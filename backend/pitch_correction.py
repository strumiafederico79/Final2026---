"""
pitch_correction.py — Auto Pitch Correction para vocales/instrumentos.

Notas:
- Usa PYIN para detectar F0 y cromagramas para estimar tonalidad.
- Cuantiza el pitch a una escala musical.
- Aplica una curva de corrección variable en el tiempo, en lugar de usar
  un único desplazamiento medio para todo el audio.
- Mantiene los canales de audio y evita contaminar la corrección con frames
  no sonoros/no detectados.
"""

from __future__ import annotations

import logging
from typing import Optional, Tuple

import numpy as np

try:
    import librosa
except ImportError:
    librosa = None  # type: ignore[assignment]


logger = logging.getLogger(__name__)

# Tolerancia de segmentación de la curva de pitch: centros consecutivos con
# rango ≤ 1 cent forman UN segmento (una "nota sostenida") que se procesa con
# una sola pasada exacta de apply_pitch_shift. Ver
# apply_time_varying_pitch_shift para el análisis completo.
_SEGMENT_TOL_CENTS = 1.0


# Pitch classes (C=0 ... B=11)
SCALES = {
    "C_major":  [0, 2, 4, 5, 7, 9, 11],
    "G_major":  [7, 9, 11, 0, 2, 4, 6],
    "D_major":  [2, 4, 6, 7, 9, 11, 1],
    "A_major":  [9, 11, 1, 2, 4, 6, 8],
    "E_major":  [4, 6, 8, 9, 11, 1, 3],
    "B_major":  [11, 1, 3, 4, 6, 8, 10],
    "F#_major": [6, 8, 10, 11, 1, 3, 5],
    "Db_major": [1, 3, 5, 6, 8, 10, 0],
    "Ab_major": [8, 10, 0, 1, 3, 5, 7],
    "Eb_major": [3, 5, 7, 8, 10, 0, 2],
    "Bb_major": [10, 0, 2, 3, 5, 7, 9],
    "F_major":  [5, 7, 9, 10, 0, 2, 4],
    "A_minor":  [9, 11, 0, 2, 4, 5, 7],
    "E_minor":  [4, 6, 7, 9, 11, 0, 2],
    "B_minor":  [11, 1, 2, 4, 6, 7, 9],
    "F#_minor": [6, 8, 9, 11, 1, 2, 4],
    "C#_minor": [1, 3, 4, 6, 8, 9, 11],
    "G#_minor": [8, 10, 11, 1, 3, 4, 6],
    "D#_minor": [3, 5, 6, 8, 10, 11, 1],
    "A#_minor": [10, 0, 1, 3, 5, 6, 8],
    "F_minor":  [5, 7, 8, 10, 0, 1, 3],
    "C_minor":  [0, 2, 3, 5, 7, 8, 10],
    "G_minor":  [7, 9, 10, 0, 2, 3, 5],
    "D_minor":  [2, 4, 5, 7, 9, 10, 0],
}


def _as_audio_array(audio: np.ndarray) -> np.ndarray:
    """Valida y normaliza el dtype del audio sin cambiar su forma."""
    audio = np.asarray(audio)
    if audio.ndim not in (1, 2):
        raise ValueError("audio debe ser mono (n,) o multicanal (n_channels, n_samples).")
    if not np.issubdtype(audio.dtype, np.number):
        raise TypeError("audio debe contener valores numéricos.")
    return audio.astype(np.float32, copy=False)


def _to_mono(audio: np.ndarray) -> np.ndarray:
    """Convierte (n,) o (channels, n) a mono."""
    if audio.ndim == 1:
        return audio
    return np.mean(audio, axis=0)


def detect_pitch_contour(
    audio: np.ndarray,
    sr: int,
    hop_length: int = 256,
    fmin: float = 60.0,
    fmax: float = 1200.0,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Detecta el contorno F0 con PYIN.

    Devuelve:
        pitches_hz: F0 por frame; NaN cuando no hay pitch fiable.
        confidences: probabilidad de frame sonoro (0..1).
        times: tiempo de cada frame en segundos.
    """
    if librosa is None:
        raise RuntimeError("librosa no está instalada; es necesaria para pitch correction.")

    if sr <= 0:
        raise ValueError("sr debe ser mayor que 0.")
    if fmin <= 0 or fmax <= fmin:
        raise ValueError("Debe cumplirse 0 < fmin < fmax.")

    audio = _as_audio_array(audio)
    mono = _to_mono(audio)

    if mono.size == 0:
        return np.array([]), np.array([]), np.array([])

    try:
        f0, voiced_flag, voiced_probs = librosa.pyin(
            mono,
            fmin=fmin,
            fmax=fmax,
            sr=sr,
            hop_length=hop_length,
        )
    except (AttributeError, TypeError):
        # Compatibilidad con versiones de librosa donde PYIN no está disponible.
        logger.warning("librosa.pyin no disponible; usando piptrack como fallback.")
        try:
            spectrum = np.abs(
                librosa.stft(mono, n_fft=2048, hop_length=hop_length)
            )
            pitches, magnitudes = librosa.piptrack(
                S=spectrum,
                sr=sr,
                hop_length=hop_length,
                fmin=fmin,
                fmax=fmax,
                threshold=0.1,
            )

            indexes = np.argmax(magnitudes, axis=0)
            frame_idx = np.arange(magnitudes.shape[1])
            pitches_hz = pitches[indexes, frame_idx].astype(float)
            selected_mag = magnitudes[indexes, frame_idx].astype(float)

            # FIX (informe DSP agente 3): la "confianza" era una normalización
            # GLOBAL (dividir por el máx de TODO el track) → un frame con pitch
            # nítido en un pasaje quedado recibía confianza ~0 y era descartado
            # por confidence_threshold, aunque la nota fuera clara. Ahora se
            # usa SALIENCIA POR FRAME: magnitud del pico elegido sobre la suma
            # de magnitudes del propio frame. Un tono concentra la energía en
            # pocos bins (saliencia alta); ruido blanco la reparte entre todos
            # (saliencia ≈ 1/n_bins) — discrimina tono vs ruido dentro de cada
            # frame, con la semántica 0..1 de la voiced probability de pYIN.
            frame_sum = np.sum(magnitudes, axis=0)
            confidence = np.where(
                frame_sum > 0.0,
                selected_mag / np.maximum(frame_sum, 1e-12),
                0.0,
            )
            confidence = np.clip(confidence, 0.0, 1.0)
            pitches_hz[pitches_hz <= 0] = np.nan

            times = librosa.frames_to_time(
                np.arange(len(pitches_hz)), sr=sr, hop_length=hop_length
            )
            return pitches_hz, confidence, times
        except Exception as exc:
            logger.exception("Error en fallback de pitch detection: %s", exc)
            return np.array([]), np.array([]), np.array([])
    except Exception as exc:
        logger.exception("Error en pitch detection: %s", exc)
        return np.array([]), np.array([]), np.array([])

    # PYIN devuelve NaN en frames sin F0; voiced_probs aporta confianza.
    pitches_hz = np.asarray(f0, dtype=float)
    confidences = np.asarray(voiced_probs, dtype=float)
    confidences[~np.isfinite(confidences)] = 0.0
    pitches_hz[~np.isfinite(pitches_hz)] = np.nan

    # No usamos voiced_flag para reemplazar la F0: PYIN ya representa la
    # incertidumbre correctamente con NaN + voiced probability.
    del voiced_flag

    times = librosa.frames_to_time(
        np.arange(len(pitches_hz)), sr=sr, hop_length=hop_length
    )
    return pitches_hz, confidences, times


def hz_to_midi(hz: float) -> float:
    """Convierte Hz a número de nota MIDI."""
    if not np.isfinite(hz) or hz <= 0:
        return np.nan
    return 12.0 * np.log2(hz / 440.0) + 69.0


def midi_to_hz(midi: float) -> float:
    """Convierte número MIDI a Hz."""
    if not np.isfinite(midi):
        return np.nan
    return 440.0 * (2.0 ** ((midi - 69.0) / 12.0))


def pitch_to_cents_error(pitch_hz: float, reference_hz: float) -> float:
    """Devuelve cuánto hay que desplazar `pitch_hz` para llegar a `reference_hz`.

    Negativo = bajar. Positivo = subir.
    """
    if pitch_hz <= 0 or reference_hz <= 0:
        return 0.0
    midi_pitch = hz_to_midi(pitch_hz)
    midi_ref = hz_to_midi(reference_hz)
    if not np.isfinite(midi_pitch) or not np.isfinite(midi_ref):
        return 0.0
    return (midi_ref - midi_pitch) * 100.0


def detect_key(
    audio: np.ndarray,
    sr: int,
    hop_length: int = 512,
) -> Tuple[str, float]:
    """Estima la tonalidad como (scale_name, confidence)."""
    if librosa is None:
        return "C_major", 0.0

    audio = _as_audio_array(audio)
    mono = _to_mono(audio)

    if mono.size == 0:
        return "C_major", 0.0

    try:
        chroma = librosa.feature.chroma_cqt(
            y=mono,
            sr=sr,
            hop_length=hop_length,
        )
        chroma_mean = np.mean(chroma, axis=1)
        total = float(np.sum(chroma_mean))

        if total <= 0:
            return "C_major", 0.0

        # Puntúa la energía relativa dentro de la escala, no un valor
        # absoluto dependiente de duración/ganancia.
        normalized = chroma_mean / total
        best_scale = max(
            SCALES,
            key=lambda name: float(np.sum(normalized[SCALES[name]])),
        )
        best_score = float(np.sum(normalized[SCALES[best_scale]]))

        # Confianza: qué tan concentrado está el score en la escala detectada.
        # Si best_score = 7/12 (distribución uniforme), conf = 0.
        # Si best_score ≈ 1.0 (todo en 7 notas), conf = 1.
        # Escala ajustada: 7/12 (baseline) -> 1.0 (pico).
        confidence = float(np.clip((best_score - 7.0 / 12.0) / (1.0 - 7.0 / 12.0), 0.0, 1.0))
        return best_scale, confidence
    except Exception as exc:
        logger.exception("Error en detección de tonalidad: %s", exc)
        return "C_major", 0.0


def quantize_to_scale(
    pitch_hz: float,
    scale_name: str,
    cents_tolerance: float = 50.0,
) -> float:
    """Cuantiza un pitch a la nota más cercana de una escala."""
    if (
        not np.isfinite(pitch_hz)
        or pitch_hz <= 0
        or scale_name not in SCALES
        or cents_tolerance < 0
    ):
        return pitch_hz

    midi_pitch = hz_to_midi(pitch_hz)
    if not np.isfinite(midi_pitch):
        return pitch_hz

    # Buscar en varios registros evita problemas alrededor de los límites
    # entre octavas.
    base_octave = int(np.floor(midi_pitch / 12.0))
    candidates = [
        (octave * 12 + pitch_class)
        for octave in range(base_octave - 1, base_octave + 2)
        for pitch_class in SCALES[scale_name]
    ]
    best_midi = min(candidates, key=lambda value: abs(midi_pitch - value))
    error_cents = abs(best_midi - midi_pitch) * 100.0

    if error_cents <= cents_tolerance:
        corrected_hz = midi_to_hz(float(best_midi))
        logger.debug(
            "Pitch correction: %.1f Hz -> %.1f Hz (%.1f cents)",
            pitch_hz,
            corrected_hz,
            (best_midi - midi_pitch) * 100.0,
        )
        return corrected_hz

    return pitch_hz


def _smooth_valid_curve(
    values: np.ndarray,
    valid: np.ndarray,
    size: int,
) -> np.ndarray:
    """Suaviza solo muestras válidas sin dejar que NaN contamine la curva."""
    if size <= 1:
        return values.copy()

    from scipy.ndimage import uniform_filter1d

    values_filled = np.where(valid, values, 0.0)
    weights = valid.astype(np.float32)

    numerator = uniform_filter1d(values_filled, size=size, mode="nearest")
    denominator = uniform_filter1d(weights, size=size, mode="nearest")

    smoothed = np.zeros_like(values, dtype=float)
    np.divide(
        numerator,
        denominator,
        out=smoothed,
        where=denominator > 1e-8,
    )
    return np.where(valid, smoothed, 0.0)


def _resample_shifts(
    shifts_cents: np.ndarray,
    times: np.ndarray,
    target_times: np.ndarray,
) -> np.ndarray:
    """Interpola la curva de cents al centro de cada bloque de audio."""
    valid = (
        np.isfinite(shifts_cents)
        & np.isfinite(times)
        & (times >= 0)
        & (times <= times[-1] if len(times) else False)
    )
    if np.count_nonzero(valid) == 0:
        return np.zeros_like(target_times, dtype=float)

    valid_times = times[valid]
    valid_shifts = shifts_cents[valid]

    if len(valid_times) == 1:
        return np.full_like(target_times, valid_shifts[0], dtype=float)

    return np.interp(
        target_times,
        valid_times,
        valid_shifts,
        left=valid_shifts[0],
        right=valid_shifts[-1],
    )


def apply_pitch_shift(
    audio: np.ndarray,
    sr: int,
    cents: float,
    mode: str = "librosa",
    n_fft: int = 2048,
) -> np.ndarray:
    """Aplica un pitch shift global manteniendo la duración."""
    audio = _as_audio_array(audio)

    if abs(float(cents)) < 1.0:
        return audio.copy()

    if librosa is None or mode != "librosa":
        logger.warning(
            "No hay backend de pitch shifting disponible; se devuelve audio sin modificar."
        )
        return audio.copy()

    try:
        return librosa.effects.pitch_shift(
            audio,
            sr=sr,
            n_steps=float(cents) / 100.0,
            n_fft=n_fft,
        ).astype(audio.dtype, copy=False)
    except Exception as exc:
        logger.exception("Error aplicando pitch shift global: %s", exc)
        return audio.copy()


def apply_time_varying_pitch_shift(
    audio: np.ndarray,
    sr: int,
    shifts_cents: np.ndarray,
    times: np.ndarray,
    hop_length: int = 512,
    window_length: int = 4096,
) -> np.ndarray:
    """Aplica una curva de pitch variable en el tiempo con UNA pasada exacta
    por segmento (notas) y crossfades Hann periódicos sólo en los cambios.

    FIX (informe DSP agente 3, extendido por verificación con invariantes):
    el OLA por bloques shift-eados INDEPENDIENTEMENTE con overlap denso
    (hop=512/wl=2048, los defaults reales de PitchCorrectionProcessor)
    reinicia la fase del phase vocoder en cada bloque; los resets suman
    incoherentemente y el pitch de SALIDA se desvía mediblemente de la
    curva pedida: +33 cents sobre un tono sostenido con +50 pedidos (y
    −8 cents con wl=4096) — un corrector de pitch que cuantiza a la escala
    no puede darse ese lujo: la corrección llega desviada en más de medio
    semitono.

    Diseño nuevo (el clásico de los correctores por bloques de notas):
    1) Resamplear la curva de cents a la grilla de centros (como antes).
    2) Segmentarla en runs (casi) constantes (rango ≤ _SEGMENT_TOL_CENTS):
       las notas sostenidas — el caso de uso real de la cuantización.
    3) Aplicar UN solo `apply_pitch_shift` de buffer entero por segmento
       (phase vocoder SIN resets intermedios → pitch exacto en el tramo).
    4) Crossfadear entre segmentos con rampas Hann periódicas
       complementarias (suman exactamente 1.0), de 2·hop de ancho,
       centradas en el cambio de nota. Los glides del smoothing quedan
       como segmentos cortos con el shift mediano del tránsito.
    """
    if librosa is None:
        return _as_audio_array(audio).copy()

    audio = _as_audio_array(audio)
    if audio.size == 0 or len(shifts_cents) == 0:
        return audio.copy()

    n_samples = audio.shape[-1]

    # Audio muy corto: no hay lugar para segmentos ni crossfades; shift
    # global con la mediana de la curva (mismo fallback que antes).
    if n_samples < 1024:
        median_shift = float(np.nanmedian(shifts_cents)) if np.any(np.isfinite(shifts_cents)) else 0.0
        logger.debug(f"Audio muy corto ({n_samples} samples); shift global de {median_shift:.1f} cents")
        return apply_pitch_shift(audio, sr, median_shift)

    # Grilla de centros: hop de análisis de la curva y también mitad del
    # crossfade entre segmentos. La fórmula conserva el hop de producción
    # anterior (512 con los defaults del processor).
    hop = max(256, min(int(hop_length * 2), max(window_length // 4, 256)))
    centers = np.arange(0, n_samples, hop, dtype=int)
    center_times = centers / float(sr)
    block_shifts = _resample_shifts(
        np.asarray(shifts_cents, dtype=float),
        np.asarray(times, dtype=float),
        center_times,
    )

    if float(np.max(np.abs(block_shifts))) < 1.0:
        return audio.copy()

    # ── 1. Segmentación greedy en runs de rango ≤ tol ─────────────────────
    tol = _SEGMENT_TOL_CENTS
    segments: list = []  # (i0, i1) índices de centros inclusivos
    i0 = 0
    seg_min = seg_max = float(block_shifts[0])
    for i in range(1, len(block_shifts)):
        lo = min(seg_min, float(block_shifts[i]))
        hi = max(seg_max, float(block_shifts[i]))
        if hi - lo > tol:
            segments.append((i0, i - 1))
            i0 = i
            seg_min = seg_max = float(block_shifts[i])
        else:
            seg_min, seg_max = lo, hi
    segments.append((i0, len(block_shifts) - 1))

    # ── 2. Regiones en samples con overlap de 2·hop en cada frontera ─────
    # Frontera k (entre segmento k y k+1) en el punto medio de los centros
    # que rodean el cambio; la región k cubre [m_{k-1}-hop, m_k+hop) para
    # que el crossfade de la frontera tenga contenido válido de ambos lados.
    boundaries = []
    for k in range(len(segments) - 1):
        last_center_of_k = centers[segments[k][1]]
        first_center_of_next = centers[segments[k + 1][0]]
        boundaries.append(int((last_center_of_k + first_center_of_next) // 2))

    regions: list = []  # (s, e, shift_cents)
    for k, (c0, c1) in enumerate(segments):
        s = 0 if k == 0 else max(0, boundaries[k - 1] - hop)
        e = n_samples if k == len(segments) - 1 else min(n_samples, boundaries[k] + hop)
        if e <= s:
            continue
        seg_shift = float(np.median(block_shifts[c0:c1 + 1]))
        regions.append((s, e, seg_shift))

    # ── 3. Rampas Hann periódicas complementarias ─────────────────────────
    # hann_periódica(2n)[i] + hann_periódica(2n)[n+i] = 1 exacto → el
    # crossfade suma 1.0 en toda la zona de solape (COLA exacto).
    ramp: np.ndarray = np.hanning(2 * hop + 1)[:-1].astype(np.float32)
    rising, falling = ramp[:hop], ramp[hop:]

    if audio.ndim == 1:
        out = np.zeros(n_samples, dtype=np.float32)
    else:
        out = np.zeros_like(audio, dtype=np.float32)
    weight = np.zeros(n_samples, dtype=np.float32)

    for s, e, seg_shift in regions:
        region_audio = audio[..., s:e]
        if abs(seg_shift) < 1.0:
            shifted = region_audio
        else:
            shifted = apply_pitch_shift(
                region_audio, sr, seg_shift,
                n_fft=min(2048, e - s),
            )
        w = np.ones(e - s, dtype=np.float32)
        if s > 0:
            w[:hop] = rising
        if e < n_samples:
            w[-hop:] = falling
        if audio.ndim == 1:
            out[s:e] += shifted.astype(np.float32) * w
        else:
            out[..., s:e] += shifted.astype(np.float32) * w[np.newaxis, :]
        weight[s:e] += w

    # Normalización por peso (COLA exacto en las zonas de fade; 1.0 en los
    # interiores). Donde el peso quedó ~0 (no debería ocurrir: las regiones
    # tapan todo el buffer) se conserva el audio original.
    weight_mask = weight > 1e-6
    processed = np.divide(
        out,
        np.maximum(weight, 1e-6),
        out=np.zeros_like(out),
        where=weight_mask,
    )
    processed = np.where(weight_mask, processed, audio)
    return processed.astype(audio.dtype, copy=False)


class PitchCorrectionProcessor:
    """Corrector de pitch automático para vocales/instrumentos."""

    MODES = {
        "OFF": 0.0,
        "LIGHT": 20.0,
        "MEDIUM": 50.0,
        "STRONG": 100.0,
    }

    def __init__(self, sr: int):
        if sr <= 0:
            raise ValueError("sr debe ser mayor que 0.")
        self.sr = int(sr)
        self._detected_key: Optional[str] = None
        self._detected_key_confidence: float = 0.0

    def process(
        self,
        audio: np.ndarray,
        mode: str = "MEDIUM",
        scale: Optional[str] = None,
        glide_time_ms: float = 50.0,
        hop_length: int = 256,
        fmin: float = 60.0,
        fmax: float = 1200.0,
        confidence_threshold: float = 0.20,
    ) -> np.ndarray:
        """Aplica corrección de pitch variable en el tiempo."""
        audio = _as_audio_array(audio)

        mode = mode.upper()
        if mode == "OFF":
            return audio.copy()
        if mode not in self.MODES:
            raise ValueError(
                f"mode inválido: {mode!r}. Usa uno de {tuple(self.MODES)}."
            )
        # BUGFIX: el frontend puede mandar scale="" (string vacío) o None
        # para indicar "detección automática". Aquí normalizamos ambos a None.
        if scale == "":
            scale = None
        if scale is not None and scale not in SCALES:
            raise ValueError(
                f"scale inválida: {scale!r}. Usa una de {tuple(SCALES)}."
            )
        if glide_time_ms < 0:
            raise ValueError("glide_time_ms no puede ser negativo.")

        pitches, confidences, times = detect_pitch_contour(
            audio,
            self.sr,
            hop_length=hop_length,
            fmin=fmin,
            fmax=fmax,
        )
        if len(pitches) == 0:
            return audio.copy()

        if scale is None:
            scale, conf = detect_key(audio, self.sr, hop_length=hop_length)
            self._detected_key = scale
            self._detected_key_confidence = conf
        else:
            self._detected_key = scale
            self._detected_key_confidence = 1.0

        logger.info(
            "Pitch correction: mode=%s scale=%s confidence=%.2f",
            mode,
            self._detected_key,
            self._detected_key_confidence,
        )

        # Solo corrige frames con pitch y confianza suficientes.
        valid = (
            np.isfinite(pitches)
            & np.isfinite(confidences)
            & (confidences >= confidence_threshold)
        )
        shifts_cents = np.zeros_like(pitches, dtype=float)

        for idx in np.flatnonzero(valid):
            corrected = quantize_to_scale(
                float(pitches[idx]),
                scale,
                self.MODES[mode],
            )
            shifts_cents[idx] = pitch_to_cents_error(
                float(pitches[idx]),
                float(corrected),
            )

        # Glide expresado en número de frames.
        if glide_time_ms > 0 and len(shifts_cents) > 1:
            frame_duration_ms = 1000.0 * hop_length / self.sr
            glide_frames = max(1, int(round(glide_time_ms / frame_duration_ms)))
            shifts_cents = _smooth_valid_curve(
                shifts_cents,
                valid,
                glide_frames,
            )

        if not np.any(valid):
            logger.warning("No se encontraron frames con pitch suficientemente fiable.")
            return audio.copy()

        return apply_time_varying_pitch_shift(
            audio,
            self.sr,
            shifts_cents=shifts_cents,
            times=times,
            hop_length=hop_length,
            window_length=max(2048, hop_length * 8),
        )

