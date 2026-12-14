from __future__ import annotations

import inspect
import logging
import os
import threading
import time
import uuid
from typing import List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse

logger = logging.getLogger(__name__)


# FIX K10 (Opción B): registry en memoria para los jobs de pitch-correct async.
# El endpoint POST /pitch-correct genera un job_id, lo guarda acá con
# status="processing", y el job runner lo actualiza a "done"/"error" cuando
# termina. El endpoint GET /pitch-correct/{job_id} consulta este registry.
# Cleanup: los jobs se borran del registry (y su archivo de disco) cuando
# se descargan o cuando superan PITCH_JOB_TTL_SECONDS (1 hora).
PITCH_JOBS: dict = {}
PITCH_JOB_TTL_SECONDS = 3600  # 1 hora

# FIX M7: lock propio + barrido. Antes el dict se mutaba desde handlers async
# y el runner sin sincronización, y el TTL solo se evaluaba al consultar ESE
# job_id -> los jobs nunca consultados (y su pitch_out_*.wav) vivían siempre.
_PITCH_JOBS_LOCK = threading.RLock()


def _combine_references_weighted(ref_paths, weights, upload_dir) -> str:
    """Combina N referencias en un único WAV por promedio ponderado.

    Trunca a la menor duración; si las sample rates difieren, resamplea por
    interpolación lineal al sr de la primera. Normaliza si el pico supera
    0.99 para no clipear. Devuelve el path del WAV combinado (PCM_24).
    (Faltaba definirla: el endpoint /master/multi-reference la llamaba y
    siempre devolvía 500 NameError — test_k8_multi_reference lo cubre.)
    """
    import numpy as np
    import soundfile as sf

    os.makedirs(upload_dir, exist_ok=True)
    audios = []
    sr = None
    for p in ref_paths:
        data, s = sf.read(p, always_2d=True, dtype="float32")
        if sr is None:
            sr = s
        elif s != sr:
            n_new = int(round(len(data) * sr / s))
            x_old = np.linspace(0, 1, len(data))
            x_new = np.linspace(0, 1, n_new)
            data = np.column_stack([np.interp(x_new, x_old, data[:, ch]) for ch in range(data.shape[1])]).astype("float32")
        audios.append(data)
    if not audios:
        raise ValueError("no references to combine")
    n = min(len(a) for a in audios)
    w = np.asarray(weights[:len(audios)], dtype=float)
    if len(w) < len(audios) or float(w.sum()) <= 0:
        w = np.ones(len(audios), dtype=float)
    w = w / w.sum()
    mix = sum(float(wi) * a[:n] for wi, a in zip(w, audios))
    peak = float(np.max(np.abs(mix))) if mix.size else 0.0
    if peak > 0.99:
        mix = (mix * (0.99 / peak)).astype("float32")
    out = os.path.join(upload_dir, f"multiref_combined_{uuid.uuid4().hex}.wav")
    sf.write(out, mix, sr, subtype="PCM_24")
    return out


def _sweep_expired_pitch_jobs() -> None:
    """Quita del registry los jobs vencidos y borra sus archivos de disco.
    Se llama al crear jobs nuevos y al completar/transportar updates del
    runner, así el barrido no depende de que alguien consulte cada job."""
    now = time.time()
    expired_paths = []
    with _PITCH_JOBS_LOCK:
        for job_id, job in list(PITCH_JOBS.items()):
            if now - float(job.get("created", 0) or 0) > PITCH_JOB_TTL_SECONDS:
                if job.get("path"):
                    expired_paths.append(job["path"])
                PITCH_JOBS.pop(job_id, None)
    for path in expired_paths:
        try:
            if path and os.path.exists(path):
                os.remove(path)
        except OSError:
            pass


def _update_pitch_job(job_id: str, **updates) -> None:
    with _PITCH_JOBS_LOCK:
        job = PITCH_JOBS.get(job_id)
        if job is not None:
            job.update(updates)


# Cache de parámetros válidos de `process_audio`, computada una sola vez.
# Los endpoints /master y /master/preset arman `params` iterando locals();
# si filtran contra este set, nunca se cuelan free variables del closure
# (como `dependencies` o `router`) que romperían process_audio(**params).
def _load_process_audio_params() -> set:
    try:
        from mastering import process_audio
        return set(inspect.signature(process_audio).parameters)
    except Exception:
        # Fallback: vacío => el loop no agrega nada => params queda solo con
        # output_format/output_bit_depth (comportamiento seguro).
        return set()


_PROCESS_AUDIO_PARAMS = _load_process_audio_params()


def _normalize_reference_param_names(params: dict) -> dict:
    """Normaliza aliases de parámetros para el pipeline de referencia."""
    out = dict(params)
    # El FE envía band_gains_array (JSON string o lista); el motor espera band_gains_db.
    if "band_gains_db" not in out and out.get("band_gains_array") is not None:
        raw = out.pop("band_gains_array")
        if isinstance(raw, str):
            try:
                import json as _json
                raw = _json.loads(raw)
            except Exception:
                raw = None
        if isinstance(raw, list):
            out["band_gains_db"] = raw
    else:
        out.pop("band_gains_array", None)
    # Compat: target_lufs -> loudness_target_lufs (firma de process_audio_with_reference)
    if "loudness_target_lufs" not in out and out.get("target_lufs") is not None:
        out["loudness_target_lufs"] = out.pop("target_lufs")
    if "loudness_target_lufs" not in out and out.get("loudness_target") is not None:
        out["loudness_target_lufs"] = out.pop("loudness_target")
    return out


def _coerce_query_value(value, p_def, p_ann):
    """Convierte un string de query string al tipo que espera la firma del motor."""
    try:
        if isinstance(p_def, bool) or p_ann is bool:
            return str(value).lower() in ("true", "1", "yes", "on")
        if (isinstance(p_def, int) and not isinstance(p_def, bool)) or p_ann is int:
            return int(value)
        if isinstance(p_def, float) or p_ann is float:
            return float(value)
        return value
    except (ValueError, TypeError):
        return value


def _merge_query_params(params: dict, query_params) -> dict:
    """FIX 4: fusiona los query params enviados por el FE en ``params``.

    ``POST /master/sync`` solo leía 7 campos declarados y descartaba ~145
    sliders (comp/eq/mb/dyneq/stereo/…) que el FE adjunta por query string
    (params-builder.ts) → masterizaba con defaults. Este helper copia todos
    los query params coercendo el tipo contra la firma real de
    ``process_audio`` (o ``_PROCESS_AUDIO_PARAMS`` como respaldo), igual que
    ya hacía ``POST /master`` (async)."""
    try:
        from mastering import process_audio
        sig_params = inspect.signature(process_audio).parameters
    except Exception:
        sig_params = {}
    for k, v in dict(query_params).items():
        if k in sig_params:
            params[k] = _coerce_query_value(v, sig_params[k].default, sig_params[k].annotation)
        elif _PROCESS_AUDIO_PARAMS and k in _PROCESS_AUDIO_PARAMS:
            params[k] = v
    return params


async def _run_mastering_sync(
    file: Optional[UploadFile],
    params: dict,
    reference_file: Optional[UploadFile] = None,
    *,
    input_data: Optional[bytes] = None,
    input_filename: Optional[str] = None,
):
    """Helper común para los endpoints /master/* sync.

    Persiste el (o los) UploadFile a disco dentro de UPLOAD_DIR (no usa /tmp).
    Alternativamente acepta ``input_data``/``input_filename`` ya resueltos desde
    la librería (cuando el cliente manda ``library_id`` sin ``file`` — FIX 2).
    Llama a ``process_audio`` o ``process_audio_with_reference`` (cuando hay
    referencia) con solo kwargs válidos según la firma real, y devuelve un
    ``FileResponse`` con el WAV procesado. Limpia los temporales en ``finally``.
    """
    from mastering import process_audio, process_audio_with_reference

    upload_dir = globals().get("UPLOAD_DIR") or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "uploads"
    )
    os.makedirs(upload_dir, exist_ok=True)

    uid = uuid.uuid4().hex
    # FIX 2: acepta bytes ya resueltos (library_id sin `file`) vía input_data.
    if input_data is None:
        if file is None:
            raise HTTPException(400, "Falta el archivo: mandá 'file' o 'library_id'.")
        input_data = await file.read()
        input_filename = file.filename
    input_filename = os.path.basename(input_filename or "input.wav") or "input.wav"
    input_path = os.path.join(upload_dir, f"sync_in_{uid}_{input_filename}")
    with open(input_path, "wb") as fh:
        fh.write(input_data)

    ref_path = None
    if reference_file is not None:
        ref_filename = os.path.basename(reference_file.filename or "reference.wav") or "reference.wav"
        ref_path = os.path.join(upload_dir, f"sync_ref_{uid}_{ref_filename}")
        with open(ref_path, "wb") as fh:
            fh.write(await reference_file.read())

    try:
        params = dict(params)
        if ref_path:
            # Ruta de reference mastering: usar process_audio_with_reference.
            # Importante: NO usar process_audio (no acepta referencia y la ignora).
            params.pop("reference", None)
            params.pop("platform_target", None)  # no forma parte de la firma de referencia
            params = _normalize_reference_param_names(params)
            ref_sig = inspect.signature(process_audio_with_reference).parameters
            kwargs = {k: v for k, v in params.items() if k in ref_sig and v is not None}
            # FIX A3: DSP bloqueante → threadpool (antes congelaba el event loop).
            result = await run_in_threadpool(process_audio_with_reference, input_path, reference_path=ref_path, **kwargs)
        else:
            # Ruta de mastering normal.
            # CC-1 (FIX K6 completo): /master/sync declara `ceiling_db` (dB) pero
            # process_audio solo acepta `limiter_ceiling` (lineal). Sin esto, el
            # filter de abajo descarta ceiling_db en silencio y el limiter usa el
            # default 0.95. Convertimos ceiling_db -> limiter_ceiling ANTES del
            # filter. Precedencia: si ceiling_db está presente, deriva
            # limiter_ceiling de él (pisa cualquier limiter_ceiling lineal previo).
            if "ceiling_db" in params and params["ceiling_db"] is not None:
                params["limiter_ceiling"] = 10.0 ** (float(params["ceiling_db"]) / 20.0)
            # Filtramos los kwargs contra la firma real para no romper process_audio
            # con keys desconocidas (los presets viejos guardan cosas como 'label').
            valid_keys = _PROCESS_AUDIO_PARAMS
            kwargs = {k: v for k, v in params.items() if k in valid_keys and v is not None}
            result = await run_in_threadpool(process_audio, input_path, **kwargs)
        output_path = result["output_path"] if isinstance(result, dict) else result

        # Calcular métricas del WAV procesado para setear headers DSP.
        # Best-effort: si measure_lufs falla, igual devolvemos el archivo sin
        # headers (frontend usa el fallback "Procesamiento completado").
        extra_headers: dict = {}
        try:
            def _measure_output_lufs(path: str):
                import soundfile as _sf

                from mastering import measure_lufs_integrated as _measure_lufs

                _sr = _sf.info(path).samplerate
                _audio, _ = _sf.read(path)
                return _measure_lufs(_audio, _sr)

            # También el read completo del WAV va al threadpool (FIX A3).
            _lufs = await run_in_threadpool(_measure_output_lufs, output_path)
            if _lufs is not None:
                extra_headers["X-Output-LUFS"] = f"{float(_lufs):.2f}"
        except Exception:
            pass
        # X-Reference-Match solo aplica cuando hay reference_file.
        if ref_path is not None and isinstance(result, dict):
            try:
                _mp = (((result.get("reference_match") or {}).get("after") or {}).get("match_percent"))
                if _mp is not None:
                    extra_headers["X-Reference-Match"] = f"{float(_mp):.2f}"
            except Exception:
                pass

        # FIX 3 (salida): nombre/media_type según la extensión REAL del
        # output (output_format=flac/mp3 ya llega vía params); antes
        # siempre "audio/wav" + extensión del input.
        base, _ext = os.path.splitext(input_filename)
        out_ext = os.path.splitext(str(output_path))[1].lower() or ".wav"
        media_types = {".wav": "audio/wav", ".flac": "audio/flac", ".mp3": "audio/mpeg"}
        if ref_path is not None:
            out_name = f"matched_{base}{out_ext}"
        else:
            out_name = f"mastered_{base}{out_ext}"
        return FileResponse(
            output_path,
            media_type=media_types.get(out_ext, "audio/wav"),
            filename=out_name,
            headers=extra_headers,
        )
    finally:
        for p in (input_path, ref_path):
            if p and os.path.exists(p):
                try:
                    os.remove(p)
                except Exception:
                    pass


def create_router(**dependencies):
    router: APIRouter = dependencies.get("router", APIRouter())
    get_current_user = dependencies.get("get_current_user")

    # ─── /master/preset/{preset_name} ──────────────────────────────────
    @router.post("/master/preset/{preset_name}", tags=["Mastering"], dependencies=[Depends(get_current_user)])
    async def master_with_preset(
        preset_name: str,
        file: UploadFile = File(...),
        platform_target: str = Query(None, description="spotify|youtube|apple_music|tidal|club|cd"),
        output_format: str = Form("wav", pattern="^(wav|flac|mp3)$"),
        output_bit_depth: int = Query(24, description="Bit depth de salida (WAV/FLAC): 16, 24 o 32 (float). Se aplica dither TPDF si baja de 32."),
        mb_low_crossover: float = Query(None, ge=20.0, le=2000.0),
        mb_high_crossover: float = Query(None, ge=500.0, le=20000.0),
        mb_low_threshold_db: float = Query(None, ge=-60.0, le=0.0),
        mb_low_ratio: float = Query(None, ge=1.0, le=20.0),
        mb_low_attack_ms: float = Query(None, ge=0.1, le=200.0),
        mb_low_release_ms: float = Query(None, ge=10.0, le=1000.0),
        mb_low_makeup_db: float = Query(None, ge=-12.0, le=24.0),
        mb_mid_threshold_db: float = Query(None, ge=-60.0, le=0.0),
        mb_mid_ratio: float = Query(None, ge=1.0, le=20.0),
        mb_mid_attack_ms: float = Query(None, ge=0.1, le=200.0),
        mb_mid_release_ms: float = Query(None, ge=10.0, le=1000.0),
        mb_mid_makeup_db: float = Query(None, ge=-12.0, le=24.0),
        mb_high_threshold_db: float = Query(None, ge=-60.0, le=0.0),
        mb_high_ratio: float = Query(None, ge=1.0, le=20.0),
        mb_high_attack_ms: float = Query(None, ge=0.1, le=200.0),
        mb_high_release_ms: float = Query(None, ge=10.0, le=1000.0),
        mb_high_makeup_db: float = Query(None, ge=-12.0, le=24.0),
        mb_bypass: Optional[bool] = Query(None),
        input_gain_db: Optional[float] = Query(None, ge=-24.0, le=24.0),
    ):
        from mastering import get_preset
        try:
            params = get_preset(preset_name)
        except KeyError:
            logger.exception("Preset '%s' no encontrado", preset_name)
            raise HTTPException(404, "Preset no encontrado")
        params.pop("label", None)
        params["output_format"] = output_format
        params["output_bit_depth"] = output_bit_depth
        if platform_target:
            params["platform_target"] = platform_target
        for key in ["mb_low_crossover", "mb_high_crossover", "mb_low_threshold_db", "mb_low_ratio",
                    "mb_low_attack_ms", "mb_low_release_ms", "mb_low_makeup_db",
                    "mb_mid_threshold_db", "mb_mid_ratio", "mb_mid_attack_ms", "mb_mid_release_ms",
                    "mb_mid_makeup_db", "mb_high_threshold_db", "mb_high_ratio", "mb_high_attack_ms",
                    "mb_high_release_ms", "mb_high_makeup_db"]:
            val = locals().get(key)
            if val is not None:
                params[key] = val
        if mb_bypass is not None:
            params["mb_bypass"] = mb_bypass
        if input_gain_db is not None:
            params["input_gain_db"] = input_gain_db

        # Sync: ejecutar el mastering ahora y devolver el WAV. Antes este endpoint
        # respondía JSON con job_id (engañoso bajo el nombre /master/preset).
        return await _run_mastering_sync(file, params)

    # ─── /master ──────────────────────────────────────────────────────
    @router.post("/master", tags=["Mastering"], dependencies=[Depends(get_current_user)])
    async def master_async(
        request: Request,
        background_tasks: BackgroundTasks,
        file: UploadFile = File(...),
        platform_target: str = Query(None, description="spotify|youtube|apple_music|tidal|club|cd"),
        output_format: str = Form("wav", pattern="^(wav|flac|mp3)$"),
        output_bit_depth: int = Query(24, description="Bit depth de salida (WAV/FLAC): 16, 24 o 32 (float). Se aplica dither TPDF si baja de 32."),
        loudness_target: Optional[float] = Query(None, ge=-30.0, le=-4.0, description="Si se especifica fija el LUFS de salida a este valor."),
        mb_low_crossover: float = Query(None, ge=20.0, le=2000.0),
        mb_high_crossover: float = Query(None, ge=500.0, le=20000.0),
        mb_low_threshold_db: float = Query(None, ge=-60.0, le=0.0),
        mb_low_ratio: float = Query(None, ge=1.0, le=20.0),
        mb_low_attack_ms: float = Query(None, ge=0.1, le=200.0),
        mb_low_release_ms: float = Query(None, ge=10.0, le=1000.0),
        mb_low_makeup_db: float = Query(None, ge=-12.0, le=24.0),
        mb_mid_threshold_db: float = Query(None, ge=-60.0, le=0.0),
        mb_mid_ratio: float = Query(None, ge=1.0, le=20.0),
        mb_mid_attack_ms: float = Query(None, ge=0.1, le=200.0),
        mb_mid_release_ms: float = Query(None, ge=10.0, le=1000.0),
        mb_mid_makeup_db: float = Query(None, ge=-12.0, le=24.0),
        mb_high_threshold_db: float = Query(None, ge=-60.0, le=0.0),
        mb_high_ratio: float = Query(None, ge=1.0, le=20.0),
        mb_high_attack_ms: float = Query(None, ge=0.1, le=200.0),
        mb_high_release_ms: float = Query(None, ge=10.0, le=1000.0),
        mb_high_makeup_db: float = Query(None, ge=-12.0, le=24.0),
        mb_bypass: Optional[bool] = Query(None),
        input_gain_db: Optional[float] = Query(None, ge=-24.0, le=24.0),
        # P3-2: `headroom_db` eliminado — estaba declarado pero NO existe en
        # la firma de process_audio: nunca tuvo efecto (el runner lo filtraba).
        ceiling_db: float = Query(-0.3, ge=-1.0, le=0.0),
        limiter_ceiling: Optional[float] = Query(None, ge=0.5, le=1.0, description="Limiter ceiling lineal 0.5-1.0 (lo que acepta el motor). Si se envía, sobreescribe ceiling_db."),
    ):
        params = {"output_format": output_format, "output_bit_depth": output_bit_depth}
        if platform_target:
            params["platform_target"] = platform_target

        # Capturar todos los query params enviados por el frontend (sliders de la interfaz)
        query_dict = dict(request.query_params)

        # Mapear equivalencias de nombres
        if "loudness_target" in query_dict:
            val = query_dict.pop("loudness_target")
            if val is not None and val != "":
                query_dict["target_lufs"] = val
        elif loudness_target is not None:
            params["target_lufs"] = float(loudness_target)

        if "ceiling_db" in query_dict and "limiter_ceiling" not in query_dict:
            try:
                c_db = float(query_dict.pop("ceiling_db"))
                query_dict["limiter_ceiling"] = str(10.0 ** (c_db / 20.0))
            except (ValueError, TypeError):
                pass
        elif ceiling_db is not None and limiter_ceiling is None:
            params["limiter_ceiling"] = 10.0 ** (float(ceiling_db) / 20.0)

        # Convertir tipos usando la firma real de process_audio
        try:
            from mastering import process_audio
            sig_params = inspect.signature(process_audio).parameters
        except Exception:
            sig_params = {}

        for k, v in query_dict.items():
            if k in sig_params:
                p_def = sig_params[k].default
                p_ann = sig_params[k].annotation
                try:
                    if isinstance(p_def, bool) or p_ann is bool:
                        params[k] = str(v).lower() in ("true", "1", "yes", "on")
                    elif isinstance(p_def, int) and not isinstance(p_def, bool) or p_ann is int:
                        params[k] = int(v)
                    elif isinstance(p_def, float) or p_ann is float:
                        params[k] = float(v)
                    else:
                        params[k] = v
                except (ValueError, TypeError):
                    params[k] = v
            elif _PROCESS_AUDIO_PARAMS and k in _PROCESS_AUDIO_PARAMS:
                params[k] = v

        # Respaldo con los parámetros declarados explícitamente en la firma
        for k in ("mb_low_crossover", "mb_high_crossover", "mb_low_threshold_db", "mb_low_ratio",
                  "mb_low_attack_ms", "mb_low_release_ms", "mb_low_makeup_db",
                  "mb_mid_threshold_db", "mb_mid_ratio", "mb_mid_attack_ms", "mb_mid_release_ms",
                  "mb_mid_makeup_db", "mb_high_threshold_db", "mb_high_ratio", "mb_high_attack_ms",
                  "mb_high_release_ms", "mb_high_makeup_db", "mb_bypass", "input_gain_db", "limiter_ceiling"):
            val = locals().get(k)
            if val is not None and k not in params:
                params[k] = val

        jobs = dependencies.get("jobs")
        run_mastering_job = dependencies.get("run_mastering_job")
        upload_dir = dependencies.get("UPLOAD_DIR")
        validate_audio_file_fn = dependencies.get("validate_audio_file")
        read_and_validate_fn = dependencies.get("read_and_validate")

        validate_audio_file_fn(file.filename)
        data = await read_and_validate_fn(file)
        job_id = uuid.uuid4().hex
        input_path = os.path.join(upload_dir, f"{job_id}_{file.filename}")
        with open(input_path, "wb") as fh:
            fh.write(data)

        jobs.create_job(job_id, {
            "status": "queued",
            "filename": file.filename,
            "created_at": time.time(),
            "params": params,
            "progress": 0,
            "stage": "En cola",
        })
        background_tasks.add_task(run_mastering_job, job_id, input_path, params)
        return {"job_id": job_id, "status": "queued", "poll_url": f"/job/{job_id}"}

    # ─── /master/sync ─────────────────────────────────────────────────
    @router.post("/master/sync", tags=["Mastering"], dependencies=[Depends(get_current_user)])
    async def master_sync(
        request: Request,
        file: Optional[UploadFile] = File(None),
        library_id: Optional[str] = Form(None),
        platform_target: str = Query(None),
        output_format: str = Form("wav"),
        output_bit_depth: int = Query(24),
        loudness_target: Optional[float] = Query(None, ge=-30.0, le=-4.0),
        # P3-2: `headroom_db` eliminado (no existe en process_audio; el
        # filtro de kwargs lo descartaba siempre — parámetro muerto).
        ceiling_db: float = Query(-0.3, ge=-1.0, le=0.0),
    ):
        params = {"output_format": output_format, "output_bit_depth": output_bit_depth,
                  "ceiling_db": ceiling_db}
        if loudness_target is not None:
            params["loudness_target"] = loudness_target
        if platform_target:
            params["platform_target"] = platform_target

        # FIX 3 + FIX 4:
        #  - FIX 3: el FE manda `output_format` por query string (params-builder.ts)
        #    mientras que acá estaba declarado como `Form("wav")` → el form default
        #    pisaba siempre WAV. Fusionar el query params lo corrige.
        #  - FIX 4: además se traían ~145 sliders de la cadena que este endpoint
        #    descartaba silenciosamente (masterizaba con defaults).
        _merge_query_params(params, request.query_params)

        # FIX 2: aceptar `library_id` sin `file` (flujo desde la librería).
        resolve_input = dependencies.get("resolve_input_source")
        if file is None:
            if not library_id:
                raise HTTPException(400, "Falta el archivo: mandá 'file' o 'library_id'.")
            if resolve_input is None:
                raise HTTPException(500, "resolve_input_source not configured")
            data, filename = await resolve_input(None, library_id)
            return await _run_mastering_sync(None, params, input_data=data, input_filename=filename)

        return await _run_mastering_sync(file, params)

    # ─── Helper: resolve reference params ──────────────────────────────
    async def _read_reference_params(reference_file: Optional[UploadFile], reference_source: str, reference_library_id: Optional[str]) -> dict:
        """Resuelve los params de referencia a partir de los Form fields del request.

        F10.1/F10.2-fix: antes leía atributos inexistentes del objeto ``fastapi.Request``
        (``request.reference_file``, ``request.reference_source``), que devolvía AttributeError
        cuando los endpoints async eran invocados. Ahora el caller declara los Form fields
        y los pasa explícitamente.
        """
        if reference_source == "library":
            if not reference_library_id:
                raise HTTPException(400, "reference_library_id required when reference_source=library")
            from library import library as _lib
            upload_dir = globals().get("UPLOAD_DIR") or os.path.join(
                os.path.dirname(os.path.abspath(__file__)), "..", "uploads"
            )
            ref_path = _lib.get_path(upload_dir, reference_library_id)
            if not ref_path or not os.path.exists(ref_path):
                raise HTTPException(404, "Reference file not found")
            return {"path": str(ref_path), "filename": os.path.basename(ref_path)}
        elif reference_source == "upload":
            if reference_file is None:
                raise HTTPException(400, "reference_file required when reference_source=upload")
            data = await reference_file.read()
            filename = os.path.basename(getattr(reference_file, "filename", "reference.wav")) or "reference.wav"
            return {"data": data, "filename": filename}
        raise HTTPException(400, "Invalid reference_source")

    # ─── /master/reference ─────────────────────────────────────────────
    @router.post("/master/reference", tags=["Mastering"], dependencies=[Depends(get_current_user)])
    async def master_with_reference(
        request: Request,
        background_tasks: BackgroundTasks,
        file: Optional[UploadFile] = File(None),
        library_id: Optional[str] = Form(None),
        reference_file: Optional[UploadFile] = File(None),
        reference_source: str = Form("upload"),
        reference_library_id: Optional[str] = Form(None),
        platform_target: str = Query(None),
        output_format: str = Form("wav"),
        output_bit_depth: int = Query(24),
    ):
        jobs = dependencies.get("jobs")
        run_reference_job = dependencies.get("run_reference_job")
        upload_dir = dependencies.get("UPLOAD_DIR")
        validate_audio_file_fn = dependencies.get("validate_audio_file")
        read_and_validate_fn = dependencies.get("read_and_validate")

        if not (jobs and run_reference_job and upload_dir and validate_audio_file_fn and read_and_validate_fn):
            raise HTTPException(500, "Reference mastering dependencies not configured")

        # FIX 2: aceptar `library_id` sin `file`. Antes `file: UploadFile = File(...)`
        # devolvía 422 "field required" cuando el usuario trabajaba desde la
        # librería (el FE manda un else-if con solo library_id, ver
        # reference-mastering.ts:224-228). Mismo patrón que /preview/source.
        resolve_input = dependencies.get("resolve_input_source")
        if file is not None:
            validate_audio_file_fn(file.filename)
            main_data = await read_and_validate_fn(file)
            main_filename = file.filename
        elif library_id:
            if resolve_input is None:
                raise HTTPException(500, "resolve_input_source not configured")
            main_data, main_filename = await resolve_input(None, library_id)
        else:
            raise HTTPException(400, "Falta el archivo: mandá 'file' o 'library_id'.")

        # Resolver referencia y persistirla a disco (el job runner recibe paths)
        ref_params = await _read_reference_params(reference_file, reference_source, reference_library_id)
        job_id = uuid.uuid4().hex
        input_path = os.path.join(upload_dir, f"{job_id}_{os.path.basename(main_filename or 'input.wav')}")
        with open(input_path, "wb") as fh:
            fh.write(main_data)

        if "path" in ref_params and ref_params["path"]:
            reference_path = str(ref_params["path"])
        else:
            ref_filename = os.path.basename(ref_params.get("filename", "reference.wav")) or "reference.wav"
            reference_path = os.path.join(upload_dir, f"{job_id}_ref_{ref_filename}")
            with open(reference_path, "wb") as fh:
                fh.write(ref_params.get("data") or b"")

        params = {"output_format": output_format, "output_bit_depth": output_bit_depth}
        if platform_target:
            params["platform_target"] = platform_target

        # Capturar params extra enviados por query (el FE manda la config de referencia aquí).
        try:
            from mastering import process_audio_with_reference
            ref_sig = inspect.signature(process_audio_with_reference).parameters
        except Exception:
            ref_sig = {}
        for k, v in dict(request.query_params).items():
            # FIX 3: antes `output_format`/`output_bit_depth` estaban en este skip
            # list, así que el query string del FE (params-builder.ts manda
            # output_format por query) se descartaba y la salida era siempre WAV.
            # Ahora se fusionan con el resto (el loop de abajo los tipa contra ref_sig).
            if k in ("platform_target", "reference_source", "reference_library_id", "library_id"):
                continue
            # Aceptar alias conocido aunque no esté en firma (se normaliza en runner).
            if k == "band_gains_array":
                params[k] = v
                continue
            if k in ref_sig:
                p_def = ref_sig[k].default
                p_ann = ref_sig[k].annotation
                try:
                    if isinstance(p_def, bool) or p_ann is bool:
                        params[k] = str(v).lower() in ("true", "1", "yes", "on")
                    elif isinstance(p_def, int) and not isinstance(p_def, bool) or p_ann is int:
                        params[k] = int(v)
                    elif isinstance(p_def, float) or p_ann is float:
                        params[k] = float(v)
                    else:
                        params[k] = v
                except (ValueError, TypeError):
                    params[k] = v

        jobs.create_job(job_id, {
            "status": "queued",
            "filename": main_filename,
            "created_at": time.time(),
            "params": {**params, "reference_filename": os.path.basename(reference_path)},
            "progress": 0,
            "stage": "En cola",
        })
        background_tasks.add_task(run_reference_job, job_id, input_path, reference_path, params)
        return {"job_id": job_id, "status": "queued", "poll_url": f"/job/{job_id}"}

    # ─── /master/reference/sync ───────────────────────────────────────
    # DECISIÓN (WS9/endpoints huérfanos): se MANTIENE como API backend-only.
    # El FE usa el async /master/reference con polling, pero el smoke test
    # (skills/run-lgmdm-studio/driver.mjs) y clientes sync externos dependen
    # de esta ruta; `deprecated=True` la marca en OpenAPI sin romperla.
    @router.post("/master/reference/sync", tags=["Mastering"], dependencies=[Depends(get_current_user)], deprecated=True)
    async def master_with_reference_sync(
        file: UploadFile = File(...),
        reference_file: UploadFile = File(...),
        platform_target: str = Query(None),
        output_format: str = Form("wav"),
        output_bit_depth: int = Query(24),
        loudness_target: Optional[float] = Query(None, ge=-30.0, le=-4.0),
    ):
        params = {"output_format": output_format, "output_bit_depth": output_bit_depth}
        if loudness_target is not None:
            params["loudness_target"] = loudness_target
        if platform_target:
            params["platform_target"] = platform_target
        return await _run_mastering_sync(file, params, reference_file=reference_file)

    # ─── /master/multi-reference (FIX K8) ───────────────────────────────
    # Endpoint: masteriza `file` contra una combinación ponderada de N (1-5)
    # referencias. Combina las referencias en un único WAV y encola un job de
    # reference mastering real (job store + runner de job_runners.py).
    @router.post("/master/multi-reference", tags=["Mastering"], dependencies=[Depends(get_current_user)])
    async def master_with_multi_reference(
        background_tasks: BackgroundTasks,
        file: UploadFile = File(...),
        reference_files: List[UploadFile] = File(...),
        reference_weights: str = Form("1.0"),
        reference_source: str = Form("upload"),
        reference_library_ids: Optional[str] = Form(None),
        platform_target: str = Query(None),
        output_format: str = Form("wav"),
        output_bit_depth: int = Query(24),
    ):
        jobs = dependencies.get("jobs")
        run_reference_job = dependencies.get("run_reference_job")
        upload_dir = dependencies.get("UPLOAD_DIR")
        validate_audio_file_fn = dependencies.get("validate_audio_file")
        read_and_validate_fn = dependencies.get("read_and_validate")
        if not (jobs and run_reference_job and upload_dir and validate_audio_file_fn and read_and_validate_fn):
            raise HTTPException(500, "Reference mastering dependencies not configured")

        # 1. Validar cantidad de referencias (1-5)
        if not reference_files or len(reference_files) < 1:
            raise HTTPException(400, "At least 1 reference file required")
        if len(reference_files) > 5:
            raise HTTPException(400, "Maximum 5 reference files")

        # 2. Parsear reference_weights: comma-separated floats, clamp [0,1],
        #    normalizar para que sumen 1.0. Si el conteo no matchea, default uniforme.
        try:
            weights = [float(w) for w in reference_weights.split(",") if w.strip() != ""]
        except ValueError:
            raise HTTPException(400, "Invalid reference_weights format (comma-separated floats expected)")
        if len(weights) != len(reference_files):
            weights = [1.0 / len(reference_files)] * len(reference_files)
        else:
            weights = [max(0.0, min(1.0, w)) for w in weights]
            total = sum(weights)
            weights = [w / total for w in weights] if total > 0 else [1.0 / len(reference_files)] * len(reference_files)

        # 3. Resolver paths de las referencias (leer a disco si upload, o de library)
        os.makedirs(upload_dir, exist_ok=True)
        ref_paths: list = []
        if reference_source == "library":
            if not reference_library_ids:
                raise HTTPException(400, "reference_library_ids required when reference_source=library")
            from library import library as _lib
            for lib_id in reference_library_ids.split(","):
                lib_id = lib_id.strip()
                if not lib_id:
                    continue
                p = _lib.get_path(upload_dir, lib_id)
                if not p or not os.path.exists(p):
                    raise HTTPException(404, f"Reference library file not found: {lib_id}")
                ref_paths.append(str(p))
        elif reference_source == "upload":
            for rf in reference_files:
                data = await rf.read()
                fn = os.path.basename(getattr(rf, "filename", "reference.wav")) or "reference.wav"
                p = os.path.join(upload_dir, f"multiref_in_{uuid.uuid4().hex}_{fn}")
                with open(p, "wb") as fh:
                    fh.write(data)
                ref_paths.append(p)
        else:
            raise HTTPException(400, "Invalid reference_source (must be 'upload' or 'library')")

        if len(ref_paths) < 1:
            raise HTTPException(400, "Could not resolve any reference path")

        # 4. Combinar las N referencias en un único WAV (weighted average).
        try:
            combined_path = _combine_references_weighted(ref_paths, weights, upload_dir)
        except Exception as exc:
            logger.exception("/master/multi-reference: combine failed: %s", exc)
            for p in ref_paths:
                try:
                    os.remove(p)
                except Exception:
                    pass
            raise HTTPException(500, f"Could not combine references: {exc}")

        # 5. Persistir input y encolar job real (integrado con job store/polling).
        validate_audio_file_fn(file.filename)
        main_data = await read_and_validate_fn(file)
        job_id = uuid.uuid4().hex
        input_path = os.path.join(upload_dir, f"{job_id}_{os.path.basename(file.filename or 'input.wav')}")
        with open(input_path, "wb") as fh:
            fh.write(main_data)

        params = {
            "output_format": output_format,
            "output_bit_depth": output_bit_depth,
        }
        if platform_target:
            logger.warning("/master/multi-reference: platform_target=%r ignorado (process_audio_with_reference no lo soporta)", platform_target)

        jobs.create_job(job_id, {
            "status": "queued",
            "filename": file.filename,
            "created_at": time.time(),
            "params": {**params, "mode": "multi-reference", "reference_count": len(ref_paths), "weights": [round(w, 4) for w in weights]},
            "progress": 0,
            "stage": "En cola",
        })
        # cleanup_paths: borra refs subidas y el WAV combinado al finalizar el job.
        background_tasks.add_task(run_reference_job, job_id, input_path, combined_path, params, ref_paths + [combined_path])
        return {
            "job_id": job_id,
            "status": "queued",
            "poll_url": f"/job/{job_id}",
            "mode": "multi-reference",
            "reference_count": len(ref_paths),
            "weights": [round(w, 4) for w in weights],
        }

    # ─── /master/normalize ─────────────────────────────────────────────
    # DECISIÓN: se mantiene backend-only (deprecated en OpenAPI); el FE
    # usa /master/normalize/sync. Ver nota en /master/reference/sync.
    @router.post("/master/normalize", tags=["Mastering"], dependencies=[Depends(get_current_user)], deprecated=True)
    async def master_normalize(
        background_tasks: BackgroundTasks,
        file: UploadFile = File(...),
        reference_file: Optional[UploadFile] = File(None),
        reference_source: str = Form("upload"),
        reference_library_id: Optional[str] = Form(None),
        platform_target: str = Query(None),
        output_format: str = Form("wav"),
        output_bit_depth: int = Query(24),
    ):
        # FIX ruff F841: ref_params se leía pero no se aplicaba. El endpoint
        # /master/normalize solo normaliza loudness, no aplica matching de
        # referencia (para eso está /master). Los params reference_* se aceptan
        # por compatibilidad de API pero no se procesan en este endpoint.
        # El FE solo usa /master/normalize/sync (verificado con grep).
        params = {"output_format": output_format, "output_bit_depth": output_bit_depth, "normalize": True}
        if platform_target:
            params["platform_target"] = platform_target
        background_tasks.add_task(_run_normalize_job, file, params)
        return {"status": "processing"}

    # ─── /master/normalize/sync ────────────────────────────────────────
    @router.post("/master/normalize/sync", tags=["Mastering"], dependencies=[Depends(get_current_user)])
    async def master_normalize_sync(
        request: Request,
        file: Optional[UploadFile] = File(None),
        library_id: Optional[str] = Form(None),
        platform_target: str = Query(None),
        output_format: str = Form("wav"),
        output_bit_depth: int = Query(24),
        loudness_target: float = Query(-14.0, ge=-30.0, le=-4.0),
    ):
        params = {"output_format": output_format, "output_bit_depth": output_bit_depth,
                  "normalize": True, "loudness_target": loudness_target}
        if platform_target:
            params["platform_target"] = platform_target
        # FIX 3: el FE manda output_format (y loudness_target) por query string
        # mientras que output_format estaba declarado como `Form("wav")` → el
        # form default pisaba siempre WAV. Fusionar el query lo corrige.
        _merge_query_params(params, request.query_params)
        # `normalize` es la marca de este endpoint: no la pisa nada del query.
        params["normalize"] = True

        # FIX 2: aceptar `library_id` sin `file` (flujo desde la librería).
        resolve_input = dependencies.get("resolve_input_source")
        if file is None:
            if not library_id:
                raise HTTPException(400, "Falta el archivo: mandá 'file' o 'library_id'.")
            if resolve_input is None:
                raise HTTPException(500, "resolve_input_source not configured")
            data, filename = await resolve_input(None, library_id)
            return await _run_mastering_sync(None, params, input_data=data, input_filename=filename)

        return await _run_mastering_sync(file, params)

    # ─── /pitch-correct ───────────────────────────────────────────────
    # B-S4: este endpoint era el único /master/* SIN auth — un agujero P0
    # conocido. Sin `dependencies=`, cualquiera podía disparar correcciones de
    # pitch costosas (CPU/GPU) sobre archivos arbitrarios sin presentar un JWT
    # válido, abriendo abuso de recursos y exfiltración de archivos ajenos.
    # `Depends(get_current_user)` valida firma Y exp del Bearer token antes de
    # tocar _run_pitch_job. Mismo patrón que los otros /master/* (línea 337).
    @router.post("/pitch-correct", tags=["Audioprocesamiento"], dependencies=[Depends(get_current_user)])
    async def pitch_correct(
        background_tasks: BackgroundTasks,
        file: Optional[UploadFile] = File(None),
        library_id: Optional[str] = Form(None),
        mode: str = Query("auto", description="auto|manual"),
        scale: Optional[str] = Query(None, description="e.g. C major, A minor"),
        # FIX 6: float (fraccionario = semitonos) para que LIGHT/MEDIUM
        # (20¢/50¢ = 0.2/0.5) sean expresables; antes `int ge=1` forzaba
        # mínimo 100¢ y el FE nunca mandaba el parámetro → cents=0 siempre.
        corrections: Optional[float] = Query(None, ge=0, le=10),
    ):
        # FIX 2: aceptar `library_id` sin `file` (el FE manda solo
        # library_id cuando el track vive en la librería de stems).
        # Resolvemos los bytes ANTES de encolar: el UploadFile/request ya
        # no existe cuando corre la BackgroundTask.
        resolve_input = dependencies.get("resolve_input_source")
        if file is not None:
            input_data = await file.read()
            input_filename = file.filename
        elif library_id:
            if resolve_input is None:
                raise HTTPException(500, "resolve_input_source not configured")
            input_data, input_filename = await resolve_input(None, library_id)
        else:
            raise HTTPException(400, "Falta el archivo: mandá 'file' o 'library_id'.")

        # FIX 6 (fallback): si no viene `corrections`, derivarlo del `mode`
        # de la UI (OFF/LIGHT/MEDIUM/STRONG = 0/20/50/100¢). El FE ahora
        # manda ambos, pero clientes que solo mandaban mode ya no caen en 0¢.
        if corrections is None:
            corrections = {
                "OFF": 0.0, "LIGHT": 0.2, "MEDIUM": 0.5, "STRONG": 1.0,
            }.get(str(mode or "").upper())

        # FIX K10 (Opción B): generar job_id, guardarlo en PITCH_JOBS con
        # status="processing", y encolar el job. El cliente recibe job_id
        # y pollea GET /pitch-correct/{job_id} hasta que esté "done".
        job_id = uuid.uuid4().hex
        with _PITCH_JOBS_LOCK:
            _sweep_expired_pitch_jobs()
            PITCH_JOBS[job_id] = {
                "status": "processing",
                "path": None,
                "created": time.time(),
                "mode": mode,
                "scale": scale,
            }
        background_tasks.add_task(
            _run_pitch_job, job_id, file, mode, scale, corrections,
            input_data=input_data, input_filename=input_filename,
        )
        return {"status": "processing", "job_id": job_id, "mode": mode, "scale": scale}

    @router.get("/pitch-correct/{job_id}", tags=["Audioprocesamiento"], dependencies=[Depends(get_current_user)])
    async def pitch_correct_download(job_id: str):
        # FIX K10 (Opción B): endpoint de descarga. Mapea job_id → path
        # internamente, NUNCA expone out_path al cliente.
        with _PITCH_JOBS_LOCK:
            _job_now = PITCH_JOBS.get(job_id)
            job = dict(_job_now) if _job_now is not None else None
        if not job:
            raise HTTPException(404, "Pitch job not found (or expired)")
        # Cleanup de jobs expirados (lazy GC on-access)
        if time.time() - job.get("created", 0) > PITCH_JOB_TTL_SECONDS:
            path = job.get("path")
            if path and os.path.exists(path):
                try:
                    os.remove(path)
                except Exception:
                    pass
            with _PITCH_JOBS_LOCK:
                PITCH_JOBS.pop(job_id, None)
            raise HTTPException(404, "Pitch job expired")
        status = job.get("status")
        if status == "processing":
            raise HTTPException(409, "Pitch job still processing")
        if status == "error":
            with _PITCH_JOBS_LOCK:
                PITCH_JOBS.pop(job_id, None)
            raise HTTPException(500, job.get("error", "Pitch correction failed"))
        if status == "done":
            path = job.get("path")
            if not path or not os.path.exists(path):
                with _PITCH_JOBS_LOCK:
                    PITCH_JOBS.pop(job_id, None)
                raise HTTPException(404, "Pitch result file missing")
            # Una vez descargado, limpiar el job del registry (el archivo se
            # sirve vía FileResponse que lo lee antes de que el handler retorne).
            with _PITCH_JOBS_LOCK:
                PITCH_JOBS.pop(job_id, None)
            return FileResponse(
                path,
                media_type="audio/wav",
                filename=f"pitch_corrected_{job_id[:8]}.wav",
            )
        raise HTTPException(500, f"Unknown job status: {status}")

    return router


# ─── Job runners (called by background_tasks) ─────────────────────────────────
# NOTA: /master y /master/reference async siguen usando el run_mastering_job
# real de job_runners.py (el que pasa por dependencies), que crea el job_id,
# trackea progreso y llama process_audio(**params) desempaquetado. Los
# endpoints /master/*/sync ya no necesitan runners propios: comparten
# _run_mastering_sync() definida arriba, que persiste a disco bajo
# /root/diego/backend/uploads (NO usa /tmp) y devuelve el WAV.

async def _run_normalize_job(file: UploadFile, params: dict):
    """Job runner para /master/normalize (async, sin job-store).

    Mantiene compatibilidad con este endpoint async, pero lee el archivo de
    entrada real (no la referencia). Los params de referencia se ignoran aquí
    porque la normalización no hace reference matching.
    """
    from mastering import process_audio
    try:
        upload_dir = globals().get("UPLOAD_DIR") or os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "..", "uploads"
        )
        os.makedirs(upload_dir, exist_ok=True)

        uid = uuid.uuid4().hex
        filename = os.path.basename(getattr(file, "filename", None) or "input.wav") or "input.wav"
        input_path = os.path.join(upload_dir, f"job_in_{uid}_{filename}")
        file_bytes = await file.read()
        with open(input_path, "wb") as fh:
            fh.write(file_bytes)

        # Limpiar claves que no aplican a process_audio / este flujo.
        clean_params = dict(params)
        clean_params.pop("reference", None)
        clean_params.pop("normalize", None)
        if "loudness_target" in clean_params and "target_lufs" not in clean_params:
            clean_params["target_lufs"] = float(clean_params.pop("loudness_target"))

        result = process_audio(input_path, **clean_params)
        return {"status": "done", "path": result}
    except Exception as exc:
        logger.exception("Normalize job failed: %s", exc)
        return {"status": "error", "error": "Normalize mastering failed", "code": 500}


async def _run_pitch_job(
    job_id: str,
    file: Optional[UploadFile],
    mode: str,
    scale: Optional[str],
    corrections: Optional[float],
    *,
    input_data: Optional[bytes] = None,
    input_filename: Optional[str] = None,
):
    """Pitch correction global usando ``apply_pitch_shift``.

    FIX K10 (Opción B): ahora recibe ``job_id`` y actualiza el registry
    ``PITCH_JOBS`` con status="done"/"error" + path cuando termina. El
    endpoint GET /pitch-correct/{job_id} consulta ese registry.

    El helper ``correct_pitch`` ya no existe en ``pitch_correction.py`` (sólo
    ``apply_pitch_shift``, ``detect_pitch_contour`` y ``quantize_to_scale``);
    aquí se reaplica el shift global con ``cents = corrections * 100``.
    El parámetro ``scale`` se ignora con warning porque la cuantización a
    escala musical requiere el pipeline completo (``detect_pitch_contour`` →
    ``quantize_to_scale`` → ``apply_time_varying_pitch_shift``) que está fuera
    del alcance de este fix mínimo del P0 (ImportError bloqueante).
    """
    import soundfile as sf

    from pitch_correction import apply_pitch_shift
    if scale:
        logger.warning("/pitch-correct: scale=%r ignorado en este fix mínimo (cuantización fuera de scope)", scale)
    try:
        # FIX 2: input_data ya resuelto desde librería (sin `file`); fallback
        # al UploadFile para compat con llamadas históricas directas.
        if input_data is None:
            if file is None:
                raise ValueError("Falta el archivo: mandá 'file' o 'library_id'.")
            data = await file.read()
        else:
            data = input_data
        upload_dir = globals().get("UPLOAD_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "uploads")
        in_path = os.path.join(upload_dir, f"pitch_in_{uuid.uuid4().hex}.tmp")
        out_path = os.path.join(upload_dir, f"pitch_out_{uuid.uuid4().hex}.wav")
        with open(in_path, "wb") as fh:
            fh.write(data)
        try:
            audio, sr = sf.read(in_path, always_2d=True, dtype="float32")
            cents = float((corrections or 0) * 100)
            # FIX K10-bug-pre-existente: `librosa.effects.pitch_shift` falla con
            # `ParameterError: Audio buffer is not finite everywhere` cuando el
            # audio es 2D (mono shape (N,1) o stereo shape (N,2)). Solo funciona
            # con audio 1D. Verificado con librosa 1.0.0 en Python 3.14.
            # Squeeze del mono (N,1) → (N,) antes de pasar a apply_pitch_shift.
            # Si es multichannel (N, C>1), aplico el shift canal por canal.
            if audio.ndim == 2:
                if audio.shape[1] == 1:
                    audio = audio[:, 0]  # (N,1) → (N,)
                else:
                    # Multichannel: shift por canal y re-stack
                    import numpy as np
                    shifted_channels = [
                        apply_pitch_shift(audio[:, c], sr, cents=cents, mode="librosa")
                        for c in range(audio.shape[1])
                    ]
                    shifted = np.column_stack(shifted_channels).astype(np.float32, copy=False)
                    sf.write(out_path, shifted, sr, subtype="PCM_24")
                    # Skip el apply_pitch_shift de abajo (ya lo hicimos por canal)
                    _update_pitch_job(job_id, status="done", path=out_path, cents=cents)
                    _sweep_expired_pitch_jobs()
                    return {"status": "done", "path": out_path, "cents": cents}
            shifted = apply_pitch_shift(audio, sr, cents=cents, mode="librosa")
            sf.write(out_path, shifted, sr, subtype="PCM_24")
            # FIX K10: actualizar el registry con el resultado. El path
            # queda en disco (pitch_out_*.wav) hasta que el cliente lo
            # descarga vía GET /pitch-correct/{job_id} o expira por TTL.
            _update_pitch_job(job_id, status="done", path=out_path, cents=cents)
            _sweep_expired_pitch_jobs()
            return {"status": "done", "path": out_path, "cents": cents}
        finally:
            if os.path.exists(in_path):
                try:
                    os.remove(in_path)
                except Exception:
                    pass
    except Exception as exc:
        logger.exception("Pitch job failed: %s", exc)
        # FIX K10: marcar el job como error en el registry.
        _update_pitch_job(job_id, status="error", error="Pitch correction failed")
        _sweep_expired_pitch_jobs()
        return {"status": "error", "error": "Pitch correction failed", "code": 500}
