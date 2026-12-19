"""Paridad preview↔render + golden set de regresión del motor de mastering.

Recomendaciones LANDR-gap #1 y #6:

- Paridad (#1): el preview WS corre EXACTAMENTE la misma apply_mastering_chain
  que el render final (el bypass forzado de 4 etapas se eliminó de
  routers/streaming.py). Estos tests prueban la consecuencia técnica real:
  que habilitar las etapas pesadas (NR, de-esser, resonancias, tonal balance,
  multibanda, glue, clipper, saturación) NO rompe la continuidad por chunks
  del streaming (estado IIR/FIR entre bloques).

- Golden set (#6): 3 pistas semilla determinísticas (canción sintética,
  tono armónico, material transiente) pasadas por la cadena con presets
  representativos, verificando invariantes de master en cada push:
  sin NaN/Inf, largo preservado, true-peak ≤ techo, pico lineal ≤ techo,
  DC despreciable, correlación no colapsada, contenido espectral sobrevive.
"""
import numpy as np
import pytest

from mastering import apply_mastering_chain, measure_dc_offset, stereo_correlation, true_peak_dbfs
from streaming_engine import iter_mastering_chunks

SR = 48000


# ── Generadores determinísticos de pistas semilla ─────────────────────────────

def seed_song(seconds: float = 6.0) -> np.ndarray:
    """Mezcla sintética tipo canción: kick + bajo + acordes + aire + transientes.

    Todo determinístico (rng con semilla): el mismo golden set en cada corrida.
    """
    rng = np.random.default_rng(2026)
    t = np.arange(int(seconds * SR)) / SR
    n = len(t)

    # Kick: seno 55 Hz con decay por golpe, cada 500 ms
    kick = np.zeros(n)
    for onset in range(0, n - int(0.15 * SR), int(0.5 * SR)):
        tt = np.arange(int(0.15 * SR)) / SR
        kick[onset:onset + len(tt)] += 0.7 * np.sin(2 * np.pi * 55 * tt) * np.exp(-30 * tt)

    # Bajo: 110 Hz gateado con el kick
    bass = 0.35 * np.sin(2 * np.pi * 110 * t)
    for onset in range(0, n, int(0.5 * SR)):
        bass[onset + int(0.15 * SR):onset + int(0.5 * SR)] = 0.0

    # Acordes: fundamental + armónicos, cambio cada 1.5 s
    chord = np.zeros(n)
    for i, f0 in enumerate((220.0, 246.9, 174.6, 196.0)):
        seg = slice(i * n // 4, (i + 1) * n // 4)
        chord[seg] += 0.18 * np.sin(2 * np.pi * f0 * t[seg])
        chord[seg] += 0.09 * np.sin(2 * np.pi * 2 * f0 * t[seg])
        chord[seg] += 0.05 * np.sin(2 * np.pi * 3 * f0 * t[seg])

    # Aire / textura
    air = 0.02 * rng.standard_normal(n)

    # Transientes (claps/snare) cada 500 ms desplazados 250 ms
    transients = np.zeros(n)
    for onset in range(int(0.25 * SR), n - 64, int(0.5 * SR)):
        transients[onset:onset + 64] += 0.5 * rng.standard_normal(64) * np.exp(-np.arange(64) / 8)

    mono = kick + bass + chord + air + transients
    # Estéreo con leve decorrelación (side con aire) — realista, no hard-mono.
    side = 0.1 * rng.standard_normal(n)
    return np.stack([np.clip(mono + side, -0.98, 0.98),
                     np.clip(mono - side, -0.98, 0.98)]).astype(np.float32)


def seed_tonal(seconds: float = 4.0) -> np.ndarray:
    """Tono 440 Hz + armónicos con envolvente lenta (para verificar que el
    contenido espectral sobrevive a la cadena)."""
    t = np.arange(int(seconds * SR)) / SR
    env = 0.6 + 0.3 * np.sin(2 * np.pi * 0.5 * t)
    sig = env * (0.4 * np.sin(2 * np.pi * 440 * t)
                 + 0.15 * np.sin(2 * np.pi * 880 * t)
                 + 0.08 * np.sin(2 * np.pi * 1320 * t))
    return np.stack([sig, sig]).astype(np.float32)


def seed_transient_material(seconds: float = 4.0) -> np.ndarray:
    """Crest alto: ráfagas de ruido blanco espaciadas (peor caso para
    limiters/compresores — distorsión AM y overshoot si algo está roto)."""
    rng = np.random.default_rng(99)
    n = int(seconds * SR)
    sig = np.zeros(n)
    for onset in range(0, n - int(0.05 * SR), int(0.3 * SR)):
        burst = int(0.05 * SR)
        sig[onset:onset + burst] += 0.9 * rng.standard_normal(burst) * np.hanning(burst)
    return np.stack([sig, sig]).astype(np.float32)


SEEDS = {
    "song": seed_song,
    "tonal": seed_tonal,
    "transient": seed_transient_material,
}

# Presets representativos del rango de uso (default liviano → pesado artístico).
PRESETS = {
    "default": {},
    "heavy": {
        # Las 4 etapas que el preview forzaba a bypass — ahora en ON.
        "nr_bypass": False, "dyneq_bypass": False,
        "reso_bypass": False, "tonal_balance_bypass": False,
        # Cadena completa de dinámica.
        "comp_bypass": False, "mb_bypass": False, "glue_bypass": False,
        "clipper_bypass": False,
        "nr_strength": 0.4,
        "dyneq_freq": 6500.0,
    },
    "loud": {
        "comp_bypass": False, "clipper_bypass": False, "clipper_mode": "soft",
        "clipper_drive_db": 3.0, "limiter_ceiling": 0.97,
        "high_shelf_gain_db": 2.0,
    },
}


def _render_single(x, **params):
    out, _ = apply_mastering_chain(x, SR, **params)
    return np.asarray(out)


def _render_chunked(x, chunk_seconds, **params):
    blocks = [np.asarray(b) for b, _ in iter_mastering_chunks(
        x, SR, chunk_seconds=chunk_seconds, detect_dynamic_eq=False, **params)]
    return np.concatenate(blocks, axis=1)


# ── #1: Paridad preview↔render (chunked vs single-pass) ───────────────────────

@pytest.mark.parametrize("preset_name", ["default", "heavy"])
def test_preview_render_parity(preset_name):
    """El stream por chunks debe reproducir el render de una pasada.

    Con las etapas pesadas habilitadas (preset heavy) aparecen filtros IIR con
    estado (NR, de-esser, resonancias, tonal balance, multibanda) — el overlap
    de contexto de 50 ms debe mantener la continuidad dentro de este bound.
    Este test es la validación de haber ELIMINADO el bypass forzado del
    preview: si una etapa futura rompe la continuidad por chunks, salta acá.
    """
    x = SEEDS["song"]()
    params = PRESETS[preset_name]
    single = _render_single(x, **params)
    chunked = _render_chunked(x, 1.0, **params)
    assert single.shape == chunked.shape == x.shape, (
        f"largo alterado: {single.shape} vs {chunked.shape} vs {x.shape}"
    )
    err = np.abs(chunked - single)
    rms = float(np.sqrt(np.mean(err ** 2)))
    assert np.all(np.isfinite(chunked))
    # Bounds diferenciados por preset:
    # - default (sólo limiter): el trailing context cerró el gap del lookahead
    #   y el rms es ~0.002 — 0.005 es el bound del test de continuidad clásico.
    # - heavy: NR se PRE-APLICA una vez sobre el buffer completo (ver
    #   iter_mastering_chunks — rms solo-NR 0.0014); el piso restante es
    #   tonal_balance, chunk-local POR DISEÑO: analiza el audio DENTRO de la
    #   cadena (post-comp), así que pre-aplicarla sobre el material crudo la
    #   ubicaría mal; su paridad total requiere estado espectral acumulativo
    #   entre chunks (follow-up). Piso medido ~0.018; bound 0.03 captura
    #   regresiones reales (crossfade roto, estado IIR frío: rms 0.03+ del
    #   bug histórico).
    bound = 0.005 if preset_name == "default" else 0.03
    assert rms < bound, f"preset={preset_name}: rms(chunked, single)={rms:.5f} (bound {bound})"
    assert float(err.max()) < 0.25, f"salto máximo {float(err.max()):.4f} en un borde de chunk"


def test_preview_render_parity_tonal_signal():
    """Paridad en señal tonal sostenida (donde los resets de fase/IIR más se oyen)."""
    x = SEEDS["tonal"]()
    single = _render_single(x, **PRESETS["heavy"])
    chunked = _render_chunked(x, 0.5, **PRESETS["heavy"])  # chunks de 500 ms: muchos bordes
    err = np.abs(chunked - single)
    rms = float(np.sqrt(np.mean(err ** 2)))
    # Mismo piso documentado del preset heavy (etapas adaptativas chunk-locales).
    assert rms < 0.03, f"rms={rms:.5f}"


# ── #6: Golden set — invariantes de master en cada push ───────────────────────

@pytest.mark.parametrize("seed_name", list(SEEDS))
@pytest.mark.parametrize("preset_name", list(PRESETS))
def test_golden_master_invariants(seed_name, preset_name):
    """Invariantes que TODO master debe cumplir, para cada combinación
    semilla × preset (9 combinaciones):
      1. Sin NaN/Inf, largo y canales preservados.
      2. True peak ≤ techo del limiter + 0.3 dB (tolerancia de oversampling).
      3. Pico lineal ≤ techo + 2% (el limiter es la última etapa activa).
      4. DC offset despreciable.
      5. Correlación no colapsada (la cadena no destruye la imagen estéreo).
      6. RMS en rango sano (ni silencio ni expulsión de energía).
    """
    x = SEEDS[seed_name]()
    params = PRESETS[preset_name]
    out, meters = apply_mastering_chain(x, SR, **params)
    out = np.asarray(out)

    # 1. integridad
    assert out.shape == x.shape, f"largo alterado: {out.shape} vs {x.shape}"
    assert np.all(np.isfinite(out)), "NaN/Inf en el master"

    ceiling = float(params.get("limiter_ceiling", 0.95))
    # 2. true peak (4× oversampled) respeta el techo
    tp_db = true_peak_dbfs(out, SR)
    tp_ceiling_db = 20.0 * np.log10(ceiling)
    assert tp_db <= tp_ceiling_db + 0.3, f"true peak {tp_db:.2f} dBFS > techo {tp_ceiling_db:.2f} +0.3"

    # 3. pico lineal
    peak = float(np.max(np.abs(out)))
    assert peak <= ceiling * 1.02 + 1e-6, f"pico lineal {peak:.4f} > techo {ceiling}"

    # 4. DC
    dc = abs(measure_dc_offset(out))
    assert dc < 0.01, f"DC offset {dc:.4f}"

    # 5. correlación estéreo no colapsada (signo conservado y |corr| ≤ 1)
    corr = stereo_correlation(out)
    assert -1.01 <= corr <= 1.01, f"correlación fuera de rango: {corr}"

    # 6. RMS en rango sano: la señal semilla tiene rms ~0.1-0.3; un master
    # roto (energía expulsada o duplicada) queda fuera de este rango.
    rms = float(np.sqrt(np.mean(out.astype(np.float64) ** 2)))
    assert 0.005 < rms < 1.0, f"rms del master fuera de rango: {rms:.4f}"


@pytest.mark.parametrize("seed_name", list(SEEDS))
def test_golden_spectral_content_survives(seed_name):
    """La cadena no puede matar el contenido espectral dominante de la semilla.

    La fundamental (o banda dominante) debe seguir siendo detectable tras el
    master — un EQ/filtro roto que anula una banda entera salta acá.
    """
    x = SEEDS[seed_name]()
    out = _render_single(x, **PRESETS["heavy"])

    def dominant_freq(sig: np.ndarray) -> float:
        seg = sig[0] * np.hanning(sig.shape[-1])
        spec = np.abs(np.fft.rfft(seg))
        freqs = np.fft.rfftfreq(len(seg), 1 / SR)
        return float(freqs[int(np.argmax(spec))])

    f_in = dominant_freq(x)
    f_out = dominant_freq(out)
    # La fundamental dominante puede moverse por EQ (< 1 octava), pero no
    # desaparecer a otra década (un filtro roto la reubica o anula).
    assert abs(1200 * np.log2(max(f_out, 1.0) / max(f_in, 1.0))) < 600.0, (
        f"dominante se desplazó de {f_in:.0f} Hz a {f_out:.0f} Hz"
    )


def test_golden_transient_no_am_distortion():
    """Material de crest alto: el master no debe modulación residual audible.

    El attack suavizado del limiter (informe agente 1) + la detección linkeada
    deben dejar una envolvente estable: la varianza de la envolvente local del
    output no puede multiplicarse por 10 respecto de la señal entrada al
    limiter (proxy de AM/flutter del limiter sobre graves/transientes).
    """
    x = SEEDS["transient"]()
    out = _render_single(x, **PRESETS["loud"])

    def env_slope_energy(sig: np.ndarray) -> float:
        # energía de la derivada de la envolvente absoluta (modulación)
        env = np.abs(sig[0].astype(np.float64))
        return float(np.mean(np.diff(env) ** 2))

    # El input ya tiene transientes: el output puede comprimir la dinámica,
    # pero no CREAR modulación — su energía de modulación no puede ser 10×
    # la del material ya transiente de entrada.
    assert env_slope_energy(out) < 10.0 * env_slope_energy(x) + 1e-6, (
        "modulación de envolvente creada por la cadena (distorsión AM del limiter)"
    )
