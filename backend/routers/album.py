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
import os
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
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

# FIX (ítem pendiente #2): registro en memoria de los renders del álbum para
# el endpoint de descarga. {render_id: path} — sólo paths que ESTE proceso
# creó (render_album_track); el cliente nunca manda paths. FIFO con tope.
import threading as _threading

_RENDER_REGISTRY: dict = {}
_RENDER_REGISTRY_LOCK = _threading.Lock()
_RENDER_REGISTRY_MAX = 256


def _register_render(render_id: str, path: str) -> None:
    with _RENDER_REGISTRY_LOCK:
        while len(_RENDER_REGISTRY) >= _RENDER_REGISTRY_MAX:
            _RENDER_REGISTRY.pop(next(iter(_RENDER_REGISTRY)))
        _RENDER_REGISTRY[render_id] = path


def get_render_path(render_id: str) -> Optional[str]:
    """Path del render de álbum si existe y el archivo sigue en disco."""
    with _RENDER_REGISTRY_LOCK:
        p = _RENDER_REGISTRY.get(str(render_id))
    if p and os.path.isfile(p):
        return p
    return None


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
            result = await run_in_threadpool(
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

        # FIX (ítem pendiente #2): registrar los renders para el endpoint de
        # descarga (el cliente sólo ve render_id + download_url, nunca paths).
        if result.get("applied"):
            for r in result.get("render", {}).get("tracks", []):
                r["download_url"] = f"/album/download/{r.get('render_id', '')}"
                _register_render(str(r.get("render_id", "")), str(r.get("output_path", "")))

        return result

    @router.get("/album/download/{render_id}", tags=["Álbum"])
    async def album_download(
        render_id: str,
        current_user: dict = Depends(current_user_dependency),
    ):
        """Descarga un render de álbum por su render_id (registro en memoria).

        El id sólo existe si ESTE proceso creó el archivo (apply=true) — no
        hay forma de pedir paths arbitrarios del servidor.
        """
        path = get_render_path(render_id)
        if path is None:
            raise HTTPException(404, "Render de álbum no encontrado (¿reinició el servidor o expiró el registro?)")
        return FileResponse(
            path,
            media_type="audio/wav",
            filename=os.path.basename(path),
        )

    return router
