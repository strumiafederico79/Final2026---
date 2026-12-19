"""Tests de las recomendaciones LANDR-gap #1 (NR pre-apply), #2 (etapas de
match en el preview de referencia) y #4 (LUFS del track completo en el
preview)."""
import numpy as np
import pytest

import audio_cache as ac
from mastering import (
    apply_reference_match_stages_preview,
    compute_lufs_corrected_gain,
    measure_lufs_integrated,
)
from streaming_engine import iter_mastering_chunks

SR = 44100
SR48 = 48000


# ── #4: audio_cache con metadata full_lufs ──────────────────────────────────

@pytest.fixture()
def _clean_audio_cache():
    with ac._lock:
        ac._cache.clear()
        ac._evict_stop.clear()
    yield ac
    with ac._lock:
        ac._cache.clear()
    ac.stop()
    with ac._lock:
        ac._evict_stop.clear()


def test_audio_cache_full_lufs_roundtrip(_clean_audio_cache):
    small = np.zeros((2, SR), dtype=np.float32)
    _clean_audio_cache.put("s1", small, SR)
    assert _clean_audio_cache.get_full_lufs("s1") is None, "sin medición → None"
    _clean_audio_cache.put("s1", small, SR, full_lufs=-14.27)
    assert abs(_clean_audio_cache.get_full_lufs("s1") - (-14.27)) < 0.01
    # Update SIN full_lufs NO pisa la medición previa (el audio ya está cropeado)
    _clean_audio_cache.put("s1", small[:, :1000], SR)
    assert _clean_audio_cache.get_full_lufs("s1") is not None
    # Basura resistente
    _clean_audio_cache.put("s2", small, SR, full_lufs=float("nan"))
    assert _clean_audio_cache.get_full_lufs("s2") is None
    assert _clean_audio_cache.get_full_lufs("inexistente") is None


# ── #4: ajuste del gain por LUFS del track completo ──────────────────────────

def _seed_audio(seconds: float = 2.0, level_db: float = -18.0) -> np.ndarray:
    rng = np.random.default_rng(11)
    t = np.arange(int(seconds * SR)) / SR
    sig = rng.standard_normal(len(t)) * (10.0 ** ((level_db + 0.7) / 20.0))
    return np.stack([sig, sig]).astype(np.float32)


def test_compute_lufs_gain_adjusts_to_full_track():
    """Invariante: gain(full) = gain(crop) + lufs(crop) − lufs(full).

    El extracto de 10 s puede ser más quieto/fuerte que el track; sin el
    ajuste, el master final terminaba desviado del target.
    """
    crop = _seed_audio(2.0, level_db=-18.0)
    chain_kwargs = {}  # default: sólo HPF+limiter (rápido)
    target = -14.0

    gain_crop, _ = compute_lufs_corrected_gain(crop, SR, dict(chain_kwargs), target)

    crop_lufs = measure_lufs_integrated(crop, SR)
    full_lufs = crop_lufs - 2.0  # simular: el track completo es 2 dB más quieto
    gain_full, notes = compute_lufs_corrected_gain(
        crop, SR, dict(chain_kwargs), target, full_track_lufs=full_lufs
    )
    # El gain debe CORREGIRSE por la diferencia: track más quieto → más gain.
    assert gain_full == pytest.approx(gain_crop + 2.0, abs=0.15), (
        f"gain_crop={gain_crop:.2f} gain_full={gain_full:.2f} (esperado ≈ +2 dB)"
    )
    assert any("LUFS corregido al track completo" in n for n in notes), notes

    # full_lufs inválido → sin ajuste (comportamiento anterior)
    gain_none, notes_none = compute_lufs_corrected_gain(
        crop, SR, dict(chain_kwargs), target, full_track_lufs=float("nan")
    )
    assert gain_none == pytest.approx(gain_crop, abs=1e-6)
    assert not any("track completo" in n for n in notes_none)


# ── #1: NR pre-aplicada una vez sobre el buffer completo ────────────────────

def test_nr_preapplied_over_full_buffer_parity():
    """El engine pre-aplica NR sobre el buffer completo (etapa 0 de la cadena,
    ubicación exacta) y streamea el RESULTADO con nr_bypass=True.

    Antes cada chunk re-estimaba su perfil de ruido local (la cabeza de los
    chunks 2..N es música, no ruido) → rms(chunked, single) ≈ 0.038.
    Con el pre-apply: ≈ 0.001 (paridad esencialmente exacta).
    """
    rng = np.random.default_rng(2026)
    t = np.arange(SR48 * 3) / SR48
    x = np.stack([
        (0.3 * rng.standard_normal(len(t)) + 0.2 * np.sin(2 * np.pi * 220 * t)),
        (0.3 * rng.standard_normal(len(t)) + 0.2 * np.sin(2 * np.pi * 221 * t)),
    ]).astype(np.float32)

    params = dict(nr_bypass=False, nr_strength=0.4)

    def render(chunk_seconds):
        blocks = [np.asarray(b) for b, _ in iter_mastering_chunks(
            x, SR48, chunk_seconds=chunk_seconds, detect_dynamic_eq=False, **params)]
        return np.concatenate(blocks, axis=1)

    single = render(60.0)   # 1 chunk → el engine pre-aplica NR y la cadena no repite
    chunked = render(1.0)   # 3 chunks → pre-apply UNA vez, chunks sin NR
    assert single.shape == chunked.shape
    rms = float(np.sqrt(np.mean((chunked - single) ** 2)))
    assert rms < 0.005, f"NR chunk-local de regreso (rms={rms:.5f} — el pre-apply se rompió)"


def test_tonal_balance_accumulates_converging_bands():
    """FIX (ítem pendiente #1): el espectro Welch de tonal_balance se
    ACUMULA entre chunks — las bandas del ÚLTIMO chunk convergen a las del
    single-pass (el render final usa el espectro del track completo; con
    chunks contiguos acumulados, el último chunk ya vió ~todo el material).

    Antes: cada chunk analizaba su espectro local → bandas distintas por
    chunk (117 Hz / 525 Hz / 193 Hz...) — el preview "flapeaba" EQ.
    """
    from mastering import apply_mastering_chain

    rng = np.random.default_rng(2026)
    t = np.arange(SR * 6) / SR
    # Tono con resonancia artificial fija (para que auto_tonal_balance
    # sugiera bandas estables) + ruido de relleno.
    x = np.stack([
        0.25 * rng.standard_normal(len(t)) + 0.35 * np.sin(2 * np.pi * 190 * t),
        0.25 * rng.standard_normal(len(t)) + 0.35 * np.sin(2 * np.pi * 190 * t),
    ]).astype(np.float32)

    params = dict(tonal_balance_bypass=False)

    _, m_single = apply_mastering_chain(x, SR, **params)
    single_bands = m_single["tonal_balance"].get("suggested_bands", [])

    bands_seq = []
    for _, m in iter_mastering_chunks(x, SR, chunk_seconds=2.0,
                                      detect_dynamic_eq=False, **params):
        bands_seq.append(m["chain_meters"]["tonal_balance"].get("suggested_bands", []))

    assert len(bands_seq) >= 2, "test necesita ≥2 chunks"
    if not single_bands:
        pytest.skip("semilla sin bandas sugeridas — invariantes no aplican")

    # Invariante 1 — la banda DOMINANTE (la corrección musical principal)
    # del último chunk es la del single-pass (freq y gain dentro de tol).
    def dom(bands):
        return max(bands, key=lambda b: abs(b["gain_db"]))
    def freqs(bands):
        return sorted(round(b["freq_hz"], 1) for b in bands)
    dom_single, dom_last = dom(single_bands), dom(bands_seq[-1])
    assert dom_last["freq_hz"] == dom_single["freq_hz"], (
        f"banda dominante divergió: chunk={dom_last['freq_hz']} single={dom_single['freq_hz']}"
    )
    assert abs(dom_last["gain_db"] - dom_single["gain_db"]) <= 0.6, (
        f"gain de la dominante: chunk={dom_last['gain_db']} single={dom_single['gain_db']}"
    )

    # Invariante 2 — SIN FLAPPING: los últimos dos chunks derivan el MISMO
    # conjunto de frecuencias (antes cada chunk sugería bandas distintas:
    # 117/525/193 Hz según el chunk — EQ inestable en el preview).
    assert freqs(bands_seq[-1]) == freqs(bands_seq[-2]), (
        f"flapping de bandas entre chunks: {freqs(bands_seq[-2])} → {freqs(bands_seq[-1])}"
    )

    # Nota honesta: la igualdad EXACTA con el single-pass no es alcanzable
    # por diseño — el overlap leading+trailing se cuenta dos veces en el
    # espectro acumulado (~50 ms por borde), lo que puede introducir/quitar
    # bandas MARGINALES (≤ min_gain_db sobre el umbral). La dominante y la
    # estabilidad son las invariantes que garantizan un preview usable.


# ── #2: etapas de match del render final en el preview ──────────────────────

def _ref_pair():
    """Par sintético propio/referencia con brechas medibles."""
    rng = np.random.default_rng(5)
    t = np.arange(SR * 4) / SR
    # Propio: quieto, sub-heavy, mono-ish, sin de-esser
    own = np.stack([
        0.15 * rng.standard_normal(len(t)) + 0.3 * np.sin(2 * np.pi * 45 * t),
        0.15 * rng.standard_normal(len(t)) + 0.3 * np.sin(2 * np.pi * 46 * t),
    ]).astype(np.float32)
    # Referencia: más fuerte, estéreo ancho (decorrelado), sub leve
    ref = np.stack([
        0.4 * rng.standard_normal(len(t)),
        0.4 * rng.standard_normal(len(t)),
    ]).astype(np.float32)
    return own, ref


def test_ref_match_stages_preview_applies_pipeline():
    """El helper corre la secuencia del render final sobre el extracto y
    reporta metas por etapa; el loudness matcheado queda dentro del techo."""
    own, ref = _ref_pair()
    out, metas = apply_reference_match_stages_preview(
        own, SR, ref, SR,
        match_stereo_width=True, match_transient=True, match_sub_bass=True,
        match_desser=True, match_saturation=False, match_loudness=True,
        adaptive_loudness_weighting=False,  # determinístico para el test
    )
    assert out.shape == own.shape
    assert np.all(np.isfinite(out))
    # Etapas activas reportadas
    for stage in ("stereo_width", "transient", "sub_bass", "desser", "loudness"):
        assert stage in metas, f"meta de {stage} ausente: {list(metas)}"
        assert "error" not in metas[stage], f"{stage} falló: {metas[stage]}"
    # Loudness: gain calculado y aplicado (la ref es más fuerte → gain > 0
    # acotado por el techo max_target_lufs=-12)
    assert "gain_db" in metas["loudness"]
    # El output no puede explotar: staging a −1 dBFS + gain acotado ±24 dB
    assert float(np.max(np.abs(out))) < 2.0


def test_ref_match_stages_preview_respects_toggles():
    """Con todo en False (+ sin target fijo) el audio sale idéntico (sólo el
    staging a −1 dBFS si supera el umbral)."""
    own, ref = _ref_pair()
    out, metas = apply_reference_match_stages_preview(
        own, SR, ref, SR,
        match_spectral_dynamics=False, match_stereo_width=False,
        match_transient=False, match_sub_bass=False, match_desser=False,
        match_saturation=False, match_loudness=False,
    )
    assert metas == {}, f"metas con todo en False: {metas}"
    peak = float(np.max(np.abs(own)))
    if peak <= 0.891:
        assert np.allclose(out, own), "sin etapas ni staging debe ser identidad"
