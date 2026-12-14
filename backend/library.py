"""
Librería persistente de archivos de audio originales.

Problema que resuelve:
  UPLOAD_DIR es efímero: cada archivo se guarda con un nombre {job_id}_{filename}
  y en general se borra (o queda huérfano) al terminar el job. Para volver a
  masterizar/previsualizar el mismo tema, había que volver a subirlo desde
  cero cada vez.

Solución:
  Al guardar un archivo en la librería, se copia a LIBRARY_DIR con un nombre
  único (uuid) y se registra su metadata (nombre original, duración, sr,
  canales, tamaño, fecha de subida) en un índice JSON. NO tiene TTL — vive
  hasta que el usuario lo borra explícitamente desde la web. El frontend
  puede listar la librería (GET /library) y usar un archivo por su id, sin
  necesidad de volver a seleccionarlo del disco local.

Formato del índice ({LIBRARY_DIR}/_index.json):
  { file_id: {id, original_filename, stored_filename, size_bytes,
              duration_sec, sample_rate, channels, uploaded_at} }
"""
import copy
import json
import logging
import os
import tempfile
import threading
import time
import uuid
from typing import Optional

try:
    import soundfile as sf
except ImportError:  # pragma: no cover
    sf = None

_lock = threading.Lock()
_log = logging.getLogger("lgmdm.library")

# MED-1 fix: in-memory cache to avoid re-parsing JSON from disk on every call.
# Entries are cheap to hold in memory (metadata only, not audio data).
# FIX M3: la caché se indexa POR DIRECTORIO (abspath) — antes era un único
# slot global y un segundo library_dir recibía el índice del primero
# hasta el TTL.
_CACHE: dict = {}
_CACHE_TTL_SEC = 30.0


def _cache_key(library_dir: str) -> str:
    return os.path.abspath(library_dir)


def _get_index(library_dir: str) -> dict:
    """Cachea el índice en memoria con TTL de 30s para evitar N lecturas
    de disco por segundo cuando hay muchas llamadas a get_path/list_files."""
    now = time.monotonic()
    key = _cache_key(library_dir)
    with _lock:
        entry = _CACHE.get(key)
        if entry is not None and (now - entry["loaded_at"]) < _CACHE_TTL_SEC:
            return entry["index"]
        index = _load_index(library_dir)
        _CACHE[key] = {"index": index, "loaded_at": now}
        return index


def _invalidate_cache(library_dir: str = None) -> None:
    """Invalida la caché después de writes (add_file, delete_file).
    Sin argumento invalida todas las entradas (compat)."""
    with _lock:
        if library_dir is None:
            _CACHE.clear()
        else:
            _CACHE.pop(_cache_key(library_dir), None)


def _index_path(library_dir: str) -> str:
    return os.path.join(library_dir, "_index.json")


def _load_index(library_dir: str) -> dict:
    """Sin lock — el caller ya lo tiene tomado."""
    path = _index_path(library_dir)
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as exc:
        # FIX M3: índice corrupto/ilegible => fallo RUIDOSO (antes {} en
        # silencio: los archivos quedaban huérfanos invisibles y el próximo
        # _save_index persistía el vacío). Nunca se toca el disco acá.
        _log.error("Librería: índice corrupto en %s (%s) — abortando en vez de devolver {}", path, exc)
        raise RuntimeError(f"Índice de librería corrupto en {path}: {exc}") from exc
    if not isinstance(data, dict):
        _log.error("Librería: índice en %s no es un dict (es %s) — abortando", path, type(data).__name__)
        raise RuntimeError(f"Índice de librería inválido en {path}: se esperaba un objeto JSON")
    return data


def _save_index(library_dir: str, index: dict) -> None:
    """Escritura atómica (tmp + os.replace) para que un crash a mitad de
    escritura nunca deje el índice corrupto/truncado."""
    path = _index_path(library_dir)
    # BUGFIX: usar tempfile en lugar de .tmp{pid} para evitar conflictos
    # entre múltiples procesos escribiendo al mismo tiempo
    try:
        # NamedTemporaryFile en el mismo directorio asegura rename atómico
        fd, tmp = tempfile.mkstemp(dir=library_dir, prefix="_index_", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(index, f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        except Exception:
            try:
                os.unlink(tmp)
            except Exception:
                pass
            raise
    except Exception as e:
        # FIX M3: el error de persistencia PROPAGA (antes se tragaba con un
        # warning y add_file devolvía la metadata como si hubiera guardado).
        _log.error("Librería: error escribiendo índice %s: %s", path, e)
        raise


def _probe_audio(path: str) -> dict:
    """Duración/sr/canales leyendo solo el header (soundfile.info), sin
    decodificar el audio completo — instantáneo incluso con archivos de
    varios cientos de MB."""
    if sf is not None:
        try:
            info = sf.info(path)
            return {
                "duration_sec": round(float(info.frames) / float(info.samplerate), 2),
                "sample_rate": int(info.samplerate),
                "channels": int(info.channels),
            }
        except Exception:
            pass
    return {"duration_sec": None, "sample_rate": None, "channels": None}


def add_file(library_dir: str, original_filename: str, data: bytes) -> dict:
    """Guarda `data` como un nuevo archivo de la librería y devuelve su metadata."""
    os.makedirs(library_dir, exist_ok=True)
    file_id = uuid.uuid4().hex
    ext = os.path.splitext(original_filename)[1].lower() or ".wav"
    stored_name = f"{file_id}{ext}"
    stored_path = os.path.join(library_dir, stored_name)
    with open(stored_path, "wb") as f:
        f.write(data)

    meta = {
        "id": file_id,
        "original_filename": original_filename,
        "stored_filename": stored_name,
        "size_bytes": len(data),
        "uploaded_at": time.time(),
        **_probe_audio(stored_path),
    }
    with _lock:
        index = _load_index(library_dir)
        index[file_id] = meta
        try:
            _save_index(library_dir, index)
        except Exception:
            # FIX M3: si el índice no persistió, no dejar el archivo huérfano
            # en disco sin entrada: limpiarlo y propagar el error.
            try:
                os.unlink(stored_path)
            except OSError:
                pass
            raise
    _invalidate_cache(library_dir)
    return copy.deepcopy(meta)


def list_files(library_dir: str, offset: int = 0, limit: int = 100) -> tuple[list, int]:
    """Más reciente primero. Devuelve (files, total) para paginación real."""
    index = _get_index(library_dir)
    all_files = sorted(index.values(), key=lambda m: m.get("uploaded_at", 0), reverse=True)
    total = len(all_files)
    # FIX M3: copias defensivas — el caller no debe mutar la caché compartida.
    return copy.deepcopy(all_files[offset:offset + limit]), total


def get_meta(library_dir: str, file_id: str) -> Optional[dict]:
    # FIX M3: copia defensiva (antes devolvía la referencia mutable a la
    # caché compartida: cualquier mutación del caller la corrompía).
    index = _get_index(library_dir)
    meta = index.get(file_id)
    return copy.deepcopy(meta) if meta is not None else None


def get_path(library_dir: str, file_id: str) -> Optional[str]:
    """Devuelve la ruta en disco del archivo, o None si no existe (id inválido
    o el archivo fue borrado del disco por fuera de este módulo)."""
    meta = get_meta(library_dir, file_id)
    if meta is None:
        return None
    path = os.path.join(library_dir, meta["stored_filename"])
    return path if os.path.exists(path) else None


def delete_file(library_dir: str, file_id: str) -> bool:
    with _lock:
        index = _load_index(library_dir)
        meta = index.pop(file_id, None)
        if meta is None:
            return False
        _save_index(library_dir, index)  # si esto raises, el archivo NO se borra y el índice en disco queda intacto
    stored_path = os.path.join(library_dir, meta["stored_filename"])
    try:
        if os.path.exists(stored_path):
            os.remove(stored_path)
    except Exception:
        pass
    _invalidate_cache(library_dir)
    return True
