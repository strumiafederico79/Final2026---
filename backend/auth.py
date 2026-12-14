"""
auth.py — Sistema de autenticación con registro + aprobación manual.

Flujo:
  1. Usuario se registra (POST /auth/register) → queda en estado pending
  2. Admin aprueba (POST /auth/admin/approve/{user_id}) → usuario puede loguearse
  3. Login (POST /auth/login) → devuelve JWT
  4. Endpoints protegidos requieren header: Authorization: Bearer <token>

Almacenamiento: JSON en disco (users_db.json) — simple, sin dependencias extra.
Para producción con muchos usuarios migrar a SQLite o PostgreSQL.

Admin: se crea automáticamente al arrancar si no existe. Credenciales en .env:
  ADMIN_EMAIL=admin@tudominio.com
  ADMIN_PASSWORD=tu_password_seguro
  JWT_SECRET=string_aleatorio_largo
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import string
import threading
import time
import uuid
from typing import Optional

from fastapi import Cookie, Depends, Header, HTTPException, Response

try:
    from dotenv import load_dotenv
    _env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if os.path.exists(_env_path):
        load_dotenv(_env_path)
    else:
        load_dotenv()
except ImportError:
    pass

logger = logging.getLogger(__name__)

# ── Config ────────────────────────────────────────────────────────────────────

USERS_DB_PATH  = os.getenv("USERS_DB_PATH", "users_db.json")

# JWT_SECRET: CRÍTICO para seguridad. Si no está configurado en producción,
# se genera un valor aleatorio (único por ejecución) en dev, pero se loguea
# una advertencia. En producción, DEBE configurarse en .env o secrets.
def _get_or_generate_jwt_secret() -> tuple[str, bool]:
    """Returns (secret, was_generated)."""
    secret = os.getenv("JWT_SECRET", "").strip()
    if secret:
        return secret, False
    generated = secrets.token_urlsafe(32)
    return generated, True

_jwt_secret, _JWT_SECRET_WAS_GENERATED = _get_or_generate_jwt_secret()
JWT_SECRET = _jwt_secret

# Flag экспортируемый para que app.py pueda проверять при старте
JWT_SECRET_WAS_GENERATED = _JWT_SECRET_WAS_GENERATED
JWT_EXPIRY_SEC = int(os.getenv("JWT_EXPIRY_HOURS", "168")) * 3600  # 7 días por defecto
ADMIN_EMAIL    = os.getenv("ADMIN_EMAIL", "admin@master.local")

# ADMIN_PASSWORD: genera una contraseña fuerte aleatoria si no está configurada.
# El admin debe cambiarla en la primera sesión o configurarla en .env.
def _get_or_generate_admin_password() -> str:
    password = os.getenv("ADMIN_PASSWORD", "").strip()
    if password:
        if len(password) < 8:
            logger.error("❌ ADMIN_PASSWORD es muy corta (mín. 8 caracteres)")
            raise ValueError("ADMIN_PASSWORD configurado pero es demasiado débil")
        return password
    # Generar una contraseña segura aleatoria: 16 caracteres alfanuméricos + símbolos
    generated = "".join(
        secrets.choice(string.ascii_letters + string.digits + "!@#$%^&*") for _ in range(16)
    )
    logger.debug(
        "ADMIN_PASSWORD no configurado. Contraseña generada disponible en logs de debug."
        " CÁMBIALA en la primera sesión. En producción, define ADMIN_PASSWORD en .env."
    )
    return generated

ADMIN_PASSWORD = _get_or_generate_admin_password()

_db_lock = threading.RLock()

# ── Helpers de hash y JWT ─────────────────────────────────────────────────────

def _hash_password(password: str) -> str:
    salt = os.urandom(16)
    key = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000)
    return base64.b64encode(salt + key).decode()

def _verify_password(password: str, hashed: str) -> bool:
    try:
        raw = base64.b64decode(hashed.encode())
        salt, key = raw[:16], raw[16:]
        candidate = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000)
        return hmac.compare_digest(key, candidate)
    except Exception:
        return False

def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

def _create_jwt(user_id: str, email: str, role: str) -> str:
    header  = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    payload = _b64url(json.dumps({
        "sub": user_id,
        "email": email,
        "role": role,
        "iat": int(time.time()),
        "exp": int(time.time()) + JWT_EXPIRY_SEC,
    }).encode())
    sig = _b64url(hmac.new(
        JWT_SECRET.encode(), f"{header}.{payload}".encode(), hashlib.sha256
    ).digest())
    return f"{header}.{payload}.{sig}"

def _verify_jwt(token: str) -> dict:
    try:
        parts = token.split(".")
        if len(parts) != 3:
            raise ValueError("formato inválido")
        header, payload, sig = parts
        expected_sig = _b64url(hmac.new(
            JWT_SECRET.encode(), f"{header}.{payload}".encode(), hashlib.sha256
        ).digest())
        if not hmac.compare_digest(sig, expected_sig):
            raise ValueError("firma inválida")
        padding = 4 - len(payload) % 4
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * padding))
        if data.get("exp", 0) < time.time():
            raise ValueError("token expirado")
        return data
    except Exception:
        logger.exception("Auth: token inválido")
        raise HTTPException(status_code=401, detail="Token inválido")

# ── DB de usuarios (JSON en disco) ────────────────────────────────────────────

def _load_db() -> dict:
    # FIX M1: un archivo existente pero corrupto/ilegible NO devuelve
    # {"users": {}} en silencio — el próximo _save_db persistiría ese dict
    # vacío sobre la base real (pérdida total de usuarios). Ahora: log +
    # raise. El caso legítimo "todavía no hay archivo" sí arranca vacío.
    # Además se garantiza la clave "users" (JSON válido sin ella => {}).
    with _db_lock:
        if not os.path.exists(USERS_DB_PATH):
            return {"users": {}}
        try:
            with open(USERS_DB_PATH, "r") as f:
                db = json.load(f)
        except Exception:
            logger.exception("Auth: ERROR leyendo DB de usuarios en %s — abortando (no se devuelve {} vacío)", USERS_DB_PATH)
            raise HTTPException(status_code=500, detail="Base de usuarios corrupta o ilegible: operación abortada para no perder datos.")
        if not isinstance(db, dict) or not isinstance(db.get("users", {}), dict):
            logger.error("Auth: DB en %s con forma inválida (se esperaba dict con clave users): %r", USERS_DB_PATH, type(db).__name__)
            raise HTTPException(status_code=500, detail="Base de usuarios corrupta (forma inválida): operación abortada.")
        db.setdefault("users", {})
        return db

def _save_db(db: dict) -> None:
    with _db_lock:
        import os
        import tempfile
        fd, tmp_path = tempfile.mkstemp(dir=os.path.dirname(USERS_DB_PATH), prefix=".users_db_", suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(db, f, indent=2)
            os.replace(tmp_path, USERS_DB_PATH)
        except Exception:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
            raise

def _get_user_by_email(email: str) -> Optional[dict]:
    db = _load_db()
    for u in db["users"].values():
        if (u.get("email") or "").lower() == email.lower():
            return u
    return None

def _get_user_by_id(user_id: str) -> Optional[dict]:
    db = _load_db()
    return db["users"].get(user_id)

# ── Bootstrap: crear admin si no existe ──────────────────────────────────────

def bootstrap_admin() -> None:
    # FIX M1: _db_lock (RLock) sostenido entre load->modify->save; sin esto
    # dos altas concurrentes se pisan (read-modify-write race).
    with _db_lock:
        _bootstrap_admin_locked()


def _bootstrap_admin_locked() -> None:
    existing = _get_user_by_email(ADMIN_EMAIL)
    if existing:
        return
    db = _load_db()
    admin_id = str(uuid.uuid4())
    db["users"][admin_id] = {
        "id": admin_id,
        "email": ADMIN_EMAIL,
        "password_hash": _hash_password(ADMIN_PASSWORD),
        "role": "admin",
        "status": "approved",
        "name": "Admin",
        "created_at": time.time(),
        "approved_at": time.time(),
    }
    _save_db(db)

# ── FastAPI dependency: usuario actual ────────────────────────────────────────

AUTH_DISABLED = os.getenv("AUTH_DISABLED", "1").strip().lower() in ("1", "true", "yes", "on")


def _local_auth_user() -> dict:
    """Usuario local cuando AUTH_DISABLED=1 (login desactivado por configuración)."""
    return {
        "id": "local-admin",
        "email": ADMIN_EMAIL or "admin@local",
        "name": "Admin",
        "role": "admin",
        "status": "approved",
    }


def get_current_user(
    authorization: Optional[str] = Header(None),
    lgmdm_access_token: Optional[str] = Cookie(None),
) -> dict:
    """Auth vía cookie HttpOnly (preferido) o Authorization header (backward compat).
    SEC-A-01: cookie HttpOnly evita que un XSS residual (e.g. SEC-M03) pueda
    exfiltar el token via document.cookie. Sigue aceptando Authorization
    header para clientes no-browser (curl, scripts, postman).

    Si AUTH_DISABLED=1 (default actual), se desactiva el login y se devuelve
    un usuario admin local para no bloquear la consola.
    """
    if AUTH_DISABLED:
        return _local_auth_user()

    token = None
    if authorization and authorization.startswith("Bearer "):
        token = authorization.split(" ", 1)[1]
    elif lgmdm_access_token:
        token = lgmdm_access_token
    if not token:
        raise HTTPException(status_code=401, detail="Se requiere autenticación")
    payload = _verify_jwt(token)
    user = _get_user_by_id(payload["sub"])
    if not user:
        raise HTTPException(status_code=401, detail="Usuario no encontrado")
    if user["status"] != "approved":
        raise HTTPException(status_code=403, detail="Tu cuenta está pendiente de aprobación")
    return user


# ── Cookie helpers (SEC-A-01) ──────────────────────────────────────────────────

AUTH_COOKIE_NAME = "lgmdm_access_token"
AUTH_COOKIE_MAX_AGE_SEC = JWT_EXPIRY_SEC


def set_auth_cookie(response: Response, token: str, secure: bool = True) -> None:
    """Setea cookie HttpOnly con el JWT. Secure flag depende del transporte —
    en localhost (HTTP) lo apagamos para que browser la acepte; en
    producción (HTTPS) Secure=True.

    SameSite: producción sirve la API bajo /api en el MISMO origin que el
    frontend (Caddy handle_path → reverse_proxy), así que la cookie es
    first-party → Lax alcanza y es más seguro que None (restringe envío
    cross-site). En dev localhost:80 → localhost:8000 es same-site (host
    igual, puerto irrelevante), también Lax. None solo sería necesario si
    volviéramos a servir la API en un subdominio cross-site."""
    response.set_cookie(
        key=AUTH_COOKIE_NAME,
        value=token,
        max_age=AUTH_COOKIE_MAX_AGE_SEC,
        path="/",
        secure=secure,
        httponly=True,
        samesite="lax",
    )


def clear_auth_cookie(response: Response, secure: bool = True) -> None:
    response.delete_cookie(
        key=AUTH_COOKIE_NAME,
        path="/",
        secure=secure,
        httponly=True,
        # Mismo samesite que set_auth_cookie — si no, el browser puede no
        # matchear la cookie a borrar (mismos atributos = delete seguro).
        samesite="lax",
    )

def get_admin_user(current_user: dict = Depends(get_current_user)) -> dict:
    if current_user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Se requiere rol de administrador")
    return current_user

# ── Handlers de endpoints (se registran en app.py) ───────────────────────────

def handle_register(email: str, password: str, name: str) -> dict:
    email = email.strip().lower()
    if not email or "@" not in email:
        raise HTTPException(status_code=400, detail="Email inválido")
    if len(password) < 8:
        raise HTTPException(status_code=400, detail="La contraseña debe tener al menos 8 caracteres")
    # FIX M1: duplicado-check + insert + save atómicos bajo _db_lock.
    with _db_lock:
        if _get_user_by_email(email):
            raise HTTPException(status_code=409, detail="Ya existe una cuenta con ese email")
        return _register_locked(email, password, name)


def _register_locked(email: str, password: str, name: str) -> dict:
    db = _load_db()
    user_id = str(uuid.uuid4())
    db["users"][user_id] = {
        "id": user_id,
        "email": email,
        "password_hash": _hash_password(password),
        "role": "user",
        "status": "pending",
        "name": name.strip() or email.split("@")[0],
        "created_at": time.time(),
        "approved_at": None,
    }
    _save_db(db)
    return {
        "message": "Registro exitoso. Tu cuenta está pendiente de aprobación.",
        "user_id": user_id,
        "status": "pending",
    }

def handle_login(email: str, password: str) -> dict:
    user = _get_user_by_email(email.strip().lower())
    if not user or not _verify_password(password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="Email o contraseña incorrectos")
    if user["status"] == "pending":
        raise HTTPException(status_code=403, detail="Tu cuenta está pendiente de aprobación")
    if user["status"] == "rejected":
        raise HTTPException(status_code=403, detail="Tu cuenta ha sido rechazada")

    token = _create_jwt(user["id"], user["email"], user["role"])
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_in": JWT_EXPIRY_SEC,
        "user": {
            "id": user["id"],
            "email": user["email"],
            "name": user["name"],
            "role": user["role"],
        },
    }



WS_TICKET_EXPIRY_SEC = int(os.getenv("WS_TICKET_EXPIRY_SEC", "60"))

def handle_ws_ticket(current_user: dict = Depends(get_current_user)) -> dict:
    """Issue a short-lived signed token dedicated to a WebSocket handshake."""
    now = int(time.time())
    payload = {
        "sub": current_user["id"],
        "email": current_user["email"],
        "role": current_user["role"],
        "iat": now,
        "exp": now + WS_TICKET_EXPIRY_SEC,
        "aud": "websocket",
        "typ": "ws-ticket",
    }
    header = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    body = _b64url(json.dumps(payload).encode())
    sig = _b64url(hmac.new(JWT_SECRET.encode(), f"{header}.{body}".encode(), hashlib.sha256).digest())
    return {"token": f"{header}.{body}.{sig}", "expires_in": WS_TICKET_EXPIRY_SEC}

def handle_me(current_user: dict = Depends(get_current_user)) -> dict:
    return {
        "id": current_user["id"],
        "email": current_user["email"],
        "name": current_user["name"],
        "role": current_user["role"],
        "status": current_user["status"],
    }

def handle_list_users(admin: dict = Depends(get_admin_user)) -> list:
    db = _load_db()
    return [
        {
            "id": u["id"],
            "email": u["email"],
            "name": u["name"],
            "role": u["role"],
            "status": u["status"],
            "created_at": u["created_at"],
            "approved_at": u.get("approved_at"),
        }
        for u in db["users"].values()
        if u["id"] != admin["id"]
    ]

def handle_approve_user(user_id: str, admin: dict = Depends(get_admin_user)) -> dict:
    with _db_lock:
        return _approve_locked(user_id)


def _approve_locked(user_id: str) -> dict:
    db = _load_db()
    user = db["users"].get(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="Usuario no encontrado")
    user["status"] = "approved"
    user["approved_at"] = time.time()
    _save_db(db)
    return {"message": f"Usuario {user['email']} aprobado", "user_id": user_id}

def handle_reject_user(user_id: str, admin: dict = Depends(get_admin_user)) -> dict:
    with _db_lock:
        return _reject_locked(user_id)


def _reject_locked(user_id: str) -> dict:
    db = _load_db()
    user = db["users"].get(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="Usuario no encontrado")
    if user.get("role") == "admin":
        raise HTTPException(status_code=400, detail="No podés rechazar al admin")
    user["status"] = "rejected"
    _save_db(db)
    return {"message": f"Usuario {user['email']} rechazado", "user_id": user_id}

def handle_delete_user(user_id: str, admin: dict = Depends(get_admin_user)) -> dict:
    with _db_lock:
        return _delete_locked(user_id)


def _delete_locked(user_id: str) -> dict:
    db = _load_db()
    user = db["users"].get(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="Usuario no encontrado")
    if user.get("role") == "admin":
        raise HTTPException(status_code=400, detail="No podés eliminar al admin")
    del db["users"][user_id]
    _save_db(db)
    return {"message": "Usuario eliminado", "user_id": user_id}

def handle_change_password(
    current_password: str,
    new_password: str,
    current_user: dict = Depends(get_current_user)
) -> dict:
    # FIX M2: con AUTH_DISABLED=1 el usuario local no tiene password_hash
    # (ni fila en la DB) → KeyError/500. Respuesta controlada.
    if not current_user.get("password_hash"):
        raise HTTPException(status_code=400, detail="La autenticación está desactivada (AUTH_DISABLED=1): no hay contraseña para cambiar.")
    if not _verify_password(current_password, current_user["password_hash"]):
        raise HTTPException(status_code=401, detail="Contraseña actual incorrecta")
    if len(new_password) < 8:
        raise HTTPException(status_code=400, detail="La nueva contraseña debe tener al menos 8 caracteres")
    # FIX M1: load->modify->save bajo _db_lock y guarda si la fila no existe.
    with _db_lock:
        db = _load_db()
        record = db["users"].get(current_user["id"])
        if record is None:
            raise HTTPException(status_code=404, detail="Usuario no encontrado")
        record["password_hash"] = _hash_password(new_password)
        _save_db(db)
    return {"message": "Contraseña actualizada"}
