"""Tests de regresión — compensación de igual-sonoría (advanced_dsp, HIGH H-D).

Bug: `equal_loudness_compensation` mezclaba contornos ISO 226 SIN normalizar y
con tablas falsas (`_ISO226_80PHON[1kHz]=54.0` en vez de 80.0). Resultado: una
ganancia/corte de BANDA ANCHA de hasta ±8 dB sobre todo el espectro en vez de
una curva de isosonía (loudness button). Ahora usa la ecuación ISO 226:2003
(validada a 0.01 dB contra dos implementaciones independientes) y normaliza a
1 kHz (la compensación sólo cambia balance tonal, nunca el nivel).

Correr:
    cd backend && .venv/bin/python -m pytest tests/test_equal_loudness.py -v
"""
import numpy as np

# Imports que existían antes del fix (para que los tests de comportamiento
# corran y fallen por la causa real contra el código viejo, no por ImportError).
from advanced_dsp import (
    _ISO226_FREQS,
    _interpolate_phon,
    equal_loudness_compensation,
)

SR = 48000
_IDX_1K = int(np.argmin(np.abs(_ISO226_FREQS - 1000.0)))


def _idx(freq):
    return int(np.argmin(np.abs(_ISO226_FREQS - freq)))


def _gain_db(playback, reference, strength):
    from advanced_dsp import _equal_loudness_gain_db  # helper nuevo (post-fix)
    return _equal_loudness_gain_db(playback, reference, strength)


def test_interpolate_phon_matches_iso226_1khz_identity():
    """En 1 kHz todo contorno vale exactamente `phon` dB (definición de phon).

    La tabla vieja `_ISO226_80PHON` tenía 54.0 en 1 kHz para "80 phon"
    (y el comentario decía "80 dB SPL": falso). La ecuación ISO 226 devuelve 80.
    """
    for ln in (20.0, 40.0, 60.0, 80.0, 90.0):
        contour = _interpolate_phon(ln)
        assert abs(contour[_IDX_1K] - ln) < 0.05, (
            f"contorno a {ln} phon vale {contour[_IDX_1K]:.2f} dB en 1 kHz "
            "(debe ser exactamente el valor de phon)"
        )


def test_interpolate_phon_reproduces_iso226_reference_points():
    """Anclajes ISO 226 verificados (dos calculadoras independientes coinciden).

    40 phon: 20 Hz≈99.85, 8 kHz≈51.80.  80 phon: 20 Hz≈119.0, 4 kHz≈78.3.
    La tabla vieja divergía >9 dB en 8 kHz.
    """
    c40 = _interpolate_phon(40.0)
    c80 = _interpolate_phon(80.0)
    assert abs(c40[_idx(20)] - 99.85) < 0.1
    assert abs(c40[_idx(8000)] - 51.80) < 0.1
    assert abs(c80[_idx(20)] - 119.0) < 0.3
    assert abs(c80[_idx(4000)] - 78.3) < 0.3


def test_equal_loudness_gain_is_zero_at_1khz_no_broadband_cut():
    """La compensación debe ser 0 en 1 kHz: sólo cambia balance tonal, no nivel.

    El bug de banda ancha: sin normalizar, `(playback−reference)` arrastraba un
    offset de nivel (≈ reference−playback dB en 1 kHz) como corte/ganancia plana
    sobre todo el espectro. Debe ser 0 en 1 kHz (y no una constante desplazada).
    """
    gain = _gain_db(40.0, 80.0, strength=1.0)
    assert abs(gain[_IDX_1K]) < 1e-6, (
        f"la compensación vale {gain[_IDX_1K]:.3f} dB en 1 kHz: no está normalizada "
        "(arrastra un offset de nivel → corte de banda ancha)"
    )
    # Y la curva NO es plana (no es un simple gain de banda ancha)
    assert gain.max() - gain.min() > 3.0, "la curva es plana: no es una curva de isosonía"


def test_equal_loudness_gain_boosts_bass_at_quiet_playback():
    """Reproducido más bajo (40 phon) que el balance (80 phon) → boost de graves.

    Es el comportamiento del "loudness button": a volumen bajo el oído pierde
    sensibilidad en graves/agudos y hay que compensar subiéndolos.
    """
    gain = _gain_db(40.0, 80.0, strength=0.3)  # strength bajo: sin clip, se ve la forma
    assert gain[_idx(100)] > 1.0, (
        f"100 Hz debía recibir boost de graves, dio {gain[_idx(100)]:.2f} dB"
    )
    assert gain[_idx(20)] > gain[_idx(50)] > gain[_idx(100)] > 0, (
        "el boost debe decrecer desde el sub hacia los medios"
    )
    # Los graves van arriba del 1 kHz (0 dB)
    assert gain[_idx(50)] > 0 and gain[_idx(12500)] >= 0


def test_equal_loudness_gain_respects_clip_bounds():
    """La compensación se recorta a ±8 dB (evita boosts extremos)."""
    gain = _gain_db(20.0, 90.0, strength=1.0)  # gap enorme
    assert gain.max() <= 8.0 + 1e-9 and gain.min() >= -8.0 - 1e-9


def test_equal_loudness_compensation_end_to_end_no_broadband_loss():
    """Un tono de 1 kHz (donde la compensación es 0) no debe caer en nivel.

    Con el corte de banda ancha viejo, un tono de 1 kHz salía ~8 dB más bajo
    (el offset negativo se aplicaba por igual en todo el espectro). Con la curva
    normalizada, 1 kHz pasa cerca de la unidad (pequeña pérdida de la ventana
    OLA, tolerada).
    """
    n = SR * 2
    t = np.arange(n) / SR
    x = np.sin(2 * np.pi * 1000 * t).astype(np.float32)
    y = equal_loudness_compensation(x, SR, playback_phon=40.0,
                                    reference_phon=80.0, strength=1.0)
    assert y.shape == x.shape
    rms_in = float(np.sqrt(np.mean(x ** 2)))
    rms_out = float(np.sqrt(np.mean(y ** 2)))
    delta_db = 20.0 * np.log10((rms_out + 1e-12) / (rms_in + 1e-12))
    assert delta_db > -4.0, (
        f"el tono de 1 kHz salió {delta_db:.2f} dB: hay un corte de banda ancha "
        "(la compensación en 1 kHz debía ser ~0)"
    )
