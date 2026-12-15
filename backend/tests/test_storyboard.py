from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import ai_generate as aig
from app import storyboard as sb
from app.main import create_app
from app.models import Clip
from app.storage import JobStore
from app.transcriber import MockTranscriber


# ── normalización ─────────────────────────────────────────────


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("primer_plano", "primer_plano"),
        ("Primer Plano", "primer_plano"),
        ("close up", "primer_plano"),
        ("plano medio", "plano_medio"),
        ("plano general", "plano_general"),
        ("detalle", "detalle"),
        ("b-roll", "b_roll"),
        ("broll", "b_roll"),
        ("inventado", "plano_medio"),
        ("", "plano_medio"),
        (None, "plano_medio"),
    ],
)
def test_normalize_plane(raw, expected) -> None:
    assert sb.normalize_plane(raw) == expected


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("estatico", "estatico"),
        ("Zoom In", "zoom_in"),
        ("zoom_out", "zoom_out"),
        ("paneo", "pan"),
        ("drone", "aereo"),
        ("inventado", "estatico"),
        (None, "estatico"),
    ],
)
def test_normalize_framing(raw, expected) -> None:
    assert sb.normalize_framing(raw) == expected


# ── armado ────────────────────────────────────────────────────


def test_build_from_script_uses_the_shots_of_the_llm() -> None:
    script = {
        "title": "Vender es entender",
        "sentences": ["Uno", "Dos", "Tres"],
        "narration_seconds": 30.0,
        "shots": [
            {"plane": "primer_plano", "framing": "zoom_in", "query": "a b"},
            {"plane": "detalle", "framing": "estatico", "query": "c d"},
            {"plane": "close up", "framing": "inventado", "query": "e f"},
        ],
    }
    board = sb.build_from_script(
        script,
        timings=[(0.0, 10.0), (10.0, 20.0), (20.0, 30.0)],
        assets=["uno.png", None, "tres.png"],
        platform="tiktok",
    )
    assert board.source == "ai"
    assert board.platform == "tiktok"
    assert len(board.scenes) == 3
    assert board.scenes[0].plane == "primer_plano"
    assert board.scenes[0].framing == "zoom_in"
    assert board.scenes[1].plane == "detalle"
    # alias en inglés y valor desconocido: se normalizan
    assert board.scenes[2].plane == "primer_plano"
    assert board.scenes[2].framing == "estatico"
    assert board.scenes[0].asset == "uno.png"
    assert board.scenes[1].asset is None
    assert board.scenes[2].duration == 10.0


def test_build_from_script_without_shots_derives_the_hook() -> None:
    """Si el modelo no manda `shots`, la primera escena es el gancho."""
    script = {"sentences": ["Uno", "Dos"], "narration_seconds": 20.0}
    board = sb.build_from_script(script)
    assert [scene.plane for scene in board.scenes] == ["primer_plano", "b_roll"]
    # sin timings: la duración se reparte en partes iguales
    assert board.scenes[0].start == 0.0
    assert board.scenes[1].end == 20.0


def test_build_from_clips_uses_each_clip_as_a_scene() -> None:
    clips = [
        Clip(id="c1", index=1, start=0.0, end=30.0, duration=30.0, title="Uno",
             line="gancho", script="gancho", score=1.0, thumbnail="thumb1.jpg"),
        Clip(id="c2", index=2, start=30.0, end=50.0, duration=20.0, title="Dos",
             line="otra", script="otra", score=0.9),
    ]
    board = sb.build_from_clips(clips, duration=50.0, platform="youtube_shorts")
    assert board.source == "clips"
    assert len(board.scenes) == 2
    assert board.scenes[0].plane == "primer_plano"
    assert board.scenes[1].plane == "plano_medio"
    assert board.scenes[0].asset == "thumb1.jpg"
    assert board.scenes[0].narration == "gancho"
    assert board.duration == 50.0


def test_storyboard_round_trip() -> None:
    board = sb.Storyboard(
        title="T",
        platform="tiktok",
        duration=12.5,
        source="ai",
        scenes=[sb.Scene(index=1, start=0.0, end=12.5, narration="hola",
                         plane="detalle", framing="pan")],
    )
    data = board.to_dict()
    again = sb.Storyboard.from_dict(data)
    assert again.to_dict() == data
    assert again.scenes[0].duration == 12.5


# ── persistencia y API ────────────────────────────────────────


def test_store_saves_and_reads_the_storyboard(tmp_path: Path) -> None:
    store = JobStore(tmp_path)
    job = store.create_job("video.mp4", owner_id="u1")
    assert store.get_storyboard(job.id) is None
    store.save_storyboard(job.id, {"title": "T", "scenes": [{"index": 1}]})
    saved = store.get_storyboard(job.id)
    assert saved is not None
    assert saved["title"] == "T"
    path = store.job_dir(job.id) / "storyboard.json"
    assert path.exists()
    assert json.loads(path.read_text(encoding="utf-8"))["title"] == "T"


def test_storyboard_endpoint_returns_the_stored_board(
    tmp_path: Path, auth_headers: dict[str, str], user_id: str
) -> None:
    app = create_app(tmp_path / "storage", MockTranscriber())
    client = TestClient(app)
    store = JobStore(tmp_path / "storage")
    job = store.create_job("video.mp4", owner_id=user_id)
    store.save_storyboard(
        job.id,
        sb.Storyboard(
            title="Mi historia",
            platform="tiktok",
            duration=30.0,
            source="ai",
            scenes=[sb.Scene(index=1, start=0.0, end=30.0, narration="hola",
                             plane="primer_plano", framing="zoom_in")],
        ).to_dict(),
    )
    resp = client.get(f"/api/jobs/{job.id}/storyboard", headers=auth_headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["title"] == "Mi historia"
    assert body["scenes"][0]["plane"] == "primer_plano"
    assert body["scenes"][0]["framing"] == "zoom_in"
    assert body["scenes"][0]["duration"] == 30.0


def test_storyboard_endpoint_falls_back_to_the_clips(
    tmp_path: Path, auth_headers: dict[str, str], user_id: str
) -> None:
    """Un job viejo (sin storyboard) responde con el storyboard derivado."""
    app = create_app(tmp_path / "storage", MockTranscriber())
    client = TestClient(app)
    store = JobStore(tmp_path / "storage")
    job = store.create_job("video.mp4", owner_id=user_id)
    store.save_clips(
        job.id,
        [Clip(id="c1", index=1, start=0.0, end=20.0, duration=20.0, title="Uno",
              line="gancho", script="gancho", score=1.0)],
    )
    resp = client.get(f"/api/jobs/{job.id}/storyboard", headers=auth_headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["source"] == "clips"
    assert body["scenes"][0]["narration"] == "gancho"


def test_storyboard_endpoint_hides_other_users_jobs(
    tmp_path: Path, auth_headers: dict[str, str]
) -> None:
    app = create_app(tmp_path / "storage", MockTranscriber())
    client = TestClient(app)
    store = JobStore(tmp_path / "storage")
    job = store.create_job("video.mp4", owner_id="otro-usuario")
    store.save_storyboard(job.id, {"title": "privado", "scenes": []})
    resp = client.get(f"/api/jobs/{job.id}/storyboard", headers=auth_headers)
    # 404 y no 403: no se revela que el job existe
    assert resp.status_code == 404, resp.text


def test_storyboard_endpoint_without_job_returns_404(
    tmp_path: Path, auth_headers: dict[str, str]
) -> None:
    app = create_app(tmp_path / "storage", MockTranscriber())
    client = TestClient(app)
    resp = client.get("/api/jobs/no-existe/storyboard", headers=auth_headers)
    assert resp.status_code == 404


# ── guion con storyboard ──────────────────────────────────────


def test_parse_script_json_normalizes_the_shots() -> None:
    raw = json.dumps(
        {
            "title": "T",
            "script": "Primera frase del guion. Segunda frase del guion.",
            "queries": ["a b", "c d"],
            "shots": [
                {"plane": "Primer Plano", "framing": "Zoom In"},
                {"plane": "inventado", "framing": "inventado"},
            ],
        }
    )
    parsed = aig._parse_script_json(raw)
    assert parsed["shots"][0]["plane"] == "primer_plano"
    assert parsed["shots"][0]["framing"] == "zoom_in"
    assert parsed["shots"][1]["plane"] == "plano_medio"
    assert parsed["shots"][1]["framing"] == "estatico"


def test_parse_script_json_without_shots_is_fine() -> None:
    raw = json.dumps({"title": "T", "script": "Una frase larga del guion.", "queries": ["a"]})
    parsed = aig._parse_script_json(raw)
    assert parsed["shots"] == []


def test_write_script_keeps_the_plane_of_every_scene(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """El guion expone el plano y el encuadre de cada escena."""
    monkeypatch.setenv("EDGETAPE_LLM_BASE_URL", "http://llm.test")
    monkeypatch.setenv("EDGETAPE_LLM_MODEL", "test-model")
    monkeypatch.setenv("EDGETAPE_LLM_API_KEY", "k")
    monkeypatch.setenv("EDGETAPE_TOPIC_PLAN", "0")
    monkeypatch.setenv("EDGETAPE_TOPIC_QA", "0")

    def _complete(system, user, **kwargs):
        return json.dumps(
            {
                "title": "T",
                "hook": "H",
                "script": "Primera frase del guion. Segunda frase del guion.",
                "queries": ["a b", "c d"],
                "shots": [
                    {"plane": "primer_plano", "framing": "zoom_in"},
                    {"plane": "detalle", "framing": "pan"},
                ],
            }
        )

    monkeypatch.setattr(aig, "_complete", _complete)
    info = aig.write_script("un tema", 20.0, "professional", "tiktok")
    assert [shot["plane"] for shot in info["shots"]] == ["primer_plano", "detalle"]
    assert [shot["framing"] for shot in info["shots"]] == ["zoom_in", "pan"]
    assert [shot["query"] for shot in info["shots"]] == ["a b", "c d"]
