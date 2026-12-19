"""Router del Modo Álbum/EP — consistencia de loudness entre pistas.

Recomendación LANDR-gap #3. Endpoint:

    POST /album/consistency
    {"library_ids": ["id1", "id2", ...], "apply": false,
     "ceiling_dbtp": -1.0, "max_trim_db": 12.0, "anchor_policy": "median"}

Resuelve las pistas contra la librería del usuario (nunca paths arbitrarios
del filesystem) y devuelve el plan completo; con apply=true además escribe
las versiones niveladas en PROCESSED_DIR. Síncrono y acotado a
MAX_TRACKS_PER_REQUEST pistas (la medición con aggregate_metrics es rápida).
"""
from __future__ import annotations

import logging
from typing import List

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

try:
    from ..album_consistency import (
        DEFAULT_CEILING_DBTP,
        DEFAULT_MAX_TRIM_DB,
        MAX_TRACKS_PER_REQUEST,
        album_consistency,
    )
except ImportError:  # pragma: no cover - importación directa
    from album_consistency import (
        DEFAULT_CEILING_DBTP,
        DEFAULT_MAX_TRIM_DB,
        MAX_TRACKS_PER_REQUEST,
        album_consistency,
    )

logger = logging.getLogger(__name__)


class AlbumConsistencyRequest(BaseModel):
    library_ids: List[str] = Field(..., min_length=1,
                                   description="IDs de pistas en la librería del usuario")
    apply: bool = Field(False, description="Escribir también las versiones niveladas")
    ceiling_dbtp: float = Field(DEFAULT_CEILING_DBTP, ge=-6.0, le=-0.1)
    max_trim_db: float = Field(DEFAULT_MAX_TRIM_DB, ge=0.0, le=24.0)
    anchor_policy: str = Field("median", pattern="^(median|loudest|quietest)$")


def create_album_router(*, library_module, library_dir: str,
                        processed_dir: str, current_user_dependency) -> APIRouter:
    router = APIRouter()

    @router.post("/album/consistency", tags=["Álbum"])
    async def album_consistency_endpoint(
        payload: AlbumConsistencyRequest,
        current_user: dict = Depends(current_user_dependency),
    ):
        ids = payload.library_ids
        if len(ids) > MAX_TRACKS_PER_REQUEST:
            raise HTTPException(400, f"Máximo {MAX_TRACKS_PER_REQUEST} pistas por request")
        # Deduplicar preservando orden (la misma pista dos veces no debe
        # mover la mediana ni duplicar renders).
        seen = set()
        unique_ids = [i for i in ids if not (i in seen or seen.add(i))]

        paths = []
        for lib_id in unique_ids:
            p = library_module.get_path(library_dir, lib_id)
            if p is None:
                raise HTTPException(
                    404, f"Pista {lib_id} no encontrada en la librería (¿se borró?)"
                )
            paths.append(p)

        logger.info("Álbum: %s mide %d pista(s) (apply=%s, policy=%s)",
                    current_user.get("email", "?"), len(paths),
                    payload.apply, payload.anchor_policy)
        try:
            # CPU-bound (librosa + LUFS) → threadpool para no bloquear el loop.
            from fastapi.concurrency import run_in_threadpool
            return await run_in_threadpool(
                album_consistency,
                paths,
                apply=payload.apply,
                output_dir=processed_dir if payload.apply else None,
                ceiling_dbtp=payload.ceiling_dbtp,
                max_trim_db=payload.max_trim_db,
                anchor_policy=payload.anchor_policy,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except Exception as exc:
            logger.exception("album/consistency falló")
            raise HTTPException(500, "Consistencia de álbum: operación no completada") from exc

    return router
