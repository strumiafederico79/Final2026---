"""Fixtures compartidas para tests del backend LGMDM.

Uso:
    cd /root/nuevito/backend
    /root/nuevito/backend/.venv/bin/pytest tests/ -v

Los tests corren contra el backend importándolo directo (no levantan un
server separado). FastAPI TestClient maneja el HTTP via httpx in-process.

FIX §9 (aislamiento + determinismo):
- TODAS las variables de entorno se fijan acá ARRIBA, antes de importar
  app/auth/config (pytest carga este conftest antes que los test modules).
  Antes AUTH_DISABLED nunca se seteaba: el default de código es 1 y los
  tests que esperaban 401 (test_auth) no podían pasar tal como estaban
  escritos. Ahora la suite corre con AUTH_DISABLED=0 y ejercita el camino
  401 real; los tests WS usan ticket JWT real (ver test_ws_ref_stream.py).
- JOB_STORE_DIR/UPLOAD_DIR/PROCESSED_DIR/etc. apuntan a un árbol temporal
  único de la sesión (nunca a los directorios reales de trabajo) y se
  borra en pytest_sessionfinish.
- El reload de módulos sigue siendo session-scope (arrancar la app es
  caro), pero ahora es determinista: el env ya está fijo antes del primer
  import, así que reload(app) + reload(auth) no dependen del orden en que
  corran los tests. Cada test debe usar datos propios (emails/ids únicos)
  en vez de asumir estado limpio entre tests.
"""
import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

# Asegurar que el backend está en el path
BACKEND_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(BACKEND_DIR))

# ── Entorno de tests: fijado ANTES de cualquier import de app/auth ──
_TEST_ROOT = Path(tempfile.mkdtemp(prefix="lgmdm-tests-"))
os.environ["AUTH_DISABLED"] = "0"
os.environ["TESTING"] = "1"
os.environ["ADMIN_EMAIL"] = "test-admin@lgmdm.test"
os.environ["ADMIN_PASSWORD"] = "TestAdmin1234"
os.environ["USERS_DB_PATH"] = str(_TEST_ROOT / "users_db.json")
os.environ["JOB_STORE_DIR"] = str(_TEST_ROOT / "jobs")
os.environ["UPLOAD_DIR"] = str(_TEST_ROOT / "uploads")
os.environ["PROCESSED_DIR"] = str(_TEST_ROOT / "processed")
os.environ["STEMS_DIR"] = str(_TEST_ROOT / "processed_stems")
os.environ["STEM_LIBRARY_DIR"] = str(_TEST_ROOT / "stem_library")
os.environ["REFERENCE_LIBRARY_DIR"] = str(_TEST_ROOT / "reference_library")


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(_TEST_ROOT, ignore_errors=True)


@pytest.fixture(scope="session")
def temp_users_db():
    """Path del users_db.json temporal aislado (fijado arriba, pre-import)."""
    yield Path(os.environ["USERS_DB_PATH"])
    db_path = Path(os.environ["USERS_DB_PATH"])
    if db_path.exists():
        db_path.unlink()


@pytest.fixture(scope="session")
def client(temp_users_db):
    """TestClient de FastAPI. Importa app DESPUÉS de fijar todo el env.

    Se recargan auth y app para que las constantes leídas al importar
    (AUTH_DISABLED, USERS_DB_PATH, dirs de config) tomen los valores de
    test aunque algo los haya importado antes en el proceso."""
    import importlib

    import auth as auth_module

    importlib.reload(auth_module)
    import app as app_module

    importlib.reload(app_module)
    with TestClient(app_module.app) as c:
        yield c


@pytest.fixture
def auth_token(client):
    """Login con el admin de test → retorna el access_token.
    Limpia cookies antes del test para que no herede sesión de tests anteriores."""
    client.cookies.clear()
    resp = client.post(
        "/auth/login",
        json={"email": "test-admin@lgmdm.test", "password": "TestAdmin1234"},
    )
    assert resp.status_code == 200, f"Login failed: {resp.text}"
    return resp.json()["access_token"]


@pytest.fixture
def auth_headers(auth_token):
    """Headers con Authorization Bearer para endpoints protegidos."""
    return {"Authorization": f"Bearer {auth_token}"}


@pytest.fixture
def clean_client(client):
    """Client con cookies limpias (para tests que verifican 401 sin token)."""
    client.cookies.clear()
    return client
