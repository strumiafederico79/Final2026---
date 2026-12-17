"""Tests de regresión — lote MEDIUM/LOW de la auditoría DSP.

Patrón de naming: test_<unidad>_<escenario>_<resultado>.

Bugs cubiertos:

1. mixer.apply_sidechain trunca el target si el trigger es más corto (y el
   mono-sum del trigger cancelaba antifase → ningún ducking).
2. Mono-sum en medidores (peak/rms/clipping) que cancela material en antifase:
   stem_analysis.analyze_stem, mastering.clipping_ratio, VU pre/post-limiter,
   fallback de measure_lufs_integrated.
3. Cuantización int16 por truncamiento en codec_simulator._to_pcm16_bytes.
4. advanced_dsp: fade-in/out de bordes en toda reconstrucción OLA
   (equal_loudness_compensation, dynamic_resonance_suppressor,
   cross_spectral_unmasking) + loop IIR por muestra en _simple_highpass.
5. _fix_ai_decision_params consolidado (3 copias → ai_assistant).

Correr:
    cd backend && .venv/bin/python -m pytest tests/test_medium_fixes.py -v
"""
import numpy as np

SR = 48000


# ── 1. mixer.apply_sidechain ─────────────────────────────────────────────────

def _burst_trigger(n, burst_slices, amp=0.9):
    """Estéreo con bursts cuadrados en las slices indicadas."""
    t = np.zeros((2, n), dtype=np.float32)
    for a, b in burst_slices:
        t[:, a:b] = amp
    return t


def test_apply_sidechain_preserves_target_length_when_trigger_shorter():
    """Trigger más corto que el target → la salida conserva TODA la cola.

    Antes se recortaban ambos a min_len = len(trigger): el target perdía su
    cola (quedaba truncada) pese al docstring ("la salida siempre conserva la
    longitud de entrada").
    """
    from mixer import apply_sidechain

    n = 2000
    target = np.full((2, n), 0.5, dtype=np.float32)
    trigger = _burst_trigger(800, [(0, 400)])  # más corto que target

    # release corto: el ducking libera rápido y la cola debe pasar intacta
    ducked, _ = apply_sidechain(target, trigger, SR, release_ms=1.0)

    assert ducked.shape[-1] == n, (
        f"salida {ducked.shape[-1]} != target {n}: el target se truncó "
        "al largo del trigger"
    )
    # El trigger termina en 800 → después no hay ducking: la cola pasa intacta
    tail = ducked[..., 900:]
    assert np.allclose(tail, 0.5, atol=0.05), "la cola del target quedó afectada/cortada"


def test_apply_sidechain_ducks_target_where_trigger_hits():
    """El ducking actúa donde el trigger está fuerte y libera donde no."""
    from mixer import apply_sidechain

    n = 4000
    target = np.full((2, n), 0.5, dtype=np.float32)
    trigger = _burst_trigger(n, [(500, 1500)])

    ducked, _ = apply_sidechain(target, trigger, SR, release_ms=1.0)

    hit = float(np.mean(np.abs(ducked[..., 800:1200])))
    rest = float(np.mean(np.abs(ducked[..., 3000:3500])))
    assert hit < 0.5 * 0.5, f"sin ducking en la zona del trigger ({hit:.3f})"
    assert rest > 0.45, f"ducking pegado fuera del trigger ({rest:.3f})"


def test_apply_sidechain_anti_phase_trigger_still_ducks():
    """Trigger en antifase (L=-R): el mono-sum daba 0 → NINGÚN ducking.

    El link de canales debe ser el promedio de magnitudes, que no cancela.
    """
    from mixer import apply_sidechain

    n = 4000
    target = np.full((2, n), 0.5, dtype=np.float32)
    trigger = _burst_trigger(n, [(500, 1500)])
    trigger[1] = -trigger[0]  # antifase

    ducked, _ = apply_sidechain(target, trigger, SR)

    hit = float(np.mean(np.abs(ducked[..., 800:1200])))
    assert hit < 0.3, (
        f"trigger antifase no produjo ducking ({hit:.3f}): el detector usa el "
        "mono-sum, que cancela"
    )


def test_apply_sidechain_lookahead_keeps_length():
    """Con lookahead (pad + trim) la salida sigue midiendo lo mismo que el target."""
    from mixer import apply_sidechain

    n = 1500
    target = np.full((2, n), 0.5, dtype=np.float32)
    trigger = _burst_trigger(n, [(300, 700)])

    ducked, _ = apply_sidechain(target, trigger, SR, lookahead_samples=int(0.005 * SR))
    assert ducked.shape == target.shape


# ── 2. Mono-sum en medidores ─────────────────────────────────────────────────

def _anti_phase(freq=1000.0, seconds=1.0, amp=0.5):
    t = np.arange(int(SR * seconds)) / SR
    s = (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)
    return np.stack([s, -s])


def test_analyze_stem_anti_phase_stem_is_not_silent():
    """Stem L=-R: el mono-sum daba ~0 → peak -120 dB y is_silent=True."""
    from stem_analysis import analyze_stem

    x = _anti_phase(amp=0.5)
    res = analyze_stem("vocals", x, SR)

    assert res["peak_db"] > -10.0, (
        f"peak {res['peak_db']} dB en antifase: se mide sobre el mono-sum, "
        "que cancela (debe ser el máximo entre canales)"
    )
    assert not res["is_silent"], "stem con canales a -6 dB marcado como silencio"


def test_clipping_ratio_detects_anti_phase_clip():
    """Canales clipeados en antifase: el mono-sum daba 0 → clipping 0%."""
    from mastering import clipping_ratio

    n = 1000
    x = np.stack([np.ones(n), -np.ones(n)])  # |1.0| >= 0.999 en ambos canales

    assert clipping_ratio(x) > 0.9, (
        "clip en antifase invisible: clipping_ratio se calcula sobre el mono-sum"
    )


def test_pre_limiter_peak_uses_per_channel_max():
    """VU pre-limiter: el peak debe ser el máximo entre canales, no el del mono-sum."""
    from mastering import apply_mastering_chain

    x = _anti_phase(amp=0.5)  # canales a -6 dBFS; mono-sum ≈ 0
    _, meters = apply_mastering_chain(x, SR, limiter_bypass=True)

    pre = meters["pre_limiter"]["peak_db"]
    assert pre > -12.0, (
        f"pre_limiter.peak_db = {pre} dB en antifase: mide el mono-sum "
        "(debe ser el máximo entre canales, ≈ -6 dB)"
    )
    post = meters["post_limiter"]["peak_db"]
    assert post > -12.0, f"post_limiter.peak_db = {post} dB: mismo mono-sum"


def test_measure_lufs_fallback_uses_channel_power(monkeypatch):
    """Último fallback de measure_lufs_integrated: potencia por canal, no mono-sum."""
    import mastering

    x = _anti_phase(amp=0.5)  # mono-sum ≈ 0 → fallback viejo ≈ -70 (piso)

    # Forzar el camino de fallback (sin pyloudnorm ni K-weighting)
    def _boom(*a, **k):
        raise RuntimeError("no K-weighting")
    monkeypatch.setattr(mastering, "filter_k_weighting", _boom)

    import pyloudnorm  # noqa: F401  (presente; el monkeypatch de arriba basta)

    class _BoomMeter:
        def __init__(self, *a, **k):
            raise RuntimeError("no pyloudnorm")
    monkeypatch.setattr("pyloudnorm.Meter", _BoomMeter)

    v = mastering.measure_lufs_integrated(x, SR)
    assert v > -30.0, (
        f"fallback dio {v} LUFS en antifase: mide el mono-sum (cancela) en vez "
        "de la potencia por canal"
    )


# ── 2b. Mono-sum en medidores auxiliares (crest, silencio) ────────────────────

def test_band_crest_factors_anti_phase_not_exploded():
    """Crest factor sobre mono-sum: antifase daba rms≈0 → crest ~180 dB.

    Con peak/rms por canal, el crest de un seno es el mismo en mono y antifase
    (≈4.4 dB con los bordes del filtro de banda incluidos).
    """
    from mastering import band_crest_factors

    seno = np.sin(2 * np.pi * 100 * np.arange(SR) / SR).astype(np.float32) * 0.5  # banda "low"
    mono = seno[np.newaxis, :]
    anti = np.stack([seno, -seno])

    c_mono = band_crest_factors(mono, SR)["low"]
    c_anti = band_crest_factors(anti, SR)["low"]

    assert 2.0 < c_anti < 8.0, (
        f"crest en antifase = {c_anti:.1f} dB (esperado ≈{c_mono:.1f} dB como el mono): "
        "se mide sobre el mono-sum, que cancela"
    )
    assert abs(c_anti - c_mono) < 0.5, f"crest mono {c_mono:.1f} ≠ antifase {c_anti:.1f}"


def test_silence_ratio_anti_phase_not_all_silent():
    """silence_ratio sobre mono-sum contaba TODO como silencio en antifase (1.0)."""
    from mastering import silence_ratio

    seno = np.sin(2 * np.pi * 1000 * np.arange(SR) / SR).astype(np.float32) * 0.5
    anti = np.stack([seno, -seno])

    assert silence_ratio(anti, SR) < 0.05, (
        "estéreo antifase fuerte contado como silencio: la energía de bloque "
        "se mide sobre el mono-sum (que cancela)"
    )
    assert silence_ratio(np.zeros((2, SR), dtype=np.float32), SR) > 0.95  # silencio real


def test_band_crest_and_stereo_matches_band_crest_factors():
    """Contrato del docstring: band_crest_and_stereo == llamar ambas por separado."""
    from mastering import band_crest_and_stereo, band_crest_factors, band_stereo_correlation

    rng = np.random.default_rng(21)
    x = (0.3 * rng.standard_normal((2, SR // 2))).astype(np.float32)

    crest, corr = band_crest_and_stereo(x, SR)
    assert crest == band_crest_factors(x, SR)
    assert corr == band_stereo_correlation(x, SR)


# ── 3. Cuantización int16 ────────────────────────────────────────────────────

def test_codec_sim_pcm16_rounds_not_truncates():
    """codec_simulator._to_pcm16_bytes debe redondear (rint), no truncar."""
    from codec_simulator import _to_pcm16_bytes

    x = np.array([0.1, -0.1], dtype=np.float32)  # 0.1*32767 = 3276.7
    out = np.frombuffer(_to_pcm16_bytes(x), dtype=np.int16)
    assert out.tolist() == [3277, -3277], (
        f"{out.tolist()}: se truncó hacia cero (esperado rint → [3277, -3277])"
    )


# ── 4. advanced_dsp: bordes OLA + _simple_highpass ────────────────────────────

def _rms(seg):
    return float(np.sqrt(np.mean(np.asarray(seg, np.float64) ** 2)) + 1e-12)


def test_equal_loudness_has_no_edge_fade():
    """Sin fade-in/out en los bordes (antes: arrancaba en 0 y terminaba con
    una rampa de ventana de ~win-hop muestras)."""
    from advanced_dsp import equal_loudness_compensation

    rng = np.random.default_rng(11)
    x = (0.3 * rng.standard_normal(SR)).astype(np.float32)
    y = equal_loudness_compensation(x, SR, playback_phon=40.0,
                                    reference_phon=80.0, strength=1.0)
    edge_in, mid = _rms(y[:256]), _rms(y[SR // 2:SR // 2 + 256])
    edge_out = _rms(y[-256:])
    assert 0.5 < edge_in / mid < 2.0, f"fade-in: borde {edge_in:.4f} vs medio {mid:.4f}"
    assert 0.5 < edge_out / mid < 2.0, f"fade-out: borde {edge_out:.4f} vs medio {mid:.4f}"


def test_suppressor_has_no_edge_fade_and_processes_the_tail():
    """dynamic_resonance_suppressor: sin rampa de bordes y con la cola procesada
    (antes el loop paraba en n_samples - win_len: la cola quedaba sin procesar)."""
    from advanced_dsp import dynamic_resonance_suppressor

    rng = np.random.default_rng(12)
    x = (0.3 * rng.standard_normal(SR)).astype(np.float32)
    y = dynamic_resonance_suppressor(x, SR, sensitivity=0.5, depth_db=-6.0)

    edge_in, mid = _rms(y[:256]), _rms(y[SR // 2:SR // 2 + 256])
    edge_out = _rms(y[-256:])
    assert 0.4 < edge_in / mid < 2.5, f"fade-in en el supresor: {edge_in:.4f} vs {mid:.4f}"
    assert 0.4 < edge_out / mid < 2.5, f"fade-out/cola: {edge_out:.4f} vs {mid:.4f}"


def test_cross_spectral_unmasking_identity_reconstructs_edges():
    """Con sensitivity=0 (gain=1) la reconstrucción OLA debe devolver la señal
    idéntica TAMBIÉN en los bordes (antes: fade de ventana en los extremos)."""
    from advanced_dsp import cross_spectral_unmasking

    rng = np.random.default_rng(13)
    x = (0.3 * rng.standard_normal(SR // 2)).astype(np.float32)
    y = cross_spectral_unmasking(x, x, SR, depth_db=-6.0, sensitivity=0.0)

    err_head = float(np.max(np.abs(y[:512] - x[:512])))
    err_tail = float(np.max(np.abs(y[-512:] - x[-512:])))
    err_mid = float(np.max(np.abs(y[10000:10512] - x[10000:10512])))
    assert err_head < 5e-3, f"borde inicial deforme ({err_head:.4f}) — fade OLA"
    assert err_tail < 5e-3, f"borde final deforme ({err_tail:.4f}) — fade OLA"
    assert err_mid < 5e-3, f"interior deforme ({err_mid:.4f}) — COLA incorrecto"


def test_simple_highpass_matches_reference_loop():
    """lfilter debe ser EXACTAMENTE el loop por muestra original (mismo estado
    inicial y[0] = x[0]) — regresión del reemplazo loop→lfilter."""
    from advanced_dsp import _simple_highpass

    rng = np.random.default_rng(14)
    x = rng.standard_normal(20000)

    # Loop original (referencia)
    rc = 1.0 / (2.0 * np.pi * 20.0)
    alpha = rc / (rc + 1.0 / SR)
    ref = np.zeros_like(x)
    ref[0] = x[0]
    prev = ref[0]
    for i in range(1, len(x)):
        if abs(prev) < 1e-40:
            prev = 0.0
        prev = alpha * (prev + x[i] - x[i - 1])
        ref[i] = prev

    out = _simple_highpass(x, SR, 20.0)
    assert out.shape == x.shape
    assert np.max(np.abs(out - ref)) < 1e-9, "lfilter no coincide con el loop original"
    assert _simple_highpass(np.array([], dtype=np.float32), SR, 20.0).size == 0


# ── 5. _fix_ai_decision_params consolidado ────────────────────────────────────

def test_fix_ai_decision_params_single_source():
    """Las tres copias delegan en ai_assistant.fix_ai_decision_params (única)."""
    import ai
    import ai_assistant
    import app
    import routers.ai as rai

    decision = {"comp_threshold": 0.1, "mb_low_threshold": 0.5, "otro": 3}
    expected = ai_assistant.fix_ai_decision_params(decision)
    assert expected == {"comp_threshold_db": -20.0, "mb_low_threshold_db": -6.02, "otro": 3}

    for fn in (ai._fix_ai_decision_params, rai._fix_ai_decision_params,
               app._fix_ai_decision_params):
        assert fn(dict(decision)) == expected, f"{fn.__module__} diverge del canónico"
