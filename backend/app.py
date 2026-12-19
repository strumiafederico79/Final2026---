import asyncio
import json
import logging
import math
import os
import secrets
import time
import uuid
import warnings
from contextlib import asynccontextmanager
from typing import Dict, List, Optional

from fastapi import (
    BackgroundTasks,
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from slowapi import Limiter
from slowapi.util import get_remote_address

try:
    from dotenv import load_dotenv
    _env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if os.path.exists(_env_path):
        load_dotenv(_env_path)
    else:
        load_dotenv()
except ImportError:
    pass

# Python 3.14 puede emitir SyntaxWarning al compilar pydub.utils antiguo.
# El warning pertenece a la dependencia, no a LGMDM; se silencia únicamente
# para ese modulo para mantener el arranque limpio sin ocultar warnings propios.
warnings.filterwarnings("ignore", category=SyntaxWarning, module=r"pydub\.utils")
import librosa
import numpy as np
import soundfile as sf
from pydantic import BaseModel, Field

try:
    from . import library
    from .audio_cache import get as audio_cache_get
    from .audio_cache import put as audio_cache_put
    from .audio_service import AudioService
    from .job_runners import create_job_runners
    from .job_service import JobService
    from .routers import (
        create_advanced_dsp_router,
        create_ai_router,
        create_album_router,
        create_analysis_router,
        create_audio_router,
        create_auth_router,
        create_dashboard_router,
        create_delivery_router,
        create_info_router,
        create_jobs_router,
        create_library_router,
        create_mastering_router,
        create_mixer_router,
        create_preview_router,
        create_projects_router,
        create_reference_library_router,
        create_stems_router,
        create_streaming_router,
    )
    from .validation_utils import MAX_FILE_SIZE, coerce_ws_chain_params, validate_audio_file
except ImportError:  # pragma: no cover - fallback for direct script execution
    import library
    from audio_cache import get as audio_cache_get
    from audio_cache import put as audio_cache_put
    from audio_service import AudioService
    from job_runners import create_job_runners
    from job_service import JobService
    from routers import (
        create_advanced_dsp_router,
        create_ai_router,
        create_album_router,
        create_analysis_router,
        create_audio_router,
        create_auth_router,
        create_dashboard_router,
        create_delivery_router,
        create_info_router,
        create_jobs_router,
        create_library_router,
        create_mastering_router,
        create_mixer_router,
        create_preview_router,
        create_projects_router,
        create_reference_library_router,
        create_stems_router,
        create_streaming_router,
    )
    from validation_utils import MAX_FILE_SIZE, coerce_ws_chain_params, validate_audio_file
try:
    from . import ai_assistant
    from . import reference_library as ref_lib
    from .config import (
        MAX_FILE_SIZE,
        PROCESSED_DIR,
        PROCESSED_TTL,
        REFERENCE_LIBRARY_DIR,
        STEM_LIBRARY_DIR,
        STEMS_DIR,
        UPLOAD_DIR,
    )
    from .mastering import (
        MASTERING_PRESETS,
        PLATFORM_LOUDNESS_TARGETS,
        _crop_preview,
        analyze_audio,
        apply_mastering_chain,
        apply_matching_fir,
        apply_ms_matching_fir,
        build_matching_fir,
        compute_lufs_corrected_gain,
        compute_ms_eq_curves,
        compute_reference_eq_curve,
        compute_reference_eq_curve_ddsp,
        derive_mb_chain_params_from_reference,
        eq_high_pass,
        eq_parametric_band,
        get_platform_target,
        get_preset,
        iterative_eq_matching,
        match_crest_factor,
        measure_lufs_integrated,
        mix_advice,
        normalize_by_lufs,
        process_audio,
        process_audio_with_reference,
        spectral_energy_at_bands,
        spectral_energy_at_bands_multires,
        spectrum_analysis_fft,
    )
    from .mixer import (
        MixParams,
        StemParams,
        _ensure_stereo,
        _match_length,
        apply_sidechain,
        mix_and_master,
        process_stem,
    )
    from .pitch_correction import PitchCorrectionProcessor
    from .preview_service import PreviewRenderer
    from .stem_analysis import analyze_stems_full
    from .stem_separation import separate_stems, separate_vocals_hq
    from .streaming_engine import iter_mastering_chunks, master_stream_to_pcm16
    from .system_monitor import get_system_stats
except ImportError:
    import ai_assistant
    import reference_library as ref_lib
    from config import (
        MAX_FILE_SIZE,
        PROCESSED_DIR,
        PROCESSED_TTL,
        REFERENCE_LIBRARY_DIR,
        STEM_LIBRARY_DIR,
        STEMS_DIR,
        UPLOAD_DIR,
    )
    from mastering import (
        MASTERING_PRESETS,
        PLATFORM_LOUDNESS_TARGETS,
        _crop_preview,
        analyze_audio,
        apply_mastering_chain,
        apply_matching_fir,
        apply_ms_matching_fir,
        build_matching_fir,
        compute_lufs_corrected_gain,
        compute_ms_eq_curves,
        compute_reference_eq_curve,
        compute_reference_eq_curve_ddsp,
        derive_mb_chain_params_from_reference,
        eq_high_pass,
        eq_parametric_band,
        get_platform_target,
        get_preset,
        iterative_eq_matching,
        match_crest_factor,
        measure_lufs_integrated,
        mix_advice,
        normalize_by_lufs,
        process_audio,
        process_audio_with_reference,
        spectral_energy_at_bands,
        spectral_energy_at_bands_multires,
        spectrum_analysis_fft,
    )
    from mixer import (
        MixParams,
        StemParams,
        _ensure_stereo,
        _match_length,
        apply_sidechain,
        mix_and_master,
        process_stem,
    )
    from pitch_correction import PitchCorrectionProcessor
    from preview_service import PreviewRenderer
    from stem_analysis import analyze_stems_full
    from stem_separation import separate_stems, separate_vocals_hq
    from streaming_engine import iter_mastering_chunks, master_stream_to_pcm16
    from system_monitor import get_system_stats
except ImportError:
    import ai_assistant
    import reference_library as ref_lib
    from config import (
        MAX_FILE_SIZE,
        PROCESSED_DIR,
        PROCESSED_TTL,
        REFERENCE_LIBRARY_DIR,
        STEM_LIBRARY_DIR,
        STEMS_DIR,
        UPLOAD_DIR,
    )

    # FIX A5: el tercer fallback repetía la lista SIN todo `mastering`
    # (y sin PreviewRenderer) — si también fallaba el 2º except, el
    # arranque explotaba recién en create_job_runners con NameError.
    # Debe espejar al segundo bloque excepto por los imports relativos.
    from mastering import (
        MASTERING_PRESETS,
        PLATFORM_LOUDNESS_TARGETS,
        _crop_preview,
        analyze_audio,
        apply_mastering_chain,
        apply_matching_fir,
        apply_ms_matching_fir,
        build_matching_fir,
        compute_lufs_corrected_gain,
        compute_ms_eq_curves,
        compute_reference_eq_curve,
        compute_reference_eq_curve_ddsp,
        derive_mb_chain_params_from_reference,
        eq_high_pass,
        eq_parametric_band,
        get_platform_target,
        get_preset,
        iterative_eq_matching,
        match_crest_factor,
        measure_lufs_integrated,
        mix_advice,
        normalize_by_lufs,
        process_audio,
        process_audio_with_reference,
        spectral_energy_at_bands,
        spectral_energy_at_bands_multires,
        spectrum_analysis_fft,
    )
    from mixer import (
        MixParams,
        StemParams,
        _ensure_stereo,
        _match_length,
        apply_sidechain,
        mix_and_master,
        process_stem,
    )
    from pitch_correction import PitchCorrectionProcessor
    from preview_service import PreviewRenderer
    from stem_analysis import analyze_stems_full
    from stem_separation import separate_stems, separate_vocals_hq
    from streaming_engine import iter_mastering_chunks, master_stream_to_pcm16
    from system_monitor import get_system_stats

try:
    from .auth import (
        _get_user_by_id,
        _verify_jwt,
        bootstrap_admin,
        get_admin_user,
        get_current_user,
        handle_approve_user,
        handle_change_password,
        handle_delete_user,
        handle_list_users,
        handle_login,
        handle_me,
        handle_register,
        handle_reject_user,
    )
except ImportError:
    from auth import (
        _get_user_by_id,
        _verify_jwt,
        bootstrap_admin,
        get_admin_user,
        get_current_user,
        handle_approve_user,
        handle_change_password,
        handle_delete_user,
        handle_list_users,
        handle_login,
        handle_me,
        handle_register,
        handle_reject_user,
    )


def verify_ws_token(token: Optional[str]) -> bool:
    """Auth para WebSockets vía ?token=, reusable por cualquier router.

    Los WebSocket nativos del browser no pueden mandar headers custom en el
    handshake, así que Depends(get_current_user) (que lee el header
    Authorization) nunca funciona ahí — de ahí este helper aparte, con la
    misma validación (JWT válido + usuario approved) que ya usaba
    /ws/mix-stream de forma ad-hoc.
    """
    if os.getenv("AUTH_DISABLED", "1").strip().lower() in ("1", "true", "yes", "on"):
        return True
    if not token:
        return False
    try:
        payload = _verify_jwt(token)
        # WebSocket frontends receive a short-lived dedicated ticket instead of
        # placing the long-lived session JWT in the query string. Direct JWTs
        # remain accepted for backward compatibility during rollout.
        if payload.get("aud") not in (None, "websocket"):
            return False
        user = _get_user_by_id(payload["sub"])
        return bool(user and user.get("status") == "approved")
    except Exception:
        return False


WS_SUBPROTOCOL = "lgmdm-ws-ticket"


def extract_ws_token(websocket: WebSocket) -> Optional[str]:
    """Extrae el ticket de WebSocket primero del header Sec-WebSocket-Protocol
    y, si no está, cae al query param ?token= (compatibilidad hacia atrás).

    El cliente moderno envía dos subprotocolos: ["lgmdm-ws-ticket", "<token>"].
    El servidor hace eco de "lgmdm-ws-ticket" en accept(subprotocol=...) y
    extrae el token del segundo slot. El token NUNCA aparece en la URL, así
    no queda en logs de proxies ni en el history del browser.

    Formatos aceptados del header (orden de preferencia):
      1) "lgmdm-ws-ticket, <token>"  → array (canónico)
      2) "lgmdm-ws-ticket.<token>"   → prefijo pegado (legacy-friendly)
      3) "?token=<token>"            → fallback de query string

    Si el header NO contiene el marker "lgmdm-ws-ticket" (ni como slot ni
    como prefijo pegado), se ignora y se cae al query param — evita aceptar
    tokens de clientes que negocian otros protocolos.
    """
    raw = websocket.headers.get("sec-websocket-protocol") or ""
    slots = [p.strip() for p in raw.split(",") if p.strip()]
    marker_present = any(
        s == WS_SUBPROTOCOL or s.startswith(WS_SUBPROTOCOL + ".")
        for s in slots
    )
    if marker_present:
        # Regla: el primer slot que NO sea el marker exacto es el token;
        # si empieza con el marker pegado, le quitamos el prefijo.
        for name in slots:
            if name == WS_SUBPROTOCOL:
                continue
            if name.startswith(WS_SUBPROTOCOL + "."):
                suffix = name[len(WS_SUBPROTOCOL) + 1:].strip()
                if suffix:
                    return suffix
                continue
            return name
    return websocket.query_params.get("token")

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
try:
    from .logging_filters import install_jwt_redaction
except ImportError:
    from logging_filters import install_jwt_redaction

install_jwt_redaction()

# D-3: START_TIME global para uptime en /health (set en startup del lifespan)
START_TIME = time.time()

async def _preview_cleanup_loop() -> None:
    """FIX M6: barrido periódico (1 h) de snapshots/renders/meters vencidos.

    cleanup() existía pero nadie lo llamaba: el directorio de previews
    crecía sin límite. Se ejecuta al arrancar y después cada hora, en un
    thread aparte para no bloquear el event loop."""
    while True:
        await asyncio.sleep(3600)
        try:
            await asyncio.to_thread(preview_renderer.cleanup)
        except Exception:
            logger.exception("Preview cleanup periódico falló")


# D-3: lifespan — graceful shutdown: registrar arranque, luego en shutdown
# esperar (máx 30s) a los jobs activos antes de cerrar el proceso.
@asynccontextmanager
async def lifespan(app: FastAPI):
    global START_TIME
    START_TIME = time.time()
    app.state.START_TIME = START_TIME
    logger.info("LGMDM startup: registrando START_TIME=%.3f", START_TIME)
    # FIX B5: el chequeo de secrets vivía en @app.on_event("startup")
    # (deprecado); ahora se invoca desde el lifespan, que es el mecanismo
    # soportado y ya coexistía con on_event (shutdown duplicado).
    _check_production_secrets()
    # FIX M6: barrido inicial de previews vencidos + loop horario.
    try:
        await asyncio.to_thread(preview_renderer.cleanup)
    except Exception:
        logger.exception("Preview cleanup inicial falló")
    _cleanup_task = asyncio.create_task(_preview_cleanup_loop())
    # Recomendación LANDR-gap #7 — warm start del JIT de numba: la primera
    # llamada a limiter()/compressor() compila sus kernels (~2-5 s); sin
    # precalentar, el PRIMER master de un server recién arrancado paga ese
    # tiempo de más (SLO de primer request). Se precalienta en un thread
    # daemon con señales desechables de 0.1 s: no bloquea el arranque, y si
    # numba no está disponible el ciclo simplemente no compila nada.
    def _jit_warmstart():
        try:
            import numpy as _np
            try:
                from .mastering import compressor, limiter
            except ImportError:
                from mastering import compressor, limiter
            _tiny = _np.zeros(4096, dtype=_np.float32) + 0.1
            limiter(_tiny, 44100, ceiling=0.95, attack_ms=1.0, oversample=4)
            limiter(_tiny, 44100, ceiling=0.95, oversample=1)
            compressor(_tiny, 44100, threshold=0.5, ratio=2.0)
            logger.info("JIT warm start: kernels de limiter/compresor precompilados")
        except Exception as _e:
            logger.debug("JIT warm start omitido (%s)", _e)
    import threading as _threading
    _threading.Thread(target=_jit_warmstart, name="jit-warmstart", daemon=True).start()
    yield
    _cleanup_task.cancel()
    # D-3: shutdown — esperar jobs activos (máx 30s) antes de morir
    logger.info("LGMDM shutdown: esperando jobs activos (timeout 30s) ...")
    try:
        running_jobs = [j for j in jobs.get_all().values() if j.get("status") == "processing"]
        if running_jobs:
            logger.info("LGMDM shutdown: %d job(s) activo(s) en curso", len(running_jobs))
        for job in running_jobs:
            try:
                await asyncio.wait_for(job.wait(), timeout=30)
            except (asyncio.TimeoutError, AttributeError, TypeError) as exc:
                logger.warning("LGMDM shutdown: job %s no finalizó en 30s (%s)", job.get("job_id", "?"), type(exc).__name__)
    except Exception:
        logger.exception("LGMDM shutdown: error al esperar jobs activos")
    # FIX B5: cierre de recursos que vivía en @app.on_event("shutdown").
    _shutdown_runtime_resources()
    logger.info("LGMDM Graceful shutdown complete")

app = FastAPI(title="Audio Mastering API", version="7.0.1", lifespan=lifespan)
# FIX (hallazgo al validar final.sh en producción): el default apuntaba al
# dominio VIEJO masteringstudio.duckdns.org, que Caddy ya no sirve (el
# handshake TLS falla — no hay cert para ese SNI). La topología real (ver
# /etc/caddy/Caddyfile) es same-origin: pgraudio.duckdns.org sirve el
# frontend y proxea /api/* a este backend. El valor puede seguir
# sobreescribiéndose por env (FRONTEND_ORIGIN).
FRONTEND_ORIGIN = os.getenv("FRONTEND_ORIGIN", "https://pgraudio.duckdns.org").rstrip("/")
CORS_ORIGINS = [origin.strip().rstrip("/") for origin in os.getenv("CORS_ORIGINS", FRONTEND_ORIGIN).split(",") if origin.strip()]

# FIX testing: si TESTING=1, desactivar el rate limiter (slowapi limita logins
# a 5/min y los tests hacen >8 logins). En producción TESTING no está seteado.
_TESTING = os.getenv("TESTING", "").strip() in ("1", "true", "True")
limiter = Limiter(key_func=get_remote_address, enabled=not _TESTING)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Detected-Key", "X-Confidence", "X-Mode", "X-Output-LUFS", "X-Reference-Match"],
    max_age=86400,
)

# ── MAX_FILE_SIZE DoS protection ────────────────────────────────────────────
# Starlette procesa middlewares en orden INVERSO al que se agregan: este se
# registra DESPUÉS de CORSMiddleware, así que corre ANTES que CORS y rechaza
# con 413 ANTES de leer el body (content-length está disponible sin leer el
# stream). Es defensa contra clientes que mandan archivos >MAX_FILE_SIZE
# (default 300MB) para agotar RAM via `await file.read()` en routers/dsp/*
# y routers/mastering.py — read_and_validate() SÍ chequea el tamaño pero
# recorta DESPUÉS de haber copiado todo el body a memoria.
from starlette.middleware.base import BaseHTTPMiddleware


class MaxFileSizeMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        cl = request.headers.get("content-length")
        if cl and cl.isdigit() and int(cl) > MAX_FILE_SIZE:
            return JSONResponse(
                status_code=413,
                content={"detail": f"Archivo excede MAX_FILE_SIZE ({MAX_FILE_SIZE // (1024*1024)} MB)"},
            )
        return await call_next(request)

app.add_middleware(MaxFileSizeMiddleware)

# ── CSRF double-submit (P3-4) ───────────────────────────────────────────────
# El FE manda `X-CSRF-Token` (core/api.ts) pero el backend NUNCA lo validaba
# ni emitía token alguno (0 matches de "csrf" en backend/). Ahora:
#  - Si el request trae AMBOS (cookie lgmdm_csrf + header x-csrf-token) en un
#    método no-seguro, deben coincidir (compare_digest) o 403. Un form
#    cross-site clásico no puede setear el header → queda bloqueado.
#  - Si falta cualquiera de los dos, se deja pasar: la auth real es Bearer
#    por header (no cookie), los clientes/tests sin cookie no se rompen y
#    el handshake WS (scope no-http, fuera de BaseHTTPMiddleware) no se toca.
#  - La cookie se emite (una sola vez, no rota) en respuestas a requests con
#    Authorization o a rutas /auth/*, para que el FE pueda leerla y mandarla.
#    No-httpOnly a propósito: el double-submit necesita que JS la lea.
class CsrfMiddleware(BaseHTTPMiddleware):
    _SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
    _COOKIE = "lgmdm_csrf"

    async def dispatch(self, request, call_next):
        if request.method in self._SAFE_METHODS:
            return await call_next(request)
        header = request.headers.get("x-csrf-token")
        cookie = request.cookies.get(self._COOKIE)
        if header and cookie and not secrets.compare_digest(header, cookie):
            logger.warning("CSRF token mismatch en %s %s", request.method, request.url.path)
            return JSONResponse(status_code=403, content={"detail": "CSRF token inválido"})
        response = await call_next(request)
        if not cookie and (
            request.headers.get("authorization") or request.url.path.startswith("/auth/")
        ):
            response.set_cookie(
                self._COOKIE,
                secrets.token_hex(16),
                path="/",
                samesite="lax",
                httponly=False,
                secure=request.url.scheme == "https",
            )
        return response


app.add_middleware(CsrfMiddleware)

# ── Security HTTP headers (B-S1) ───────────────────────────────────────────
# Endurece toda respuesta con headers de seguridad estándar. Se registra
# DESPUÉS de MaxFileSize/CORS, así que es el middleware MÁS externo sobre la
# respuesta (corre último al añadir headers). Uso `set` para asegurar el
# header aunque una respuesta interna ya intente bajarlo; no toco ACAO (CORS
# se maneja aparte en enforce_frontend_cors).
# CSP elegida: `default-src 'self'; style-src 'self' 'unsafe-inline'; img-src
# 'self' data:`. La app sirve el frontend como archivo plano SIN bundler y
# usa estilos inline + data URIs de forma intensiva; un CSP puro `default-src
# 'self'` rompería el layout y los spectrometers del canvas. `unsafe-inline`
# se limita al scope `style-src` (no a `script-src`), así que el JS sigue
# confinado a origen propio. Documentado en AGENTS.md.
class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        response = await call_next(request)
        response.headers.setdefault("Strict-Transport-Security", "max-age=63072000; includeSubDomains")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:",
        )
        return response

app.add_middleware(SecurityHeadersMiddleware)

@app.middleware("http")
async def enforce_frontend_cors(request, call_next):
    """Defensa de última milla para evitar que el proxy deje una respuesta sin ACAO."""
    response = await call_next(request)
    origin = request.headers.get("origin")
    if origin in CORS_ORIGINS:
        response.headers.setdefault("Access-Control-Allow-Origin", origin)
        response.headers.setdefault("Access-Control-Allow-Credentials", "true")
        response.headers.setdefault("Access-Control-Allow-Methods", "GET,POST,PUT,PATCH,DELETE,OPTIONS")
        response.headers.setdefault("Access-Control-Allow-Headers", "Authorization,Content-Type,X-Requested-With")
        response.headers.setdefault("Vary", "Origin")
    return response


# Exception handler global: cuando una excepción no atrapada ocurre durante
# la serialización del response (p.ej. jsonable_encoder sobre un job con
# params no serializables), Starlette retorna un 500 plano SIN headers CORS.
# El navegador entonces bloquea la respuesta por CORS y el frontend no puede
# leer el error. Este handler intercepta TODAS las excepciones y devuelve un
# JSONResponse con los headers CORS correctos para que el frontend siempre
# pueda leer el mensaje de error.
@app.exception_handler(Exception)
async def _cors_aware_500_handler(request: Request, exc: Exception):
    logger.error("Unhandled exception on %s %s: %s", request.method, request.url.path, exc, exc_info=True)
    origin = request.headers.get("origin")
    headers = {}
    if origin in CORS_ORIGINS:
        headers["Access-Control-Allow-Origin"] = origin
        headers["Access-Control-Allow-Credentials"] = "true"
        headers["Access-Control-Allow-Methods"] = "GET,POST,PUT,PATCH,DELETE,OPTIONS"
        headers["Access-Control-Allow-Headers"] = "Authorization,Content-Type,X-Requested-With"
        headers["Vary"] = "Origin"
    # HTTPException ya tiene su propio handler en Starlette; solo capturamos
    # excepciones genuinamente no manejadas.
    status = getattr(exc, "status_code", 500)
    # Antes: detail = getattr(exc, "detail", str(exc)) filtraba stack traces
    # al cliente. Ahora: usar mensaje genérico para no-HTTPException; el
    # logger.exception de arriba retiene la traza interna completa.
    if hasattr(exc, "detail"):
        detail = exc.detail
    elif status >= 500:
        detail = "Error interno del servidor."
    else:
        detail = "Solicitud inválida."
    return JSONResponse(status_code=status, content={"detail": detail}, headers=headers)

# Crear admin si no existe
bootstrap_admin()

# FIX B5: eliminadas las auto-asignaciones no-op (UPLOAD_DIR = UPLOAD_DIR, etc.);
# los nombres ya vienen importados de config.py más arriba.

# Librería persistente de archivos originales (a diferencia de UPLOAD_DIR, NO
# tiene TTL ni se toca en cleanup_old() — vive hasta que el usuario borra un
# archivo explícitamente desde la web). Se calcula como hermano de UPLOAD_DIR
# para no requerir tocar config.py; si preferís definirlo ahí como LIBRARY_DIR
# y pisar esta línea con el import, funciona igual.
LIBRARY_DIR = os.path.join(os.path.dirname(os.path.normpath(UPLOAD_DIR)), "library")

# Snapshots inmutables de 25s + renders cancelables del Preview en vivo
# (ver preview_service.PreviewRenderer). Mismo patrón que LIBRARY_DIR:
# hermano de UPLOAD_DIR para no tocar config.py.
PREVIEW_DIR = os.path.join(os.path.dirname(os.path.normpath(UPLOAD_DIR)), "preview")

os.makedirs(UPLOAD_DIR,    exist_ok=True)
os.makedirs(PROCESSED_DIR, exist_ok=True)
ref_lib.init(REFERENCE_LIBRARY_DIR)  # carga índice + arranca watcher
os.makedirs(STEMS_DIR,     exist_ok=True)
os.makedirs(LIBRARY_DIR,   exist_ok=True)
os.makedirs(PREVIEW_DIR,   exist_ok=True)

preview_renderer = PreviewRenderer(directory=PREVIEW_DIR)
os.makedirs(STEM_LIBRARY_DIR, exist_ok=True)

jobs = JobService()
audio_service = AudioService(upload_dir=UPLOAD_DIR)

def _check_production_secrets():
    """Arranque: falla si JWT_SECRET fue generado automáticamente (no configurado)."""
    try:
        from .auth import JWT_SECRET_WAS_GENERATED
    except ImportError:
        from auth import JWT_SECRET_WAS_GENERATED
    if JWT_SECRET_WAS_GENERATED:
        import logging as _logging
        _logging.getLogger(__name__).critical(
            "JWT_SECRET not configured. Set JWT_SECRET environment variable before running in production."
        )
        raise RuntimeError(
            "JWT_SECRET environment variable must be set before running in production. "
            "Generated secrets are not persistent and compromise security."
        )


def _shutdown_runtime_resources():
    """Cierra recursos persistentes antes de terminar el proceso."""
    try:
        from . import streaming_engine as _streaming_engine
    except ImportError:
        try:
            import streaming_engine as _streaming_engine
        except Exception:
            _streaming_engine = None
    if _streaming_engine is not None:
        try:
            _streaming_engine.shutdown_chain_pool()
        except Exception:
            logger.exception("No se pudo cerrar recursos de streaming correctamente")

    try:
        preview_renderer.shutdown()
    except Exception:
        logger.exception("No se pudo cerrar preview_renderer correctamente")

    try:
        from .audio_cache import stop as _audio_cache_stop
    except ImportError:
        from audio_cache import stop as _audio_cache_stop
    try:
        _audio_cache_stop()
    except Exception:
        logger.exception("No se pudo detener el thread de evicción de audio_cache")

    try:
        ref_lib.shutdown()
    except Exception:
        logger.exception("No se pudo detener reference_library watcher correctamente")

def sanitize_track_name(name: Optional[str], fallback: str = "mastered") -> str:
    """Limpia un nombre de tema provisto por el usuario para usarlo como filename seguro."""
    if not name:
        return fallback
    name = name.strip()
    if not name:
        return fallback
    name = name.replace("/", "-").replace("\\", "-")
    name = "".join(c for c in name if c.isprintable())
    safe = "".join(c for c in name if c.isalnum() or c in " ._-()[]áéíóúÁÉÍÓÚñÑüÜ")
    safe = safe.strip(" .")
    safe = safe[:120]
    return safe or fallback

# Magic bytes por formato — RIFF/WAVE, FORM/AIFF y fLaC/OggS tienen firma
# fija y confiable. MP3 no (ID3v2 opcional + frame sync variable sin un
# patrón simple y confiable), así que se deja sin chequear, igual que
# siempre — no vale la pena arriesgar falsos rechazos de MP3s legítimos.
_AUDIO_MAGIC_CHECKS = {
    ".wav":  lambda d: len(d) >= 12 and d[:4] == b"RIFF" and d[8:12] == b"WAVE",
    ".aiff": lambda d: len(d) >= 12 and d[:4] == b"FORM" and d[8:12] == b"AIFF",
    ".aif":  lambda d: len(d) >= 12 and d[:4] == b"FORM" and d[8:12] == b"AIFF",
    ".flac": lambda d: len(d) >= 4 and d[:4] == b"fLaC",
    ".ogg":  lambda d: len(d) >= 4 and d[:4] == b"OggS",
}


def _check_audio_magic_bytes(filename: str, data: bytes) -> None:
    ext = os.path.splitext(filename)[-1].lower()
    check = _AUDIO_MAGIC_CHECKS.get(ext)
    if check and not check(data):
        raise HTTPException(400, f"El archivo no parece ser un {ext} válido (cabecera incorrecta) — ¿le cambiaron la extensión?")


async def read_and_validate(file: UploadFile) -> bytes:
    """Lee y valida un archivo subido: extensión permitida + tamaño máximo +
    magic bytes (evita que un archivo con extensión falseada, ej. un .exe
    renombrado a .wav, pase la validación solo por el nombre)."""
    # Validar extensión PRIMERO antes de leer (evita procesar datos innecesarios)
    validate_audio_file(file.filename)
    # Luego validar tamaño
    data = await file.read()
    if len(data) > MAX_FILE_SIZE:
        raise HTTPException(413, f"Archivo demasiado grande. Máximo: {MAX_FILE_SIZE // 1024 // 1024} MB")
    _check_audio_magic_bytes(file.filename, data)
    logger.info(f"✓ Upload validado: {file.filename} ({len(data) / 1024 / 1024:.1f} MB)")
    return data

async def resolve_input_source(file: Optional[UploadFile], library_id: Optional[str]) -> tuple:
    """Resuelve el audio de entrada de un endpoint que acepta O un archivo
    subido O un library_id (archivo ya guardado en LIBRARY_DIR). Devuelve
    (data: bytes, filename: str). Reemplaza el
    `validate_audio_file(file.filename); data = await read_and_validate(file)`
    que se repetía en cada endpoint de mastering — agregar soporte de
    librería a un endpoint nuevo es agregar `library_id` a la firma y
    reemplazar esas dos líneas por una llamada acá."""
    if library_id:
        path = library.get_path(LIBRARY_DIR, library_id)
        if path is None:
            raise HTTPException(404, "Archivo de la librería no encontrado (¿se borró?).")
        meta = library.get_meta(LIBRARY_DIR, library_id)
        filename = meta["original_filename"] if meta else os.path.basename(path)
        with open(path, "rb") as f:
            data = f.read()
        if len(data) > MAX_FILE_SIZE:
            raise HTTPException(413, f"Archivo demasiado grande. Máximo: {MAX_FILE_SIZE // 1024 // 1024} MB")
        return data, filename
    if file is None:
        raise HTTPException(400, "Falta el archivo: mandá 'file' o 'library_id'.")
    validate_audio_file(file.filename)
    data = await read_and_validate(file)
    return data, file.filename


# BUGFIX (/ai/auto-master): ai_assistant.decide_mastering() devuelve estas 4
# claves en escala LINEAL (0-1) con el nombre interno viejo del motor, pero
# process_audio()/apply_mastering_chain() esperan la versión "_db" (en dB) —
# no existe ningún "comp_threshold" ni "mb_low_threshold" etc. en la firma de
# process_audio(), que tampoco tiene **kwargs. Sin este fix, process_audio(
# **params) explota con "unexpected keyword argument" y el job de auto-master
# termina siempre en status=error. Se convierte lineal->dB (20*log10) y se
# renombra a la clave real que el motor espera.
def _fix_ai_decision_params(decision: dict) -> dict:
    """Normaliza el dict que devuelve decide_mastering() a los nombres/escala
    reales que acepta process_audio() (ver ai_assistant.AI_LINEAR_TO_DB_PARAMS).

    Implementación canónica en ai_assistant.fix_ai_decision_params — éste es un
    wrapper que conserva el nombre local (antes había tres copias de esta
    función: acá, en ai.py y en routers/ai.py)."""
    try:
        from . import ai_assistant as _aia
    except ImportError:
        import ai_assistant as _aia
    return _aia.fix_ai_decision_params(decision)


def _get_input_duration(input_path: str) -> Optional[float]:
    """Calcula la duración del archivo para que /dashboard pueda estimar el ETA del job."""
    duration = audio_service.get_duration(input_path)
    if duration is None:
        logger.warning(f"No se pudo calcular la duración de '{input_path}'")
    return duration


def cleanup_old() -> None:
    """Elimina archivos viejos (con TTL) en PROCESSED_DIR y STEMS_DIR.
    Evita llenar disco y reduce clutter. Se llama antes de cada job importante."""
    now = time.time()
    deleted_files = 0
    deleted_dirs = 0

    # Limpiar archivos individuales en PROCESSED_DIR
    try:
        for fname in os.listdir(PROCESSED_DIR):
            fpath = os.path.join(PROCESSED_DIR, fname)
            try:
                if os.path.isfile(fpath) and (now - os.path.getmtime(fpath)) > PROCESSED_TTL:
                    os.remove(fpath)
                    deleted_files += 1
            except OSError as e:
                logger.warning(f"No se pudo borrar {fpath}: {e}")
    except OSError as e:
        logger.warning(f"Error accediendo PROCESSED_DIR: {e}")

    # Limpiar directorios viejos en STEMS_DIR
    try:
        import shutil
        for dirname in os.listdir(STEMS_DIR):
            dpath = os.path.join(STEMS_DIR, dirname)
            try:
                if os.path.isdir(dpath) and (now - os.path.getmtime(dpath)) > PROCESSED_TTL:
                    shutil.rmtree(dpath, ignore_errors=True)
                    deleted_dirs += 1
            except OSError as e:
                logger.warning(f"No se pudo borrar directorio {dpath}: {e}")
    except OSError as e:
        logger.warning(f"Error accediendo STEMS_DIR: {e}")

    if deleted_files > 0 or deleted_dirs > 0:
        logger.info(f"🧹 Cleanup: {deleted_files} archivos + {deleted_dirs} directorios borrados (TTL: {PROCESSED_TTL}s)")

# Workers de background: la lógica de ejecución vive en job_runners.py;
# app.py solo ensambla sus dependencias y expone la API HTTP/WebSocket.
run_mastering_job, run_reference_job, run_normalize_job, run_stems_job = create_job_runners(
    jobs=jobs,
    cleanup_old=cleanup_old,
    process_audio=process_audio,
    process_audio_with_reference=process_audio_with_reference,
    normalize_by_lufs=normalize_by_lufs,
    separate_stems=separate_stems,
    separate_vocals_hq=separate_vocals_hq,
    analyze_stems_full=analyze_stems_full,
    measure_lufs_integrated=measure_lufs_integrated,
    stems_dir=STEMS_DIR,
)


app.include_router(create_info_router(
    app=app,
    jobs=jobs,
    upload_dir=UPLOAD_DIR,
    processed_dir=PROCESSED_DIR,
    stems_dir=STEMS_DIR,
    max_file_size=MAX_FILE_SIZE,
    mastering_presets=MASTERING_PRESETS,
    get_preset=get_preset,
    platform_loudness_targets=PLATFORM_LOUDNESS_TARGETS,
    frontend_origin=FRONTEND_ORIGIN,
    reference_library_module=ref_lib,
))
# BUGFIX (seguridad): estos routers manejan jobs, archivos y datos de usuario
# pero no tenían NINGUNA dependencia de auth — con el JWT armado y todo,
# quedaban accesibles sin login (cualquiera podía listar/bajar masters
# ajenos, tocar la librería, archivar jobs, etc). `dependencies=` a nivel
# include_router aplica get_current_user a todos los endpoints HTTP del
# router de una sola vez, sin tocar cada handler. El WS de /ws/dashboard es
# la excepción — ver nota en create_dashboard_router, ahí se autentica
# aparte porque los WebSocket del browser no pueden mandar header
# Authorization.
app.include_router(create_library_router(
    library_module=library,
    library_dir=LIBRARY_DIR,
    read_and_validate=read_and_validate,
    validate_audio_file=validate_audio_file,
), dependencies=[Depends(get_current_user)])
app.include_router(create_reference_library_router(
    reference_library_module=ref_lib,
    reference_library_dir=REFERENCE_LIBRARY_DIR,
    current_user_dependency=get_current_user,
), dependencies=[Depends(get_current_user)])
# Modo Álbum/EP (recomendación LANDR-gap #3): consistencia de loudness entre
# pistas de la librería — plan + render nivelado en PROCESSED_DIR.
app.include_router(create_album_router(
    library_module=library,
    library_dir=LIBRARY_DIR,
    processed_dir=PROCESSED_DIR,
    current_user_dependency=get_current_user,
), dependencies=[Depends(get_current_user)])
# Chequeo de entrega por plataforma (recomendación LANDR-gap #5): simulación
# del normalizador de streaming sobre las métricas del master.
app.include_router(create_delivery_router(
    current_user_dependency=get_current_user,
), dependencies=[Depends(get_current_user)])
# dashboard mezcla un GET normal con un WebSocket — el WS no puede llevar
# el dependencies=[...] de acá porque el browser no puede mandarle un header
# Authorization al handshake (ver /ws/mix-stream más abajo, mismo problema).
# create_dashboard_router() aplica el auth manualmente adentro para poder
# usar ?token= en el WS y Depends(get_current_user) en el GET.
app.include_router(create_dashboard_router(
    jobs=jobs,
    get_system_stats=get_system_stats,
    logger=logger,
    get_current_user=get_current_user,
    verify_ws_token=verify_ws_token,
    extract_ws_token=extract_ws_token,
    ws_subprotocol=WS_SUBPROTOCOL,
))
app.include_router(create_jobs_router(
    jobs=jobs,
    sanitize_track_name=sanitize_track_name,
    processed_dir=PROCESSED_DIR,
), dependencies=[Depends(get_current_user)])
app.include_router(create_projects_router(
    jobs=jobs,
    sanitize_track_name=sanitize_track_name,
    processed_dir=PROCESSED_DIR,
), dependencies=[Depends(get_current_user)])
app.include_router(create_auth_router(logger=logger, limiter=limiter))
app.include_router(create_analysis_router(
    upload_dir=UPLOAD_DIR,
    read_and_validate=read_and_validate,
    logger=logger,
    current_user_dependency=get_current_user,
    audio_service=audio_service,
))
app.include_router(create_ai_router(
    upload_dir=UPLOAD_DIR,
    read_and_validate=read_and_validate,
    resolve_input_source=resolve_input_source,
    validate_audio_file=validate_audio_file,
    jobs=jobs,
    logger=logger,
    run_mastering_job=run_mastering_job,
    current_user_dependency=get_current_user,
    limiter=limiter,
))
app.include_router(create_preview_router(
    preview_renderer=preview_renderer,
    library_dir=LIBRARY_DIR,
    read_and_validate=read_and_validate,
    validate_audio_file=validate_audio_file,
    current_user_dependency=get_current_user,
))

# ── Endpoints movidos a routers/ ───────────────────────────────────────────────
# - auth
# - analysis
# - ai
# Se mantienen aquí solo utilidades de negocio y endpoints de mastering/mix.

# Audio/mastering/mix endpoints are isolated from the app entrypoint.
_audio_router_dependencies = dict(
    globals()
)
app.include_router(create_stems_router(**_audio_router_dependencies))
app.include_router(create_mastering_router(**_audio_router_dependencies))
app.include_router(create_mixer_router(**_audio_router_dependencies))
app.include_router(create_streaming_router(**_audio_router_dependencies))
app.include_router(create_advanced_dsp_router(
    upload_dir=UPLOAD_DIR,
    processed_dir=PROCESSED_DIR,
    get_current_user=get_current_user,
    logger=logger
))
