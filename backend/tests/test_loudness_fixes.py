"""Tests de regresión — medidores de loudness BS.1770 (HIGH H-B + H-E).

Bug: `short_term_loudness_stats` / `short_term_loudness_and_lra` medían el RMS
del MONO (`audio.mean(axis=0)`) en dB y armaban el LRA con un gate de media-en-dB:
- no era LUFS (sin K-weighting),
- el mono-sum CANCELABA material en antifase (L=-R → silencio),
- el LRA no era el de EBU R128 ni coincidía con `measure_lra` (el docstring
  afirmaba "bit-idéntico a llamar ambas funciones por separado": falso).
`reference_library` medía LUFS sobre el mono-sum con fallback `rms−0.691`.

Ahora: K-weighting BS.1770 real (filter_k_weighting + suma de potencias por
canal) y LRA por EBU Tech 3342 vía `measure_lra` (unificado).

Correr:
    cd backend && .venv/bin/python -m pytest tests/test_loudness_fixes.py -v
"""
import numpy as np

from mastering import (
    measure_lra,
    measure_short_term_lufs,
    short_term_loudness_and_lra,
    short_term_loudness_stats,
)

SR = 48000


def _stereo(freq=1000.0, seconds=5.0, amp=0.3, anti_phase=False):
    t = np.arange(int(SR * seconds)) / SR
    s = (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)
    return np.stack([s, -s]) if anti_phase else np.stack([s, s])


def _dynamic(seconds=10.0):
    """Sección fuerte + sección suave → LRA > 0 (para discriminar métodos de LRA)."""
    n = int(SR * seconds)
    t = np.arange(n) / SR
    s = 0.4 * np.sin(2 * np.pi * 1000 * t)
    env = np.where(t < seconds / 2, 1.0, 0.05).astype(np.float32)  # loud | quiet
    s = (s * env).astype(np.float32)
    return np.stack([s, s])


def test_short_term_loudness_stats_anti_phase_stereo_is_not_silence():
    """L=-R (antifase): el mono-sum daba 0 → silencio. BS.1770 suma potencias
    por canal, así que debe medir el nivel real, no -70."""
    x = _stereo(1000, anti_phase=True)
    stats = short_term_loudness_stats(x, SR)
    assert stats["max"] > -50.0, (
        f"antifase dio {stats['max']} LUFS: el mono-sum cancela el estéreo "
        "(debe usar la suma de potencias por canal de BS.1770)"
    )


def test_short_term_loudness_stats_is_k_weighted():
    """El short-term debe ser LUFS K-weighted (coincidir con measure_short_term_lufs),
    no RMS plano de mono. A 50 Hz el K-weighting atenúa → el RMS plano diverge."""
    x = _stereo(50, amp=0.5)
    stats = short_term_loudness_stats(x, SR, block_s=3.0, hop_s=0.1)
    expected = measure_short_term_lufs(x, SR, hop_s=0.1)  # K-weighted canónico
    assert abs(stats["max"] - expected) < 0.5, (
        f"short-term {stats['max']} ≠ K-weighted {expected}: no está K-ponderado"
    )


def test_short_term_loudness_and_lra_lra_comes_from_measure_lra():
    """El LRA debe venir de `measure_lra` (EBU Tech 3342 via pyloudnorm).

    Señal dinámica (loud|quiet) → LRA > 0 y el método importa: el LRA inline
    viejo (RMS-dB, gate de media) no coincidía con el EBU R128.
    """
    x = _dynamic()
    st, lra = short_term_loudness_and_lra(x, SR)
    assert abs(lra - measure_lra(x, SR)) < 0.01, (
        f"LRA {lra} ≠ measure_lra {measure_lra(x, SR)}: no está unificado a EBU R128"
    )
    assert lra > 0.5, f"en señal dinámica el LRA debía ser > 0 (dio {lra})"


def test_short_term_loudness_and_lra_matches_stats_dict():
    """El docstring promete bit-idéntico a llamar ambas funciones por separado."""
    x = _stereo(1000)
    st, _ = short_term_loudness_and_lra(x, SR)
    assert st == short_term_loudness_stats(x, SR), (
        "short_term_loudness_and_lra no coincide con short_term_loudness_stats"
    )


def test_reference_library_lufs_is_not_mono_sum(tmp_path):
    """`reference_library` debe medir LUFS sobre todos los canales, no el mono-sum.

    Con estéreo en antifase el mono-sum es silencio → -70; BS.1770 debe medir la
    potencia real por canal.
    """
    import soundfile as sf

    from reference_library import _analyze_file

    x = _stereo(1000, seconds=3.0, anti_phase=True)  # (2, N)
    path = tmp_path / "anti.wav"
    sf.write(path, x.T, SR)  # soundfile espera (N, ch)
    res = _analyze_file(str(path))
    assert res is not None
    assert res["lufs"] > -50.0, (
        f"reference_library midió {res['lufs']} LUFS sobre antifase: "
        "está usando el mono-sum (que cancela) en vez de la potencia por canal"
    )
