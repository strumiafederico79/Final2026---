"""
Configuración de performance para 8 CPUs / 32GB RAM.

FIX (informe DSP agente 2): este módulo era config MUERTA — nadie lo importaba
y los defaults vivían duplicados en cada endpoint. Ahora:
- WS_PREVIEW_CHUNK_SEC / WS_PREFETCH_CHUNKS los consume routers/streaming.py
  (defaults de chunk/prefetch de los 3 streams WS, + clamp de sanidad).
- AUDIO_CACHE_MAX_MB lo consume audio_cache.py (presupuesto de RAM del caché
  de previews, además del límite por entradas).
- CHAIN_POOL_WORKERS es LEGACY sin efecto: el ProcessPoolExecutor global se
  eliminó de streaming_engine.py (el streaming procesa por bloques sin pool
  global). Se conserva por compatibilidad con despliegues que setean la
  variable de entorno.

Todos los valores son overridables por variable de entorno (ver cada constante).
"""
import os


def _env_int(name: str, default: int) -> int:
    """Lee una variable de entorno como int, cayendo al default si no es parseable."""
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    """Lee una variable de entorno como float, cayendo al default si no es parseable."""
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


# LEGACY (sin efecto — ver docstring del módulo): el ProcessPoolExecutor
# global se eliminó de streaming_engine.py. Se conserva la variable para
# despliegues que aún la setean en el entorno.
CHAIN_POOL_WORKERS = _env_int("CHAIN_POOL_WORKERS", 6)

# Cache de audio en RAM — consumido por audio_cache.py como presupuesto total
# de bytes del caché de previews (además del límite MAX_ENTRIES).
# 512MB de caché = ~50 tracks de 3min a 44100 stereo float32
AUDIO_CACHE_MAX_MB = _env_int("AUDIO_CACHE_MAX_MB", 512)

# Chunks del preview WS — default de chunk_seconds en los 3 endpoints de
# routers/streaming.py (el valor explícito del cliente sigue ganando, con
# clamp de sanidad [0.25, 30] s). 1s = respuesta más rápida.
WS_PREVIEW_CHUNK_SEC = _env_float("WS_PREVIEW_CHUNK_SEC", 1.0)

# Prefetch de chunks paralelos — profundidad de la cola de chunks ya
# procesados en master_stream_to_pcm (amortigua jitter del consumidor;
# expuesta como perf.queue_depth en el evento "chunk" del WS).
WS_PREFETCH_CHUNKS = _env_int("WS_PREFETCH_CHUNKS", 3)
