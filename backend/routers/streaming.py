from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid

import librosa
import numpy as np
import soundfile as sf
from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, WebSocket
from starlette.websockets import WebSocketDisconnect

# FIX ruff F821 (12 NameError críticos en streaming.py):
# - WebSocketDisconnect, HTTPException no estaban importadas (NameError en except/raise).
# - compute_lufs_corrected_gain no se recibía de dependencies (NameError en línea 259).
# - _mix_library_stem_path, _mix_session_stem_path, _resolve_mix_stem_path, run_mix_job
#   no existían (NameError en /mix/submit y /ws/mix-stream). Implementadas abajo.

try:
    from ..auth import get_current_user
except ImportError:
    from auth import get_current_user

# FIX (recomendación LANDR-gap #4): acceso directo al LUFS del track completo
# cacheado junto al extracto del preview (audio_cache.put(full_lufs=...)).
# FIX (recomendación LANDR-gap #2): helper de etapas de match del render
# final aplicables al preview de referencia.
try:
    from ..audio_cache import get_full_lufs as audio_cache_get_full_lufs
    from ..mastering import apply_reference_match_stages_preview
    from ..mastering import measure_lufs_integrated as mastering_measure_lufs_integrated
except ImportError:  # pragma: no cover - fallback for direct script execution
    from audio_cache import get_full_lufs as audio_cache_get_full_lufs
    from mastering import apply_reference_match_stages_preview
    from mastering import measure_lufs_integrated as mastering_measure_lufs_integrated

logger = logging.getLogger(__name__)

router = APIRouter()

# FIX (informe DSP agente 2): config_performance.py era config MUERTA — el
# módulo definía WS_PREVIEW_CHUNK_SEC / WS_PREFETCH_CHUNKS pero nadie lo
# importaba: los defaults estaban duplicados y hardcodeados en cada endpoint.
# Ahora los defaults de chunk/prefetch vienen de acá (tunables por env,
# ver config_performance.py).
try:
    from ..config_performance import WS_PREFETCH_CHUNKS, WS_PREVIEW_CHUNK_SEC
except ImportError:
    from config_performance import WS_PREFETCH_CHUNKS, WS_PREVIEW_CHUNK_SEC


def _sanitize_chunk_seconds(value) -> float:
    """Clamp del tamaño de chunk WS a un rango sano [0.25, 30] s.

    El cliente puede mandar chunk_seconds arbitrario: 0.001 genera un chunk
    por milisegundo (el overhead de métricas/DSP por chunk domina al audio),
    y 600 procesa media pista como UN solo chunk (bloquea el threadpool y el
    usuario espera minutos sin feedback de progreso). El rango cubre desde
    respuesta snappy (0.25 s) hasta pistas cortas enteras (30 s).
    Antes el valor entraba sin validación alguna.
    """
    try:
        v = float(value)
    except (TypeError, ValueError):
        return float(WS_PREVIEW_CHUNK_SEC)
    if not np.isfinite(v):
        return float(WS_PREVIEW_CHUNK_SEC)
    return float(min(max(v, 0.25), 30.0))


def _join_chunks(chunks: list[bytes]) -> bytes:
    """Concatena chunks fuera del event loop (hasta MAX_FILE_SIZE)."""
    return b"".join(chunks)


def _write_bytes_to_path(path: str, data: bytes) -> None:
    """E/S de disco en threadpool: no bloquea el event loop del WebSocket."""
    with open(path, "wb") as handle:
        handle.write(data)


def create_router(**dependencies):
    global MAX_FILE_SIZE, UPLOAD_DIR, PROCESSED_DIR, LIBRARY_DIR
    global audio_cache_get, audio_cache_put, cleanup_old
    global coerce_ws_chain_params, derive_mb_chain_params_from_reference
    global get_platform_target, get_preset, jobs, library
    global master_stream_to_pcm16, process_audio_with_reference
    global read_and_validate, ref_lib, resolve_input_source, run_in_threadpool
    global validate_audio_file, verify_ws_token, extract_ws_token, WS_SUBPROTOCOL, analyze_audio
    global apply_mastering_chain, apply_sidechain, build_matching_fir
    global compute_ms_eq_curves, compute_reference_eq_curve
    global compute_reference_eq_curve_ddsp, eq_high_pass, eq_parametric_band
    global apply_matching_fir, apply_ms_matching_fir
    global spectral_energy_at_bands, spectral_energy_at_bands_multires
    # FIX P2-9: matching iterativo + crest para el preview de /ws/ref-stream
    # (mismas etapas §2/§2c del render final; antes el preview hacía 1 sola
    # pasada e ignoraba iterative_eq_passes/match_crest).
    global iterative_eq_matching, match_crest_factor
    global StemParams, MixParams, process_stem, mix_and_master
    global normalize_by_lufs, run_normalize_job
    global _crop_preview, _ensure_stereo, _get_input_duration
    global _match_length
    # FIX ruff F821: agregar globals que se usan pero no estaban declarados.
    global compute_lufs_corrected_gain, STEM_LIBRARY_DIR

    # Resolve dependencies injected from app.py
    MAX_FILE_SIZE = dependencies["MAX_FILE_SIZE"]
    UPLOAD_DIR = dependencies["UPLOAD_DIR"]
    PROCESSED_DIR = dependencies["PROCESSED_DIR"]
    LIBRARY_DIR = dependencies["LIBRARY_DIR"]
    audio_cache_get = dependencies["audio_cache_get"]
    audio_cache_put = dependencies["audio_cache_put"]
    cleanup_old = dependencies["cleanup_old"]
    coerce_ws_chain_params = dependencies["coerce_ws_chain_params"]
    derive_mb_chain_params_from_reference = dependencies["derive_mb_chain_params_from_reference"]
    get_platform_target = dependencies["get_platform_target"]
    get_preset = dependencies["get_preset"]
    jobs = dependencies["jobs"]
    library = dependencies["library"]
    master_stream_to_pcm16 = dependencies["master_stream_to_pcm16"]
    process_audio_with_reference = dependencies["process_audio_with_reference"]
    read_and_validate = dependencies["read_and_validate"]
    ref_lib = dependencies["ref_lib"]
    resolve_input_source = dependencies["resolve_input_source"]
    run_in_threadpool = dependencies["run_in_threadpool"]
    validate_audio_file = dependencies["validate_audio_file"]
    verify_ws_token = dependencies["verify_ws_token"]
    extract_ws_token = dependencies["extract_ws_token"]
    WS_SUBPROTOCOL = dependencies["WS_SUBPROTOCOL"]
    analyze_audio = dependencies["analyze_audio"]
    apply_mastering_chain = dependencies["apply_mastering_chain"]
    apply_sidechain = dependencies["apply_sidechain"]
    build_matching_fir = dependencies["build_matching_fir"]
    compute_ms_eq_curves = dependencies["compute_ms_eq_curves"]
    compute_reference_eq_curve = dependencies["compute_reference_eq_curve"]
    compute_reference_eq_curve_ddsp = dependencies["compute_reference_eq_curve_ddsp"]
    eq_high_pass = dependencies["eq_high_pass"]
    eq_parametric_band = dependencies["eq_parametric_band"]
    apply_matching_fir = dependencies["apply_matching_fir"]
    apply_ms_matching_fir = dependencies["apply_ms_matching_fir"]
    spectral_energy_at_bands = dependencies["spectral_energy_at_bands"]
    spectral_energy_at_bands_multires = dependencies["spectral_energy_at_bands_multires"]
    # .get() a propósito: routers construidos en tests con deps parciales no
    # deben romper; _compute_matching cae a la pasada única si faltan.
    iterative_eq_matching = dependencies.get("iterative_eq_matching")
    match_crest_factor = dependencies.get("match_crest_factor")
    StemParams = dependencies["StemParams"]
    MixParams = dependencies["MixParams"]
    process_stem = dependencies["process_stem"]
    mix_and_master = dependencies["mix_and_master"]
    normalize_by_lufs = dependencies["normalize_by_lufs"]
    run_normalize_job = dependencies["run_normalize_job"]
    _crop_preview = dependencies["_crop_preview"]
    _ensure_stereo = dependencies["_ensure_stereo"]
    _get_input_duration = dependencies["_get_input_duration"]
    _match_length = dependencies["_match_length"]
    # FIX ruff F821: recibir de dependencies las que faltaban.
    compute_lufs_corrected_gain = dependencies["compute_lufs_corrected_gain"]
    STEM_LIBRARY_DIR = dependencies["STEM_LIBRARY_DIR"]

    # Attach for any direct access
    for key, val in dependencies.items():
        setattr(router, key, val)

    return router


# FIX ruff F821: helpers de path de stems para /mix/submit y /ws/mix-stream.
# Antes estas funciones no existían → NameError en runtime. Implementación
# basada en routers/mixer.py (que usa el mismo patrón de paths).
import glob as _glob_stem


def _mix_library_stem_path(library_id):
    """Resuelve el path de un stem en la librería persistente (STEM_LIBRARY_DIR)
    a partir de su library_id. Retorna None si no existe."""
    if not library_id:
        return None
    return library.get_path(STEM_LIBRARY_DIR, library_id)


def _mix_session_stem_path(session_id, name):
    """Resuelve el path de un stem en UPLOAD_DIR (sesión temporal).
    El upload lo guarda como mix_{session_id}_{name}.{ext} (ver mixer.py:81).
    Retorna None si no existe."""
    if not session_id or not name:
        return None
    # FIX: escapar el nombre para que corchetes/paréntesis no se interpreten
    # como wildcards de glob (mismo bugfix que mixer.py:155).
    pattern = os.path.join(UPLOAD_DIR, _glob_stem.escape(f"mix_{session_id}_{name}") + ".*")
    matches = _glob_stem.glob(pattern)
    return matches[0] if matches else None


def _resolve_mix_stem_path(session_id, name, stem_library_ids):
    """Resuelve el path de un stem: primero librería (si hay ID), luego sesión.
    Retorna None si no se encuentra en ningún lado."""
    library_id = (stem_library_ids or {}).get(name)
    if library_id:
        path = _mix_library_stem_path(library_id)
        if path and os.path.exists(path):
            return path
    return _mix_session_stem_path(session_id, name)


def run_mix_job(job_id, stem_paths, sr, s_params_dict, m_params_dict, cleanup_paths):
    """Job en background para /mix/submit: carga audios de los paths, parsea
    parámetros, ejecuta mix_and_master, guarda el resultado en PROCESSED_DIR y
    actualiza el job. Es el equivalente async del mix sync de mixer.py."""
    try:
        jobs.set_stage(job_id, "Cargando stems", progress=5, status="processing")
        stems = {}
        for name, path in stem_paths.items():
            audio, file_sr = librosa.load(path, sr=sr, mono=False)
            if audio.ndim == 1:
                audio = audio[np.newaxis, :]
            stems[name] = audio

        jobs.set_stage(job_id, "Procesando stems", progress=15)
        # Parsear parámetros: s_params_dict es {nombre: {campos StemParams}},
        # m_params_dict es {campos MixParams}.
        stem_params = {}
        for name, p_dict in (s_params_dict or {}).items():
            if isinstance(p_dict, dict):
                stem_params[name] = StemParams(name=name, **{k: v for k, v in p_dict.items() if hasattr(StemParams, k)})
        mix_params = MixParams(**{k: v for k, v in (m_params_dict or {}).items() if hasattr(MixParams, k)})

        def _progress_cb(pct, stage):
            jobs.set_stage(job_id, stage, progress=int(20 + pct * 0.7))

        jobs.set_stage(job_id, "Mezclando y masterizando", progress=20)
        result = mix_and_master(stems, sr, stem_params, mix_params, progress_cb=_progress_cb)

        # Guardar el resultado en PROCESSED_DIR
        output_path = os.path.join(PROCESSED_DIR, f"mix_{job_id}.wav")
        sf.write(output_path, result.get("audio", np.zeros(2)), sr) if "audio" in result else None

        jobs.set_stage(job_id, "Finalizado", progress=100, status="done")
        jobs.update_job(job_id, output_path=output_path, result=result)
    except Exception as e:
        logger.exception("Error en run_mix_job %s: %s", job_id, e)
        jobs.mark_failed(job_id, f"Error en mix: {e}")
    finally:
        # Cleanup de archivos temporales de sesión (no de librería).
        for p in (cleanup_paths or []):
            try:
                if p and os.path.exists(p):
                    os.remove(p)
            except Exception:
                pass


@router.websocket("/ws/master-stream")
async def ws_master_stream(websocket: WebSocket):
    token = extract_ws_token(websocket)
    if not verify_ws_token(token):
        await websocket.close(code=4001)
        return
    await websocket.accept(subprotocol=WS_SUBPROTOCOL)
    tmp_path = None
    try:
        config_msg = await websocket.receive_json()
        chunk_seconds = _sanitize_chunk_seconds(config_msg.get("chunk_seconds", WS_PREVIEW_CHUNK_SEC))
        preset_name = config_msg.get("preset")
        platform = config_msg.get("platform_target")
        preview_seconds_stream = config_msg.get("preview_seconds")
        stream_pcm_format = str(config_msg.get("stream_pcm_format", "int16")).lower()
        if stream_pcm_format not in ("int16", "pcm24", "float32"):
            stream_pcm_format = "int16"
        # session_id identifica el archivo actual en el caché del servidor.
        # El cliente lo genera al cargar un archivo (crypto.randomUUID()) y lo
        # envía en cada preview del mismo archivo para evitar re-subir los bytes.
        session_id = config_msg.get("session_id")
        # library_id: el archivo ya vive en LIBRARY_DIR (subido antes desde el
        # panel de librería). Si viene y no hay cache aún para este session_id,
        # se lee directo del disco del servidor — el cliente no manda bytes.
        library_id = config_msg.get("library_id")

        chain_params = {k: v for k, v in config_msg.items() if k not in (
            "chunk_seconds", "preset", "platform_target", "preview_seconds", "type",
            "session_id", "library_id", "stream_pcm_format",
        )}
        if preset_name:
            chain_params = {**get_preset(preset_name), **chain_params}
            chain_params.pop("label", None)
        if platform:
            platform_target_data = get_platform_target(platform)
            if not platform_target_data or "lufs" not in platform_target_data:
                raise ValueError(f"Plataforma '{platform}' no tiene configuración de LUFS válida")
            chain_params["use_lufs_normalize"] = True
            chain_params["target_lufs"] = platform_target_data["lufs"]
        chain_params = coerce_ws_chain_params(chain_params)

        # ── Audio: intentar reusar del caché antes de pedir el upload ─────────
        audio = sr = None
        # FIX (recomendación LANDR-gap #4): LUFS integrado del TRACK COMPLETO.
        # Se mide UNA vez en el primer load (antes del crop) y se cachea junto
        # al extracto; los previews siguientes (cache hit) lo reusan para que
        # la corrección de LUFS del preview apunte al nivel real del track y
        # no al del extracto de 10 s.
        full_track_lufs = None

        if session_id:
            cached = audio_cache_get(session_id)
            if cached is not None:
                audio, sr = cached
                full_track_lufs = audio_cache_get_full_lufs(session_id)
                # Avisamos al cliente: puede saltarse el upload de bytes.
                # El cliente responde {"event":"params_only"} y no envía binarios.
                await websocket.send_json({"event": "use_cache"})

        if audio is None and library_id:
            lib_path = library.get_path(LIBRARY_DIR, library_id)
            if lib_path is None:
                await websocket.send_json({
                    "event": "error",
                    "message": "Archivo de la librería no encontrado (¿se borró?).",
                })
                return
            # librosa.load es CPU-bound → threadpool para no bloquear el event loop.
            audio, sr = await run_in_threadpool(librosa.load, lib_path, sr=None, mono=False)
            if audio.ndim == 1:
                audio = audio[np.newaxis, :]
            # FIX LANDR-gap #4: medir el LUFS del track COMPLETO antes del crop.
            try:
                full_track_lufs = await run_in_threadpool(
                    mastering_measure_lufs_integrated, audio, sr
                )
            except Exception:
                full_track_lufs = None
            preview_window = float(preview_seconds_stream) if preview_seconds_stream else 10.0
            audio = _crop_preview(audio, sr, preview_window)
            if session_id:
                audio_cache_put(session_id, audio, sr, full_lufs=full_track_lufs)
            # Igual que con el caché: el cliente no necesita mandar bytes.
            await websocket.send_json({"event": "use_cache"})

        if audio is None:
            # No hay caché ni library_id utilizable → hace falta el archivo.
            # BUGFIX: antes el cliente empezaba a mandar los bytes del
            # archivo en cuanto abría el WebSocket, SIN esperar ninguna
            # confirmación del servidor — por eso "use_cache" nunca ahorraba
            # banda de verdad: el cliente igual mandaba todo en paralelo.
            # Este evento explícito es la señal que el cliente ahora espera
            # antes de leer/enviar el archivo (ver index.html, ws.onmessage).
            await websocket.send_json({"event": "need_upload"})
            # Recibir el archivo en trozos (igual que antes).
            audio_chunks = []
            total_size = 0
            while True:
                message = await websocket.receive()
                if message.get("bytes") is not None:
                    chunk = message["bytes"]
                    total_size += len(chunk)
                    if total_size > MAX_FILE_SIZE:
                        await websocket.send_json({
                            "event": "error",
                            "message": f"Archivo demasiado grande. Máximo: {MAX_FILE_SIZE // 1024 // 1024} MB",
                        })
                        return
                    audio_chunks.append(chunk)
                elif message.get("text") is not None:
                    try:
                        ctrl = json.loads(message["text"])
                    except Exception:
                        ctrl = {}
                    # "upload_complete" = flujo viejo; "params_only" = flujo nuevo con caché
                    if ctrl.get("event") in ("upload_complete", "params_only"):
                        break
                elif message.get("type") == "websocket.disconnect":
                    return
                else:
                    break

            # E/S y concatenación en threadpool: antes bloqueaban el event loop
            # con hasta 300 MB, deteniendo los chunks de TODOS los streams.
            audio_bytes = await run_in_threadpool(_join_chunks, audio_chunks)
            if not audio_bytes:
                await websocket.send_json({"event": "error", "message": "No se recibió audio."})
                return

            tmp_path = os.path.join(UPLOAD_DIR, f"stream_{uuid.uuid4().hex}")
            await run_in_threadpool(_write_bytes_to_path, tmp_path, audio_bytes)

            # librosa.load es CPU-bound → threadpool para no bloquear el event loop.
            audio, sr = await run_in_threadpool(librosa.load, tmp_path, sr=None, mono=False)
            if audio.ndim == 1:
                audio = audio[np.newaxis, :]

            # FIX (recomendación LANDR-gap #4): medir el LUFS del track
            # COMPLETO antes del crop — la corrección de LUFS del preview
            # apunta al nivel real del track, no al del extracto.
            try:
                full_track_lufs = await run_in_threadpool(
                    mastering_measure_lufs_integrated, audio, sr
                )
            except Exception:
                full_track_lufs = None

            # Recortar el preview ANTES de cachear: así todos los previews
            # siguientes (mismo session_id, distintos parámetros) usan exactamente
            # el mismo extracto sin volver a recortar.
            preview_window = float(preview_seconds_stream) if preview_seconds_stream else 10.0
            audio = _crop_preview(audio, sr, preview_window)

            # Guardar en caché para los próximos previews de esta sesión.
            if session_id:
                audio_cache_put(session_id, audio, sr, full_lufs=full_track_lufs)

        chain_params.pop("output_format", None)
        chain_params.pop("preview_seconds", None)

        # FIX (recomendación LANDR-gap #1 — paridad preview↔render): este loop
        # forzaba bypass=True en 4 etapas "para perf", pero los defaults de
        # apply_mastering_chain ya son True para esas mismas etapas — es decir
        # era un NO-OP frente al render final, que sólo servía para FORZAR la
        # divergencia si algún default de la cadena cambiara en el futuro.
        # Se elimina: preview y render comparten UNA fuente de verdad (los
        # defaults de la cadena + lo que el usuario mande explícito). Si el
        # usuario activa NR/de-esser/resonancias/tonal balance, el preview
        # ahora corre exactamente lo mismo que el master final. La paridad de
        # continuidad con las etolas pesadas habilitadas está cubierta por
        # tests/test_parity_golden.py (chunked vs single-pass, rms < 0.01).

        # BUGFIX: apply_mastering_chain (lo que corre por chunk) ignora
        # use_lufs_normalize/target_peak/target_lufs — esos campos no hacen
        # nada dentro de la cadena en sí. Antes esto significaba que
        # "Normalizar por LUFS" no tenía ningún efecto en el preview en vivo,
        # aunque sí funcionara en el archivo final (/master, /master/sync,
        # /preview pasan por process_audio, que sí corre el safety check).
        # Acá se corre el mismo safety check UNA vez, en batch, sobre el
        # audio ya recortado al preview — no por chunk, porque sería carísimo
        # y generaría saltos de gain audibles en tiempo real — y el
        # input_gain_db corregido resultante es el que se usa para generar
        # todos los chunks del stream.
        # PERF: compute_lufs_corrected_gain analiza el audio completo — antes
        # bloqueaba el inicio del stream. Con la cadena liviana del preview (los
        # 4 bypasses de arriba) mide ~0.18s en 10s de audio (verificado), así
        # que ahora se awaitea con timeout corto (LUFS_AWAIT_TIMEOUT) y el gain
        # se hornea como input_gain_db ANTES del stream: el chain limiter ve el
        # nivel corregido desde el chunk 0. Si el future no resuelve a tiempo
        # (hardware lento), el fallback post-chain con soft-knee aplica el gain
        # cuando llega (path degradado, igual que antes).
        _lufs_gain_ready = False
        _lufs_gain_db = 0.0
        if chain_params.get("use_lufs_normalize"):
            target_lufs_val = float(chain_params.get("target_lufs", -14.0))
            _lufs_fut = asyncio.ensure_future(run_in_threadpool(
                compute_lufs_corrected_gain, audio, sr, dict(chain_params), target_lufs_val,
                full_track_lufs=full_track_lufs,
            ))
        else:
            _lufs_fut = None

        # ── FIX (signal-flow): bake LUFS gain into the chain BEFORE streaming ──
        # The corrected input_gain_db must reach the chain LIMITER (last stage
        # of apply_mastering_chain, mastering.py:4215) so it limits the
        # CORRECTED level. Before this, the gain was applied to the PCM bytes
        # AFTER the chain (post-chain soft-knee below), so the limiter never saw
        # the corrected level → wrong limiting when gain > 0 boosts quiet
        # material, AND an audible level step mid-stream when the LUFS future
        # resolved (chunk N-1 had no gain, chunk N jumped to the gain).
        #
        # Now we await the LUFS future with a short timeout and bake the
        # corrected input_gain_db into chain_params BEFORE creating the chunk
        # generator, so every chunk (from chunk 0) is limited at the corrected
        # level. The light preview chain (stream bypasses nr/dyneq/reso/
        # tonal_balance all on by default, lines above) makes
        # compute_lufs_corrected_gain ~0.18s on a 10s preview (measured on this
        # box, 44.1k, warm numba JIT; ~0.38s cold), so the await is well under
        # the 1.0s timeout on normal hardware and stream-start latency is
        # unaffected for the common case.
        #
        # asyncio.wait (NOT wait_for) is used so the future is NOT cancelled on
        # timeout: the post-chain soft-knee fallback below still picks it up if
        # it resolves later. wait_for would cancel the future, and the
        # fallback's `_lufs_fut.result()` would raise CancelledError — a
        # BaseException, not caught by `except Exception` at the fallback —
        # which would break the stream.
        LUFS_AWAIT_TIMEOUT = 1.0  # 5x the measured ~0.18s steady-state margin
        if _lufs_fut is not None:
            try:
                _done, _pending = await asyncio.wait(
                    [_lufs_fut], timeout=LUFS_AWAIT_TIMEOUT
                )
                if _lufs_fut in _done:
                    try:
                        corrected_gain, lufs_notes = _lufs_fut.result()
                        # Bake the corrected gain into the chain so the limiter
                        # sees the corrected level. compute_lufs_corrected_gain
                        # returns the TOTAL input_gain_db (user trim + LUFS
                        # correction), so this replaces — does not double-apply.
                        chain_params["input_gain_db"] = float(corrected_gain)
                        # Mark ready with 0.0 so the post-chain soft-knee block
                        # below is SKIPPED (gain already baked into the chain).
                        # The lufs_safety event is sent here, before the stream,
                        # so the client shows the corrected gain from chunk 0.
                        _lufs_gain_ready = True
                        _lufs_gain_db = 0.0
                        await websocket.send_json({
                            "event": "lufs_safety",
                            "target_lufs": round(target_lufs_val, 2),
                            "corrected_input_gain_db": round(corrected_gain, 2),
                            "notes": lufs_notes,
                        })
                    except Exception:
                        # Future resolved with an error → no LUFS correction
                        # available; fall through to stream without gain.
                        _lufs_fut = None
                # else: timed out → _lufs_fut still pending. The post-chain
                # fallback loop below applies the gain (with soft-knee) when it
                # resolves — i.e. the previous behavior. Stream starts now.
            except Exception:
                _lufs_fut = None

        chunk_gen = master_stream_to_pcm16(audio, sr, chunk_seconds=chunk_seconds,
                                          pcm_format=stream_pcm_format,
                                          prefetch=WS_PREFETCH_CHUNKS, **chain_params)
        _SENTINEL = object()

        def _next_ws_chunk():
            try:
                return next(chunk_gen)
            except StopIteration:
                return _SENTINEL

        while True:
            # Aplicar gain LUFS en cuanto esté listo (sin bloquear el stream)
            # BUGFIX: antes se recreaba chunk_gen, lo que causaba repetición/pérdida de chunks.
            # Ahora solo almacenamos el gain y lo aplicamos al PCM ya generado.
            if _lufs_fut is not None and _lufs_fut.done() and not _lufs_gain_ready:
                try:
                    corrected_gain, lufs_notes = _lufs_fut.result()
                    _lufs_gain_db = corrected_gain
                    _lufs_gain_ready = True
                    await websocket.send_json({
                        "event": "lufs_safety",
                        "target_lufs": round(target_lufs_val, 2),
                        "corrected_input_gain_db": round(corrected_gain, 2),
                        "notes": lufs_notes,
                    })
                except Exception:
                    _lufs_fut = None
            item = await run_in_threadpool(_next_ws_chunk)
            if item is _SENTINEL:
                break
            pcm_bytes, metrics = item

            # Aplicar gain LUFS si está listo (solo después de que se calcule)
            if _lufs_gain_ready and abs(_lufs_gain_db) > 0.01:
                gain_linear = 10.0 ** (_lufs_gain_db / 20.0)
                # Fix #5 (re-pass): soft-knee safety net para TODOS los formatos
                # (int16, float32, pcm24), no solo float32. Antes int16 y pcm24
                # hard-clippeaban (fold-back aliasing en boost positivo). El soft-knee
                # es identity para |x|<=0.98, asymptote a 1.0 (no fold-back).
                # NOTA: este bloque es ahora el FALLBACK (path de timeout/error).
                # El path principal (fix arquitectural de signal-flow) hornea
                # input_gain_db en chain_params ANTES de crear el chunk_gen (ver
                # LUFS_AWAIT_TIMEOUT arriba), así que el chain limiter ya ve el
                # nivel corregido y este bloque se saltea (_lufs_gain_db=0.0).
                # Solo se llega acá si el LUFS future no resolvió dentro del
                # timeout (hardware lento) o tiró excepción — el gain se aplica
                # post-chain con soft-knee como antes (limiting aproximado, pero
                # sin fold-back). Es el degradado graceful, no el path normal.
                _KNEE = 0.98
                if stream_pcm_format == "int16":
                    pcm_data = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
                    _scaled = pcm_data * gain_linear
                    _abs_scaled = np.abs(_scaled)
                    pcm_data = np.sign(_scaled) * np.where(
                        _abs_scaled > _KNEE,
                        1.0 - (1.0 - _KNEE) * np.exp(-(_abs_scaled - _KNEE)),
                        _abs_scaled,
                    )
                    # BUGFIX (mismo que streaming_engine._to_pcm): `.astype(np.int16)`
                    # trunca hacia cero — se redondea antes del cast.
                    pcm_bytes = np.rint(pcm_data * 32767.0).astype(np.int16).tobytes()
                elif stream_pcm_format == "float32":
                    pcm_data = np.frombuffer(pcm_bytes, dtype=np.float32)
                    _scaled = pcm_data * gain_linear
                    _abs_scaled = np.abs(_scaled)
                    pcm_data = np.sign(_scaled) * np.where(
                        _abs_scaled > _KNEE,
                        1.0 - (1.0 - _KNEE) * np.exp(-(_abs_scaled - _KNEE)),
                        _abs_scaled,
                    )
                    pcm_bytes = pcm_data.astype(np.float32).tobytes()
                elif stream_pcm_format == "pcm24":
                    # Fix #9 (re-pass): pcm24 decode roto — antes solo leía 2 bytes
                    # (bytes 1,2) y cast a int16, perdiendo byte 0 y el signo/MSB.
                    # Ahora lee los 3 bytes little-endian con sign extension.
                    pcm_u8 = np.frombuffer(pcm_bytes, dtype=np.uint8).reshape(-1, 3)
                    # 24-bit LE signed: byte0=LSB, byte1=mid, byte2=MSB (signed)
                    audio24 = (pcm_u8[:, 0].astype(np.int32)
                               | (pcm_u8[:, 1].astype(np.int32) << 8)
                               | (pcm_u8[:, 2].astype(np.int32) << 16))
                    # Sign extension: si bit 23 set, restar 2^24
                    audio24 = np.where(audio24 >= (1 << 23), audio24 - (1 << 24), audio24)
                    audio24_f = audio24.astype(np.float32) / 8388608.0  # normalize to [-1, 1)
                    _scaled = audio24_f * gain_linear
                    _abs_scaled = np.abs(_scaled)
                    _clipped = np.sign(_scaled) * np.where(
                        _abs_scaled > _KNEE,
                        1.0 - (1.0 - _KNEE) * np.exp(-(_abs_scaled - _KNEE)),
                        _abs_scaled,
                    )
                    # Re-encode a 24-bit LE
                    q = np.rint(_clipped * 8388607.0).astype(np.int32)
                    u = q.astype(np.uint32)
                    out_u8 = np.empty(u.size * 3, dtype=np.uint8)
                    out_u8[0::3] = (u & 0xFF).astype(np.uint8)
                    out_u8[1::3] = ((u >> 8) & 0xFF).astype(np.uint8)
                    out_u8[2::3] = ((u >> 16) & 0xFF).astype(np.uint8)
                    pcm_bytes = out_u8.tobytes()
                else:
                    raise ValueError(f"Unsupported pcm_format: {stream_pcm_format}")

            await websocket.send_json({"event": "chunk", "metrics": metrics, "sample_rate": sr, "channels": int(audio.shape[0])})
            await websocket.send_bytes(pcm_bytes)

        await websocket.send_json({"event": "done"})

    except WebSocketDisconnect:
        pass
    except Exception as e:
        logger.exception("WebSocket error: %s", e)
        try:
            await websocket.send_json({"event":"error","message":"Error interno en el stream"})
        except Exception:
            pass  # socket ya cerrado: no enmascarar la excepción original
    finally:
        # El safety-check LUFS puede quedar pending si venció el timeout o el
        # cliente desconectó. Cancelarlo y esperarlo evita trabajo huérfano y
        # el warning "Task was destroyed but it is pending" al apagar.
        _pending_lufs = locals().get("_lufs_fut")
        if _pending_lufs is not None and not _pending_lufs.done():
            _pending_lufs.cancel()
            await asyncio.gather(_pending_lufs, return_exceptions=True)
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)


# ─── WebSocket: preview en tiempo real con referencia ─────────────────────────
# Flujo:
#   1. Cliente envía JSON de config (params de matching + band_gains_db)
#   2. Servidor responde need_upload / use_cache para el archivo PROPIO
#   3. Cliente responde need_upload_ref / use_cache_ref para la REFERENCIA
#   4. Servidor calcula EQ de matching FIR UNA VEZ contra la referencia
#   5. Aplica ganancias manuales por banda (band_gains_db)
#   6. Hace streaming del audio procesado chunk a chunk (PCM16 + métricas)
#
# Preview: siempre 10 segundos a partir del segundo 40 (o desde el inicio
# si la pista es más corta). El mismo fragmento se reutiliza mientras no
# cambie el session_id, asegurando comparación consistente entre distintas
# configuraciones de sliders.

PREVIEW_START_SEC = 40.0
PREVIEW_DURATION_SEC = 10.0

def _crop_ref_preview(audio: np.ndarray, sr: int,
                      start_sec: float = PREVIEW_START_SEC,
                      duration_sec: float = PREVIEW_DURATION_SEC) -> np.ndarray:
    """Recorta `duration_sec` segundos a partir de `start_sec`.
    Si la pista es más corta que start_sec, arranca desde 0.
    Siempre devuelve exactamente duration_sec segundos (o el total si es más corto)."""
    total = audio.shape[-1]
    start_sample = int(min(start_sec, max(0.0, total / sr - duration_sec)) * sr)
    end_sample = min(start_sample + int(duration_sec * sr), total)
    return audio[:, start_sample:end_sample]

@router.websocket("/ws/ref-stream")
async def ws_ref_stream(websocket: WebSocket):
    """Preview en tiempo real del match por referencia con sliders de banda."""
    token = extract_ws_token(websocket)
    if not verify_ws_token(token):
        await websocket.close(code=4001)
        return
    await websocket.accept(subprotocol=WS_SUBPROTOCOL)
    tmp_src = tmp_ref = None
    try:
        # ── 1. Configuración ───────────────────────────────────────────────────
        cfg = await websocket.receive_json()

        session_id     = cfg.get("session_id")      # caché del archivo propio
        ref_session_id = cfg.get("ref_session_id")  # caché de la referencia
        library_id     = cfg.get("library_id")
        ref_library_id = cfg.get("ref_library_id")
        # FIX (informe DSP agente 2): default unificado a WS_PREVIEW_CHUNK_SEC
        # (era 2.0 hardcodeado acá y 1.0 en master-stream — inconsistencia;
        # el FE siempre manda 1.0 explícito así que esto sólo afecta a
        # clientes que no mandan el campo). Clamp de sanidad igual que los
        # demás endpoints.
        chunk_seconds  = _sanitize_chunk_seconds(cfg.get("chunk_seconds", WS_PREVIEW_CHUNK_SEC))

        # Parámetros de matching
        # FIX P2-9: defaults alineados con process_audio_with_reference
        # (boost 4.0 / cut -6.0 / blend 0.55; antes 6.0/-9.0/0.75 = preview
        # más agresivo que el render final cuando el FE no mandaba el valor).
        eq_bands        = int(cfg.get("eq_bands", 28))
        eq_max_boost    = float(cfg.get("eq_max_boost_db", 4.0))
        eq_max_cut      = float(cfg.get("eq_max_cut_db", -6.0))
        eq_q            = float(cfg.get("eq_q", 1.3))
        eq_blend        = float(cfg.get("eq_match_blend", 0.55))
        eq_fit_method   = str(cfg.get("eq_fit_method", "heuristic"))
        ms_eq_matching  = bool(cfg.get("ms_eq_matching", True))
        hp_cutoff       = float(cfg.get("hp_cutoff", 30.0))
        band_gains_db   = cfg.get("band_gains_array") or cfg.get("band_gains_db") or []
        # FIX P2-9: pasadas iterativas de EQ (el FE las mandaba y el handler
        # WS las descartaba → preview 1 pasada vs final N). Clamp a un rango
        # útil para preview en vivo; el render final no clampa.
        try:
            eq_passes = int(cfg.get("iterative_eq_passes", 2))
        except (TypeError, ValueError):
            eq_passes = 2
        eq_passes = max(1, min(6, eq_passes))
        # FIX P2-9: toggles de match que SÍ tienen etapa en el preview.
        match_dynamics  = bool(cfg.get("match_dynamics", True))
        match_crest     = bool(cfg.get("match_crest", True))
        try:
            crest_amount = float(np.clip(float(cfg.get("crest_amount", 0.35)), 0.0, 1.0))
        except (TypeError, ValueError):
            crest_amount = 0.35

        # FIX (recomendación LANDR-gap #2): las 7 etapas de match que antes
        # sólo existían en el render final ahora se aplican al preview (una
        # vez sobre el extracto, mismas funciones de producción — ver
        # apply_reference_match_stages_preview). Defaults = los de
        # process_audio_with_reference.
        match_loudness  = bool(cfg.get("match_loudness", True))
        match_stereo_width = bool(cfg.get("match_stereo_width", True))
        match_transient = bool(cfg.get("match_transient", True))
        match_sub_bass  = bool(cfg.get("match_sub_bass", True))
        match_desser    = bool(cfg.get("match_desser", True))
        match_saturation = bool(cfg.get("match_saturation", False))
        match_spectral_dynamics = bool(cfg.get("match_spectral_dynamics", False))
        transient_mode  = str(cfg.get("transient_mode", "envelope"))
        try:
            stereo_blend = float(cfg.get("stereo_blend", 0.65))
        except (TypeError, ValueError):
            stereo_blend = 0.65
        premium_vocal_protect = bool(cfg.get("premium_vocal_protect", True))
        premium_match_profile = str(cfg.get("premium_match_profile", "balanced"))
        try:
            spectral_dynamics_amount = float(cfg.get("spectral_dynamics_amount", 0.45))
            spectral_dynamics_bins = int(cfg.get("spectral_dynamics_bins", 4))
        except (TypeError, ValueError):
            spectral_dynamics_amount, spectral_dynamics_bins = 0.45, 4
        try:
            eq_smooth_window = int(cfg.get("eq_smooth_window", 3))
        except (TypeError, ValueError):
            eq_smooth_window = 3
        adaptive_loudness_weighting = bool(cfg.get("adaptive_loudness_weighting", True))
        try:
            loudness_sensitivity_amount = float(cfg.get("loudness_sensitivity_amount", 0.65))
        except (TypeError, ValueError):
            loudness_sensitivity_amount = 0.65
        try:
            loudness_target_lufs = (float(cfg["loudness_target_lufs"])
                                    if cfg.get("loudness_target_lufs") is not None else None)
        except (TypeError, ValueError):
            loudness_target_lufs = None
        try:
            max_target_lufs = float(cfg.get("max_target_lufs", -12.0))
        except (TypeError, ValueError):
            max_target_lufs = -12.0
        # FIX P2-9 (mecanismo conservado): lista de toggles SIN etapa en el
        # preview. Desde LANDR-gap #2 las 7 etapas históricas se aplican, así
        # que la lista queda vacía por defecto — el mecanismo queda como
        # hook honesto para etapas futuras que sólo existan en el render.
        _PREVIEW_UNSUPPORTED_TOGGLES: tuple = ()
        not_applied_in_preview = [
            name for name in _PREVIEW_UNSUPPORTED_TOGGLES
            if cfg.get(name) is True or str(cfg.get(name)).lower() == "true"
        ]

        # ── 2. Cargar archivo PROPIO ───────────────────────────────────────────
        audio = sr = None

        if session_id:
            cached = audio_cache_get(session_id)
            if cached is not None:
                audio, sr = cached
                await websocket.send_json({"event": "use_cache"})

        if audio is None and library_id:
            lib_path = library.get_path(LIBRARY_DIR, library_id)
            if lib_path is None:
                await websocket.send_json({"event": "error", "message": "Archivo propio no encontrado en librería."})
                return
            audio, sr = await run_in_threadpool(librosa.load, lib_path, sr=None, mono=False)
            if audio.ndim == 1:
                audio = audio[np.newaxis, :]
            audio = _crop_ref_preview(audio, sr)
            if session_id:
                audio_cache_put(session_id, audio, sr)
            await websocket.send_json({"event": "use_cache"})

        if audio is None:
            await websocket.send_json({"event": "need_upload"})
            chunks, total_size = [], 0
            while True:
                msg = await websocket.receive()
                if msg.get("bytes"):
                    total_size += len(msg["bytes"])
                    if total_size > MAX_FILE_SIZE:
                        await websocket.send_json({"event": "error", "message": "Archivo demasiado grande."})
                        return
                    chunks.append(msg["bytes"])
                elif msg.get("text"):
                    ctrl = json.loads(msg["text"])
                    ev = ctrl.get("event")
                    if ev == "upload_complete":
                        break
                    # FIX P2-10: un `params_only` con 0 bytes es un ack
                    # rezagado de una fase `use_cache` anterior (el FE lo
                    # manda apenas recibe use_cache/use_cache_ref y puede
                    # llegar a este loop antes que el binario). Cortar acá
                    # truncaba la subida en silencio ("No se recibió
                    # audio."). Con bytes ya recibidos sí cierra el upload.
                    if ev == "params_only" and chunks:
                        break
                elif msg.get("type") == "websocket.disconnect":
                    return
            audio_bytes = await run_in_threadpool(_join_chunks, chunks)
            if not audio_bytes:
                await websocket.send_json({"event": "error", "message": "No se recibió audio."})
                return
            tmp_src = os.path.join(UPLOAD_DIR, f"refws_src_{uuid.uuid4().hex}")
            await run_in_threadpool(_write_bytes_to_path, tmp_src, audio_bytes)
            audio, sr = await run_in_threadpool(librosa.load, tmp_src, sr=None, mono=False)
            if audio.ndim == 1:
                audio = audio[np.newaxis, :]
            audio = _crop_ref_preview(audio, sr)
            if session_id:
                audio_cache_put(session_id, audio, sr)

        # ── 3. Cargar REFERENCIA ───────────────────────────────────────────────
        ref_audio = ref_sr = None

        if ref_session_id:
            cached_ref = audio_cache_get(ref_session_id)
            if cached_ref is not None:
                ref_audio, ref_sr = cached_ref
                await websocket.send_json({"event": "use_cache_ref"})

        if ref_audio is None and ref_library_id:
            lib_ref_path = library.get_path(LIBRARY_DIR, ref_library_id)
            if lib_ref_path is None:
                await websocket.send_json({"event": "error", "message": "Referencia no encontrada en librería."})
                return
            ref_audio, ref_sr = await run_in_threadpool(librosa.load, lib_ref_path, sr=None, mono=False)
            if ref_audio.ndim == 1:
                ref_audio = ref_audio[np.newaxis, :]
            # Guardar solo el extracto en caché (matching sigue usando la pista
            # completa): el caché limita entradas, no bytes → una referencia
            # entera podía ocupar ~100 MB por sesión (F5).
            if ref_session_id:
                audio_cache_put(ref_session_id, _crop_ref_preview(ref_audio, ref_sr), ref_sr)
            await websocket.send_json({"event": "use_cache_ref"})

        if ref_audio is None:
            await websocket.send_json({"event": "need_upload_ref"})
            ref_chunks, ref_total = [], 0
            while True:
                msg = await websocket.receive()
                if msg.get("bytes"):
                    ref_total += len(msg["bytes"])
                    if ref_total > MAX_FILE_SIZE:
                        await websocket.send_json({"event": "error", "message": "Referencia demasiado grande."})
                        return
                    ref_chunks.append(msg["bytes"])
                elif msg.get("text"):
                    ctrl = json.loads(msg["text"])
                    ev = ctrl.get("event")
                    if ev == "upload_complete":
                        break
                    # FIX P2-10: ver loop de arriba. Este es el caso reporte:
                    # archivo propio en caché (FE manda params_only) +
                    # referencia que necesita upload → el params_only era el
                    # primer mensaje de este loop y cortaba con 0 bytes.
                    if ev == "params_only" and ref_chunks:
                        break
                elif msg.get("type") == "websocket.disconnect":
                    return
            ref_bytes = await run_in_threadpool(_join_chunks, ref_chunks)
            if not ref_bytes:
                await websocket.send_json({"event": "error", "message": "No se recibió referencia."})
                return
            tmp_ref = os.path.join(UPLOAD_DIR, f"refws_ref_{uuid.uuid4().hex}")
            await run_in_threadpool(_write_bytes_to_path, tmp_ref, ref_bytes)
            ref_audio, ref_sr = await run_in_threadpool(librosa.load, tmp_ref, sr=None, mono=False)
            if ref_audio.ndim == 1:
                ref_audio = ref_audio[np.newaxis, :]
            if ref_session_id:
                audio_cache_put(ref_session_id, _crop_ref_preview(ref_audio, ref_sr), ref_sr)

        # ── 4. Calcular EQ de matching FIR contra la referencia ───────────────
        await websocket.send_json({"event": "analyzing", "message": "Calculando EQ de matching..."})

        def _compute_matching(audio, sr, ref_audio, ref_sr):
            nyquist  = min(sr, ref_sr) / 2.0
            max_freq = float(np.clip(min(20000.0, nyquist - 100.0), 200.0, nyquist - 1.0))
            edges    = np.logspace(np.log10(20.0), np.log10(max_freq), eq_bands + 1)
            band_edges = list(zip(edges[:-1].tolist(), edges[1:].tolist()))
            centers  = [float(np.sqrt(lo * hi)) for lo, hi in band_edges]
            src_bands_db = spectral_energy_at_bands(audio, sr, band_edges)
            ref_bands_db = spectral_energy_at_bands(ref_audio, ref_sr, band_edges)
            if eq_fit_method == "ddsp":
                src_mr = spectral_energy_at_bands_multires(audio, sr, band_edges)
                ref_mr = spectral_energy_at_bands_multires(ref_audio, ref_sr, band_edges)
                curve  = compute_reference_eq_curve_ddsp(src_mr, ref_mr, centers,
                                                          max_boost_db=eq_max_boost,
                                                          max_cut_db=eq_max_cut)
            else:
                curve = compute_reference_eq_curve(src_bands_db, ref_bands_db, centers,
                                                   max_boost_db=eq_max_boost,
                                                   max_cut_db=eq_max_cut,
                                                   blend=eq_blend)
            processed = eq_high_pass(audio, sr, cutoff_hz=hp_cutoff)
            _is_ms = ms_eq_matching and processed.ndim == 2 and processed.shape[0] == 2
            if eq_passes > 1 and iterative_eq_matching is not None:
                # FIX P2-9: mismas N pasadas iterativas que el render final
                # (process_audio_with_reference §2). Antes el preview hacía
                # siempre 1 pasada aunque el usuario eligiera 3 en el slider.
                processed = iterative_eq_matching(
                    processed, sr, ref_audio, ref_sr,
                    band_edges=band_edges, centers=centers,
                    passes=eq_passes,
                    max_boost_db=eq_max_boost, max_cut_db=eq_max_cut,
                    eq_fit_method=eq_fit_method, eq_q=eq_q,
                    ms_mode=bool(_is_ms),
                )
                # Curva para matching_ready = residuo de la última pasada
                # (blend 0.20), espejo del reporte del render final §2.
                if _is_ms:
                    curve_mid, _curve_side = compute_ms_eq_curves(
                        processed, sr, ref_audio, ref_sr,
                        band_edges=band_edges, centers=centers,
                        max_boost_db=eq_max_boost, max_cut_db=eq_max_cut,
                        blend=0.20, eq_fit_method=eq_fit_method,
                    )
                    curve = curve_mid
                else:
                    src_final = spectral_energy_at_bands(processed, sr, band_edges)
                    curve = compute_reference_eq_curve(
                        src_final, ref_bands_db, centers,
                        max_boost_db=eq_max_boost, max_cut_db=eq_max_cut, blend=0.20)
            elif _is_ms:
                src_mr_ms = src_mr if eq_fit_method == "ddsp" else None
                ref_mr_ms = ref_mr if eq_fit_method == "ddsp" else None
                curve_mid, curve_side = compute_ms_eq_curves(
                    processed, sr, ref_audio, ref_sr,
                    band_edges=band_edges, centers=centers,
                    max_boost_db=eq_max_boost, max_cut_db=eq_max_cut,
                    blend=eq_blend, eq_fit_method=eq_fit_method,
                    src_bands_multires=src_mr_ms, ref_bands_multires=ref_mr_ms,
                )
                processed = apply_ms_matching_fir(processed, sr, curve_mid, curve_side, eq_q=eq_q)
                curve = curve_mid  # para el evento matching_ready / reporte (Mid es la más representativa)
            else:
                fir_taps = build_matching_fir(curve, sr, precision=eq_q)
                processed = apply_matching_fir(processed, sr, fir_taps)
            # FIX P2-9: crest factor matching (§2c del render final). El
            # preview no lo aplicaba: misma etapa, mismos parámetros.
            if match_crest and match_crest_factor is not None:
                processed = match_crest_factor(
                    processed, sr, ref_audio, ref_sr,
                    amount=crest_amount, band_mode=True,
                )
            # Ganancias manuales por banda — array dinámico [{freq_hz, gain_db}]
            n = len(band_gains_db)
            auto_q = float(max(0.7, min(2.0, 0.5 + (n / 28.0) * 1.5))) if n else 1.0
            for entry in band_gains_db:
                freq_hz = float(entry.get("freq_hz", 0))
                gain    = float(entry.get("gain_db", 0.0))
                if freq_hz >= 10 and abs(gain) >= 0.1:
                    processed = eq_parametric_band(processed, sr, freq=freq_hz, gain_db=gain, q=auto_q)
            return processed, curve

        audio_matched, eq_curve = await run_in_threadpool(_compute_matching, audio, sr, ref_audio, ref_sr)

        # ── 4a. FIX (recomendación LANDR-gap #2): etapas de match del render ──
        # final aplicadas UNA vez sobre el extracto matcheado — mismas
        # funciones y mismo orden que process_audio_with_reference (§2d
        # spectral dynamics → §3 stereo → §5 transient → §6 sub-bass → §7
        # desser → §7b saturation → tilt → staging −1dBFS → §8 loudness).
        # El resultado se streamea por chunks: consistencia temporal dentro
        # del preview y calibración contra la misma referencia; la diferencia
        # restante vs el render final es el material de calibración
        # (extracto vs track completo) — inherente a cualquier preview.
        _stages_active = (
            match_spectral_dynamics or match_stereo_width or match_transient
            or match_sub_bass or match_desser or match_saturation
            or match_loudness or loudness_target_lufs is not None
        )
        stage_metas: dict = {}
        if _stages_active:
            audio_matched, stage_metas = await run_in_threadpool(
                apply_reference_match_stages_preview,
                audio_matched, sr, ref_audio, ref_sr,
                match_spectral_dynamics=match_spectral_dynamics,
                match_stereo_width=match_stereo_width,
                match_transient=match_transient,
                transient_mode=transient_mode,
                match_sub_bass=match_sub_bass,
                match_desser=match_desser,
                premium_vocal_protect=premium_vocal_protect,
                match_saturation=match_saturation,
                premium_match_profile=premium_match_profile,
                match_loudness=match_loudness,
                eq_bands=eq_bands,
                eq_max_boost_db=eq_max_boost,
                eq_max_cut_db=eq_max_cut,
                eq_q=eq_q,
                eq_smooth_window=eq_smooth_window,
                spectral_dynamics_amount=spectral_dynamics_amount,
                spectral_dynamics_bins=spectral_dynamics_bins,
                stereo_blend=stereo_blend,
                adaptive_loudness_weighting=adaptive_loudness_weighting,
                loudness_sensitivity_amount=loudness_sensitivity_amount,
                loudness_target_lufs=loudness_target_lufs,
                max_target_lufs=max_target_lufs,
            )

        await websocket.send_json({
            "event": "matching_ready",
            "eq_curve": [{"freq_hz": round(f, 1), "gain_db": round(g, 2)} for f, g in eq_curve],
            # FIX P2-9: toggles activos sin etapa en preview (solo render
            # final). Vacío = el preview refleja todo lo configurado.
            # Desde LANDR-gap #2 las 7 etapas históricas SÍ se aplican al
            # preview (applied_in_preview lleva sus metas por etapa).
            "not_applied_in_preview": not_applied_in_preview,
            "applied_in_preview": stage_metas,
        })

        # ── 4b. Dinámica multibanda calibrada contra la referencia ────────────
        # BUGFIX (preview de match mastering sin GR real): antes acá no se
        # pasaba ningún chain_param a master_stream_to_pcm16, así que el
        # multibanda de apply_mastering_chain corría con thresholds genéricos
        # fijos (-18dB, ratio 2.0) sin ninguna relación con la referencia — el
        # GR que se veía (si se veía) no tenía nada que ver con el ajuste real
        # que después aplica process_audio_with_reference en el render final.
        # Ahora se calcula una sola vez, con la misma fórmula banda-por-banda
        # que match_dynamics_bands, y se fuerza mb_bypass=False para que el
        # preview muestre el mismo GR calibrado que va a tener el archivo final.
        # FIX P2-9: si el usuario apagó match_dynamics, el preview no deriva
        # cadena calibrada contra la referencia (diagnóstico neutro = cadena
        # genérica, igual que hacía el render final sin dynamics matching).
        if match_dynamics:
            mb_chain_params = await run_in_threadpool(
                derive_mb_chain_params_from_reference, audio_matched, sr, ref_audio, ref_sr
            )
        else:
            mb_chain_params = {}

        # ── 5. Streaming chunk a chunk ─────────────────────────────────────────
        # U-1: pcm_format="int16" para matchear /ws/master-stream y
        # /ws/mix-stream. El FE (reference-mastering.ts) decodifica como
        # Int16Array; sin esto el default float32 produce bit-pattern noise.
        chunk_gen = master_stream_to_pcm16(audio_matched, sr, chunk_seconds=chunk_seconds,
                                           pcm_format="int16", detect_dynamic_eq=False,
                                           prefetch=WS_PREFETCH_CHUNKS, **mb_chain_params)
        _SENTINEL = object()

        def _next_ref_chunk():
            try:
                return next(chunk_gen)
            except StopIteration:
                return _SENTINEL

        while True:
            item = await run_in_threadpool(_next_ref_chunk)
            if item is _SENTINEL:
                break
            pcm_bytes, metrics = item
            await websocket.send_json({
                "event": "chunk",
                "metrics": metrics,
                "sample_rate": sr,
                "channels": int(audio_matched.shape[0]),
            })
            await websocket.send_bytes(pcm_bytes)

        await websocket.send_json({"event": "done"})

    except WebSocketDisconnect:
        pass
    except Exception as e:
        logger.exception("WebSocket error: %s", e)
        await websocket.send_json({"event":"error","message":"Error interno en el stream"})
    finally:
        for p in (tmp_src, tmp_ref):
            if p and os.path.exists(p):
                os.remove(p)

# ─── Endpoint con preset (parámetros multibanda ahora opcionales) ──────────────────

@router.post("/mix/submit", tags=["Mixer"])
async def mix_submit(
    background_tasks: BackgroundTasks,
    session_id: str = Form(...),
    current_user: dict = Depends(get_current_user),
    stem_names: str = Form(..., description="JSON list de nombres de stems subidos"),
    stem_params: str = Form("{}", description="JSON: {nombre: StemParams}"),
    mix_params: str = Form("{}", description="JSON: MixParams"),
    stem_library_ids: str = Form("{}", description="JSON opcional: {nombre: library_id} para stems reutilizables"),
    sr: int = Form(44100),
):
    """Inicia el job de mezcla con los stems ya subidos via /mix/upload-stem."""
    import json as _json

    try:
        names = _json.loads(stem_names)
        s_params_dict = _json.loads(stem_params)
        m_params_dict = _json.loads(mix_params)
        library_ids = _json.loads(stem_library_ids or "{}")
    except Exception as e:
        logger.error("JSON inválido en /mix/submit: %s", e, exc_info=True)
        raise HTTPException(400, "JSON inválido: operación no completada")

    # Reconstruir paths desde librería persistente o desde uploads temporales de sesión.
    stem_paths = {}
    cleanup_paths = set()
    for name in names:
        library_path = _mix_library_stem_path((library_ids or {}).get(name))
        session_path = _mix_session_stem_path(session_id, name)
        path = library_path or session_path
        if not path:
            raise HTTPException(404, f"Stem '{name}' no encontrado para session_id '{session_id}' ni en librería.")
        stem_paths[name] = path
        if path == session_path:
            cleanup_paths.add(path)

    if not stem_paths:
        raise HTTPException(400, "No se encontraron stems para esta sesión.")

    job_id = uuid.uuid4().hex
    jobs.create_job(job_id, {
        "status": "queued",
        "type": "mix",
        "session_id": session_id,
        "stem_names": list(stem_paths.keys()),
        "created_at": time.time(),
        "progress": 0,
        "stage": "En cola",
    })

    background_tasks.add_task(
        run_mix_job, job_id, stem_paths, sr, s_params_dict, m_params_dict, cleanup_paths
    )

    return {"job_id": job_id, "status": "queued",
            "stem_names": list(stem_paths.keys()),
            "poll_url": f"/job/{job_id}"}

@router.websocket("/ws/mix-stream")
async def ws_mix_stream(websocket: WebSocket):
    # El frontend pide un ticket corto a /auth/ws-ticket y lo manda como
    # subprotocol "lgmdm-ws-ticket.<token>" (o, en compatibilidad, ?token=).
    # verify_ws_token() — misma validación (JWT + usuario approved) que
    # ahora también usa /ws/dashboard.
    token = extract_ws_token(websocket)
    if not verify_ws_token(token):
        await websocket.close(code=4001)
        return
    """Preview en vivo del mixdown multistem, streameado como PCM16.

    Reusa el mismo protocolo de eventos que /ws/master-stream (chunk/done/error)
    para que el frontend pueda compartir la lógica de reproducción. A diferencia
    del preview de mastering, acá los stems YA están en disco (subidos antes
    via /mix/upload-stem) — el cliente solo manda session_id + params, nunca
    bytes de audio.

    Flujo: cargar (o reusar del caché) cada stem recortado a `preview_seconds`
    → process_stem individual + sidechain + suma + gain/normalize del mix bus
    → esa mezcla se pasa por master_stream_to_pcm16 igual que el preview normal
    (con el mismo bypass de stages costosos), chunkeada y streameada.
    """
    await websocket.accept(subprotocol=WS_SUBPROTOCOL)
    try:
        config_msg = await websocket.receive_json()
        session_id = config_msg.get("session_id")
        stem_names = config_msg.get("stem_names") or []
        stem_library_ids = config_msg.get("stem_library_ids") or {}
        stem_params_dict = config_msg.get("stem_params") or {}
        mix_params_dict = config_msg.get("mix_params") or {}
        chunk_seconds = _sanitize_chunk_seconds(config_msg.get("chunk_seconds", WS_PREVIEW_CHUNK_SEC))
        preview_seconds = float(config_msg.get("preview_seconds", 12.0))
        sr = int(config_msg.get("sr", 44100))

        if not session_id or not stem_names:
            await websocket.send_json({"event": "error", "message": "Falta session_id o stem_names."})
            return

        # ── Cargar (o reusar del caché) cada stem, ya recortado al preview ────
        stems: dict = {}
        for name in stem_names:
            library_id = stem_library_ids.get(name)
            cache_key = f"mixlib_{library_id}" if library_id else f"mix_{session_id}_{name}"
            cached = audio_cache_get(cache_key)
            if cached is not None:
                audio, file_sr = cached
            else:
                path = _resolve_mix_stem_path(session_id, name, stem_library_ids)
                if not path:
                    await websocket.send_json({"event": "error", "message": f"Stem '{name}' no encontrado (¿se subió o existe en librería?)."})
                    return
                # librosa.load es CPU-bound → threadpool para no bloquear el event loop.
                audio, file_sr = await run_in_threadpool(librosa.load, path, sr=None, mono=False)
                if audio.ndim == 1:
                    audio = audio[np.newaxis, :]
                audio = _crop_preview(audio, file_sr, preview_seconds)
                audio_cache_put(cache_key, audio, file_sr)
            if file_sr != sr:
                audio = await run_in_threadpool(librosa.resample, audio, orig_sr=file_sr, target_sr=sr)
            stems[name] = audio.astype(np.float32)

        # ── Reconstruir StemParams / MixParams desde el JSON del cliente ──────
        s_params = {}
        for name in stem_names:
            sp = StemParams(name=name)
            for k, v in (stem_params_dict.get(name) or {}).items():
                if hasattr(sp, k):
                    setattr(sp, k, v)
            s_params[name] = sp

        mp = MixParams()
        for k, v in mix_params_dict.items():
            if hasattr(mp, k):
                setattr(mp, k, v)

        # ── Procesar stems + sidechain + suma (batch, sobre el crop corto) ────
        def _build_mix():
            processed = {}
            solo_active = any(p.solo for p in s_params.values())
            for name, audio in stems.items():
                p = s_params[name]
                if solo_active and not p.solo:
                    processed[name] = np.zeros_like(_ensure_stereo(audio))
                    continue
                proc, _m = process_stem(_ensure_stereo(audio), sr, p)
                processed[name] = proc
            for name, p in s_params.items():
                if p.sidechain_trigger_name and p.sidechain_trigger_name in processed:
                    ducked, _sc = apply_sidechain(
                        processed[name], processed[p.sidechain_trigger_name], sr,
                        threshold=p.sidechain_threshold, ratio=p.sidechain_ratio,
                        attack_ms=p.sidechain_attack_ms, release_ms=p.sidechain_release_ms,
                    )
                    processed[name] = ducked
            arrays = _match_length(list(processed.values()))
            mix = np.sum(arrays, axis=0).astype(np.float32)
            if abs(mp.master_gain_db) > 0.01:
                mix = mix * 10.0 ** (mp.master_gain_db / 20.0)
            if mp.normalize_before_master:
                peak = np.max(np.abs(mix))
                if peak > 0.9:
                    mix = mix * (0.9 / peak)
            return mix

        mix = await run_in_threadpool(_build_mix)

        # ── Streaming del mix bus por la cadena de mastering ──────────────────
        # Mismo protocolo de eventos y mismo bypass de stages costosos que
        # /ws/master-stream — ver ese endpoint para el detalle del porqué.
        chain_params = coerce_ws_chain_params(dict(mp.chain_params))
        # FIX (recomendación LANDR-gap #1): sin bypass forzado de stages —
        # preview y render comparten los defaults de la cadena (ver
        # /ws/master-stream para el análisis completo y test_parity_golden).
        # Fix #6 (re-pass): seed limiter_ceiling desde mp.master_limiter_ceiling
        # para que el preview use el mismo ceiling que el render final (mixer.py:440).
        # Sin esto, el preview usa el default 0.95 ≠ slider del usuario.
        chain_params.setdefault("limiter_ceiling", float(mp.master_limiter_ceiling))

        chunk_gen = master_stream_to_pcm16(mix, sr, chunk_seconds=chunk_seconds,
                                          pcm_format="int16",
                                          prefetch=WS_PREFETCH_CHUNKS, **chain_params)
        _SENTINEL = object()

        def _next_chunk():
            try:
                return next(chunk_gen)
            except StopIteration:
                return _SENTINEL

        while True:
            item = await run_in_threadpool(_next_chunk)
            if item is _SENTINEL:
                break
            pcm_bytes, metrics = item
            await websocket.send_json({"event": "chunk", "metrics": metrics, "sample_rate": sr, "channels": int(mix.shape[0])})
            await websocket.send_bytes(pcm_bytes)

        await websocket.send_json({"event": "done"})

    except WebSocketDisconnect:
        pass
    except Exception as e:
        logger.exception("WebSocket error: %s", e)
        await websocket.send_json({"event":"error","message":"Error interno en el stream"})

