"""Router del chequeo de entrega (recomendación LANDR-gap #5).

    POST /delivery/check
    {"lufs": -9.5, "true_peak_db": -0.8, "platform": "spotify"}

Responde, por cada plataforma de streaming (usa el mismo
PLATFORM_LOUDNESS_TARGETS del resto del backend):
  - turn_down_db: cuánto BAJA el volumen el normalizador de la plataforma
    (target − tu LUFS, si estás por encima del target).
  - effective_lufs: el loudness con el que el oyente realmente lo escucha.
  - true_peak_safe: el true-peak queda bajo el techo de la plataforma tras
    la normalización (si te bajan el volumen, sobra margen; si te SUBEN,
    puede clipear en los conversores).
  - summary: texto listo para UI.

Sin audio (usa las métricas ya medidas del master) — barato y síncrono.
"""
from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

try:
    from .mastering import PLATFORM_LOUDNESS_TARGETS
except ImportError:  # pragma: no cover - importación directa
    from mastering import PLATFORM_LOUDNESS_TARGETS

logger = logging.getLogger(__name__)


class DeliveryCheckRequest(BaseModel):
    lufs: float = Field(..., ge=-70.0, le=0.0, description="LUFS integrado del master")
    true_peak_db: float = Field(..., ge=-70.0, le=6.0, description="True peak del master (dBFS)")
    lra: Optional[float] = Field(None, ge=0.0, le=40.0, description="Loudness Range (opcional)")
    # Platform específica: si se pide, además de la tabla completa se
    # resalta esa (el FE la usa para el banner).
    platform: Optional[str] = None


def _platform_report(name: str, target: dict, lufs: float, true_peak_db: float) -> dict:
    """Normalización de streaming simulada para una plataforma.

    Los normalizadores de las plataformas bajan el volumen cuando el master
    está POR ENCIMA del target (Spotify/YT: −14 LUFS); por debajo
    generalmente NO suben (Spotify sube hasta +6 LU máx en some clients,
    pero conservative: reportamos el caso sin boost como base y el
    post-boost como advertencia si aplica).
    """
    gain_db = min(0.0, float(target["lufs"]) - lufs)  # turn-down; nunca boost
    effective_lufs = lufs + gain_db
    tp_after = true_peak_db + gain_db
    tp_ceiling = float(target["true_peak_db"])
    # Si el master está por debajo del target, algunos clientes (Spotify
    # mobile "loudness normalization" con positive gain habilitado) SUBEN
    # hasta ~el target (máx +6 LU en Spotify) → el TP puede acercarse al techo.
    boost_cap_db = min(6.0, max(0.0, float(target["lufs"]) - lufs))
    tp_after_boost = true_peak_db + boost_cap_db
    return {
        "platform": name,
        "target_lufs": float(target["lufs"]),
        "true_peak_ceiling_db": tp_ceiling,
        "turn_down_db": round(gain_db, 2),
        "effective_lufs": round(effective_lufs, 2),
        "true_peak_after_db": round(tp_after, 2),
        "true_peak_safe": bool(tp_after <= tp_ceiling + 0.05),
        "true_peak_safe_if_boosted": bool(tp_after_boost <= tp_ceiling + 0.05),
        "summary": (
            f"{'Sin cambios de volumen' if abs(gain_db) < 0.05 else f'Tu master se baja {abs(gain_db):.1f} dB'}"
            f" → suena a {effective_lufs:.1f} LUFS"
            + (f" (el true-peak queda en {tp_after:.1f} dBFS ✓)" if tp_after <= tp_ceiling + 0.05
               else f" (⚠ true-peak {tp_after:.1f} dBFS sobre el techo {tp_ceiling:.1f})")
        ),
    }


def create_delivery_router(*, current_user_dependency) -> APIRouter:
    router = APIRouter()

    @router.post("/delivery/check", tags=["Entrega"])
    async def delivery_check(
        payload: DeliveryCheckRequest,
        current_user: dict = Depends(current_user_dependency),
    ):
        """Chequeo de entrega por plataforma (recomendación LANDR-gap #5).

        El diagnóstico que hace LANDR al entregar: 'tu master está a X LUFS;
        Spotify lo normaliza a −14 y pierdes/ganas Y dB de impacto'. Usa el
        mismo PLATFORM_LOUDNESS_TARGETS que el resto del backend, así el
        target de la UI y este chequeo nunca divergen.
        """
        report = {
            p: _platform_report(p, t, payload.lufs, payload.true_peak_db)
            for p, t in PLATFORM_LOUDNESS_TARGETS.items()
        }
        chosen = None
        if payload.platform:
            key = str(payload.platform).lower().strip()
            if key not in report:
                raise HTTPException(400, f"Plataforma '{key}' desconocida (usá una de {list(report)})")
            chosen = report[key]
        logger.info("delivery/check: %s (LUFS %.1f, TP %.1f) — elegida: %s",
                    current_user.get("email", "?"), payload.lufs, payload.true_peak_db,
                    payload.platform or "tabla completa")
        return {
            "master": {
                "lufs": payload.lufs,
                "true_peak_db": payload.true_peak_db,
                "lra": payload.lra,
            },
            "platforms": report,
            "highlighted": chosen,
        }

    return router
