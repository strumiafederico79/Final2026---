"""Tests de dsp_chain.py — features en cadena + el fix de coeficientes del tilt.

El fix histórico (issue C del re-pass) corrigió el coeficiente del highpass de
`_apply_spectral_tilt` (usaba el de lowpass → atenuaba todo -46 dB). El
comentario decía "Verificado con freqz: -3 dB en cutoff, unity a altas" — acá
queda congelado: si alguien vuelve a mezclar los coeficientes, estos tests
fallan. También se cubre la delegación a mastering (phase_rotation /
harmonic_saturation) y el contrato de errores de apply_feature_chain.

Correr:
    cd backend && .venv/bin/python -m pytest tests/test_dsp_chain.py -v
"""
import numpy as np
import pytest

from dsp_chain import SUPPORTED_FEATURES, apply_feature_chain

SR = 48000


def _steady_gain(freq_hz: float, chain: list) -> float:
    """Ganancia en dB de la cadena sobre un seno de `freq_hz` (estado estacionario)."""
    t = np.arange(SR * 1.0) / SR
    x = (0.5 * np.sin(2 * np.pi * freq_hz * t)).astype(np.float32)
    y = apply_feature_chain(x, SR, chain)
    # Medir la segunda mitad (transitorio del IIR ya asentado)
    mid = x.size // 2
    gin = np.sqrt(np.mean(x[mid:] ** 2)) + 1e-12
    gout = np.sqrt(np.mean(y[mid:] ** 2)) + 1e-12
    return 20.0 * np.log10(gout / gin)


# ── spectral_tilt: fix de coeficientes congelado ──────────────────────────────

def test_spectral_tilt_highpass_minus_3db_at_cutoff_unity_at_highs():
    """tilt > 0 = highpass con -3 dB en cutoff y ~0 dB a altas (freqz claim).

    tilt=6 con pivot=1000 → cutoff = 1000 * 2^(-6/6) = 500 Hz.
    Antes (coeficiente de lowpass) atenuaba ~-46 dB: el test lo pilla.
    """
    chain = [{"feature": "spectral_tilt", "params": {"tilt_db": 6.0, "pivot_hz": 1000.0}}]
    at_cut = _steady_gain(500.0, chain)
    at_high = _steady_gain(8000.0, chain)
    assert abs(at_cut + 3.01) < 0.5, f"en cutoff dio {at_cut:.2f} dB (esperado ≈ -3 dB)"
    assert abs(at_high) < 0.5, f"a 8 kHz dio {at_high:.2f} dB (esperado ≈ unity)"


def test_spectral_tilt_lowpass_minus_3db_at_cutoff_unity_at_lows():
    """tilt < 0 = lowpass con -3 dB en cutoff y ~0 dB a bajas."""
    chain = [{"feature": "spectral_tilt", "params": {"tilt_db": -6.0, "pivot_hz": 1000.0}}]
    at_cut = _steady_gain(500.0, chain)
    at_low = _steady_gain(50.0, chain)
    assert abs(at_cut + 3.01) < 0.5, f"en cutoff dio {at_cut:.2f} dB (esperado ≈ -3 dB)"
    assert abs(at_low) < 0.5, f"a 50 Hz dio {at_low:.2f} dB (esperado ≈ unity)"


def test_spectral_tilt_zero_tilt_is_bypass_copy():
    """tilt=0 es bypass: devuelve una copia (no el mismo buffer)."""
    x = np.ones(100, dtype=np.float32)
    chain = [{"feature": "spectral_tilt", "params": {"tilt_db": 0.0}}]
    y = apply_feature_chain(x, SR, chain)
    assert np.array_equal(y, x)
    assert y is not x


# ── delegación a mastering ────────────────────────────────────────────────────

def test_phase_rotation_delegates_to_mastering():
    """phase_rotation delega en mastering.phase_rotation (que SÍ existe).

    El NotImplementedError del guard es defensivo: este test verifica que la
    función canónica está presente y la cadena la corre sin errores.
    """
    import mastering

    assert hasattr(mastering, "phase_rotation"), (
        "mastering.phase_rotation desapareció: dsp_chain._apply_phase_rotation "
        "volvería a fallar con NotImplementedError"
    )
    t = np.arange(SR // 2) / SR
    x = (0.5 * np.sin(2 * np.pi * 250 * t)).astype(np.float32)
    chain = [{"feature": "phase_rotation", "params": {"freq_hz": 250.0, "angle_deg": 90.0, "q": 0.7}}]
    y = apply_feature_chain(x, SR, chain)
    assert y.shape == x.shape
    assert np.all(np.isfinite(y))
    assert np.max(np.abs(y)) > 0.1, "phase_rotation devolvió silencio"


def test_saturation_delegates_to_mastering():
    """saturation delega en mastering.harmonic_saturation."""
    t = np.arange(SR // 2) / SR
    x = (0.5 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    chain = [{"feature": "saturation", "params": {"drive": 0.3, "mode": "tape", "mix": 0.5}}]
    y = apply_feature_chain(x, SR, chain)
    assert y.shape == x.shape
    assert np.all(np.isfinite(y))


def test_chain_applies_features_cumulatively():
    """Dos features en cadena: la salida es el resultado compuesto (orden)."""
    t = np.arange(SR // 2) / SR
    x = (0.4 * np.sin(2 * np.pi * 300 * t)).astype(np.float32)
    chain = [
        {"feature": "spectral_tilt", "params": {"tilt_db": 3.0, "pivot_hz": 800.0}},
        {"feature": "saturation", "params": {"drive": 0.1, "mix": 0.3}},
    ]
    y = apply_feature_chain(x, SR, chain)
    only_tilt = apply_feature_chain(x, SR, chain[:1])
    assert y.shape == x.shape
    assert not np.allclose(y, only_tilt), "el 2º paso no se aplicó"


# ── contrato de errores ───────────────────────────────────────────────────────

def test_unknown_feature_raises_not_implemented():
    with pytest.raises(NotImplementedError):
        apply_feature_chain(np.ones(64, dtype=np.float32), SR,
                            [{"feature": "no_existe"}])


def test_non_dict_step_raises_type_error():
    with pytest.raises(TypeError):
        apply_feature_chain(np.ones(64, dtype=np.float32), SR, ["spectral_tilt"])


def test_empty_chain_returns_copy_and_none_audio_raises():
    x = np.ones(64, dtype=np.float32)
    y = apply_feature_chain(x, SR, [])
    assert np.array_equal(y, x) and y is not x
    with pytest.raises(ValueError):
        apply_feature_chain(None, SR, [])


def test_supported_features_match_dispatch():
    """SUPPORTED_FEATURES debe listar exactamente las features despachables."""
    import dsp_chain

    assert set(SUPPORTED_FEATURES) == set(dsp_chain._DISPATCH)
