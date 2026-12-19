"""Regresión de los fixes del informe DSP agente 3 (pitch/perceptivo/stems).

Invariantes:
- apply_time_varying_pitch_shift por SEGMENTOS de nota: shift constante ==
  single-pass exacto; curva de dos notas sale con cada pitch exacto. (El OLA
  denso por bloques independiente desviaba +33 cents en producción.)
- Fallback piptrack: saliencia por frame (tono >> ruido blanco).
- stem_analysis multicanal: material en ANTIFASE visible en el perfil
  espectral, en _is_silent y en detect_masking (el mono-sum lo cancelaba).
"""
import librosa
import numpy as np
import pytest

from pitch_correction import (
    apply_pitch_shift,
    apply_time_varying_pitch_shift,
    detect_pitch_contour,
)
from stem_analysis import (
    _band_energy_profile,
    _is_silent,
    _low_band_envelope,
    analyze_stem,
    detect_masking,
)

SR = 22050
SR_STEM = 44100


def _dom_freq(sig, sr):
    seg = sig * np.hanning(len(sig))
    spec = np.abs(np.fft.rfft(seg))
    freqs = np.fft.rfftfreq(len(seg), 1 / sr)
    return float(freqs[int(np.argmax(spec))])


# ── Pitch shift por segmentos de nota ────────────────────────────────────────

@pytest.fixture()
def sine_440():
    t = np.arange(SR * 2) / SR
    return (0.4 * np.sin(2 * np.pi * 440.0 * t)).astype(np.float32)


def test_constant_shift_equals_single_pass(sine_440):
    """Shift constante: la OLA por segmentos debe ser IGUAL al single-pass.

    Pre-fix (OLA denso de bloques independientes): rms ≈ 0.27 con +33 cents
    de desvío de pitch. Con la segmentación por notas: exacto.
    """
    shifts = np.full(200, 50.0)
    times = np.linspace(0.0, 2.0, 200)
    y = apply_time_varying_pitch_shift(sine_440, SR, shifts, times,
                                       hop_length=512, window_length=4096)
    assert len(y) == len(sine_440)
    assert np.all(np.isfinite(y))
    y_single = apply_pitch_shift(sine_440, SR, 50.0, n_fft=2048)
    err = float(np.sqrt(np.mean((y - y_single) ** 2)))
    rms = float(np.sqrt(np.mean(sine_440 ** 2)))
    assert err < 0.05 * rms, f"rms(y_ola - y_single)={err:.4f} vs rms(x)={rms:.4f}"


def test_constant_shift_output_pitch_exact(sine_440):
    shifts = np.full(200, 50.0)
    times = np.linspace(0.0, 2.0, 200)
    y = apply_time_varying_pitch_shift(sine_440, SR, shifts, times,
                                       hop_length=512, window_length=4096)
    f_out = _dom_freq(y, SR)
    f_expected = 440.0 * 2 ** (50.0 / 1200.0)
    assert abs(f_out - f_expected) < 3.0, (
        f"pico en {f_out:.1f} Hz (esperado {f_expected:.1f}; "
        "pre-fix el OLA denso daba +33 cents ≈ 461 Hz)"
    )
    # Sin clicks: el salto máximo entre muestras no puede superar el rango
    # dinámico de la pendiente de la señal (~0.05/sample a esta f/sr).
    assert float(np.max(np.abs(np.diff(y)))) < 0.3


def test_two_note_curve_each_note_exact(sine_440):
    """+50c durante 1s, −50c durante 1s: cada mitad con SU pitch exacto."""
    shifts = np.concatenate([np.full(100, 50.0), np.full(100, -50.0)])
    times = np.linspace(0.0, 2.0, 200)
    y = apply_time_varying_pitch_shift(sine_440, SR, shifts, times,
                                       hop_length=512, window_length=4096)
    half = SR // 2
    f_a = _dom_freq(y[half:half + half], SR)
    f_b = _dom_freq(y[SR + SR // 4:SR + SR // 4 + half], SR)
    f_a_exp = 440.0 * 2 ** (50.0 / 1200.0)
    f_b_exp = 440.0 * 2 ** (-50.0 / 1200.0)
    assert np.all(np.isfinite(y))
    assert abs(f_a - f_a_exp) < 3.0, f"nota 1: {f_a:.1f} vs {f_a_exp:.1f} Hz"
    assert abs(f_b - f_b_exp) < 3.0, f"nota 2: {f_b:.1f} vs {f_b_exp:.1f} Hz"


# ── Fallback piptrack: saliencia por frame ───────────────────────────────────

def test_piptrack_fallback_detects_tone_and_discriminates_noise(sine_440, monkeypatch):
    """Forzando el fallback (sin librosa.pyin): f0 correcta y saliencia
    tono >> ruido (la normalización global anterior no discriminaba)."""
    monkeypatch.delattr(librosa, "pyin", raising=True)
    pitches, confs, _ = detect_pitch_contour(sine_440, SR, fmin=60.0, fmax=1200.0)
    voiced = pitches[np.isfinite(pitches)]
    assert voiced.size > 0, "ningún frame voiced en un tono puro"
    assert abs(float(np.median(voiced)) - 440.0) < 8.0
    assert float(np.min(confs)) >= 0.0 and float(np.max(confs)) <= 1.0
    noise = (0.2 * np.random.default_rng(2).standard_normal(SR)).astype(np.float32)
    _, confs_noise, _ = detect_pitch_contour(noise, SR, fmin=60.0, fmax=1200.0)
    mean_tone = float(np.mean(confs))
    mean_noise = float(np.mean(confs_noise)) if confs_noise.size else 0.0
    assert mean_tone > 2.0 * mean_noise, (
        f"saliencia tono={mean_tone:.4f} vs ruido={mean_noise:.4f}"
    )


# ── stem_analysis multicanal (material en antifase) ──────────────────────────

@pytest.fixture()
def antiphase_stems():
    t = np.arange(SR_STEM * 3) / SR_STEM
    # Kick en ANTIFASE (L = -R): el mono-sum lo cancela entero
    kick_sig = np.zeros(len(t))
    for beat in range(0, len(t) - int(0.15 * SR_STEM), int(0.5 * SR_STEM)):
        n_b = int(0.15 * SR_STEM)
        tt = np.arange(n_b) / SR_STEM
        kick_sig[beat:beat + n_b] += 0.8 * np.sin(2 * np.pi * 55.0 * tt) * np.exp(-30 * tt)
    kick = np.stack([kick_sig, -kick_sig]).astype(np.float32)
    # Bass rítmico que pega CON el kick (corr de envolvente > 0.35)
    bass_sig = (0.6 * np.sin(2 * np.pi * 50.0 * t)).astype(np.float32)
    for onset in range(0, len(bass_sig), int(0.5 * SR_STEM)):
        bass_sig[onset + int(0.15 * SR_STEM):onset + int(0.5 * SR_STEM)] = 0.0
    bass = np.stack([bass_sig, bass_sig]).astype(np.float32)
    return kick, bass


def test_is_silent_antiphase_is_not_silent(antiphase_stems):
    kick, _ = antiphase_stems
    assert not _is_silent(kick), "L=-R con canales a tope NO es silencio"


def test_analyze_stem_antiphase_profile_not_empty(antiphase_stems):
    """El perfil espectral del stem antifase debe verse (pre-fix: ≈0)."""
    kick, _ = antiphase_stems
    res = analyze_stem("drums", kick, SR_STEM)
    prof = res["band_energy_profile"]
    low = prof.get("low_end", 0.0) + prof.get("sub", 0.0)
    assert low > 0.15, f"low_end+sub={low:.3f} (mono-sum lo cancelaba)"
    assert res["dominant_band"] in ("sub", "low_end", "low_mid")


def test_low_band_envelope_power_sum_per_channel(antiphase_stems):
    kick, _ = antiphase_stems
    # Canales idénticos: potencia sumada = √2 × env de un canal
    mono_env = _low_band_envelope(kick[0], SR_STEM, lo=30, hi=150)
    stereo_env = _low_band_envelope(np.stack([kick[0], kick[0]]), SR_STEM,
                                    lo=30, hi=150)
    n = min(len(mono_env), len(stereo_env))
    ratio = float(np.median(stereo_env[:n] / np.maximum(mono_env[:n], 1e-9)))
    assert abs(ratio - np.sqrt(2)) < 0.05, f"ratio={ratio:.3f} (esperado √2)"
    # Antifase: la envolvente sobrevive (el mono-sum la cancela)
    anti_env = _low_band_envelope(kick, SR_STEM, lo=30, hi=150)
    mono_sum_env = _low_band_envelope(kick.mean(axis=0), SR_STEM, lo=30, hi=150)
    assert float(np.max(anti_env)) > 10.0 * (float(np.max(mono_sum_env)) + 1e-9)


def test_detect_masking_sees_antiphase_collision(antiphase_stems):
    kick, bass = antiphase_stems
    recs = detect_masking({"drums": kick, "bass": bass}, SR_STEM)
    assert any(r["type"] == "kick_bass_collision" for r in recs), (
        f"colisión kick/bass invisible al mono-sum; recs={[r['type'] for r in recs]}"
    )
    # Path genérico de pares con stem antifase
    other = np.stack([bass[0], -bass[0]]).astype(np.float32)
    recs2 = detect_masking({"bass": bass, "other": other}, SR_STEM)
    assert len(recs2) >= 1


def test_mono_stem_profile_regression(antiphase_stems):
    """Un stem MONO centrado se analiza igual que antes (regresión)."""
    kick, _ = antiphase_stems
    res = analyze_stem("drums", kick[0][None, :].astype(np.float32), SR_STEM)
    low = (res["band_energy_profile"].get("low_end", 0.0)
           + res["band_energy_profile"].get("sub", 0.0))
    assert low > 0.15
