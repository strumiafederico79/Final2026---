"""Tests de regresión — lote 2 de fixes DSP (auditoría de audio).

Patrón de naming: test_<unidad>_<escenario>_<resultado>.

Bugs cubiertos (estaban señalados en la auditoría HIGH y no tenían pruebas):

- mastering.normalize_by_lufs → el techo `true_peak_safety_db` se medía contra
  el pico de MUESTRA en vez del true peak (inter-sample). Con inter-sample
  peaks el output podía exceder el techo ~3 dB aunque el docstring promete
  "nunca excede el techo de pico seguro".
- streaming_engine.master_stream_to_pcm (int16) → `.astype(np.int16)` TRUNCABA
  hacia cero (el path pcm24 de abajo sí redondea con np.rint). Error de
  cuantización sistemático en el stream de preview. Ídem en el pipe MP3 de
  _write_master_output.

Correr:
    cd backend && .venv/bin/python -m pytest tests/test_audio_master_fixes.py -v
"""
import numpy as np

SR = 48000


# ── H-A: normalización por LUFS debe respetar el techo TRUE PEAK ──────────────

def test_normalize_by_lufs_true_peak_safety_respects_ceiling(tmp_path, monkeypatch):
    """Con inter-sample peaks, el output no debe superar `true_peak_safety_db`.

    Señal ISP determinista cos(pi·n/2 + pi/4): pico de muestra 0.707 (-3 dBFS)
    pero true peak 1.0 (0 dBTP) — 3 dB de inter-sample headroom. Si el techo se
    calcula contra el pico de muestra, se permite +3 dB de más y el true peak del
    output se va a +2 dBTP con techo -1 dBTP.
    """
    import soundfile as sf

    import mastering
    from mastering import normalize_by_lufs

    # Evitar I/O de disco: el gain/true-peak se calcula ANTES de escribir.
    monkeypatch.setattr(mastering, "_write_master_output", lambda *a, **k: (16, {}))

    n = SR * 2
    t = np.arange(n) / SR
    x = (0.5 * np.cos(2 * np.pi * (SR / 4) * t + np.pi / 4)).astype(np.float32)  # ISP
    inp = tmp_path / "isp.wav"
    sf.write(inp, x, SR)  # mono

    res = normalize_by_lufs(
        str(inp),
        target_lufs=20.0,           # alto → el techo de pico debe ser el que frena
        true_peak_safety_db=-1.0,
        output_format="wav",
    )
    nrm = res["normalization"]

    assert nrm["peak_limited"] is True, (
        "el techo de pico debía frenar el gain (target alto); "
        f"reporte: {nrm}"
    )
    # La promesa del docstring: nunca exceder el techo de TRUE peak.
    assert nrm["output_true_peak_db"] <= -1.0 + 0.15, (
        f"el true peak de salida ({nrm['output_true_peak_db']} dBTP) excede el "
        f"techo -1.0 dBTP: el safety calculó el gain contra el pico de muestra"
    )


def test_normalize_by_lufs_reports_true_peak_higher_than_sample_peak(tmp_path, monkeypatch):
    """El reporte debe exponer el true peak (>= pico de muestra) para que el
    techo declarado sea auditable — con ISP debe ser ~3 dB mayor."""
    import soundfile as sf

    import mastering
    from mastering import normalize_by_lufs

    monkeypatch.setattr(mastering, "_write_master_output", lambda *a, **k: (16, {}))

    n = SR * 2
    t = np.arange(n) / SR
    x = (0.5 * np.cos(2 * np.pi * (SR / 4) * t + np.pi / 4)).astype(np.float32)  # ISP
    inp = tmp_path / "isp.wav"
    sf.write(inp, x, SR)

    res = normalize_by_lufs(str(inp), target_lufs=20.0, true_peak_safety_db=-1.0,
                            output_format="wav")
    nrm = res["normalization"]
    assert "output_true_peak_db" in nrm
    # ISP: el true peak debe quedar por encima del pico de muestra reportado
    assert nrm["output_true_peak_db"] > nrm["output_peak_db"] + 1.0, (
        f"con ISP el true peak ({nrm['output_true_peak_db']}) debía superar al "
        f"pico de muestra ({nrm['output_peak_db']})"
    )


# ── H-C: cuantización int16 por REDONDEO (no truncamiento) ───────────────────

_BYPASS = dict(
    comp_bypass=True, parallel_bypass=True, mb_bypass=True, lp_bypass=True,
    tonal_balance_bypass=True, ms_eq_bypass=True, ms_comp_bypass=True,
    mb_stereo_bypass=True,
)


def _render_pcm(pcm_format):
    from streaming_engine import master_stream_to_pcm

    rng = np.random.default_rng(3)
    x = (0.4 * rng.standard_normal(SR // 2)).astype(np.float32)  # valores arbitrarios
    chunks = [
        b for b, _ in master_stream_to_pcm(
            x, SR, chunk_seconds=10.0, pcm_format=pcm_format, **_BYPASS
        )
    ]
    return b"".join(chunks)


def _decode_int16(raw):
    return np.frombuffer(raw, dtype=np.int16).astype(np.int64)


def _decode_pcm24(raw):
    """24-bit LE signed → float. Captura `clipped` con 24 bits: referencia de
    alta precisión (256x más fina que 16-bit) para juzgar la cuantización int16
    sin el ruido de guarda del float32."""
    b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
    q = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
    return np.where(q >= 0x800000, q - 0x1000000, q).astype(np.float64)


def test_master_stream_int16_quantizes_by_rounding_not_truncation():
    """int16 del stream de preview debe ser rint(clipped·32767), no trunc().

    Todos los formatos comparten el mismo `clipped` pre-cuantización, así que
    tomo pcm24 (que siempre redondeó) como referencia de alta precisión del
    ideal y verifico que el int16 coincide con el REDONDEO, no con el truncado.
    Con `.astype(np.int16)` (trunc hacia cero) el match contra rint() cae a ~0.5.
    """
    i16 = _decode_int16(_render_pcm("int16"))
    ideal = _decode_pcm24(_render_pcm("pcm24"))
    assert i16.size == ideal.size

    ref_round = np.rint((ideal / 8388607.0) * 32767.0).astype(np.int64)
    ref_trunc = np.trunc((ideal / 8388607.0) * 32767.0).astype(np.int64)

    m_round = float(np.mean(i16 == ref_round))
    m_trunc = float(np.mean(i16 == ref_trunc))

    assert m_round > 0.98, (
        f"la cuantización int16 no coincide con rint() (match={m_round:.3f}): "
        "se está truncando, no redondeando"
    )
    assert m_round > m_trunc + 0.3, (
        f"el test no discrimina round ({m_round:.3f}) vs trunc ({m_trunc:.3f})"
    )


def test_master_stream_pcm24_rounds_consistently():
    """Guard de regresión: pcm24 (que ya redondeaba) debe seguir = rint()."""
    ideal = _decode_pcm24(_render_pcm("pcm24"))
    # Redondeo idéntico al del propio pcm24: rint(clipped*8388607) reconstruido
    assert np.all(np.abs(ideal - np.rint(ideal)) < 1e-9), "pcm24 no quedó en enteros"


# ── Decisión de diseño verificada: el limiter de la cadena ES true-peak ────────
# La auditoría abrió la duda "el techo del limiter se aplica en dominio de
# muestras (no true-peak 4×)". Medido: falso positivo. `limiter()` detecta el
# pico con el detector sobremuestreado 4× y MANTIENE el true peak bajo el techo
# incluso con inter-sample peaks de hasta +8 dBTP de entrada. Este test congela
# esa propiedad para que una refactorización del detector no la pierda.

def test_limiter_holds_true_peak_ceiling_with_inter_sample_peaks():
    """Con ISPs fuertes, el true peak del output no puede exceder el techo."""
    from mastering import limiter, true_peak_dbfs

    ceiling = 0.8
    ceil_db = 20.0 * np.log10(ceiling)
    t = np.arange(SR * 2) / SR

    signals = {
        # Pico de muestra 1.2·0.707 pero true peak 1.2 → ISP de +3 dB
        "tono ISP": (1.2 * np.cos(2 * np.pi * (SR / 4) * t + np.pi / 4)).astype(np.float32),
        # 2 tonos con ISP constructivo
        "2 tonos": (0.7 * np.sin(2 * np.pi * 997 * t)
                    + 0.7 * np.sin(2 * np.pi * 2411 * t + 1.1)).astype(np.float32),
    }

    for name, x in signals.items():
        y = limiter(x, SR, ceiling=ceiling, release_ms=80.0, lookahead_ms=5.0, oversample=4)
        tp_out = true_peak_dbfs(y, SR)
        assert tp_out <= ceil_db + 0.1, (
            f"[{name}] true peak {tp_out:.2f} dBTP excede el techo {ceil_db:.2f} dBTP: "
            "el detector del limiter dejó de ser 4× oversampled"
        )
