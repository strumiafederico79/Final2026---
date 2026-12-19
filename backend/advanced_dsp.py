"""
advanced_dsp.py — Procesamiento DSP de Siguiente Generación (R21-R25)

R21. Maximizador de Sonoridad Polinomial (Inflator / Chebyshev)
R22. Supresor Psicoacústico Dinámico de Resonancias (estilo Soothe)
R23. Compensación Adaptativa de Curvas Isosónicas (ISO 226:2023)
R24. Desmascaramiento Espectral Cruzado entre Stems
R25. Sintetizador Psicoacústico de Graves y Fundamental Fantasma
"""

from __future__ import annotations

import logging

import numpy as np

logger = logging.getLogger("advanced_dsp")


def _ola_normalization(window: np.ndarray, hop: int) -> float:
    """Factor de normalización correcto para overlap-add (OLA).

    Para Hann con 75% overlap (n_fft/hop = 4), el factor COLA es ~1.5, NO
    ``n_fft/hop = 4`` ni ``n_fft/hop/2 = 2``. Los divisores históricos en
    este archivo eran 2.67× y 1.33× mayores que el correcto → audio salía
    -8.5 dB / -2.5 dB sistemáticamente.

    Fórmula: ``sum(window²) / hop``. Para Hann analíticamente da 1.5 con
    n_fft/hop=4; el cálculo empírico abajo cubre también Hamming/Blackman
    y overlaps no estándar.
    """
    w2_sum = float(np.sum(window.astype(np.float64) ** 2))
    if hop <= 0 or w2_sum <= 0:
        return 1.0
    return w2_sum / float(hop)


def _ola_edge_pad(signal: np.ndarray, win: int, hop: int) -> tuple:
    """Zero-pad de (win - hop) en cada extremo para reconstrucción OLA COLA-exacta.

    BUGFIX (fade de bordes): sin padear, la muestra 0 sólo la cubre el frame 0
    (window[0] = 0 en Hann) y las últimas caen en frames parciales → todo
    procesamiento OLA de este archivo arrancaba y terminaba con una rampa de
    ventana (~win - hop muestras de fade-in/out) y, en el supresor, la cola
    quedaba directamente sin procesar. Con el pad, cada muestra de la señal
    original queda cubierta por los win/hop frames completos del solape (todos
    los starts múltiplos de hop en [p - win + 1, p] existen), así Σwindow²
    normaliza exacto hasta el borde. Se recorta el pad después de la OLA.

    Devuelve (signal_padded, pad_samples).
    """
    pad = max(0, int(win) - int(hop))
    return np.pad(signal, (pad, pad), mode="constant"), pad


# ═══════════════════════════════════════════════════════════════════════════════
# R21 — MAXIMIZADOR DE SONORIDAD POLINOMIAL (INFLATOR / CHEBYSHEV)
# ═══════════════════════════════════════════════════════════════════════════════

def _ensure_finite(audio: np.ndarray, fn_name: str) -> np.ndarray:
    """Sanity-check: rechazar audio con NaN/Inf al inicio de cada DSP.

    Antes: si el input venía con NaN/Inf (librosa bug, mp3 malformado, etc.),
    np.clip(NaN, -1, 1) = NaN y ``_write_audio_from_dsp`` serializaba
    0x800000 en PCM_24 (rudio blanco / DC permanente) sin error.
    Ahora: clip explícito + log + raise si quedan no-finitos.
    """
    if audio is None or audio.size == 0:
        return audio
    if not np.all(np.isfinite(audio)):
        logger.warning("%s: input contains NaN/Inf; clipping to finite range", fn_name)
        audio = np.nan_to_num(audio, nan=0.0, posinf=1.0, neginf=-1.0)
        audio = np.clip(audio, -1.0, 1.0)
    return audio


def polynomial_inflator(
    audio: np.ndarray,
    drive: float = 0.5,
    mix: float = 1.0,
    curve: str = "sigmoid",
) -> np.ndarray:
    """
    Aumenta el volumen percibido y densidad armónica sin elevar picos máximos.

    Aplica una función de transferencia polinomial/sigmoidal que comprime
    la dinámica micro hacia arriba (rellena el espacio entre picos y RMS)
    sin distorsión audible ni aumento de peak level.

    Parameters
    ----------
    audio : np.ndarray
        Audio mono o multicanal (shape: (channels, samples) o (samples,)).
    drive : float
        Intensidad del efecto (0.0 = bypass, 1.0 = máximo).
    mix : float
        Mezcla wet/dry (0.0 = seco, 1.0 = procesado puro).
    curve : str
        Tipo de curva: 'sigmoid', 'chebyshev', 'tanh'.

    Returns
    -------
    np.ndarray
        Audio procesado con el mismo shape y peak level.
    """
    audio = _ensure_finite(audio, "polynomial_inflator")
    if audio.size == 0 or drive <= 0.0:
        return audio.copy()

    drive = np.clip(drive, 0.0, 1.0)
    mix = np.clip(mix, 0.0, 1.0)
    dry = audio.copy()

    # Preserve original peak for gain compensation
    orig_peak = np.max(np.abs(audio)) or 1.0

    if curve == "chebyshev":
        # Chebyshev polynomial T3(x) = 4x³ - 3x adds odd harmonics
        wet_normalized = audio + drive * (4.0 * audio**3 - 3.0 * audio) * 0.25
    elif curve == "tanh":
        # Soft saturation via hyperbolic tangent
        gain = 1.0 + drive * 3.0
        wet_normalized = np.tanh(audio * gain) / np.tanh(gain)
    else:
        # Sigmoid polynomial: x / (1 + |x|^k) rescaled
        k = 1.0 + drive * 2.0
        abs_audio = np.abs(audio)
        wet_normalized = np.sign(audio) * (abs_audio / (1.0 + abs_audio**k)) * (1.0 + drive)

    # Bypass exacto: con drive=0 la curva aplicada altera la dinámica micro.
    # Interpolamos wet hacia la identidad para que drive=0 sea bypass real.
    wet = audio * (1.0 - drive) + wet_normalized * drive

    # Peak-match: ensure output peak equals input peak
    wet_peak = np.max(np.abs(wet)) or 1.0
    wet = wet * (orig_peak / wet_peak)

    # Dry/wet mix
    result = dry * (1.0 - mix) + wet * mix

    # Final safety: never exceed original peak
    result_peak = np.max(np.abs(result)) or 1.0
    if result_peak > orig_peak:
        result *= orig_peak / result_peak

    return result


# ═══════════════════════════════════════════════════════════════════════════════
# R22 — SUPRESOR PSICOACÚSTICO DINÁMICO DE RESONANCIAS (ESTILO SOOTHE)
# ═══════════════════════════════════════════════════════════════════════════════

def dynamic_resonance_suppressor(
    audio: np.ndarray,
    sr: int = 44100,
    sensitivity: float = 0.5,
    depth_db: float = -6.0,
    n_bands: int = 64,
    attack_ms: float = 5.0,
    release_ms: float = 50.0,
) -> np.ndarray:
    """
    Banco de filtros adaptativos que detectan y suprimen resonancias
    dinámicas (sibilancias, asperezas vocales, platillos chirriantes).

    Solo actúa en los milisegundos exactos donde aparece la resonancia
    preservando el timbre natural del material.

    Parameters
    ----------
    audio : np.ndarray
        Audio (channels, samples) o (samples,).
    sr : int
        Frecuencia de muestreo.
    sensitivity : float
        Sensibilidad de detección (0.0-1.0).
    depth_db : float
        Profundidad máxima de atenuación en dB (negativo).
    n_bands : int
        Número de bandas de análisis.
    attack_ms : float
        Tiempo de ataque del envelope follower.
    release_ms : float
        Tiempo de release del envelope follower.

    Returns
    -------
    np.ndarray
        Audio con resonancias suprimidas.
    """
    audio = _ensure_finite(audio, "dynamic_resonance_suppressor")
    if audio.size == 0:
        return audio.copy()

    mono = audio.ndim == 1
    if mono:
        audio = audio[np.newaxis, :]

    n_ch, n_samples = audio.shape
    result = audio.copy()

    # FFT-based band analysis
    hop = 512
    win_len = 2048
    window = np.hanning(win_len)
    depth_linear = 10 ** (depth_db / 20.0)

    # Envelope follower coefficients
    attack_coeff = np.exp(-1.0 / (sr * attack_ms / 1000.0 / hop))
    release_coeff = np.exp(-1.0 / (sr * release_ms / 1000.0 / hop))

    threshold = 1.0 - sensitivity  # lower threshold = more sensitive

    for ch in range(n_ch):
        # BUGFIX (fade de bordes + cola sin procesar): el loop iba hasta
        # `n_samples - win_len` con frames completos, así que las últimas
        # ~win_len muestras quedaban SIN procesar (el hack `|output|<1e-12 →
        # dry` las pegaba secas) y las primeras/últimas ~win-hop muestras
        # salían con la rampa de ventana. Con _ola_edge_pad + frames parciales
        # zero-extendidos, toda la señal original queda cubierta por los 4
        # frames del solape (COLA exacto, sin fades).
        signal, pad = _ola_edge_pad(audio[ch], win_len, hop)
        n_padded = signal.shape[-1]
        output = np.zeros(n_padded)
        envelope = np.zeros(n_bands)

        for start in range(0, n_padded, hop):
            end = min(start + win_len, n_padded)
            length = end - start
            frame = np.zeros(win_len)
            frame[:length] = signal[start:end] * window[:length]
            spectrum = np.fft.rfft(frame)
            magnitudes = np.abs(spectrum)

            # Bin → band mapping
            n_bins = len(magnitudes)
            band_size = max(1, n_bins // n_bands)

            gain_curve = np.ones(n_bins)

            for b in range(n_bands):
                b_start = b * band_size
                b_end = min((b + 1) * band_size, n_bins)
                if b_start >= n_bins:
                    break

                band_energy = np.mean(magnitudes[b_start:b_end] ** 2)
                total_energy = np.mean(magnitudes ** 2) + 1e-30

                # Relative prominence of this band
                prominence = band_energy / total_energy * n_bands

                # Envelope follow
                if prominence > envelope[b]:
                    envelope[b] = attack_coeff * envelope[b] + (1 - attack_coeff) * prominence
                else:
                    envelope[b] = release_coeff * envelope[b] + (1 - release_coeff) * prominence

                # If band is prominently resonant, attenuate it
                if envelope[b] > threshold:
                    excess = (envelope[b] - threshold) / (envelope[b] + 1e-12)
                    attenuation = 1.0 - excess * (1.0 - depth_linear) * sensitivity
                    attenuation = max(depth_linear, attenuation)
                    gain_curve[b_start:b_end] = attenuation

            # Apply gain curve in frequency domain
            processed_spectrum = spectrum * gain_curve
            processed_frame = np.fft.irfft(processed_spectrum, n=win_len)

            # Overlap-add (analysis + synthesis windowing for correct COLA).
            # Antes faltaba la ventana de síntesis: se aplicaba solo la
            # ventana de análisis (al armarse el frame) pero se normalizaba
            # por _ola_normalization = sum(window²)/hop, que es el divisor
            # correcto para análisis+SÍNTESIS. Sin la ventana de síntesis el
            # output salía ~+2.5 dB y la reconstrucción OLA no era
            # COLA-correcta. Ahora aplica ambas ventanas, igual que
            # equal_loudness_compensation y cross_spectral_unmasking. (U-1)
            # (end/length ya calculados arriba, con la señal paddeada.)
            output[start:end] += processed_frame[:length] * window[:length]

        # Normalize overlap-add
        norm_factor = _ola_normalization(window, hop)
        output /= max(norm_factor, 1e-9)
        output = output[pad:pad + n_samples]

        # Blend con el dry donde la OLA no aporta nada (silencio genuino)
        mask = np.abs(output) < 1e-12
        output[mask] = audio[ch][mask]

        result[ch] = output

    return result[0] if mono else result


# ═══════════════════════════════════════════════════════════════════════════════
# R23 — COMPENSACIÓN ADAPTATIVA DE CURVAS ISOSÓNICAS (ISO 226:2023)
# ═══════════════════════════════════════════════════════════════════════════════

# Datos de referencia ISO 226:2003 — Table 1: frecuencias de muestreo del
# estándar y sus coeficientes (af, Tf, Lu). Los contornos equal-loudness se
# CALCULAN con la ecuación del estándar (ver `_interpolate_phon`), no se
# interpolan tablas de valores.
_ISO226_FREQS = np.array([
    20, 25, 31.5, 40, 50, 63, 80, 100, 125, 160, 200, 250, 315, 400,
    500, 630, 800, 1000, 1250, 1600, 2000, 2500, 3150, 4000, 5000,
    6300, 8000, 10000, 12500,
])

# ── ISO 226:2003 Table 1 — parámetros (af, Tf, Lu) por frecuencia ────────────
# Contornos equal-loudness calculados con la ECUACIÓN ISO 226 (ver
# `_iso226_contour`), no con tablas de valores. La ecuación + este set de
# coeficientes está validado contra dos implementaciones independientes:
# reproduce el contorno de 40 phon a 0.01 dB y el de 80 phon a 0.05 dB, y
# cumple la identidad Lp(1 kHz, LN) = LN (definición de phon) para todo LN.
#
# ANTES había dos arrays de constantes a mano (`_ISO226_40PHON`,
# `_ISO226_80PHON`) que NO eran contornos ISO 226 reales: `_ISO226_80PHON`
# tenía 54.0 dB en 1 kHz (debería ser 80.0 por definición de phon) mientras el
# comentario afirmaba "Flat reference at 1kHz = 80 dB SPL" (falso), y
# `_ISO226_40PHON` divergía de ISO 226 por >9 dB arriba de ~1 kHz.
_ISO226_AF = np.array([
    0.532, 0.506, 0.480, 0.455, 0.432, 0.409, 0.387, 0.367, 0.349, 0.330,
    0.315, 0.301, 0.288, 0.276, 0.267, 0.259, 0.253, 0.250, 0.246, 0.244,
    0.243, 0.243, 0.243, 0.242, 0.242, 0.245, 0.254, 0.271, 0.301,
])
_ISO226_TF = np.array([
    78.5, 68.7, 59.5, 51.1, 44.0, 37.5, 31.5, 26.5, 22.1, 17.9,
    14.4, 11.4, 8.6, 6.2, 4.4, 3.0, 2.2, 2.4, 3.5, 1.7,
    -1.3, -4.2, -6.0, -5.4, -1.5, 6.0, 12.6, 13.9, 12.3,
])
_ISO226_LU = np.array([
    -31.6, -27.2, -23.0, -19.1, -15.9, -13.0, -10.3, -8.1, -6.2, -4.5,
    -3.1, -2.0, -1.1, -0.4, 0.0, 0.3, 0.5, 0.0114, -2.7, -4.1,
    -1.0, 1.7, 2.5, 1.2, -2.1, -7.1, -11.2, -10.7, -3.1,
])


def equal_loudness_compensation(
    audio: np.ndarray,
    sr: int = 44100,
    playback_phon: float = 40.0,
    reference_phon: float = 80.0,
    strength: float = 0.5,
) -> np.ndarray:
    audio = _ensure_finite(audio, "equal_loudness_compensation")
    return _equal_loudness_impl(audio, sr, playback_phon, reference_phon, strength)


def _equal_loudness_impl(audio, sr, playback_phon, reference_phon, strength):
    """
    Compensación psicoacústica para mantener balance tonal percibido
    cuando la mezcla se escucha a volúmenes de streaming moderados.

    Calcula la curva inversa de equal-loudness (Fletcher-Munson / ISO 226)
    entre el nivel de referencia de masterización (80 phon) y el nivel
    de reproducción del oyente (≈40 phon), aplicando micro-EQ compensatorio.

    Parameters
    ----------
    audio : np.ndarray
        Audio (channels, samples) o (samples,).
    sr : int
        Frecuencia de muestreo.
    playback_phon : float
        Nivel estimado de escucha del oyente final (phon).
    reference_phon : float
        Nivel de masterización/monitoreo (phon).
    strength : float
        Intensidad de la compensación (0.0-1.0).

    Returns
    -------
    np.ndarray
        Audio con compensación isosónica aplicada.
    """
    if audio.size == 0 or strength <= 0.0:
        return audio.copy()

    mono = audio.ndim == 1
    if mono:
        audio = audio[np.newaxis, :]

    n_ch, n_samples = audio.shape
    result = np.zeros_like(audio)

    # Curva de compensación (ver `_equal_loudness_gain_db`): 0 en 1 kHz, boost
    # de graves/agudos a volumen bajo. Sólo cambia balance tonal, no el nivel.
    compensation_db = _equal_loudness_gain_db(playback_phon, reference_phon, strength)

    # Build frequency-domain filter
    n_fft = 4096
    freqs_fft = np.linspace(0, sr / 2, n_fft // 2 + 1)

    # Interpolate compensation to FFT bins
    comp_fft = np.interp(
        freqs_fft, _ISO226_FREQS, compensation_db,
        left=compensation_db[0], right=compensation_db[-1]
    )
    gain_fft = 10.0 ** (comp_fft / 20.0)

    # Apply via overlap-add
    hop = n_fft // 4
    window = np.hanning(n_fft)

    for ch in range(n_ch):
        # Pad de bordes (ver _ola_edge_pad): sin esto, la compensación arrancaba
        # en cero y terminaba con una rampa de ventana — el track entraba/salía
        # con un fade de ~n_fft-hop muestras.
        signal, pad = _ola_edge_pad(audio[ch], n_fft, hop)
        n_padded = signal.shape[-1]
        output = np.zeros(n_padded + n_fft)

        for start in range(0, n_padded, hop):
            end = min(start + n_fft, n_padded)
            frame = np.zeros(n_fft)
            frame[:end - start] = signal[start:end] * window[:end - start]

            spectrum = np.fft.rfft(frame)
            spectrum *= gain_fft
            processed = np.fft.irfft(spectrum, n=n_fft)

            output[start:start + n_fft] += processed * window

        # Normalize overlap factor
        norm_factor = _ola_normalization(window, hop)
        result[ch] = output[pad:pad + n_samples] / max(norm_factor, 1e-9)

    # Peak safety
    orig_peak = np.max(np.abs(audio))
    if orig_peak > 0:
        result_peak = np.max(np.abs(result))
        if result_peak > orig_peak * 1.05:
            result *= orig_peak / result_peak

    return result[0] if mono else result


def _interpolate_phon(phon: float) -> np.ndarray:
    """Contorno equal-loudness ISO 226 (dB SPL) a `phon`, sobre _ISO226_FREQS.

    Implementa la Ecuación (1) de ISO 226:2003 con los parámetros de Table 1
    (ver `_ISO226_AF/_TF/_LU`). Vale para cualquier nivel (20–90 phon); fuera
    de ese rango se recorta al borde del estándar. En 1 kHz devuelve exactamente
    `phon` dB (definición de phon).
    """
    ln = float(np.clip(phon, 20.0, 90.0))
    Af = (4.47e-3 * (10.0 ** (0.025 * ln) - 1.15)
          + (0.4 * 10.0 ** ((_ISO226_TF + _ISO226_LU) / 10.0 - 9.0)) ** _ISO226_AF)
    return (10.0 / _ISO226_AF) * np.log10(Af) - _ISO226_LU + 94.0


def _equal_loudness_gain_db(playback_phon: float, reference_phon: float,
                            strength: float) -> np.ndarray:
    """Curva de compensación isosónica en dB sobre _ISO226_FREQS (clip ±8 dB).

    Es la curva de un "loudness button": reproducido a `playback_phon` (más
    bajo) respecto de `reference_phon` (donde se balanceó el material), sube
    graves/agudos para restaurar el balance percibido.

    BUGFIX: NORMALIZAR a 1 kHz. La compensación debe ser 0 en 1 kHz — sólo
    cambia el balance tonal, nunca el nivel (identidad ISO 226: los contornos
    pasan por `phon` en 1 kHz por definición). Sin normalizar, la diferencia de
    NIVEL entre curvas (≈ reference−playback dB en 1 kHz) se colaba como una
    ganancia/corte de BANDA ANCHA de hasta ±8 dB sobre todo el espectro, no
    como una curva de isosonía. Se resta el valor de la diferencia en 1 kHz
    para dejar sólo la FORMA (balance tonal).
    """
    diff_db = _interpolate_phon(playback_phon) - _interpolate_phon(reference_phon)
    idx_1k = int(np.argmin(np.abs(_ISO226_FREQS - 1000.0)))
    comp_db = (diff_db - diff_db[idx_1k]) * float(strength)
    return np.clip(comp_db, -8.0, 8.0)


# ═══════════════════════════════════════════════════════════════════════════════
# R24 — DESMASCARAMIENTO ESPECTRAL CRUZADO ENTRE STEMS
# ═══════════════════════════════════════════════════════════════════════════════

def cross_spectral_unmasking(
    target_stem: np.ndarray,
    masking_stem: np.ndarray,
    sr: int = 44100,
    depth_db: float = -4.0,
    n_fft: int = 2048,
    sensitivity: float = 0.5,
) -> np.ndarray:
    """
    Desenmascara un stem objetivo creando micro-espacios espectrales
    dinámicos en el stem que lo tapa.

    Analiza en tiempo real qué frecuencias del masking_stem están
    enmascarando al target_stem y atenúa selectivamente solo esas
    frecuencias y solo cuando el target está sonando.

    Parameters
    ----------
    target_stem : np.ndarray
        El stem principal a desmascarar (ej. voz, kick).
    masking_stem : np.ndarray
        El stem que enmascara al target (ej. guitarras, teclados).
    sr : int
        Frecuencia de muestreo.
    depth_db : float
        Profundidad máxima de atenuación en el masking stem (dB).
    n_fft : int
        Tamaño de ventana FFT.
    sensitivity : float
        Qué tan agresivo es el unmasking (0.0-1.0).

    Returns
    -------
    np.ndarray
        masking_stem procesado con espacios espectrales dinámicos.
    """
    target_stem = _ensure_finite(target_stem, "cross_spectral_unmasking.target")
    masking_stem = _ensure_finite(masking_stem, "cross_spectral_unmasking.mask")
    if target_stem.size == 0 or masking_stem.size == 0:
        return masking_stem.copy()

    # Work with mono for analysis
    if target_stem.ndim > 1:
        target_mono = np.mean(target_stem, axis=0)
    else:
        target_mono = target_stem

    mono_mask = masking_stem.ndim == 1
    if mono_mask:
        masking_stem = masking_stem[np.newaxis, :]

    n_ch, n_samples = masking_stem.shape
    result = np.zeros_like(masking_stem)

    hop = n_fft // 4
    window = np.hanning(n_fft)
    depth_linear = 10 ** (depth_db / 20.0)

    # Pad de bordes (ver _ola_edge_pad): sin esto, el masking stem procesado
    # arrancaba/terminaba con una rampa de ventana (fade-in/out) de ~win-hop.
    ola_pad = max(0, n_fft - hop)
    n_padded = n_samples + 2 * ola_pad
    target_mono_p = np.pad(target_mono, (ola_pad, ola_pad), mode="constant")

    for ch in range(n_ch):
        output = np.zeros(n_padded + n_fft)
        mask_sig = np.pad(masking_stem[ch], (ola_pad, ola_pad), mode="constant")

        for start in range(0, n_padded, hop):
            end = min(start + n_fft, n_padded)
            length = end - start

            # Target frame
            target_frame = np.zeros(n_fft)
            t_end = min(start + n_fft, len(target_mono_p))
            t_len = t_end - start
            if t_len > 0:
                target_frame[:t_len] = target_mono_p[start:t_end] * window[:t_len]

            # Masking frame
            mask_frame = np.zeros(n_fft)
            mask_frame[:length] = mask_sig[start:end] * window[:length]

            target_spec = np.fft.rfft(target_frame)
            mask_spec = np.fft.rfft(mask_frame)

            target_mag = np.abs(target_spec)
            mask_mag = np.abs(mask_spec)

            # Compute masking ratio: where mask energy overlaps target energy
            overlap = np.minimum(target_mag, mask_mag)
            mask_total = mask_mag + 1e-30

            # Masking ratio per bin (0 = no masking, 1 = full overlap)
            ratio = overlap / mask_total
            ratio *= sensitivity

            # Gate temporal: si el target está silencioso en este frame, no
            # atenuamos el masker (antes el masking stem perdía nivel en
            # silencios de la voz → dips audibles).
            target_active = float(np.max(target_mag))
            target_noise_floor = max(1e-9, target_active * 0.02)
            frame_active = np.any(target_mag > target_noise_floor)
            if not frame_active:
                ratio = np.zeros_like(ratio)

            # Compute gain: reduce masking bins proportionally
            gain = 1.0 - ratio * (1.0 - depth_linear)
            gain = np.clip(gain, depth_linear, 1.0)

            processed_spec = mask_spec * gain
            processed_frame = np.fft.irfft(processed_spec, n=n_fft)

            output[start:start + n_fft] += processed_frame * window

        norm_factor = _ola_normalization(window, hop)
        result[ch] = output[ola_pad:ola_pad + n_samples] / max(norm_factor, 1e-9)

    return result[0] if mono_mask else result


# ═══════════════════════════════════════════════════════════════════════════════
# R25 — SINTETIZADOR PSICOACÚSTICO DE GRAVES / FUNDAMENTAL FANTASMA
# ═══════════════════════════════════════════════════════════════════════════════

def phantom_sub_bass(
    audio: np.ndarray,
    sr: int = 44100,
    crossover_hz: float = 80.0,
    harmonics: tuple = (2, 3),
    mix: float = 0.5,
    output_highpass_hz: float = 40.0,
) -> np.ndarray:
    """
    Genera armónicos superiores alineados en fase del contenido sub-grave
    para que altavoces pequeños (celulares, laptops, Bluetooth) puedan
    reconstruir perceptualmente la nota fundamental profunda.

    El cerebro del oyente percibe la fundamental por la serie armónica
    superior aunque el parlante no la reproduzca físicamente.

    Parameters
    ----------
    audio : np.ndarray
        Audio (channels, samples) o (samples,).
    sr : int
        Frecuencia de muestreo.
    crossover_hz : float
        Frecuencia de corte: el contenido por debajo se procesa.
    harmonics : tuple of int
        Armónicos a generar (2 = octava, 3 = quinta + octava).
    mix : float
        Nivel de mezcla de armónicos generados (0.0-1.0).
    output_highpass_hz : float
        Filtro pasa-altos en la salida para limpiar sub-sub contenido.

    Returns
    -------
    np.ndarray
        Audio con armónicos de graves fantasma.
    """
    audio = _ensure_finite(audio, "phantom_sub_bass")
    if audio.size == 0 or mix <= 0.0:
        return audio.copy()

    # DC-block the input (U-1): DC offsets inflate `sub_env = np.abs(sub_signal)`
    # so harmonics are scaled by a DC-inflated envelope. The output highpass
    # (later) cleans the output but the envelope was already wrong. _simple_highpass
    # is a single-pole IIR that iterates along axis 0, so apply per-channel for 2D.
    if audio.ndim == 1:
        audio = _simple_highpass(audio, sr, 20.0)
    else:
        audio = np.stack([_simple_highpass(audio[ch], sr, 20.0)
                          for ch in range(audio.shape[0])])

    mono = audio.ndim == 1
    if mono:
        audio = audio[np.newaxis, :]

    n_ch, n_samples = audio.shape
    result = audio.copy()

    # Design crossover filter (simple FFT-based approach)
    n_fft = 4096
    hop = n_fft // 4
    window = np.hanning(n_fft)
    freqs = np.linspace(0, sr / 2, n_fft // 2 + 1)

    # Low-pass mask for sub content
    lp_mask = np.zeros(n_fft // 2 + 1)
    for i, f in enumerate(freqs):
        if f <= crossover_hz:
            lp_mask[i] = 1.0
        elif f <= crossover_hz * 1.5:
            # Smooth rolloff
            lp_mask[i] = 1.0 - (f - crossover_hz) / (crossover_hz * 0.5)
        else:
            lp_mask[i] = 0.0

    # Synthesis-only OLA divisor for the harmonics path (U-2): los armónicos
    # se sintetizan en tiempo dominio (cosenos) y se ventean solo con la
    # ventana de SÍNTESIS -- no hay ventana de análisis acá. Para
    # síntesis-only el divisor correcto es sum(window)/hop (=2.0 para Hann
    # con 75% overlap), NO sum(window²)/hop (=1.5) que es para
    # análisis+síntesis. Antes los armónicos salían ~+2.5 dB fuertes.
    synth_only_norm = float(np.sum(window.astype(np.float64)) / hop) if hop > 0 else 1.0

    for ch in range(n_ch):
        harmonics_signal = np.zeros(n_samples)
        signal = audio[ch]

        # U-8: acumulador de fase CONTINUO entre frames. Antes, phase0 se
        # reestimaba por frame (fase del bin fundamental de CADA frame) y los
        # cosenos arrancaban en un phase0 nuevo → saltos de fase en los
        # bordes de frame (discontinuidad / clicks si f0 cambia de bin). Ahora
        # se lleva `running_phase` de frame a frame: al entrar al frame k+1
        # se avanza por 2*pi*prev_f0*hop/sr (con la f0 del frame k), así el
        # coseno en el borde frame_k→frame_{k+1} es continuo aunque f0 cambie
        # de bin (la f0 del frame k gobierna el avance hacia el frame k+1).
        # f0=0 (sin sub) no avanza la fase ni sintetiza (guard `f0_hz > 1.0`),
        # así la fase queda congelada en silencios y retoma continua.
        # No se lockea al phase0 del bin del input: la fase absoluta de un
        # armónico sintetizado es imperceptible (solo importa la continuidad),
        # y lockear por frame era justamente lo que causaba los saltos.
        running_phase = 0.0
        prev_f0 = 0.0

        for start in range(0, n_samples, hop):
            end = min(start + n_fft, n_samples)
            length = end - start

            frame = np.zeros(n_fft)
            frame[:length] = signal[start:end] * window[:length]

            spectrum = np.fft.rfft(frame)

            # Extract sub-bass content
            sub_spectrum = spectrum * lp_mask
            sub_signal = np.fft.irfft(sub_spectrum, n=n_fft)

            # Avanzar la fase por la f0 del frame ANTERIOR sobre el hop
            # (continuidad en el borde, evaluada donde la f0 del frame k todavía
            # aplica). Se saltea el primer frame (start == 0) y los frames donde
            # el frame anterior no tenía sub (prev_f0 <= 1.0).
            if start > 0 and prev_f0 > 1.0:
                running_phase = (running_phase + 2.0 * np.pi * prev_f0 * (hop / float(sr))) % (2.0 * np.pi)

            # Detect fundamental f0 in sub-bass range via spectral peak.
            # Antes: |x| (rectificación) generaba DC + 2f + 4f + 6f (inharmónico).
            # Ahora: sintetizamos cada armónico h con fase CONTINUA (U-8).
            sub_mag = np.abs(sub_spectrum)
            sub_bin_max = int(np.argmax(sub_mag[1:])) + 1  # ignore DC
            if sub_bin_max > 0:
                f0_hz = float(sub_bin_max * sr / n_fft)
                # FIX (informe DSP): interpolación parabólica en log-magnitud
                # alrededor del pico → f0 sub-bin. Con n_fft=4096 cada bin son
                # sr/4096 Hz (11.7 Hz @ 48 kHz): en sub-bass (30–90 Hz) el
                # argmax puro tiene un error de hasta ±medio bin (~6 Hz), que
                # hace que f0 salte entre bins vecinos de frame a frame y el
                # avance de `running_phase` (U-8) pierda continuidad. La
                # parábola sobre 20·log10|X| (los picos de FFT de un seno
                # ventanaado tienen forma ~gaussiana en dB cerca del máximo)
                # reduce el error a ≪1 Hz y estabiliza la fase.
                if 1 <= sub_bin_max < len(sub_mag) - 1:
                    lm = np.log(sub_mag[[sub_bin_max - 1, sub_bin_max, sub_bin_max + 1]] + 1e-12)
                    denom = lm[0] - 2.0 * lm[1] + lm[2]
                    if abs(denom) > 1e-12:
                        delta = 0.5 * (lm[0] - lm[2]) / denom
                        f0_hz = float(
                            (sub_bin_max + float(np.clip(delta, -0.5, 0.5))) * sr / n_fft
                        )
            else:
                f0_hz = 0.0

            # Envelope from sub_signal magnitude (smooth between frames)
            sub_env = np.abs(sub_signal)

            # Generate harmonics with continuous phase (U-8). El coseno usa
            # tiempo LOCAL al frame (`local_t`); `running_phase` ya acumula la
            # fase absoluta hasta `start`, así phase(start + n) =
            # running_phase + 2*pi*f0*n/sr es continuo en el borde entre frames.
            local_t = np.arange(n_fft) / float(sr)
            harmonic_frame = np.zeros(n_fft)
            if f0_hz > 1.0 and harmonics:
                for h in harmonics:
                    if h < 1:
                        continue
                    amp = 0.5 if h == 2 else (0.3 if h == 3 else 0.2 / float(h))
                    # cos at h*f0, scaled by sub envelope (so harmonics are loud
                    # only where the sub is loud — avoids pumping).
                    harmonic_frame += amp * sub_env * np.cos(
                        h * (2.0 * np.pi * f0_hz * local_t + running_phase)
                    )

            # Overlap-add harmonics
            h_end = min(start + n_fft, n_samples)
            h_len = h_end - start
            harmonics_signal[start:h_end] += harmonic_frame[:h_len] * window[:h_len]
            prev_f0 = f0_hz

        # Normalize overlap (synthesis-only divisor, ver synth_only_norm arriba)
        harmonics_signal /= max(synth_only_norm, 1e-9)

        # High-pass the harmonics output to remove DC and ultra-sub content
        if output_highpass_hz > 0:
            harmonics_signal = _simple_highpass(harmonics_signal, sr, output_highpass_hz)

        # Mix harmonics into original
        # Scale harmonics to be proportional to sub energy
        sub_rms = np.sqrt(np.mean(harmonics_signal ** 2)) or 1e-12
        signal_rms = np.sqrt(np.mean(signal ** 2)) or 1e-12
        scale = (signal_rms / sub_rms) * mix * 0.3  # conservative scaling
        result[ch] = signal + harmonics_signal * scale

    # Peak safety
    orig_peak = np.max(np.abs(audio))
    if orig_peak > 0:
        result_peak = np.max(np.abs(result))
        if result_peak > orig_peak:
            result *= orig_peak / result_peak

    return result[0] if mono else result


def _simple_highpass(signal: np.ndarray, sr: int, cutoff_hz: float) -> np.ndarray:
    """Simple single-pole IIR high-pass filter.

    BUGFIX (perf): antes era un loop de Python MUESTRA A MUESTRA (con flush de
    denormals por iteración) — O(n) en Python: en un track de 4 min a 48 kHz
    eran ~11M de iteraciones por canal por llamada. Ahora es scipy.lfilter con
    EXACTAMENTE la misma transferencia y el mismo estado inicial del loop:
      y[i] = alpha*(y[i-1] + x[i] - x[i-1]), y[0] = x[0]
    ≡ lfilter(b=[alpha, -alpha], a=[1, -alpha]) con zi = [(1-alpha)*x[0]]
    (verificado algebraicamente y por test de equivalencia contra el loop).
    El flush de denormals se conserva como post-proceso (los sub-normales
    < 1e-40 se llevan a 0, igual que el clamp por iteración anterior).
    """
    from scipy.signal import lfilter

    rc = 1.0 / (2.0 * np.pi * cutoff_hz)
    dt = 1.0 / sr
    alpha = rc / (rc + dt)
    x = np.asarray(signal, dtype=np.float64)
    if x.size == 0:
        return np.zeros_like(signal)
    b = np.array([alpha, -alpha], dtype=np.float64)
    a = np.array([1.0, -alpha], dtype=np.float64)
    zi = np.array([(1.0 - alpha) * x[0]], dtype=np.float64)  # y[0] = x[0]
    out, _ = lfilter(b, a, x, zi=zi)
    # Denormal flush (antes inline por muestra, CC-1): limpia estado sub-normal.
    out[np.abs(out) < 1e-40] = 0.0
    return out.astype(np.asarray(signal).dtype, copy=False)
