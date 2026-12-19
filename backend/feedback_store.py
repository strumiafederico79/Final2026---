"""feedback_store.py — Recolección de feedback del asistente (recomendación
LANDR-gap #4, fase 1: DATOS).

El "AI real" de LANDR es un modelo entrenado sobre millones de masters.
Acá la base es otra: el asistente LLM/heurístico ya propone parámetros; lo
que falta es SABER CUÁNDO ACIERTA. Este módulo registra, por cada master
hecho con el asistente:

    {analysis_features, applied_params, action, ts}

donde action ∈ {"accepted" (descargó el master tal cual),
"remastered" (re-masterizó con otros parámetros), "regenerated"}. Con
esos pares (features → params → veredicto) un futuro entrenamiento tiene
su dataset supervisado — la fase 2 (entrenar un ranker) es proyecto
aparte; SIN esta fase de recolección no hay nada que entrenar.

Almacenamiento: JSONL append-only en FEEDBACK_FILE (default
data/feedback.jsonl — data/ está gitignored, es runtime data). Append con
lock de thread; sin dependencias nuevas; falla silenciosa a log (el
feedback NUNCA puede romper un master).
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from typing import Optional

logger = logging.getLogger(__name__)

try:
    from .config import DATA_DIR
except ImportError:  # pragma: no cover
    try:
        from config import DATA_DIR
    except ImportError:
        DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data")

FEEDBACK_FILE = os.getenv("FEEDBACK_FILE") or os.path.join(DATA_DIR, "feedback.jsonl")
_LOCK = threading.Lock()

VALID_ACTIONS = ("accepted", "remastered", "regenerated")


def record_feedback(action: str,
                    analysis_features: Optional[dict] = None,
                    applied_params: Optional[dict] = None,
                    user_email: Optional[str] = None,
                    source: str = "assistant") -> bool:
    """Registra un evento de feedback. Nunca lanza (log y False).

    action: 'accepted' (el usuario descargó el master propuesto tal cual),
    'remastered' (re-masterizó cambiando parámetros), 'regenerated' (pidió
    otra pasada de IA sobre el mismo material).
    """
    if action not in VALID_ACTIONS:
        logger.warning("feedback: action inválida %r (válidas: %s)", action, VALID_ACTIONS)
        return False
    entry = {
        "ts": round(time.time(), 3),
        "action": action,
        "source": str(source),
        "analysis": analysis_features or {},
        "params": applied_params or {},
    }
    if user_email:
        # Email hasheado a nivel de bit-commit (no PII cruda en el dataset):
        # suficiente para agrupar por usuario sin guardar el email.
        import hashlib
        entry["user_hash"] = hashlib.sha256(str(user_email).encode()).hexdigest()[:16]
    try:
        os.makedirs(os.path.dirname(FEEDBACK_FILE), exist_ok=True)
        with _LOCK:
            with open(FEEDBACK_FILE, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
        return True
    except Exception:
        logger.exception("feedback: no se pudo registrar (no interrumpe el master)")
        return False


def feedback_stats() -> dict:
    """Resumen para diagnóstico (cuántos eventos y de qué tipo)."""
    counts = {"total": 0}
    try:
        with _LOCK:
            if not os.path.isfile(FEEDBACK_FILE):
                return {"total": 0, "file": FEEDBACK_FILE}
            with open(FEEDBACK_FILE, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        ev = json.loads(line)
                        a = ev.get("action", "?")
                        counts[a] = counts.get(a, 0) + 1
                        counts["total"] += 1
                    except json.JSONDecodeError:
                        continue
    except Exception:
        logger.exception("feedback_stats falló")
    counts["file"] = FEEDBACK_FILE
    return counts


__all__ = ["record_feedback", "feedback_stats", "VALID_ACTIONS", "FEEDBACK_FILE"]
