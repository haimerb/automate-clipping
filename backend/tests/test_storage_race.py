"""Regresión: la API no puede devolver 500 por una escritura concurrente.

La tarea de procesamiento reescribe `job.json` en un hilo mientras el endpoint
que creó el job lo relee del disco. Con escrituras no atómicas, la lectura podía
pillarse un archivo a medias (`get_job` → `None`) y FastAPI respondía 500.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app
from app.storage import JobStore
from app.transcriber import MockTranscriber


def test_save_job_es_atomico(tmp_path: Path) -> None:
    """`save_job` no deja el archivo a medias: escribe a un temporal y reemplaza."""
    store = JobStore(tmp_path)
    job = store.create_job("video.mp4", owner_id="u1")
    path = store.job_dir(job.id) / "job.json"

    # mientras se escribe, el lector siempre ve un JSON válido
    for _ in range(50):
        store.save_job(job)
        raw = path.read_text(encoding="utf-8")
        assert json.loads(raw)["id"] == job.id
    # no quedan temporales sueltos
    assert list(path.parent.glob("*.tmp")) == []


def test_get_job_tolera_un_archivo_corrupto(tmp_path: Path) -> None:
    store = JobStore(tmp_path)
    job = store.create_job("video.mp4", owner_id="u1")
    path = store.job_dir(job.id) / "job.json"
    path.write_text('{"id": "truncado', encoding="utf-8")
    assert store.get_job(job.id) is None
    # y vuelve a leerse bien cuando el archivo es válido
    store.save_job(job)
    assert store.get_job(job.id) is not None


def test_post_jobs_responde_aunque_la_tarea_reecriba_el_job(
    tmp_path: Path, auth_headers: dict[str, str]
) -> None:
    """El alta no relee `job.json`: si la tarea lo está escribiendo, da igual."""
    app = create_app(tmp_path / "storage", MockTranscriber())
    client = TestClient(app)

    # el store de la app devuelve None al leer el job (simula la carrera)
    app.state.store.get_job = lambda job_id: None  # type: ignore[method-assign]

    resp = client.post(
        "/api/jobs",
        headers=auth_headers,
        files={"file": ("video.mp4", b"fake", "video/mp4")},
    )
    assert resp.status_code == 202, resp.text
    assert resp.json()["filename"] == "video.mp4"
    assert resp.json()["brand_kit"]["primary"] == "#1E3A8A"


def test_escritura_concurrente_no_rompe_la_lectura(tmp_path: Path) -> None:
    """Con Many escrituras y lecturas a la vez, `get_job` nunca devuelve None."""
    store = JobStore(tmp_path)
    job = store.create_job("video.mp4", owner_id="u1")
    stop = threading.Event()
    misses: list[str] = []

    def writer() -> None:
        while not stop.is_set():
            store.save_job(job)

    thread = threading.Thread(target=writer, daemon=True)
    thread.start()
    try:
        for _ in range(300):
            if store.get_job(job.id) is None:
                misses.append("job")
                break
    finally:
        stop.set()
        thread.join(timeout=2)
    assert not misses, "get_job devolvió None con escrituras concurrentes"
