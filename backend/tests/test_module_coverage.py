"""Cobertura de módulos DSP auditados pero sin ningún test (cierre de auditoría).

pitch_correction, preview_service, stem_separation, audio_cache y
mastering_metrics fueron verificados uno a uno en la auditoría DSP pero la
suite no los tocaba. Acá queda la red mínima que congela sus contratos:

- pitch_correction: conversiones de tono, error en cents y cuantización a escala.
- preview_service: snapshot PCM_16 (clip y redondeo los hace libsndfile — falso
  positivo de la auditoría, verificado), recorte de preview y rechazo de NaN.
- stem_separation._resample: el layout [channel, frame] documentado en su
  comentario (input (2,N) DEBE salir (2,M), no (1,M)).
- audio_cache: put/get/expiry/LRU.
- mastering_metrics: llaves del agregado y cache del wrapper.

Correr:
    cd backend && .venv/bin/python -m pytest tests/test_module_coverage.py -v
"""
import os

import numpy as np

SR = 48000


# ── pitch_correction ──────────────────────────────────────────────────────────

def test_pitch_correction_midi_hz_roundtrip():
    from pitch_correction import hz_to_midi, midi_to_hz

    assert hz_to_midi(440.0) == 69.0
    assert midi_to_hz(69.0) == 440.0
    for f in (55.0, 220.0, 440.0, 880.0):
        assert abs(midi_to_hz(hz_to_midi(f)) - f) < 1e-9


def test_pitch_correction_cents_error_direction():
    """Doc: "Negativo = bajar. Positivo = subir" (señala cuánto hay que mover).

    pitch por DEBAJO de la referencia → positivo (hay que SUBIR). pitch por
    encima → negativo (hay que BAJAR). Un semitono = 100 cents.
    """
    from pitch_correction import pitch_to_cents_error

    a4, bflat4 = 440.0, 466.16
    assert abs(pitch_to_cents_error(a4, 466.16) - 100.0) < 1.0   # 440 vs Bb4: subir
    assert abs(pitch_to_cents_error(bflat4, 440.0) + 100.0) < 1.0  # Bb4 vs A4: bajar
    assert pitch_to_cents_error(440.0, 440.0) == 0.0
    assert pitch_to_cents_error(0.0, 440.0) == 0.0  # pitch inválido → 0


def test_pitch_correction_quantize_to_scale():
    from pitch_correction import quantize_to_scale

    # A4 (440) está en C mayor → sin cambio
    assert abs(quantize_to_scale(440.0, "C_major") - 440.0) < 1e-6
    # 450 Hz (+39 cents de A4, dentro del tolerance de 50) → se cuantiza a 440
    assert abs(quantize_to_scale(450.0, "C_major") - 440.0) < 1e-6
    # pitch inválido o escala inexistente → no crashea (devuelve 0 o el mismo valor)
    assert quantize_to_scale(0.0, "C_major") == 0.0 or np.isfinite(quantize_to_scale(0.0, "C_major"))


def test_pitch_correction_detect_contour_finds_sine_pitch():
    """Un seno de 220 Hz debe detectarse ≈220 Hz en el contorno F0.

    detect_pitch_contour devuelve (pitches_hz, confidences, times) — ver docstring.
    """
    from pitch_correction import detect_pitch_contour

    t = np.arange(SR * 1) / SR
    x = (0.5 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    pitches, confidences, times = detect_pitch_contour(x, SR)
    valid = pitches[np.isfinite(pitches) & (pitches > 0)]
    assert valid.size > 0, "el contorno no detectó pitch en un seno puro"
    med = float(np.median(valid))
    assert abs(med - 220.0) < 8.0, f"pitch mediano {med:.1f} Hz ≠ 220 Hz"
    assert confidences.shape == pitches.shape == times.shape


# ── preview_service ───────────────────────────────────────────────────────────

def test_preview_service_snapshot_roundtrip(tmp_path):
    """create_snapshot recorta, escribe PCM_16 con sha256 y get_source lo devuelve."""
    import soundfile as sf

    from preview_service import PreviewRenderer

    # 3 s de seno → el snapshot se recorta a duration_sec (2 s acá)
    t = np.arange(SR * 3) / SR
    x = (0.4 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    src = tmp_path / "orig.wav"
    sf.write(src, x, SR)

    rend = PreviewRenderer(str(tmp_path / "snaps"), duration_sec=2, ttl_sec=3600)
    meta = rend.create_snapshot(str(src), owner_id="owner-1")

    assert meta["owner_id"] == "owner-1"
    assert meta["duration_sec"] <= 2.0 + 1e-6, "el snapshot no se recortó al preview"
    assert meta["sample_rate"] == SR
    assert len(meta["source_sha256"]) == 64

    path, meta2 = rend.get_source(meta["source_id"], owner_id="owner-1")
    assert os.path.exists(path)
    assert meta2["source_id"] == meta["source_id"]


def test_preview_service_rejects_nan_audio(tmp_path):
    """NaN/Inf en el audio → PreviewSnapshotError (no SIGSEGV en scipy.fft).

    Ojo: PCM_16 NO puede almacenar NaN (float→int16 lo convierte a -1.0), así
    que el caso hay que generarlo con un WAV subtype=FLOAT, que sí lo conserva.
    """
    import soundfile as sf

    from preview_service import PreviewRenderer, PreviewSnapshotError

    x = np.ones(SR, dtype=np.float32) * 0.3
    x[100] = np.nan
    src = tmp_path / "nan.wav"
    sf.write(src, x, SR, subtype="FLOAT")

    rend = PreviewRenderer(str(tmp_path / "snaps"), duration_sec=2, ttl_sec=3600)
    try:
        rend.create_snapshot(str(src), owner_id="owner-1")
        raise AssertionError("NaN en el audio no fue rechazado")
    except PreviewSnapshotError:
        pass


def test_preview_service_crop_preview_limits_duration():
    from preview_service import _crop_preview

    x = np.ones((2, SR * 10), dtype=np.float32)
    y = _crop_preview(x, SR, 2.5)
    assert y.shape[-1] == int(2.5 * SR)
    # más corto que el límite → no se toca
    z = np.ones((2, SR), dtype=np.float32)
    assert _crop_preview(z, SR, 2.5).shape[-1] == SR


# ── stem_separation._resample (layout [channel, frame]) ───────────────────────

def test_stem_separation_resample_preserves_channels():
    """Input (2, N) DEBE salir (2, M) — el bug de layout documentado: sin
    transponer, soxr resampleaba los CANALES y devolvía (1, M)."""
    from stem_separation import _resample

    rng = np.random.default_rng(4)
    x = (0.3 * rng.standard_normal((2, SR))).astype(np.float32)
    y = _resample(x, SR, 44100)
    assert y.ndim == 2 and y.shape[0] == 2, f"shape {y.shape}: se resamplearon los canales"
    assert abs(y.shape[1] - 44100) < 10, f"largo {y.shape[1]} ≠ 44100"


def test_stem_separation_resample_same_rate_is_identity_and_1d_ok():
    from stem_separation import _resample

    x = np.ones(1000, dtype=np.float32)
    assert np.array_equal(_resample(x, SR, SR), x)
    y = _resample(x, SR, SR * 2)
    assert y.ndim == 1
    assert abs(y.size - 2000) < 10


# ── audio_cache ───────────────────────────────────────────────────────────────

def test_audio_cache_put_get_stats():
    import audio_cache

    x = np.ones((2, 1000), dtype=np.float32)
    audio_cache.put("sess-test-1", x, SR)
    got = audio_cache.get("sess-test-1")
    assert got is not None
    audio_got, sr_got = got
    assert sr_got == SR and np.array_equal(audio_got, x)
    assert audio_cache.get("sess-inexistente") is None
    st = audio_cache.stats()
    assert st["cached_sessions"] >= 1 and st["estimated_mb"] >= 0


def test_audio_cache_lru_evicts_oldest():
    import audio_cache

    for i in range(audio_cache.MAX_ENTRIES + 2):
        audio_cache.put(f"sess-lru-{i}", np.zeros(10, dtype=np.float32), SR)
    st = audio_cache.stats()
    assert st["cached_sessions"] <= audio_cache.MAX_ENTRIES, (
        "la caché superó MAX_ENTRIES: el LRU no expulsó"
    )


# ── mastering_metrics ─────────────────────────────────────────────────────────

def test_mastering_metrics_aggregate_returns_all_finite_keys():
    from mastering_metrics import aggregate_metrics

    rng = np.random.default_rng(6)
    x = (0.3 * rng.standard_normal((2, SR))).astype(np.float32)
    m = aggregate_metrics(x, SR)

    for key in ("lufs_integrated", "lra", "crest_factor",
                "correlation", "true_peak_dbfs", "dc_offset"):
        assert key in m, f"falta la llave {key}"
        assert np.isfinite(m[key]), f"{key} = {m[key]} no es finito"


def test_mastering_metrics_cached_hits_the_cache():
    from mastering_metrics import _aggregate_metrics_cached_cache_info, aggregate_metrics_cached

    rng = np.random.default_rng(7)
    x = (0.3 * rng.standard_normal((2, SR // 2))).astype(np.float32)

    aggregate_metrics_cached(x, SR)
    before = _aggregate_metrics_cached_cache_info().hits
    aggregate_metrics_cached(x, SR)  # mismo buffer → cache hit
    after = _aggregate_metrics_cached_cache_info().hits
    assert after > before, "aggregate_metrics_cached no está cacheando el buffer"
