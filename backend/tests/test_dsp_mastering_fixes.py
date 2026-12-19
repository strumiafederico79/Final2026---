"""Regresión de los fixes del informe DSP agente 1 (cadena de mastering).

Cada test fija una invariante medible (metodología Think DSP):
- Convención RBJ shelf (S=1) verificada con sosfreqz en puntos conocidos:
  |H(f0)| = medio gain, |H(borde)| = gain total, monotonía sin overshoot.
- Brickwall del limiter con attack_ms suavizado (true peak ≤ techo en todos
  los casos de esquina: arranque, slam tras silencio, attack grande).
- Wiener + floor adaptativo del fallback de noise_reduction.
- f0 parabólica de phantom_sub_bass (armónico 2 en ≈80 Hz desde 40 Hz).
- room_size escala RT60 linealmente; wet_amount lineal en RMS.
- audio_clipper hard con oversampling 4× (largo preservado, sin plegado).
"""
import sys

import numpy as np
import pytest
from scipy.signal import sosfreqz

from advanced_dsp import phantom_sub_bass
from mastering import (
    _design_high_shelf_sos,
    _design_low_shelf_sos,
    audio_clipper,
    limiter,
    mid_side_compressor,
    noise_reduction,
    true_peak_dbfs,
)
from reverb import _synthesize_ir, apply_convolution_reverb

SR = 48000


# ── RBJ shelf (S=1): el fix de la fórmula alpha ──────────────────────────────

@pytest.mark.parametrize("gain_db", [2.0, 6.0, -4.0])
@pytest.mark.parametrize("f0", [200.0, 1000.0, 8000.0])
def test_high_shelf_rbj_half_gain_at_corner(gain_db, f0):
    """Con S=1, |H(f0)| debe ser EXACTAMENTE el medio gain (convención RBJ).

    El bug anterior (alpha con (1/S−1) reemplazado por 1.0 ≡ S=0.5) hacía que
    el shelf no llegara al medio gain en f0.
    """
    sos = _design_high_shelf_sos(SR, f0, gain_db)
    _, h = sosfreqz(sos, worN=[f0, SR / 2.0 - 1.0], fs=SR)
    g_f0_db = 20.0 * np.log10(np.abs(h[0]) + 1e-12)
    g_nyq_db = 20.0 * np.log10(np.abs(h[1]) + 1e-12)
    assert abs(g_f0_db - gain_db / 2.0) < 0.25, (
        f"H(f0)={g_f0_db:.3f} dB (esperado {gain_db / 2.0})"
    )
    assert abs(g_nyq_db - gain_db) < 0.25, f"H(Nyq)={g_nyq_db:.3f} dB"


@pytest.mark.parametrize("gain_db", [2.0, 6.0, -4.0])
@pytest.mark.parametrize("f0", [200.0, 1000.0, 8000.0])
def test_low_shelf_rbj_half_gain_at_corner(gain_db, f0):
    sos = _design_low_shelf_sos(SR, f0, gain_db)
    _, h = sosfreqz(sos, worN=[f0, 10.0], fs=SR)
    g_f0_db = 20.0 * np.log10(np.abs(h[0]) + 1e-12)
    g_dc_db = 20.0 * np.log10(np.abs(h[1]) + 1e-12)
    assert abs(g_f0_db - gain_db / 2.0) < 0.25
    assert abs(g_dc_db - gain_db) < 0.25


def test_high_shelf_monotonic_no_overshoot():
    """S=1 es 'máxima pendiente sin overshoot': la respuesta es monótona."""
    sos = _design_high_shelf_sos(SR, 4000.0, 6.0)
    _, h = sosfreqz(sos, worN=2048, fs=SR)
    db = 20.0 * np.log10(np.abs(h) + 1e-12)
    assert np.all(np.diff(db) >= -0.05), "overshoot/diente en la respuesta del shelf"


# ── Verificación de los 2 "críticos" que ya estaban implementados ───────────

def test_mid_side_compressor_is_implemented_and_compresses():
    """compressor()/mid_side_compressor existen y comprimen Mid sobre el umbral."""
    t = np.arange(SR) / SR
    x = np.stack([0.6 * np.sin(2 * np.pi * 220.0 * t),
                  0.6 * np.sin(2 * np.pi * 221.0 * t)])
    out, meter = mid_side_compressor(x, SR, mid_threshold_db=-12.0, mid_ratio=4.0,
                                     side_threshold_db=-12.0, side_ratio=4.0,
                                     bypass=False)
    assert out.shape == x.shape and np.all(np.isfinite(out))
    assert abs(float(meter["mid"]["gr_db"])) > 0.1


def test_phase_rotation_delegates_from_dsp_chain():
    import dsp_chain
    import mastering
    assert hasattr(mastering, "phase_rotation")
    x = np.zeros((SR,), dtype=np.float32) + 0.1
    y = dsp_chain.apply_feature_chain(
        x, SR,
        [{"feature": "phase_rotation",
          "params": {"freq_hz": 250.0, "angle_deg": 90.0, "q": 0.7}}],
    )
    assert np.all(np.isfinite(y)) and np.max(np.abs(y)) > 0.05


# ── Clipper hard 4× ──────────────────────────────────────────────────────────

def test_audio_clipper_hard_4x_length_and_no_folded_energy():
    t = np.arange(20000) / SR
    clip_in = (0.9 * np.sin(2 * np.pi * 1000.0 * t)).astype(np.float32)
    clipped, _ = audio_clipper(clip_in[None, :], SR, ceiling=0.5, mode="hard",
                               drive_db=6.0, bypass=False)
    assert clipped.shape == (1, 20000)
    assert np.all(np.isfinite(clipped))
    spec = np.abs(np.fft.rfft(clipped[0]))
    bin_hz = SR / len(spec)
    hi = float(np.sum(spec[int(20000 / bin_hz):] ** 2))
    tot = float(np.sum(spec ** 2)) + 1e-12
    assert hi / tot < 0.02, f"energía plegada >20 kHz: {100 * hi / tot:.3f}%"


# ── Limiter: attack_ms suavizado SIN romper el brickwall ─────────────────────

@pytest.mark.parametrize("attack_ms", [0.0, 1.0, 5.0, 20.0])
def test_limiter_attack_holds_true_peak_ceiling(attack_ms):
    """True peak ≤ techo para todo attack (ventana de detección ampliada)."""
    t = np.arange(SR) / SR
    sine = 0.99 * np.sin(2 * np.pi * 3000.0 * t)  # inter-sample peaks al 4×
    ceiling = 0.95
    y = limiter(sine, SR, ceiling=ceiling, release_ms=80.0, lookahead_ms=5.0,
                attack_ms=attack_ms, oversample=4)
    tp = true_peak_dbfs(y, SR)
    tp_ceiling = 20.0 * np.log10(ceiling)
    assert tp <= tp_ceiling + 0.05, f"attack={attack_ms}: TP={tp:.3f} > {tp_ceiling:.3f}"


@pytest.mark.parametrize("attack_ms", [1.0, 5.0])
def test_limiter_attack_after_silence_and_onset_edge(attack_ms):
    """Los dos casos de esquina: slam tras silencio y pico en el sample 4."""
    t = np.arange(SR) / SR
    sine = 0.99 * np.sin(2 * np.pi * 3000.0 * t)
    ceiling = 0.95
    tp_ceiling = 20.0 * np.log10(ceiling)
    quiet = 0.001 * np.random.default_rng(0).standard_normal(SR)
    slam = np.concatenate([quiet, sine])
    y = limiter(slam, SR, ceiling=ceiling, release_ms=80.0, lookahead_ms=5.0,
                attack_ms=attack_ms, oversample=4)
    assert true_peak_dbfs(y, SR) <= tp_ceiling + 0.05, "overshoot tras silencio"
    onset = 0.99 * np.sin(2 * np.pi * 3000.0 * (t + 0.25 / 6.0))  # arranca en el pico
    y2 = limiter(onset, SR, ceiling=ceiling, release_ms=80.0, lookahead_ms=5.0,
                 attack_ms=attack_ms, oversample=4)
    assert true_peak_dbfs(y2, SR) <= tp_ceiling + 0.05, "overshoot en el arranque"


def test_limiter_attack_ramp_is_real():
    """attack_ms=1 ≠ attack_ms=0 en un escalón de amplitud (la rampa existe)."""
    t = np.arange(SR) / SR
    step = np.concatenate([
        0.3 * np.sin(2 * np.pi * 3000.0 * t[: SR // 2]),
        0.99 * np.sin(2 * np.pi * 3000.0 * t[: SR // 2]),
    ])
    y1 = limiter(step, SR, ceiling=0.95, attack_ms=1.0)
    y0 = limiter(step, SR, ceiling=0.95, attack_ms=0.0)
    assert float(np.max(np.abs(y1 - y0))) > 1e-4, "attack_ms no tiene efecto"


# ── noise_reduction: fallback Wiener + floor adaptativo ───────────────────────

def test_noise_reduction_fallback_wiener(monkeypatch):
    """Forzando el fallback (sin noisereduce): reduce el ruido sin anularlo."""
    monkeypatch.setitem(sys.modules, "noisereduce", None)
    import mastering as M
    rng = np.random.default_rng(42)
    tn = np.arange(SR * 2) / SR
    noise = 0.05 * rng.standard_normal(len(tn))
    tone = np.concatenate([np.zeros(SR), 0.3 * np.sin(2 * np.pi * 440.0 * tn[SR:])])
    noisy = (tone + noise).astype(np.float32)
    cleaned = M.noise_reduction(noisy[None, :], SR, strength=0.75, noise_sample_sec=0.4)
    rms_in = float(np.sqrt(np.mean(noisy[: SR // 2] ** 2)))
    rms_out = float(np.sqrt(np.mean(cleaned[0][: SR // 2] ** 2)))
    assert rms_out < rms_in * 0.75, f"no reduce: {rms_in:.5f} → {rms_out:.5f}"
    assert rms_out > rms_in * 0.005, "anulación total (musical noise)"


# ── phantom_sub_bass: f0 parabólica ──────────────────────────────────────────

def test_phantom_sub_bass_parabolic_f0_places_harmonic_at_80hz():
    """Seno de 40 Hz → armónico 2 en ≈80 Hz (pre-fix el argmax de bin daba ≈70)."""
    t = np.arange(SR) / SR
    sub = (0.6 * np.sin(2 * np.pi * 40.0 * t))[None, :].astype(np.float32)
    ph = phantom_sub_bass(sub, SR, crossover_hz=80.0, harmonics=(2, 3), mix=0.5)
    ph = ph if ph.ndim == 2 else ph[None, :]
    resid = ph[0] - sub[0]
    spec = np.abs(np.fft.rfft(resid * np.hanning(len(resid))))
    freqs = np.fft.rfftfreq(len(resid), 1 / SR)
    mask = freqs > 55.0
    peak_f = float(freqs[mask][int(np.argmax(spec[mask]))])
    assert np.all(np.isfinite(ph))
    assert 76.0 <= peak_f <= 84.0, f"pico residual en {peak_f:.1f} Hz (esperado ≈80)"


# ── Reverb: room_size → RT60 lineal + wet lineal en RMS ──────────────────────

def _tail_seconds(y, sr, floor_db=-40.0):
    env = np.abs(y)
    peak = float(np.max(env)) + 1e-12
    win = max(1, int(0.05 * sr))
    n = len(env) // win
    e = np.array([np.max(env[i * win:(i + 1) * win]) for i in range(n)])
    db = 20.0 * np.log10(e / peak + 1e-12)
    below = np.flatnonzero(db <= floor_db)
    return (below[0] * win / sr) if below.size else n * win / sr


def test_reverb_room_size_scales_rt60_linearly():
    ir = _synthesize_ir(SR, decay_time=1.0, size=0.5)
    click = np.zeros(SR * 3, dtype=np.float32)
    click[100] = 1.0
    w1 = apply_convolution_reverb(click, SR, ir, wet_amount=1.0, room_size=1.0)
    w2 = apply_convolution_reverb(click, SR, ir, wet_amount=1.0, room_size=2.0)
    w05 = apply_convolution_reverb(click, SR, ir, wet_amount=1.0, room_size=0.5)
    t1 = _tail_seconds(w1, SR)
    ratio2 = _tail_seconds(w2, SR) / max(t1, 1e-9)
    ratio05 = _tail_seconds(w05, SR) / max(t1, 1e-9)
    assert 1.6 <= ratio2 <= 2.6, f"room_size=2 estira {ratio2:.2f}x (esperado ≈2)"
    assert 0.35 <= ratio05 <= 0.9, f"room_size=0.5 acorta {ratio05:.2f}x (esperado ≈0.5)"


def test_reverb_wet_amount_linear_in_rms():
    ir = _synthesize_ir(SR, decay_time=0.5, size=0.5)
    t = np.arange(SR) / SR
    dry = (0.5 * np.sin(2 * np.pi * 220.0 * t)).astype(np.float32)
    y_dry = apply_convolution_reverb(dry, SR, ir, wet_amount=0.0)
    assert float(np.max(np.abs(y_dry - dry))) < 1e-6, "wet=0 debe devolver el dry"
    y_half = apply_convolution_reverb(dry, SR, ir, wet_amount=0.5)
    wet_part = y_half - 0.5 * dry
    rms_dry = float(np.sqrt(np.mean(dry ** 2)))
    rms_wet = float(np.sqrt(np.mean(wet_part ** 2)))
    assert abs(rms_wet / (0.5 * rms_dry) - 1.0) < 0.15, (
        f"RMS wet={rms_wet:.4f} vs esperado {0.5 * rms_dry:.4f} (lineal en energía)"
    )
