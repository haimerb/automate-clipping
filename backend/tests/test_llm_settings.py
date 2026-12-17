from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import ai_generate, llm_config
from app.main import create_app
from app.providers.llm import build_registry
from app.transcriber import MockTranscriber


def _client(tmp_path: Path) -> TestClient:
    return TestClient(create_app(tmp_path / "storage", MockTranscriber()))


def _register(client: TestClient, email: str) -> dict[str, str]:
    resp = client.post(
        "/api/auth/register", json={"email": email, "password": "clave123", "name": "Tester"}
    )
    assert resp.status_code == 201
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


# ── el archivo de ajustes ─────────────────────────────────────


def test_settings_file_is_written_atomically(tmp_path: Path) -> None:
    root = tmp_path / "storage"
    saved = llm_config.save(root, provider="groq", model="m", api_key="k")
    assert saved.provider == "groq"
    path = root / llm_config.SETTINGS_FILE
    assert path.exists()
    assert not path.with_name(path.name + ".tmp").exists()
    assert json.loads(path.read_text(encoding="utf-8"))["api_key"] == "k"


def test_settings_default_to_the_provider_defaults(tmp_path: Path) -> None:
    saved = llm_config.save(tmp_path, provider="nvidia")
    assert saved.base_url == llm_config.DEFAULT_BASE_URL["nvidia"]
    assert saved.model == llm_config.DEFAULT_MODEL["nvidia"]
    assert saved.configured is False, "sin clave no hay provider remoto"


def test_saving_keeps_the_key_when_it_is_not_sent(tmp_path: Path) -> None:
    llm_config.save(tmp_path, provider="groq", model="m", api_key="secreto")
    again = llm_config.save(tmp_path, provider="groq", model="m2")
    assert again.api_key == "secreto"
    assert again.model == "m2"


def test_switching_provider_drops_the_old_key(tmp_path: Path) -> None:
    llm_config.save(tmp_path, provider="groq", model="m", api_key="secreto")
    other = llm_config.save(tmp_path, provider="nvidia")
    assert other.api_key == ""
    assert other.base_url == llm_config.DEFAULT_BASE_URL["nvidia"]
    assert other.model == llm_config.DEFAULT_MODEL["nvidia"]


def test_clear_removes_the_file(tmp_path: Path) -> None:
    llm_config.save(tmp_path, provider="groq", model="m", api_key="k")
    llm_config.clear(tmp_path)
    assert not (tmp_path / llm_config.SETTINGS_FILE).exists()
    assert llm_config.load_file(tmp_path).configured is False


def test_unknown_provider_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        llm_config.save(tmp_path, provider="inventado")


# ── la API ────────────────────────────────────────────────────


def test_llm_settings_require_auth(tmp_path: Path) -> None:
    client = _client(tmp_path)
    assert client.get("/api/settings/llm").status_code == 401


def test_llm_settings_never_return_the_key(tmp_path: Path) -> None:
    client = _client(tmp_path)
    headers = _register(client, "llm@test.dev")

    resp = client.put(
        "/api/settings/llm",
        json={"provider": "groq", "model": "openai/gpt-oss-20b", "api_key": "secreto"},
        headers=headers,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert "api_key" not in body
    assert body["has_api_key"] is True
    assert body["provider"] == "groq"
    assert body["configured"] is True
    assert body["source"] == "app"

    # el GET tampoco devuelve la clave
    got = client.get("/api/settings/llm", headers=headers).json()
    assert "api_key" not in got
    assert got["model"] == "openai/gpt-oss-20b"
    assert got["has_api_key"] is True


def test_llm_settings_reject_an_unknown_provider(tmp_path: Path) -> None:
    client = _client(tmp_path)
    headers = _register(client, "llm2@test.dev")
    resp = client.put(
        "/api/settings/llm", json={"provider": "inventado"}, headers=headers
    )
    assert resp.status_code == 422


def test_delete_llm_settings_falls_back_to_the_environment(tmp_path: Path) -> None:
    client = _client(tmp_path)
    headers = _register(client, "llm3@test.dev")
    client.put(
        "/api/settings/llm",
        json={"provider": "groq", "model": "m", "api_key": "k"},
        headers=headers,
    )
    resp = client.delete("/api/settings/llm", headers=headers)
    assert resp.status_code == 200
    assert resp.json()["source"] == "env"
    assert not (tmp_path / "storage" / llm_config.SETTINGS_FILE).exists()


# ── el pipeline usa lo configurado ───────────────────────────


def test_registry_uses_the_saved_provider(tmp_path: Path) -> None:
    root = tmp_path / "storage"
    llm_config.save(root, provider="groq", model="mi-modelo", api_key="secreto")
    registry = build_registry(root)
    assert len(registry.providers) == 1
    provider = registry.providers[0]
    assert provider.name == "groq"
    assert provider.model == "mi-modelo"
    assert provider.base_url == llm_config.DEFAULT_BASE_URL["groq"]


def test_script_endpoint_uses_the_saved_settings(tmp_path: Path) -> None:
    root = tmp_path / "storage"
    llm_config.save(
        root,
        provider="groq",
        base_url="https://mi-proxy.test/v1",
        model="mi-modelo",
        api_key="secreto",
    )
    url, model, headers = ai_generate._llm_endpoint(root)
    assert url == "https://mi-proxy.test/v1/chat/completions"
    assert model == "mi-modelo"
    assert headers["Authorization"] == "Bearer secreto"


def test_script_endpoint_for_ollama_uses_the_openai_dialect(tmp_path: Path) -> None:
    root = tmp_path / "storage"
    llm_config.save(
        root,
        provider="ollama",
        base_url="http://localhost:11434",
        ollama_url="http://localhost:11434",
        model="qwen2.5-coder:7b",
    )
    url, model, headers = ai_generate._llm_endpoint(root)
    assert url == "http://localhost:11434/v1/chat/completions"
    assert model == "qwen2.5-coder:7b"
    assert "Authorization" not in headers
