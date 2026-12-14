"""Registry de providers de LLM: fallback, cuotas y rotación de modelos.

El registry es el punto único de entrada a los providers gratuitos (NVIDIA NIM,
Groq, Ollama). Estos tests fijan el comportamiento que evita que un provider
caído o sin cuota rompa el pipeline.
"""

from __future__ import annotations

import json

import httpx
import pytest

from app.providers.llm import (
    NoProviderAvailable,
    OllamaProvider,
    OpenAICompatibleProvider,
    ProviderQuota,
    ProviderRegistry,
    build_registry,
)


def _ok(content: str) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


def _fail(status: int) -> httpx.Response:
    return httpx.Response(status, json={"error": {"message": "boom"}})


class _FakeProvider:
    def __init__(self, name: str, content: str = "hola", error: Exception | None = None) -> None:
        self.name = name
        self.model = f"{name}-model"
        self.content = content
        self.error = error
        self.calls = 0

    def available(self) -> bool:
        return True

    def complete(self, system, user, temperature=0.7, max_tokens=None):
        self.calls += 1
        if self.error is not None:
            raise self.error
        from app.providers.llm import LLMResponse

        return LLMResponse(content=self.content, provider=self.name, model=self.model)


def test_registry_usa_el_primer_provider() -> None:
    first = _FakeProvider("nvidia", "de nvidia")
    second = _FakeProvider("groq", "de groq")
    registry = ProviderRegistry([first, second])

    resp = registry.complete("sys", "user")

    assert resp.content == "de nvidia"
    assert resp.provider == "nvidia"
    assert second.calls == 0
    assert registry.last_used == "nvidia"


def test_registry_cae_al_siguiente_si_el_primero_falla() -> None:
    first = _FakeProvider("nvidia", error=RuntimeError("caído"))
    second = _FakeProvider("groq", "de groq")
    registry = ProviderRegistry([first, second])

    resp = registry.complete("sys", "user")

    assert resp.provider == "groq"
    assert resp.content == "de groq"


def test_registry_lanza_si_ningun_provider_sirve() -> None:
    registry = ProviderRegistry([_FakeProvider("nvidia", error=RuntimeError("caído"))])
    with pytest.raises(NoProviderAvailable):
        registry.complete("sys", "user")


def test_registry_salta_provider_sin_cuota() -> None:
    first = _FakeProvider("nvidia", "de nvidia")
    second = _FakeProvider("groq", "de groq")
    quota = ProviderQuota(max_requests_per_day=0)
    quota.record("nvidia")
    quota.per_provider_limits["nvidia"] = 1
    registry = ProviderRegistry([first, second], quota)

    resp = registry.complete("sys", "user")

    assert resp.provider == "groq"
    assert first.calls == 0


def test_cuota_persiste_y_agota_el_dia() -> None:
    quota = ProviderQuota(max_requests_per_day=2)
    quota.record("nvidia", tokens=10)
    quota.record("nvidia", tokens=5)

    assert not quota.allow("nvidia")
    assert quota.allow("groq")
    snap = quota.snapshot()
    assert snap["nvidia"]["requests"] == 2
    assert snap["nvidia"]["tokens"] == 15


def test_cuota_se_guarda_en_disco(tmp_path) -> None:
    path = tmp_path / "llm_usage.json"
    quota = ProviderQuota(path=path, max_requests_per_day=5)
    quota.record("nvidia", tokens=7)

    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["nvidia"]["requests"] == 1

    recargada = ProviderQuota(path=path, max_requests_per_day=5)
    assert recargada.snapshot()["nvidia"]["tokens"] == 7


def test_nim_usa_base_url_configurable() -> None:
    provider = OpenAICompatibleProvider(
        name="nvidia",
        model="meta/llama-3.1-8b-instruct",
        base_url="https://integrate.api.nvidia.com/v1",
        api_key="nvapi-secret",
    )
    assert provider.available()
    assert provider.base_url.endswith("/v1")


def test_openai_compatible_rota_al_modelo_de_respaldo() -> None:
    pedidos: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        model = json.loads(request.content)["model"]
        pedidos.append(model)
        if model == "viejo":
            return _fail(400)
        return _ok("respuesta")

    provider = OpenAICompatibleProvider(
        name="groq",
        model="viejo",
        base_url="https://example.com/v1",
        api_key="k",
        fallback_models=("nuevo",),
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    resp = provider.complete("sys", "user")

    assert resp.content == "respuesta"
    assert resp.model == "nuevo"
    assert pedidos == ["viejo", "nuevo"]


def test_openai_compatible_manda_authorization() -> None:
    capturado: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        capturado["auth"] = request.headers.get("authorization")
        capturado["body"] = request.read().decode()
        return _ok("ok")

    provider = OpenAICompatibleProvider(
        name="nvidia",
        model="m",
        base_url="https://example.com/v1",
        api_key="nvapi-secret",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    provider.complete("sys", "user")

    assert capturado["auth"] == "Bearer nvapi-secret"
    assert '"role":"system"' in capturado["body"]


def test_ollama_usa_api_chat() -> None:
    capturado: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        capturado["url"] = str(request.url)
        capturado["body"] = request.read().decode()
        return httpx.Response(200, json={"message": {"content": "hola"}})

    provider = OllamaProvider(
        model="qwen2.5-coder:7b",
        base_url="http://localhost:11434",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    resp = provider.complete("sys", "user")

    assert resp.content == "hola"
    assert capturado["url"].endswith("/api/chat")
    assert '"role":"system"' in capturado["body"]


def test_build_registry_respeta_el_orden_de_env(monkeypatch) -> None:
    monkeypatch.setenv("EDGETAPE_LLM_PROVIDERS", "groq,nvidia")
    monkeypatch.setenv("EDGETAPE_GROQ_API_KEY", "k")
    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-x")

    registry = build_registry()

    assert registry.provider_names() == ["groq", "nvidia"]
    assert registry.available()


def test_build_registry_sin_credenciales_no_hay_providers(monkeypatch) -> None:
    monkeypatch.setenv("EDGETAPE_LLM_PROVIDERS", "nvidia,groq,ollama,openai")
    monkeypatch.setenv("NVIDIA_API_KEY", "")
    monkeypatch.setenv("EDGETAPE_NIM_API_KEY", "")
    monkeypatch.setenv("EDGETAPE_GROQ_API_KEY", "")
    monkeypatch.setenv("EDGETAPE_OLLAMA_PROBE", "0")
    monkeypatch.setenv("EDGETAPE_LLM_MODEL", "")
    monkeypatch.setenv("EDGETAPE_LLM_BASE_URL", "")

    registry = build_registry()

    assert registry.provider_names() == []
    assert not registry.available()


def test_metadata_generator_del_registry_usa_el_provider_activo() -> None:
    from app.viral import RegistryMetadataGenerator

    contenido = json.dumps(
        {"title": "Título", "description": "Descripción", "tags": ["cafe"]}, ensure_ascii=False
    )
    registry = ProviderRegistry([_FakeProvider("nvidia", contenido)])
    gen = RegistryMetadataGenerator(registry)

    meta = gen.generate("guion", "", 18.0, "tiktok")

    assert meta["title"] == "Título"
    assert registry.last_used == "nvidia"


def test_build_metadata_generator_cae_al_heuristico_sin_providers(monkeypatch) -> None:
    from app.viral import HeuristicMetadataGenerator, build_metadata_generator

    monkeypatch.setenv("NVIDIA_API_KEY", "")
    monkeypatch.setenv("EDGETAPE_NIM_API_KEY", "")
    monkeypatch.setenv("EDGETAPE_GROQ_API_KEY", "")
    monkeypatch.setenv("EDGETAPE_OLLAMA_PROBE", "0")
    monkeypatch.setenv("EDGETAPE_LLM_MODEL", "")
    monkeypatch.setenv("EDGETAPE_LLM_BASE_URL", "")

    assert isinstance(build_metadata_generator(), HeuristicMetadataGenerator)
