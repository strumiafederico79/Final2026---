"""Tests del estado del limiter entre chunks (fix TODO de streaming_engine).

Antes, `limiter()` reseteaba la ganancia suavizada a 1.0 en cada llamada:
en streaming por chunks las primeras muestras pasaban sin reducción aunque
el chunk anterior estuviera limitando fuerte. Con `state` (dict por stream)
la ganancia arranca desde la última del chunk anterior.
"""
import numpy as np

from mastering import apply_mastering_chain, limiter


def test_limiter_state_carries_gain_across_chunks():
    sr = 8000
    loud = np.full(800, 0.99, dtype=np.float64)   # gain instantánea ≈ 0.5/0.99
    quiet = np.full(800, 0.10, dtype=np.float64)  # sin limitar: ganancia 1.0

    state: dict = {}
    limiter(loud, sr, ceiling=0.5, oversample=1, state=state)
    assert state["prev_gain"] < 0.6  # quedó limitando fuerte

    carried = limiter(quiet, sr, ceiling=0.5, oversample=1, state=state)
    stateless = limiter(quiet, sr, ceiling=0.5, oversample=1)

    # Con estado: la 1ª muestra del chunk quieto todavía sale atenuada
    # (la ganancia sube con el release desde ~0.505, no salta a 1.0).
    assert carried[0] < 0.06
    # Sin estado: reset a 1.0 → pasa casi íntegra.
    assert stateless[0] > 0.09
    # Y el estado sigue vivo tras el segundo chunk (subió hacia 1.0).
    assert 0.6 < state["prev_gain"] < 1.0


def test_limiter_state_oversampled_path_stores_prev_gain_up():
    sr = 8000
    loud = np.full(800, 0.99, dtype=np.float64)
    quiet = np.full(800, 0.10, dtype=np.float64)

    state: dict = {}
    limiter(loud, sr, ceiling=0.5, oversample=4, state=state)
    assert "prev_gain_up" in state
    assert state["prev_gain_up"] < 0.6

    carried = limiter(quiet, sr, ceiling=0.5, oversample=4, state=state)
    stateless = limiter(quiet, sr, ceiling=0.5, oversample=4)
    assert carried[0] < stateless[0] * 0.8


def test_apply_mastering_chain_accepts_limiter_state():
    sr = 22050
    t = np.linspace(0, 0.5, int(sr * 0.5), endpoint=False)
    mono = (0.9 * np.sin(2 * np.pi * 440.0 * t)).astype(np.float32)
    # channels-first, como lo entrega librosa.load(mono=False)
    stereo = np.stack([mono, mono]).astype(np.float32)

    state: dict = {}
    out1, _meters = apply_mastering_chain(stereo, sr, limiter_state=state)
    out2, _meters = apply_mastering_chain(stereo, sr, limiter_state=state)

    assert out1.shape == stereo.shape
    assert out2.shape == stereo.shape
    # La cadena dejó estado persistido (path oversampled o nativo).
    assert "prev_gain_up" in state or "prev_gain" in state
