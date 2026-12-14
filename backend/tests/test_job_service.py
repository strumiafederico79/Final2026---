"""Tests unitarios de JobService + JobStore (FIX M4/M5, §9 cobertura).

Solo stdlib (job_store/job_service no importan numpy ni fastapi): corren
sin el stack DSP completo. Cada test usa su propio directorio temporal.
"""
import json

import pytest

from job_service import JobService
from job_store import JobStore


@pytest.fixture
def svc(tmp_path):
    return JobService(storage_dir=str(tmp_path))


def test_delete_removes_job_from_queue(svc):
    """M4: delete() quita el id de _queue (antes quedaba stale)."""
    svc.create_job("job-a")
    svc.create_job("job-b")
    svc.delete("job-a")
    assert "job-a" not in svc._queue
    assert not svc.exists("job-a")


def test_enqueue_prunes_stale_queue_ids(svc):
    """M4: ids stale en la cola no explotan enqueue_job con KeyError."""
    svc.create_job("job-a")
    svc._queue.append("fantasma-inexistente")
    svc.enqueue_job("job-b")  # no debe lanzar KeyError
    assert "fantasma-inexistente" not in svc._queue


def test_get_job_returns_deep_copy(svc):
    """M4: mutar el dict devuelto (anidado) no altera el store."""
    svc.create_job("job-a", {"logs": []})
    leaked = svc.get_job("job-a")
    leaked["logs"].append({"message": "inyectado"})
    leaked["status"] = "done"
    stored = svc.get_job("job-a")
    assert stored["logs"] == []
    assert stored["status"] != "done"


def test_get_project_missing_raises_keyerror(svc):
    """M4: get_project ausente -> KeyError (contrato que routers/projects
    captura para responder 404)."""
    with pytest.raises(KeyError):
        svc.get_project("no-existe")


def test_projects_persist_across_instances(tmp_path):
    """M4: los proyectos sobreviven un reinicio (projects.json en disco)."""
    first = JobService(storage_dir=str(tmp_path))
    first.create_project("proj-1", {"owner_id": "user-1"})
    first.add_version("proj-1", "v1")
    second = JobService(storage_dir=str(tmp_path))
    project = second.get_project("proj-1")
    assert project["owner_id"] == "user-1"
    assert project["versions"][0]["version_name"] == "v1"


def test_jobstore_setitem_flushes_immediately(tmp_path):
    """M5: __setitem__ persiste al instante (flush), sin esperar debounce."""
    store = JobStore(storage_dir=str(tmp_path))
    store["job-1"] = {"id": "job-1", "progress": 42}
    on_disk = json.loads((tmp_path / "jobs.json").read_text(encoding="utf-8"))
    assert on_disk["job-1"]["progress"] == 42


def test_jobstore_pop_flushes_immediately(tmp_path):
    """M5: pop() también persiste al instante."""
    store = JobStore(storage_dir=str(tmp_path))
    store["job-1"] = {"id": "job-1"}
    store.pop("job-1")
    on_disk = json.loads((tmp_path / "jobs.json").read_text(encoding="utf-8"))
    assert "job-1" not in on_disk
