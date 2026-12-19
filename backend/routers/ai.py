from __future__ import annotations

import asyncio
import os
import re
import time
import uuid
from typing import Optional

import librosa
import numpy as np
from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, Field

try:
    from .. import ai_assistant
    from ..mastering import PLATFORM_LOUDNESS_TARGETS, analyze_audio, mix_advice
except ImportError:
    import ai_assistant
    from mastering import PLATFORM_LOUDNESS_TARGETS, analyze_audio, mix_advice


_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _safe_filename(name: str | None, fallback_prefix: str = "file") -> str:
    """Sanitiza un nombre de archivo para uso decorativo en paths internos.

    - Toma solo el basename (descarta separadores de directorio).
    - Reemplaza cualquier caracter fuera de [A-Za-z0-9._-] por '_'.
    - Limita la longitud para evitar nombres absurdamente largos.
    - Si el resultado queda vacío, genera un nombre basado en uuid.
    """
    if not name:
        return f"{fallback_prefix}_{uuid.uuid4().hex[:12]}"
    base = os.path.basename(name).strip()
    base = base.replace(" ", "_")
    base = _SAFE_FILENAME_RE.sub("_", base)
    base = base.strip("._-")
    if not base:
        return f"{fallback_prefix}_{uuid.uuid4().hex[:12]}"
    if len(base) > 96:
        stem, dot, ext = base.rpartition(".")
        if dot and 0 < len(ext) <= 8:
            base = stem[: 96 - len(ext) - 1].rstrip("._-") + "." + ext
        else:
            base = base[:96]
    return base


class AiChatMessage(BaseModel):
    role: str
    content: str


class AiFeedbackRequest(BaseModel):
    """FIX (bug de producción): modelo a nivel de módulo — los modelos
    Pydantic anidados en funciones crean ForwardRefs que rompen
    /openapi.json. Ver create_ai_router."""
    action: str = Field(..., description="accepted | remastered | regenerated")
    analysis_features: Optional[dict] = None
    applied_params: Optional[dict] = None
    source: str = "assistant"


class AiChatRequest(BaseModel):
    message: str
    history: list[AiChatMessage] = Field(default_factory=list)
    analysis: dict | None = None
    preset: str | None = None
    platform: str | None = None
    # BUGFIX (ai-current-state): el frontend mandaba el snapshot de la cadena
    # pero este modelo NO lo declaraba (pydantic lo descartaba) — el modelo y el
    # fallback resolvían ediciones relativas ("bajale un poco el threshold") a
    # ciegas. Ahora viaja y entra al contexto.
    params: dict | None = None


def _fix_ai_decision_params(decision: dict) -> dict:
    """Normaliza parámetros en formato legacy lineal a los nombres esperados por
    process_audio(). Implementación canónica en ai_assistant.fix_ai_decision_params
    (antes había tres copias de esta función: acá, en app.py y en ai.py)."""
    return ai_assistant.fix_ai_decision_params(decision)


def create_ai_router(*, upload_dir: str, read_and_validate, resolve_input_source, validate_audio_file, jobs, logger, run_mastering_job, current_user_dependency, limiter) -> APIRouter:
    router = APIRouter()

    # FIX (bug de producción hallado al verificar /openapi.json): el modelo
    # Pydantic de feedback definido DENTRO de la función creaba un ForwardRef
    # que FastAPI no puede resolver al armar el schema OpenAPI → /openapi.json
    # y /docs devolvían 500. Los modelos de request viven a nivel de módulo
    # (ver AiFeedbackRequest abajo del todo), igual que AiChatRequest.
    try:
        from ..feedback_store import VALID_ACTIONS, feedback_stats, record_feedback
    except ImportError:
        from feedback_store import VALID_ACTIONS, feedback_stats, record_feedback

    @router.get("/ai/status", tags=["Asistente IA"])
    async def ai_status():
        available = ai_assistant.is_available()
        # BUGFIX (status honesto): `reason` también viaja cuando el asistente
        # está "available" pero degradado (Gemini rechazó la clave: responde la
        # heurística local). Antes el frontend decía "Listo para ayudarte" con
        # cada llamada cayendo silenciosa al fallback.
        degraded = ai_assistant.is_degraded()
        return {
            "available": available,
            "degraded": degraded,
            "model": ai_assistant.AI_MODEL if available else None,
            "reason": (ai_assistant.get_unavailable_reason() if (degraded or not available) else None),
        }

    @router.post("/ai/chat", tags=["Asistente IA"])
    @limiter.limit("15/minute")
    async def ai_chat(request: Request, req: AiChatRequest, current_user: dict = Depends(current_user_dependency)):
        if not req.message or not req.message.strip():
            raise HTTPException(400, "El mensaje no puede estar vacío.")
        try:
            result = await ai_assistant.chat(
                req.message,
                [(m.model_dump() if hasattr(m, "model_dump") else m.dict()) for m in req.history],
                req.analysis,
                req.preset,
                req.platform,
                getattr(req, "params", None),
            )
            return result
        except RuntimeError as exc:
            logger.exception("RuntimeError en /ai/chat: %s", exc)
            raise HTTPException(503, "Asistente de IA temporalmente no disponible") from exc
        except ValueError as exc:
            logger.exception("ValueError en /ai/chat: %s", exc)
            raise HTTPException(400, "Solicitud inválida") from exc
        except Exception as exc:
            logger.error(f"Error en /ai/chat: {exc}", exc_info=True)
            raise HTTPException(500, "Error interno del asistente de IA.") from exc

    @router.post("/ai/suggest", tags=["Asistente IA"])
    @limiter.limit("10/minute")
    async def ai_suggest(request: Request,
        current_user: dict = Depends(current_user_dependency),
        file: UploadFile | None = File(None),
        library_id: str | None = Form(None),
    ):
        if file is None and not library_id:
            raise HTTPException(400, "Falta el archivo: mandá 'file' o 'library_id'.")

        data, filename = await resolve_input_source(file, library_id)
        safe_name = _safe_filename(filename, fallback_prefix="aisuggest")
        tmp_path = os.path.join(upload_dir, f"aisuggest_{uuid.uuid4().hex}_{safe_name}")
        with open(tmp_path, "wb") as fh:
            fh.write(data)
        try:
            audio, sr = await asyncio.to_thread(librosa.load, tmp_path, sr=None, mono=False)
            if audio.ndim == 1:
                audio = audio[np.newaxis, :]
            analysis = await asyncio.to_thread(analyze_audio, audio, sr)
            analysis["mix_advice"] = mix_advice(analysis)
            platform_options = list(PLATFORM_LOUDNESS_TARGETS.keys())
            decision = await ai_assistant.decide_mastering(analysis, platform_options, audio, sr)
        except ValueError as exc:
            logger.exception("ValueError en /ai/suggest: %s", exc)
            raise HTTPException(400, "Solicitud inválida") from exc
        except Exception as exc:
            logger.error(f"Error en /ai/suggest: {exc}", exc_info=True)
            raise HTTPException(500, "No se pudo analizar el track para sugerir parámetros.") from exc
        finally:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)

        decision = _fix_ai_decision_params(decision)
        return {"ai_decision": decision, "analysis": analysis}

    @router.post("/ai/auto-master", tags=["Asistente IA"])
    @limiter.limit("5/minute")
    async def ai_auto_master(request: Request,
        background_tasks: BackgroundTasks,
        file: UploadFile = File(...),
        output_format: str = Form("wav", pattern="^(wav|flac|mp3)$"),
        output_bit_depth: int = Query(24, description="Bit depth de salida (WAV/FLAC): 16, 24 o 32 (float). Se aplica dither TPDF si baja de 32."),
        current_user: dict = Depends(current_user_dependency),
    ):
        validate_audio_file(file.filename)
        data = await read_and_validate(file)
        job_id = uuid.uuid4().hex
        safe_name = _safe_filename(file.filename, fallback_prefix=job_id)
        input_path = os.path.join(upload_dir, f"{job_id}_{safe_name}")
        with open(input_path, "wb") as fh:
            fh.write(data)

        try:
            audio, sr = await asyncio.to_thread(librosa.load, input_path, sr=None, mono=False)
            if audio.ndim == 1:
                audio = audio[np.newaxis, :]
            analysis = await asyncio.to_thread(analyze_audio, audio, sr)
            analysis["mix_advice"] = mix_advice(analysis)
            platform_options = list(PLATFORM_LOUDNESS_TARGETS.keys())
            decision = await ai_assistant.decide_mastering(analysis, platform_options, audio, sr)
        except ValueError as exc:
            if os.path.exists(input_path):
                os.remove(input_path)
            logger.exception("ValueError en /ai/auto-master: %s", exc)
            raise HTTPException(400, "Solicitud inválida") from exc
        except Exception as exc:
            if os.path.exists(input_path):
                os.remove(input_path)
            logger.error(f"Error en /ai/auto-master (análisis/decisión): {exc}", exc_info=True)
            raise HTTPException(500, "No se pudo analizar el track para el mastering automático.") from exc

        decision = _fix_ai_decision_params(decision)
        params = {k: v for k, v in decision.items() if k not in ("platform", "reasoning")}
        params["output_format"] = output_format
        params["output_bit_depth"] = output_bit_depth
        if decision.get("platform"):
            params["platform_target"] = decision["platform"]

        duration = None
        try:
            duration = librosa.get_duration(path=input_path)
        except Exception:
            duration = None

        job_params = {**params, "ai_decision": decision}
        if duration is not None:
            job_params["_input_duration_sec"] = duration

        jobs.create_job(job_id, {
            "status": "queued",
            "filename": file.filename,
            "created_at": time.time(),
            "params": job_params,
            "ai_decision": decision,
            "ai_analysis": analysis,
            "progress": 0,
            "stage": "En cola",
        })
        background_tasks.add_task(run_mastering_job, job_id, input_path, params)
        logger.info(f"Auto-mastering IA: job {job_id} -> parámetros calculados por IA, platform={decision.get('platform')}")
        return {
            "job_id": job_id,
            "status": "queued",
            "ai_decision": decision,
            "analysis": analysis,
            "poll_url": f"/job/{job_id}",
        }

    # FIX (recomendación LANDR-gap #4, fase 1 — datos): registro de feedback
    # del asistente. 'accepted' cuando el usuario descarga el master
    # propuesto tal cual, 'remastered'/'regenerated' cuando no. Este dataset
    # (features → params → veredicto) es la base del futuro ranker entrenado.
    # FIX (bug de producción hallado al verificar /openapi.json): el modelo
    # Pydantic definido DENTRO de la función creaba un ForwardRef que FastAPI
    # no puede resolver al armar el schema → /openapi.json y /docs daban 500.
    # AiFeedbackRequest vive a nivel de módulo (ver abajo), igual que
    # AiChatRequest.
    @router.post("/ai/feedback", tags=["Asistente IA"])
    async def ai_feedback(
        payload: AiFeedbackRequest,
        current_user: dict = Depends(current_user_dependency),
    ):
        ok = record_feedback(
            payload.action,
            analysis_features=payload.analysis_features,
            applied_params=payload.applied_params,
            user_email=str(current_user.get("email") or "") or None,
            source=payload.source,
        )
        return {"recorded": ok, "actions": VALID_ACTIONS, "stats": feedback_stats()}

    @router.get("/ai/feedback/stats", tags=["Asistente IA"])
    async def ai_feedback_stats(current_user: dict = Depends(current_user_dependency)):
        return feedback_stats()

    return router
