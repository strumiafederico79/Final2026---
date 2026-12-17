"""Tests de regresión — bugs latentes (streaming prefetch, fallback LUFS, rutas).

Bugs cubiertos:

1. `master_stream_to_pcm(prefetch=0)` emitía CERO chunks (el llenado inicial
   de la cola dejaba 0 items y el `while queue` nunca iteraba).
2. Los fallbacks de LUFS del meter en vivo usaban `rms_db - 0.691` (mono, sin
   K-weighting) etiquetado "LUFS" hacia el frontend, y peak/rms del meter se
   calculaban sobre el mono-sum (cancelaba antifase).
3. Salidas a "processed/" RELATIVO al cwd en 3 puntos de mastering (ignorando
   config.PROCESSED_DIR) y default "uploads" en AudioService — los tests
   ensuciaban el árbol del repo y en prod caían en el cwd del proceso.

Correr:
    cd backend && .venv/bin/python -m pytest tests/test_streaming_paths_fixes.py -v
"""
import os

import numpy as np

SR = 48000

# Bypass liviano para no correr la cadena entera donde no importa
_BYPASS = dict(
    comp_bypass=True, parallel_bypass=True, mb_bypass=True, lp_bypass=True,
    tonal_balance_bypass=True, ms_eq_bypass=True, ms_comp_bypass=True,
    mb_stereo_bypass=True,
)


def _anti_phase(seconds=0.5, amp=0.5):
    t = np.arange(int(SR * seconds)) / SR
    s = (amp * np.sin(2 * np.pi * 1000 * t)).astype(np.float32)
    return np.stack([s, -s])


# ── 1. prefetch=0 ────────────────────────────────────────────────────────────

def test_master_stream_prefetch_zero_emits_all_chunks():
    """prefetch=0 debe emitir lo mismo que prefetch=3 (serial directo).

    Antes: el llenado inicial de la cola con `range(0)` ponía 0 items y el
    `while queue` no iteraba → 0 bytes de stream.
    """
    from streaming_engine import master_stream_to_pcm

    rng = np.random.default_rng(5)
    x = (0.3 * rng.standard_normal(SR // 2)).astype(np.float32)

    def render(prefetch):
        return b"".join(
            b for b, _ in master_stream_to_pcm(
                x, SR, chunk_seconds=10.0, pcm_format="int16",
                prefetch=prefetch, **_BYPASS
            )
        )

    zero, three = render(0), render(3)
    assert len(zero) > 0, "prefetch=0 emitió 0 bytes"
    assert zero == three, "prefetch=0 difiere del render con cola"


# ── 2. Meter del stream: sin mono-sum y fallback LUFS canónico ────────────────

def test_streaming_meter_peak_is_per_channel_not_mono_sum():
    """Antifase (L=-R): el mono-sum daba ~0 → peak_db ≈ -90 en el meter."""
    from streaming_engine import iter_mastering_chunks

    x = _anti_phase(amp=0.5)  # canales a -6 dBFS
    metrics = next(iter_mastering_chunks(x, SR, chunk_seconds=10.0,
                                         detect_dynamic_eq=False, **_BYPASS))[1]
    assert metrics["peak_db"] > -12.0, (
        f"peak_db={metrics['peak_db']} en antifase: se mide sobre el mono-sum "
        "(debe ser el máximo entre canales)"
    )


def test_streaming_lufs_fallback_uses_channel_power(monkeypatch):
    """Si measure_lufs_integrated falla, el fallback debe ser potencia por canal
    (measure_lufs_power_fallback), no `rms_db - 0.691` del mono (≈ -70 en antifase)."""
    import streaming_engine

    x = _anti_phase(amp=0.5)

    def _boom(*a, **k):
        raise RuntimeError("medición caída")
    monkeypatch.setattr(streaming_engine, "measure_lufs_integrated", _boom)

    metrics = next(streaming_engine.iter_mastering_chunks(
        x, SR, chunk_seconds=10.0, detect_dynamic_eq=False, **_BYPASS))[1]
    assert metrics["lufs_momentary"] > -30.0, (
        f"fallback dio {metrics['lufs_momentary']}: es el mono (cancela antifase) "
        "en vez de la potencia por canal"
    )


def test_measure_lufs_power_fallback_matches_power_formula():
    """El helper canónico: potencia por canal + piso -70, mono idéntico al RMS."""
    from mastering import measure_lufs_power_fallback

    x = _anti_phase(amp=0.5)
    expected = -0.691 + 10.0 * np.log10(np.mean(x.astype(np.float64) ** 2))
    assert abs(measure_lufs_power_fallback(x, SR) - expected) < 1e-6
    assert measure_lufs_power_fallback(np.zeros(100), SR) == -70.0  # silencio


# ── 3. Rutas de salida desde config ───────────────────────────────────────────

def test_normalize_by_lufs_writes_to_processed_dir(tmp_path, monkeypatch):
    """normalize_by_lufs debe escribir en config.PROCESSED_DIR, no en "processed/"."""
    import soundfile as sf

    import mastering
    from mastering import normalize_by_lufs

    monkeypatch.setattr(mastering, "PROCESSED_DIR", str(tmp_path))

    x = (0.2 * np.sin(2 * np.pi * 440 * np.arange(SR // 4) / SR)).astype(np.float32)
    inp = tmp_path / "in.wav"
    sf.write(inp, x, SR)

    res = normalize_by_lufs(str(inp), target_lufs=-14.0, output_format="wav")

    out = res["output_path"]
    assert str(tmp_path) in out, f"output_path fuera de PROCESSED_DIR: {out}"
    assert os.path.exists(out), f"el archivo no quedó en {out}"


def test_process_audio_writes_to_processed_dir(tmp_path, monkeypatch):
    """process_audio debe escribir en config.PROCESSED_DIR (antes "processed/" cwd)."""
    import soundfile as sf

    import mastering

    monkeypatch.setattr(mastering, "PROCESSED_DIR", str(tmp_path))

    x = (0.2 * np.sin(2 * np.pi * 440 * np.arange(SR // 4) / SR)).astype(np.float32)
    inp = tmp_path / "in.wav"
    sf.write(inp, x, SR)

    res = mastering.process_audio(str(inp), output_format="wav", preview_seconds=0.2)

    out = res["output_path"]
    assert str(tmp_path) in out, f"output_path fuera de PROCESSED_DIR: {out}"
    assert os.path.exists(out)


def test_audio_service_default_upload_dir_comes_from_config():
    """AudioService() sin args debe resolver UPLOAD_DIR desde config, no "uploads"."""
    import config
    from audio_service import AudioService

    svc = AudioService()
    assert svc.upload_dir == config.UPLOAD_DIR, (
        f"upload_dir={svc.upload_dir}: el default no viene de config.UPLOAD_DIR"
    )
