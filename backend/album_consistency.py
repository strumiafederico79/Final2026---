"""
album_consistency.py — Modo Álbum/EP: consistencia de loudness entre pistas.

Recomendación LANDR-gap #3: LANDR masteriza álbumes con loudness/timbre
consistentes; LGMDM era pista-por-pista y el oyente subía/bajaba el volumen
en cada cambio de tema. Se resuelve con el criterio clásico de estudio:

  1. Medir LUFS integrado + true peak de cada pista (aggregate_metrics —
     el mismo motor del resto del backend).
  2. Elegir ANCLA (default: la pista de LUFS MEDIANO — "median": no arrastra
     el álbum hacia el tema más aplastado ni hacia el más quieto; políticas
     alternativas: "loudest" / "quietest").
  3. Trim por pista = ancla − LUFS_i, clamped a ±MAX_TRIM_DB (subir más que
     eso ya no es "consistencia", es decisión artística por pista).
  4. Proyección de true peak post-trim: si tp_i + trim > techo, la pista se
     marca needs_limiter y (con apply=True) se re-limita al techo con el
     limiter true-peak 4× canónico del backend.

NO toca EQ/timbre (decisión artística por pista) — sólo nivel. Módulo puro
sin dependencias de FastAPI (importable desde jobs, scripts y tests, igual
que stem_analysis).
"""
from __future__ import annotations

import logging
import os
import uuid
from typing import Dict, List, Optional

import numpy as np

try:
    from .mastering_metrics import aggregate_metrics
except ImportError:  # pragma: no cover - importación directa (tests/scripts)
    from mastering_metrics import aggregate_metrics

logger = logging.getLogger(__name__)

# Techo de seguridad por defecto para el re-limit (−1 dBTP, estándar de
# entrega de álbum: deja margen para lossy encoders y replicas).
DEFAULT_CEILING_DBTP = -1.0
# Trim máximo por pista: más que esto es una decisión artística, no
# "consistencia" — el reporte lo deja visible en `clamped`.
DEFAULT_MAX_TRIM_DB = 12.0
# Cota del endpoint: medir 12 pistas síncronas es rápido (< ~15 s); más que
# eso merece un job async.
MAX_TRACKS_PER_REQUEST = 12


def measure_track(path: str) -> Dict[str, float]:
    """Mide una pista del disco: LUFS integrado, true peak, crest, correlación.

    Devuelve además duración y nombre para el reporte.
    """
    import librosa

    audio, sr = librosa.load(path, sr=None, mono=False)
    if audio.ndim == 1:
        audio = audio[np.newaxis, :]
    metrics = aggregate_metrics(audio, sr)  # uncached: buffers distintos por pista
    return {
        "name": os.path.splitext(os.path.basename(path))[0],
        "path": path,
        "duration_sec": round(float(audio.shape[-1] / sr), 2),
        "sr": int(sr),
        **metrics,
    }


def select_anchor(tracks: List[Dict], policy: str = "median") -> int:
    """Índice de la pista ancla según la política.

    median (default): la pista de LUFS mediano — álbum que converge sin
    arrastrarse al extremo. loudest/quietest: casos de uso explícitos
    (p. ej. el single ya aprobado como referencia de nivel).
    """
    lufs_values = [float(t.get("lufs_integrated", -70.0)) for t in tracks]
    if policy == "loudest":
        return int(np.argmax(lufs_values))
    if policy == "quietest":
        return int(np.argmin(lufs_values))
    # median: devuelve el índice de la pista cuyo LUFS es el más cercano a la
    # mediana (empates → el primero).
    med = float(np.median(lufs_values))
    return int(np.argmin(np.abs(np.asarray(lufs_values) - med)))


def plan_album(tracks: List[Dict],
               ceiling_dbtp: float = DEFAULT_CEILING_DBTP,
               max_trim_db: float = DEFAULT_MAX_TRIM_DB,
               anchor_policy: str = "median") -> Dict:
    """Arma el plan de trims del álbum a partir de las métricas por pista.

    No toca audio — es la parte pura/determinística (testearla es barato).
    """
    if not tracks:
        raise ValueError("plan_album: lista de pistas vacía")

    anchor_idx = select_anchor(tracks, anchor_policy)
    anchor_lufs = float(tracks[anchor_idx]["lufs_integrated"])

    plan_tracks = []
    spreads_before, spreads_after = [], []
    for t in tracks:
        lufs = float(t["lufs_integrated"])
        tp = float(t["true_peak_dbfs"])
        raw_trim = anchor_lufs - lufs
        trim = float(np.clip(raw_trim, -max_trim_db, max_trim_db))
        clamped = abs(raw_trim) > max_trim_db + 1e-9
        post_tp = tp + trim
        needs_limiter = post_tp > ceiling_dbtp
        spreads_before.append(lufs)
        spreads_after.append(lufs + trim)
        plan_tracks.append({
            "name": t["name"],
            "duration_sec": t.get("duration_sec"),
            "lufs": round(lufs, 2),
            "true_peak_dbfs": round(tp, 2),
            "trim_db": round(trim, 2),
            "clamped": bool(clamped),
            "projected_post_trim_lufs": round(lufs + trim, 2),
            "projected_post_trim_true_peak_dbfs": round(post_tp, 2),
            "needs_limiter": bool(needs_limiter),
        })

    return {
        "anchor_index": anchor_idx,
        "anchor_name": tracks[anchor_idx]["name"],
        "anchor_policy": anchor_policy,
        "anchor_lufs": round(anchor_lufs, 2),
        "ceiling_dbtp": ceiling_dbtp,
        "max_trim_db": max_trim_db,
        # Spread = max−min de LUFS: el número que el oído percibe como
        # "saltos de volumen entre temas". Antes vs después del plan.
        "lufs_spread_before_db": round(float(np.max(spreads_before) - np.min(spreads_before)), 2),
        "lufs_spread_after_db": round(float(np.max(spreads_after) - np.min(spreads_after)), 2),
        "n_tracks": len(tracks),
        "tracks": plan_tracks,
    }


def render_album_track(path: str, trim_db: float, needs_limiter: bool,
                       output_dir: str, ceiling_dbtp: float = DEFAULT_CEILING_DBTP) -> Dict:
    """Aplica el trim de una pista (+ re-limit si proyecta pasar el techo).

    Escribe WAV float (el dithering/formato de entrega lo decide el flujo de
    descarga del álbum) y devuelve la ruta + métricas reales post-proceso.
    FIX (ítem pendiente #2): incluye render_id para el endpoint de descarga
    del router (registro en memoria — los paths nunca salen al cliente como
    interface de descarga).
    """
    import librosa
    import soundfile as sf
    try:
        from .mastering import limiter, measure_lufs_integrated, true_peak_dbfs
    except ImportError:  # pragma: no cover
        from mastering import limiter, measure_lufs_integrated, true_peak_dbfs

    audio, sr = librosa.load(path, sr=None, mono=False)
    if audio.ndim == 1:
        audio = audio[np.newaxis, :]

    out = audio * (10.0 ** (trim_db / 20.0))
    if needs_limiter:
        ceiling_lin = float(10.0 ** (ceiling_dbtp / 20.0))
        out = limiter(out, sr, ceiling=ceiling_lin, release_ms=80.0,
                      lookahead_ms=5.0, attack_ms=1.0, oversample=4)

    os.makedirs(output_dir, exist_ok=True)
    base = os.path.splitext(os.path.basename(path))[0]
    render_id = uuid.uuid4().hex[:12]
    out_path = os.path.join(output_dir, f"{base}_album_{render_id}.wav")
    sf.write(out_path, out.T if out.ndim == 2 else out, sr, subtype="FLOAT")

    return {
        "render_id": render_id,
        "name": base,
        "output_path": out_path,
        "lufs_after": round(float(measure_lufs_integrated(out, sr)), 2),
        "true_peak_after_dbfs": round(float(true_peak_dbfs(out, sr)), 2),
        "limited": bool(needs_limiter),
    }


def album_consistency(paths: List[str],
                      apply: bool = False,
                      output_dir: Optional[str] = None,
                      ceiling_dbtp: float = DEFAULT_CEILING_DBTP,
                      max_trim_db: float = DEFAULT_MAX_TRIM_DB,
                      anchor_policy: str = "median") -> Dict:
    """Punto de entrada único: medir → plan → (opcional) render.

    apply=True escribe las versiones con trim aplicado en output_dir y
    devuelve las métricas REALES post-proceso (no las proyectadas).
    """
    if not paths:
        raise ValueError("album_consistency: se requiere al menos una pista")
    if len(paths) > MAX_TRACKS_PER_REQUEST:
        raise ValueError(
            f"album_consistency: máximo {MAX_TRACKS_PER_REQUEST} pistas por "
            "request (más merece un job async)"
        )

    tracks = [measure_track(p) for p in paths]
    plan = plan_album(tracks, ceiling_dbtp=ceiling_dbtp,
                      max_trim_db=max_trim_db, anchor_policy=anchor_policy)

    result = {"applied": False, "plan": plan}
    if apply:
        if not output_dir:
            raise ValueError("apply=True requiere output_dir")
        rendered = []
        for t, p in zip(plan["tracks"], paths):
            rendered.append(render_album_track(
                p, t["trim_db"], t["needs_limiter"], output_dir,
                ceiling_dbtp=ceiling_dbtp,
            ))
        result["applied"] = True
        # Spread real tras el render (los trims clampados dejan spread > 0).
        lufs_after = [r["lufs_after"] for r in rendered]
        result["render"] = {
            "tracks": rendered,
            "lufs_spread_after_db": round(float(np.max(lufs_after) - np.min(lufs_after)), 2),
        }
    return result


__all__ = [
    "album_consistency",
    "plan_album",
    "measure_track",
    "render_album_track",
    "select_anchor",
    "DEFAULT_CEILING_DBTP",
    "DEFAULT_MAX_TRIM_DB",
    "MAX_TRACKS_PER_REQUEST",
]
