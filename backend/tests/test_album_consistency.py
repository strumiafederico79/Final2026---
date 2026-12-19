"""Tests del Modo Álbum/EP (recomendación LANDR-gap #3).

Invariantes:
- El plan converge: tras los trims, el spread de LUFS queda ~0 (salvo
  clampados, que se reportan).
- El ancla 'median' no arrastra el álbum a los extremos.
- La proyección de true-peak marca needs_limiter exactamente cuando
  corresponde.
- Con apply=True: los archivos salen con LUFS matcheado (±0.3 LU) y
  true-peak ≤ techo (el re-limit respeta el techo — misma garantía del
  golden set).
"""
import numpy as np
import pytest
import soundfile as sf

from album_consistency import (
    DEFAULT_CEILING_DBTP,
    MAX_TRACKS_PER_REQUEST,
    album_consistency,
    plan_album,
    select_anchor,
)
from mastering import true_peak_dbfs

SR = 44100


def _write_track(path, lufs_target_db: float, seconds: float = 4.0,
                 hot_peak: bool = False) -> None:
    """Pista sintética con LUFS integrado aproximado al pedido.

    rms ≈ 10^(lufs/20) (para ruido blanco, LUFS ≈ rms dB − ~0.7 dB; el test
    usa TOLERANCIAS, no igualdad exacta).
    """
    rng = np.random.default_rng(int(abs(lufs_target_db * 100)) + 7)
    n = int(seconds * SR)
    sig = rng.standard_normal(n) * (10.0 ** ((lufs_target_db + 0.7) / 20.0))
    if hot_peak:
        sig[int(0.5 * SR)] = 0.99  # pico caliente post-trim
    stereo = np.stack([sig, sig]).astype(np.float32)
    sf.write(path, stereo.T, SR)


@pytest.fixture()
def album_dir(tmp_path):
    """Álbum sintético de 3 pistas: quieto (con pico caliente) / medio / aplastado."""
    paths = []
    # La pista QUIETA lleva el pico caliente: su trim es POSITIVO (sube hacia
    # el ancla) y el TP proyectado cruza el techo → caso needs_limiter real.
    for i, lufs in enumerate((-19.0, -14.0, -8.0)):
        p = tmp_path / f"track_{i}.wav"
        _write_track(str(p), lufs, hot_peak=(i == 0))
        paths.append(str(p))
    return paths


def test_plan_converges_lufs_spread(album_dir):
    result = album_consistency(album_dir, apply=False)
    plan = result["plan"]
    # El spread antes es ~11 LU (de −19 a −8); tras el plan, ~0.
    assert plan["lufs_spread_before_db"] > 9.0
    assert plan["lufs_spread_after_db"] < 0.05, (
        f"spread tras el plan: {plan['lufs_spread_after_db']} LU (debe converger al ancla)"
    )
    # Ningún trim puede superar el clamp.
    for t in plan["tracks"]:
        assert abs(t["trim_db"]) <= plan["max_trim_db"] + 1e-9


def test_anchor_median_is_the_middle_track(album_dir):
    tracks_lufs = [-19.0, -14.0, -8.0]
    idx = select_anchor(
        [{"lufs_integrated": v} for v in tracks_lufs], "median"
    )
    assert tracks_lufs[idx] == -14.0, "median no elige la pista del medio"
    assert select_anchor([{"lufs_integrated": v} for v in tracks_lufs], "loudest") == 2
    assert select_anchor([{"lufs_integrated": v} for v in tracks_lufs], "quietest") == 0


def test_needs_limiter_flag_and_ceiling(album_dir):
    result = album_consistency(
        album_dir, apply=False, ceiling_dbtp=DEFAULT_CEILING_DBTP
    )
    for t in result["plan"]["tracks"]:
        expected = t["projected_post_trim_true_peak_dbfs"] > DEFAULT_CEILING_DBTP
        assert t["needs_limiter"] == expected, (
            f"{t['name']}: needs_limiter={t['needs_limiter']} pero TP proyectado "
            f"{t['projected_post_trim_true_peak_dbfs']} vs techo {DEFAULT_CEILING_DBTP}"
        )


def test_apply_renders_matched_lufs_and_ceiling(album_dir, tmp_path):
    out_dir = str(tmp_path / "out")
    result = album_consistency(album_dir, apply=True, output_dir=out_dir)
    assert result["applied"]
    anchor_lufs = result["plan"]["anchor_lufs"]
    assert len(result["render"]["tracks"]) == 3
    for r in result["render"]["tracks"]:
        assert r["output_path"].endswith(".wav")
        # LUFS real post-render matchea el ancla ± 0.5 LU (ruido blanco:
        # la medición integrada del material sintético tiene su propia
        # varianza pequeña).
        assert abs(r["lufs_after"] - anchor_lufs) < 0.5, (
            f"{r['name']}: LUFS {r['lufs_after']} vs ancla {anchor_lufs}"
        )
        # True peak ≤ techo (+tolerancia del oversampling).
        assert r["true_peak_after_dbfs"] <= DEFAULT_CEILING_DBTP + 0.2, (
            f"{r['name']}: TP post-render {r['true_peak_after_dbfs']} > techo"
        )


def test_apply_hot_track_gets_limited(album_dir, tmp_path):
    """La pista quieta (−19 LUFS, pico caliente ~0 dBFS) sube ~+5 dB de trim:
    su TP proyectado cruza el techo → el limiter debe activarse y el TP del
    archivo final quedar bajo el techo."""
    out_dir = str(tmp_path / "out2")
    result = album_consistency(album_dir, apply=True, output_dir=out_dir)
    quiet = result["plan"]["tracks"][0]
    assert quiet["trim_db"] > 0, "la pista más quieta respecto al ancla sube"
    assert quiet["needs_limiter"], "TP proyectado sobre el techo → needs_limiter"
    rendered = result["render"]["tracks"][0]
    assert rendered["limited"], "el render de la pista quieta debe pasar por el limiter"
    audio, sr = sf.read(rendered["output_path"], dtype="float32", always_2d=False)
    audio = audio if audio.ndim == 2 else audio[np.newaxis, :]
    tp = true_peak_dbfs(audio, sr)
    assert tp <= DEFAULT_CEILING_DBTP + 0.2, f"TP del archivo limitado: {tp:.2f} dBFS"


def test_empty_and_overcap_rejected(album_dir):
    with pytest.raises(ValueError):
        album_consistency([])
    many = album_dir * (MAX_TRACKS_PER_REQUEST // len(album_dir) + 1)
    with pytest.raises(ValueError):
        album_consistency(many[:MAX_TRACKS_PER_REQUEST + 1])
