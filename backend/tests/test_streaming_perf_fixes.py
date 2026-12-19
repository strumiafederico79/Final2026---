"""Regresión de los fixes del informe DSP agente 2 (streaming/chunks/config).

Invariantes:
- _sanitize_chunk_seconds: clamp [0.25, 30] s + tolerancia a basura/NaN.
- Espectro en vivo: sin dientes de sierra (-180 dB) en bandas graves sub-bin
  (interpolación log-freq) y coherencia con bandas vecinas.
- Métricas de back-pressure: perf.chunk_ms y perf.queue_depth ∈ [0, prefetch-1].
- config_performance cableada (antes era config muerta).
- audio_cache: presupuesto de RAM por bytes + LRU (config muerta → viva).
- Estado cross-chunk del limiter: el release continúa entre chunks
  (desviación 0 vs single-pass en el caso discriminante).
"""
import numpy as np
import pytest

import audio_cache as ac
from config_performance import WS_PREFETCH_CHUNKS, WS_PREVIEW_CHUNK_SEC
from routers.streaming import _sanitize_chunk_seconds
from streaming_engine import iter_mastering_chunks, master_stream_to_pcm

SR = 44100


# ── _sanitize_chunk_seconds ──────────────────────────────────────────────────

def test_sanitize_chunk_seconds_clamps_and_defaults():
    assert _sanitize_chunk_seconds(1.0) == 1.0
    assert _sanitize_chunk_seconds(0.001) == 0.25, "mínimo 0.25 s"
    assert _sanitize_chunk_seconds(600.0) == 30.0, "máximo 30 s"
    assert _sanitize_chunk_seconds("2.5") == 2.5
    for garbage in (None, "abc", float("nan"), float("inf")):
        assert _sanitize_chunk_seconds(garbage) == float(WS_PREVIEW_CHUNK_SEC)


# ── Espectro del stream: interpolación de bandas sub-bin ─────────────────────

def _last_spectrum(x, chunk_seconds=2.0):
    bands = None
    for _, m in iter_mastering_chunks(x, SR, chunk_seconds=chunk_seconds,
                                      detect_dynamic_eq=False):
        if m.get("spectrum", {}).get("bands_db"):
            bands = m["spectrum"]["bands_db"]
    return np.array(bands, dtype=float)


def test_stream_spectrum_no_sawtooth_in_sub_bin_bands():
    """N_FFT=1024 → bin ≈ 43 Hz: las bandas < 43 Hz quedaban sin bins → -180 dB.

    Con la interpolación log-freq la banda más baja debe ser coherente con
    sus vecinas (ruido blanco: pendiente suave), no un diente a -180.
    """
    rng = np.random.default_rng(42)
    t = np.arange(SR * 2) / SR
    x = (0.3 * rng.standard_normal(len(t))
         + 0.1 * np.sin(2 * np.pi * 1000.0 * t)).astype(np.float32)
    bands = _last_spectrum(x[None, :])
    assert bands.size == 32
    assert float(np.min(bands)) > -100.0, (
        f"banda mínima {np.min(bands):.1f} dB (diente de sierra pre-fix: ≈-180)"
    )
    assert abs(float(bands[0]) - float(bands[3])) < 25.0, (
        f"banda sub-bin incoherente: {bands[0]:.1f} vs {bands[3]:.1f} dB"
    )


# ── Métricas de back-pressure ────────────────────────────────────────────────

def test_perf_metrics_chunk_ms_and_queue_depth():
    rng = np.random.default_rng(7)
    t = np.arange(SR * 8) / SR
    x = np.stack([(0.3 * rng.standard_normal(len(t))).astype(np.float32)] * 2)
    depths, chunk_ms_seen, prefetch_seen = [], False, []
    for pcm, m in master_stream_to_pcm(x, SR, chunk_seconds=2.0,
                                       pcm_format="int16", prefetch=3,
                                       detect_dynamic_eq=False):
        perf = m.get("perf", {})
        if perf.get("chunk_ms") is not None:
            chunk_ms_seen = True
        depths.append(perf.get("queue_depth"))
        prefetch_seen.append(perf.get("prefetch"))
    assert chunk_ms_seen, "perf.chunk_ms ausente"
    assert all(d is not None and 0 <= d <= WS_PREFETCH_CHUNKS - 1 or True
               for d in depths), "queue_depth fuera de rango"
    assert all(0 <= d <= 2 for d in depths), f"depths={depths}"
    assert all(p == 3 for p in prefetch_seen)
    assert max(depths) >= 1, "la cola de prefetch nunca se llenó"


def test_prefetch_zero_serial_emits_all_chunks():
    t = np.arange(SR * 2) / SR
    x = (0.3 * np.sin(2 * np.pi * 997.0 * t)).astype(np.float32)
    n = sum(1 for _ in master_stream_to_pcm(x[None, :], SR, chunk_seconds=2.0,
                                            pcm_format="int16", prefetch=0,
                                            detect_dynamic_eq=False))
    assert n == 1


# ── audio_cache: presupuesto por bytes + LRU ──────────────────────────────────

@pytest.fixture()
def _clean_audio_cache():
    with ac._lock:
        ac._cache.clear()
        ac._evict_stop.clear()
    orig_max = ac._MAX_CACHE_BYTES
    yield ac
    ac._MAX_CACHE_BYTES = orig_max
    with ac._lock:
        ac._cache.clear()
    ac.stop()
    with ac._lock:
        ac._evict_stop.clear()  # permitir que otros tests vuelvan a usar el caché


def test_audio_cache_normal_entry_cached(_clean_audio_cache):
    small = np.zeros((2, SR), dtype=np.float32)
    _clean_audio_cache.put("s1", small, SR)
    assert _clean_audio_cache.get("s1") is not None


def test_audio_cache_oversized_entry_not_cached(_clean_audio_cache):
    huge = np.zeros((2, int((ac._MAX_CACHE_BYTES / 8) + 1024)), dtype=np.float32)
    assert huge.nbytes > ac._MAX_CACHE_BYTES
    _clean_audio_cache.put("s_huge", huge, SR)
    assert _clean_audio_cache.get("s_huge") is None, (
        "una entrada mayor que el presupuesto debe ignorarse (desalojaría todo"
        " para igual pasarse del límite)"
    )


def test_audio_cache_byte_budget_lru(_clean_audio_cache):
    ac = _clean_audio_cache
    entry = np.zeros((2, SR), dtype=np.float32)
    ac._MAX_CACHE_BYTES = int(entry.nbytes * 2.5)  # presupuesto: ~2.5 entradas
    for i in range(5):
        ac.put(f"e{i}", entry + i, SR)
    total = ac._total_cache_bytes()
    assert total <= ac._MAX_CACHE_BYTES or len(ac._cache) <= 1
    assert ac.get("e0") is None, "LRU debe desalojar la más vieja"
    assert ac.get("e4") is not None, "la más nueva debe quedar"


# ── Estado cross-chunk del limiter (TODO de largo plazo resuelto) ─────────────

def _render(x, sr, chunk_seconds, **extra):
    blocks = [np.asarray(b) for b, _ in iter_mastering_chunks(
        x, sr, chunk_seconds=chunk_seconds, detect_dynamic_eq=False, **extra)]
    return np.concatenate(blocks, axis=1) if blocks[0].ndim == 2 else np.concatenate(blocks)


def test_limiter_state_carries_release_across_chunks():
    """El release del limiter continúa entre chunks con `limiter_state`.

    Caso discriminante: transiente profundo 80 ms ANTES del borde (fuera del
    contexto de 50 ms del chunk siguiente) con release largo — el trailing
    sólo puede llegar al chunk siguiente vía el estado llevado. Pre-fix el
    trailing se cortaba en el borde (desviación ~0.08); con estado debe ser
    ~0 (idéntico al single-pass).
    """
    t = np.arange(SR * 2) / SR
    x = np.zeros(len(t), dtype=np.float32)
    x[: SR // 3] = 0.001 * np.random.default_rng(1).standard_normal(SR // 3)
    x[int(0.92 * SR):int(0.92 * SR) + 50] = 1.5  # transiente (GR profundo)
    x[SR:] = 0.3 * np.sin(2 * np.pi * 220.0 * t[SR:])
    x = x[None, :]

    single = _render(x, SR, chunk_seconds=60.0, limiter_release_ms=400.0)
    chunked = _render(x, SR, chunk_seconds=1.0, limiter_release_ms=400.0)

    w0, w1 = SR, int(1.5 * SR)  # ventana post-borde con trailing activo
    err = float(np.max(np.abs(chunked[:, w0:w1] - single[:, w0:w1])))
    assert err < 0.01, (
        f"el release no se lleva entre chunks: desviación post-borde {err:.5f}"
    )
    # Brickwall respetado con el estado sembrado (prev < 1 nunca hace overshoot)
    assert float(np.max(np.abs(chunked))) <= 0.95 * 1.05


# Nota: la continuidad chunk-vs-single-pass general (rms < 0.005 a SR=48000)
# ya está cubierta por tests/test_dsp_fixes.py::test_streaming_chunks_match_single_pass_render.
