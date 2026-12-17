"""Registry de proveedores de LLM (Fase 1, ítem 11 del roadmap).

Normaliza las APIs heterogéneas en una sola interfaz:

- **NVIDIA NIM** (`integrate.api.nvidia.com/v1`, compatible con OpenAI): gratis
  con créditos, es el proveedor principal.
- **Groq**: gratis, muy rápido, con cadena de respaldo de modelos (retira
  modelos seguido).
- **Ollama**: local, sin API key ni coste.
- **OpenAI-compatible**: cualquier otro endpoint (`EDGETAPE_LLM_*`).

Además lleva la cuenta del uso por proveedor (`llm_usage.json`) para no
quemar la cuota diaria de los proveedores gratuitos y saber cuál está
sirviendo cada llamada.
"""

from __future__ import annotations

import json
import logging
import os
import random
import threading
import time
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Protocol

import httpx

from .. import llm_config

logger = logging.getLogger(__name__)

DEFAULT_PROVIDER_ORDER = ("nvidia", "groq", "ollama", "openai")

NIM_BASE_URL = "https://integrate.api.nvidia.com/v1"
NIM_DEFAULT_MODEL = "meta/llama-3.1-8b-instruct"
GROQ_BASE_URL = "https://api.groq.com/openai/v1"


class NoProviderAvailable(RuntimeError):
    """Ningún provider pudo servir la petición."""


@dataclass
class LLMResponse:
    content: str
    provider: str
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0


class LLMProvider(Protocol):
    name: str
    model: str

    def available(self) -> bool: ...

    def complete(
        self,
        system: str,
        user: str,
        temperature: float = 0.7,
        max_tokens: int | None = None,
    ) -> LLMResponse: ...


class OpenAICompatibleProvider:
    """Provider con endpoint `/chat/completions` (NIM, Groq, OpenAI, vLLM...).

    Reintenta 429 con backoff exponencial. Un 400 (modelo decomisionado o
    prompt rechazado) no se reintenta: se rota a `fallback_models` y, si se
    agotan, se propaga el error para que el registry pruebe el siguiente
    provider.
    """

    def __init__(
        self,
        name: str,
        model: str,
        base_url: str,
        api_key: str | None = None,
        fallback_models: tuple[str, ...] = (),
        timeout: float = 60.0,
        client: httpx.Client | None = None,
        max_attempts: int = 5,
    ) -> None:
        self.name = name
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.fallback_models = fallback_models
        self.timeout = timeout
        self._client = client
        self.max_attempts = max_attempts

    def available(self) -> bool:
        return bool(self.model and self.base_url)

    def complete(
        self,
        system: str,
        user: str,
        temperature: float = 0.7,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        url = f"{self.base_url}/chat/completions"
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]

        client = self._client or httpx.Client(timeout=self.timeout)
        last_error: Exception | None = None
        try:
            for model in (self.model, *self.fallback_models):
                if model != self.model:
                    logger.warning(
                        "%s: modelo %s no disponible; probando %s", self.name, self.model, model
                    )
                payload: dict = {"model": model, "messages": messages, "temperature": temperature}
                if max_tokens:
                    payload["max_tokens"] = max_tokens
                for attempt in range(self.max_attempts):
                    resp = client.post(url, json=payload, headers=headers)
                    if resp.status_code == 429:
                        wait = (3 * (2**attempt)) + random.random() * 2
                        logger.warning("%s 429 — retry %d in %.1fs", self.name, attempt + 1, wait)
                        time.sleep(wait)
                        continue
                    if resp.status_code in (500, 502, 503, 504):
                        # Saturación del free tier (NIM 503 Overloaded) o gateway.
                        wait = min(2 * (2**attempt), 10) + random.random()
                        logger.warning(
                            "%s %d — retry %d in %.1fs", self.name, resp.status_code, attempt + 1, wait
                        )
                        time.sleep(wait)
                        continue
                    if resp.status_code == 400:
                        logger.warning(
                            "%s 400 con %s: %s", self.name, model, resp.text[:200]
                        )
                        last_error = httpx.HTTPStatusError(
                            f"{self.name} 400 con {model}", request=resp.request, response=resp
                        )
                        break
                    resp.raise_for_status()
                    data = resp.json()
                    usage = data.get("usage") or {}
                    return LLMResponse(
                        content=data["choices"][0]["message"]["content"],
                        provider=self.name,
                        model=model,
                        prompt_tokens=int(usage.get("prompt_tokens") or 0),
                        completion_tokens=int(usage.get("completion_tokens") or 0),
                    )
                else:
                    last_error = httpx.HTTPStatusError(
                        f"{self.name} 429 persistente con {model}",
                        request=resp.request,
                        response=resp,
                    )
            raise last_error or RuntimeError(f"{self.name} sin modelos disponibles")
        finally:
            if self._client is None:
                client.close()


class OllamaProvider:
    """Ollama local (`/api/chat`). Sin API key ni coste."""

    def __init__(
        self,
        model: str | None = None,
        base_url: str | None = None,
        client: httpx.Client | None = None,
        timeout: float = 120.0,
    ) -> None:
        self.name = "ollama"
        self.model = model or os.environ.get("EDGETAPE_OLLAMA_MODEL", "qwen2.5-coder:7b")
        self.base_url = (base_url or os.environ.get("EDGETAPE_OLLAMA_URL", "http://localhost:11434")).rstrip("/")
        self.timeout = timeout
        self._client = client
        self._models: list[str] | None = None

    def available(self) -> bool:
        if os.environ.get("EDGETAPE_OLLAMA_PROBE", "1") == "0":
            return False
        if self._models is not None:
            return any(self.model in m for m in self._models)
        client = self._client or httpx.Client(timeout=3.0)
        try:
            resp = client.get(f"{self.base_url}/api/tags")
            if resp.status_code != 200:
                return False
            models = [m["name"] for m in resp.json().get("models", [])]
            self._models = models
            return any(self.model in m for m in models)
        except Exception:
            return False
        finally:
            if self._client is None:
                client.close()

    def complete(
        self,
        system: str,
        user: str,
        temperature: float = 0.7,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        payload: dict = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "stream": False,
            "options": {"temperature": temperature},
        }
        if max_tokens:
            payload["options"]["num_predict"] = max_tokens
        client = self._client or httpx.Client(timeout=self.timeout)
        try:
            resp = client.post(f"{self.base_url}/api/chat", json=payload)
            resp.raise_for_status()
            data = resp.json()
            return LLMResponse(
                content=data["message"]["content"],
                provider=self.name,
                model=self.model,
                prompt_tokens=int(data.get("prompt_eval_count") or 0),
                completion_tokens=int(data.get("eval_count") or 0),
            )
        finally:
            if self._client is None:
                client.close()


@dataclass
class ProviderUsage:
    requests: int = 0
    tokens: int = 0
    day: str = field(default_factory=lambda: date.today().isoformat())


class ProviderQuota:
    """Contador diario por proveedor, persistido en JSON.

    `max_requests_per_day = 0` significa sin tope. El reset es por día local:
    al cambiar de día, los contadores vuelven a cero.
    """

    def __init__(
        self,
        path: Path | None = None,
        max_requests_per_day: int = 0,
        per_provider_limits: dict[str, int] | None = None,
    ) -> None:
        self.path = path
        self.max_requests_per_day = max_requests_per_day
        self.per_provider_limits = per_provider_limits or {}
        self._usage: dict[str, ProviderUsage] = {}
        self._lock = threading.Lock()
        self._load()

    # ── persistencia ────────────────────────────────
    def _load(self) -> None:
        if self.path is None or not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return
        today = date.today().isoformat()
        for name, data in (raw or {}).items():
            usage = ProviderUsage(
                requests=int(data.get("requests") or 0),
                tokens=int(data.get("tokens") or 0),
                day=str(data.get("day") or today),
            )
            if usage.day != today:
                usage = ProviderUsage(day=today)
            self._usage[name] = usage

    def _save(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(
                json.dumps(
                    {k: {"requests": v.requests, "tokens": v.tokens, "day": v.day}
                     for k, v in self._usage.items()},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            tmp.replace(self.path)
        except Exception as exc:  # noqa: BLE001
            logger.warning("no se pudo guardar el uso de LLM: %s", exc)

    # ── API ─────────────────────────────────────────
    def limit_for(self, provider: str) -> int:
        if provider in self.per_provider_limits:
            return self.per_provider_limits[provider]
        return self.max_requests_per_day

    def allow(self, provider: str) -> bool:
        limit = self.limit_for(provider)
        if limit <= 0:
            return True
        with self._lock:
            usage = self._usage.get(provider)
            if usage is None or usage.day != date.today().isoformat():
                return True
            return usage.requests < limit

    def record(self, provider: str, tokens: int = 0) -> None:
        today = date.today().isoformat()
        with self._lock:
            usage = self._usage.get(provider)
            if usage is None or usage.day != today:
                usage = ProviderUsage(day=today)
            usage.requests += 1
            usage.tokens += max(0, tokens)
            self._usage[provider] = usage
            self._save()

    def snapshot(self) -> dict:
        with self._lock:
            return {
                name: {
                    "requests": usage.requests,
                    "tokens": usage.tokens,
                    "day": usage.day,
                    "limit": self.limit_for(name),
                }
                for name, usage in self._usage.items()
            }


class ProviderRegistry:
    """Cadena de providers con fallback: si uno falla, se prueba el siguiente."""

    def __init__(
        self,
        providers: list[LLMProvider],
        quota: ProviderQuota | None = None,
    ) -> None:
        self.providers = providers
        self.quota = quota
        self.last_used: str | None = None

    def available(self) -> bool:
        return any(p.available() for p in self.providers)

    def provider_names(self) -> list[str]:
        return [p.name for p in self.providers]

    def complete(
        self,
        system: str,
        user: str,
        temperature: float = 0.7,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        errors: list[str] = []
        for provider in self.providers:
            if not provider.available():
                continue
            if self.quota is not None and not self.quota.allow(provider.name):
                logger.info(
                    "provider %s sin cuota disponible hoy; se prueba el siguiente", provider.name
                )
                errors.append(f"{provider.name}: cuota diaria agotada")
                continue
            try:
                resp = provider.complete(system, user, temperature, max_tokens)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "provider %s falló (%s); probando el siguiente", provider.name, exc
                )
                errors.append(f"{provider.name}: {exc}")
                continue
            if self.quota is not None:
                self.quota.record(
                    provider.name, resp.prompt_tokens + resp.completion_tokens
                )
            self.last_used = provider.name
            return resp
        raise NoProviderAvailable("; ".join(errors) or "sin providers configurados")


def _nim_provider() -> OpenAICompatibleProvider | None:
    api_key = os.environ.get("EDGETAPE_NIM_API_KEY") or os.environ.get("NVIDIA_API_KEY")
    if not api_key:
        return None
    model = os.environ.get("EDGETAPE_NIM_MODEL", NIM_DEFAULT_MODEL)
    base_url = os.environ.get("EDGETAPE_NIM_BASE_URL", NIM_BASE_URL)
    fallback = tuple(
        m.strip()
        for m in os.environ.get("EDGETAPE_NIM_FALLBACK_MODELS", "").split(",")
        if m.strip()
    )
    return OpenAICompatibleProvider(
        name="nvidia",
        model=model,
        base_url=base_url,
        api_key=api_key,
        fallback_models=fallback,
    )


def _groq_provider() -> OpenAICompatibleProvider | None:
    api_key = os.environ.get("EDGETAPE_GROQ_API_KEY")
    if not api_key:
        return None
    model = os.environ.get("EDGETAPE_GROQ_MODEL", "openai/gpt-oss-20b")
    fallback = tuple(
        m.strip()
        for m in os.environ.get("EDGETAPE_GROQ_FALLBACK_MODELS", "qwen/qwen3.8-27b,openai/gpt-oss-120b").split(",")
        if m.strip()
    )
    return OpenAICompatibleProvider(
        name="groq",
        model=model,
        base_url=os.environ.get("EDGETAPE_GROQ_BASE_URL", GROQ_BASE_URL),
        api_key=api_key,
        fallback_models=fallback,
    )


def _ollama_provider() -> OllamaProvider | None:
    if os.environ.get("EDGETAPE_OLLAMA_PROBE", "1") == "0":
        return None
    return OllamaProvider()


def _openai_provider() -> OpenAICompatibleProvider | None:
    model = os.environ.get("EDGETAPE_LLM_MODEL")
    if not model:
        return None
    base_url = os.environ.get("EDGETAPE_LLM_BASE_URL") or "https://api.openai.com/v1"
    return OpenAICompatibleProvider(
        name="openai",
        model=model,
        base_url=base_url,
        api_key=os.environ.get("EDGETAPE_LLM_API_KEY") or None,
    )


_BUILDERS = {
    "nvidia": _nim_provider,
    "groq": _groq_provider,
    "ollama": _ollama_provider,
    "openai": _openai_provider,
}


def _provider_from_settings(settings: llm_config.LLMSettings) -> LLMProvider | None:
    """Provider a partir de lo que el usuario guardó desde la app.

    Si guardó un proveedor concreto en la UI, ese manda: no se encadena con los
    demás ni se mezclan sus claves.
    """
    provider = settings.provider
    if not provider:
        return None
    if provider == "ollama":
        base_url = settings.ollama_url or settings.base_url
        if not base_url:
            return None
        return OllamaProvider(model=settings.model or None, base_url=base_url)
    if not settings.model or not settings.base_url:
        return None
    base_url = llm_config.normalize_base_url(settings.base_url)
    fallback: tuple[str, ...] = ()
    if provider == "groq":
        fallback = tuple(
            m.strip()
            for m in os.environ.get(
                "EDGETAPE_GROQ_FALLBACK_MODELS", "qwen/qwen3.8-27b,openai/gpt-oss-120b"
            ).split(",")
            if m.strip()
        )
    elif provider == "nvidia":
        fallback = tuple(
            m.strip()
            for m in os.environ.get("EDGETAPE_NIM_FALLBACK_MODELS", "").split(",")
            if m.strip()
        )
    return OpenAICompatibleProvider(
        name=provider,
        model=settings.model,
        base_url=base_url,
        api_key=settings.api_key or None,
        fallback_models=fallback,
    )


def build_registry(storage_root: Path | str | None = None) -> ProviderRegistry:
    """Registry con los providers configurados, en el orden de preferencia.

    Si el usuario configuró un proveedor desde la app (`<storage>/llm.json`),
    ese es el único que se usa. Sin archivo, el orden se controla con
    `EDGETAPE_LLM_PROVIDERS` (lista separada por comas). El consumo por
    proveedor se guarda en `<storage>/llm_usage.json`.
    """
    providers: list[LLMProvider] = []
    saved = llm_config.load_file(storage_root)
    if saved.configured:
        provider = _provider_from_settings(saved)
        if provider is not None:
            providers.append(provider)
    else:
        order = tuple(
            p.strip().lower()
            for p in os.environ.get(
                "EDGETAPE_LLM_PROVIDERS", ",".join(DEFAULT_PROVIDER_ORDER)
            ).split(",")
            if p.strip()
        )
        for name in order:
            builder = _BUILDERS.get(name)
            if builder is None:
                logger.warning("provider de LLM desconocido: %s", name)
                continue
            provider = builder()
            if provider is not None:
                providers.append(provider)

    quota = ProviderQuota(
        path=Path(storage_root) / "llm_usage.json" if storage_root else None,
        max_requests_per_day=int(os.environ.get("EDGETAPE_LLM_MAX_REQUESTS_PER_DAY", "0") or 0),
        per_provider_limits={
            "nvidia": int(os.environ.get("EDGETAPE_LLM_MAX_REQUESTS_NVIDIA", "0") or 0),
            "groq": int(os.environ.get("EDGETAPE_LLM_MAX_REQUESTS_GROQ", "0") or 0),
            "ollama": int(os.environ.get("EDGETAPE_LLM_MAX_REQUESTS_OLLAMA", "0") or 0),
            "openai": int(os.environ.get("EDGETAPE_LLM_MAX_REQUESTS_OPENAI", "0") or 0),
        },
    )
    return ProviderRegistry(providers, quota)
