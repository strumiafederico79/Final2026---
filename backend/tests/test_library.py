"""Tests unitarios de library.py (FIX M3, §9 cobertura).

library.py es stdlib + soundfile opcional: sin soundfile (o con un archivo
que no es audio) el probe devuelve metadata None, que es justo lo que
necesitan estos tests de índice/caché/persistencia. Cada test usa
directorios temporales propios (tmp_path).
"""
import os

import pytest

import library


def test_cache_isolated_per_directory(tmp_path):
    """M3: la caché se indexa por directorio — dos dirs no se contaminan."""
    dir_a = str(tmp_path / "a")
    dir_b = str(tmp_path / "b")
    meta = library.add_file(dir_a, "tema.wav", b"fake-audio-a")
    files_b, total_b = library.list_files(dir_b)
    assert (files_b, total_b) == ([], 0)
    files_a, total_a = library.list_files(dir_a)
    assert total_a == 1
    assert files_a[0]["id"] == meta["id"]


def test_corrupt_index_raises(tmp_path):
    """M3: índice corrupto -> RuntimeError ruidoso (antes {} silencioso)."""
    lib_dir = str(tmp_path / "lib")
    os.makedirs(lib_dir)
    with open(os.path.join(lib_dir, "_index.json"), "w", encoding="utf-8") as f:
        f.write("{esto no es json")
    with pytest.raises(RuntimeError):
        library.list_files(lib_dir)


def test_save_failure_propagates_and_cleans_up(tmp_path, monkeypatch):
    """M3: si el índice no persiste, add_file PROPAGA el error y no deja el
    archivo huérfano en disco (antes devolvía la metadata como éxito)."""
    lib_dir = str(tmp_path / "lib")

    def _boom(*args, **kwargs):
        raise OSError("disco lleno (simulado)")

    monkeypatch.setattr(library.os, "replace", _boom)
    with pytest.raises(OSError):
        library.add_file(lib_dir, "tema.wav", b"fake-audio")
    # Sin archivo almacenado ni tmp del índice en el directorio.
    assert os.listdir(lib_dir) == []


def test_get_meta_returns_defensive_copy(tmp_path):
    """M3: mutar el dict devuelto no corrompe la caché compartida."""
    lib_dir = str(tmp_path / "lib")
    meta = library.add_file(lib_dir, "tema.wav", b"fake-audio")
    leaked = library.get_meta(lib_dir, meta["id"])
    leaked["original_filename"] = "HACKEADO.wav"
    assert library.get_meta(lib_dir, meta["id"])["original_filename"] == "tema.wav"
