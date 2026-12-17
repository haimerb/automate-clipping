"""Configuración del LLM de la app (proveedor, modelo, endpoint y clave).

La configuración vive en `<storage>/llm.json` para que la app de escritorio
funcione sin un `.env` (los secretos no viajan en el instalable) y para que el
usuario pueda cambiarla desde la UI.

Si no hay archivo, se usan las variables de entorno (`EDGETAPE_LLM_*`,
`EDGETAPE_GROQ_API_KEY`, `EDGETAPE_NIM_API_KEY`, `EDGETAPE_OLLAMA_URL`): así un
despliegue con `.env` sigue funcionando igual que antes.
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path

PROVIDERS = ("groq", "nvidia", "ollama", "openai")

DEFAULT_MODEL = {
    "groq": "openai/gpt-oss-20b",
    "nvidia": "openai/gpt-oss-120b",
    "ollama": "qwen2.5-coder:7b",
    "openai": "gpt-4o-mini",
}

DEFAULT_BASE_URL = {
    "groq": "https://api.groq.com/openai/v1",
    "nvidia": "https://integrate.api.nvidia.com/v1",
    "ollama": "http://localhost:11434",
    "openai": "https://api.openai.com/v1",
}

SETTINGS_FILE = "llm.json"

# La app arma `<base>/chat/completions`. Si el usuario pega la URL completa
# (como aparece en la documentación de NVIDIA o Groq) hay que quitar el
# sufijo: si no, el backend pide `/chat/completions/chat/completions` y el
# proveedor responde 404.
_CHAT_SUFFIXES = ("/chat/completions", "/completions", "/api/chat")

# Proveedores remotos que necesitan clave sí o sí. Ollama es local y no lleva
# clave; `openai` puede apuntar a un endpoint propio sin autenticación.
_KEY_REQUIRED = ("groq", "nvidia")


def normalize_base_url(url: str) -> str:
    """Deja el endpoint en su forma base: sin barra final y sin el sufijo del chat."""
    base = (url or "").strip().rstrip("/")
    changed = True
    while changed:
        changed = False
        for suffix in _CHAT_SUFFIXES:
            if base.lower().endswith(suffix):
                base = base[: -len(suffix)].rstrip("/")
                changed = True
    return base


@dataclass
class LLMSettings:
    """Ajustes del LLM. `api_key` nunca sale por la API."""

    provider: str = ""
    base_url: str = ""
    model: str = ""
    api_key: str = ""
    ollama_url: str = ""

    @property
    def configured(self) -> bool:
        """¿Hay con qué hablar con un modelo?"""
        if not self.provider:
            return bool(self.base_url and self.model)
        if self.provider == "ollama":
            return bool(self.ollama_url or self.base_url)
        if not self.model:
            return False
        if self.provider in _KEY_REQUIRED:
            return bool(self.api_key)
        if self.provider == "openai":
            base = self.base_url.rstrip("/")
            local = any(h in base for h in ("localhost", "127.0.0.1", "0.0.0.0"))
            return bool(base) and (bool(self.api_key) or local)
        return bool(self.base_url)

    def public(self) -> dict:
        """Lo que puede ver la UI: nunca la clave."""
        data = asdict(self)
        data.pop("api_key", None)
        data["configured"] = self.configured
        data["has_api_key"] = bool(self.api_key)
        return data


def storage_root() -> Path:
    """Raíz del storage: la misma que usa el resto de la app."""
    configured = os.environ.get("EDGETAPE_STORAGE")
    if configured:
        return Path(configured).expanduser()
    return Path(__file__).resolve().parent.parent / "storage"


def settings_path(root: str | Path | None = None) -> Path:
    base = Path(root).expanduser() if root else storage_root()
    return base / SETTINGS_FILE


def _from_env() -> LLMSettings:
    """Los ajustes por defecto que se deducen del entorno."""
    groq_key = os.environ.get("EDGETAPE_GROQ_API_KEY")
    nim_key = os.environ.get("EDGETAPE_NIM_API_KEY") or os.environ.get("NVIDIA_API_KEY")
    base = os.environ.get("EDGETAPE_LLM_BASE_URL")
    model = os.environ.get("EDGETAPE_LLM_MODEL")
    key = os.environ.get("EDGETAPE_LLM_API_KEY")

    if base and model:
        return LLMSettings(
            provider="openai",
            base_url=base,
            model=model,
            api_key=key or "",
        )
    if groq_key:
        return LLMSettings(
            provider="groq",
            base_url=os.environ.get("EDGETAPE_GROQ_BASE_URL", DEFAULT_BASE_URL["groq"]),
            model=os.environ.get("EDGETAPE_GROQ_MODEL", DEFAULT_MODEL["groq"]),
            api_key=groq_key,
        )
    if nim_key:
        return LLMSettings(
            provider="nvidia",
            base_url=os.environ.get("EDGETAPE_NIM_BASE_URL", DEFAULT_BASE_URL["nvidia"]),
            model=os.environ.get("EDGETAPE_NIM_MODEL", DEFAULT_MODEL["nvidia"]),
            api_key=nim_key,
        )
    ollama_url = os.environ.get("EDGETAPE_OLLAMA_URL")
    if ollama_url:
        return LLMSettings(
            provider="ollama",
            base_url=ollama_url,
            model=os.environ.get("EDGETAPE_OLLAMA_MODEL", DEFAULT_MODEL["ollama"]),
            ollama_url=ollama_url,
        )
    return LLMSettings()


def load_file(root: str | Path | None = None) -> LLMSettings:
    """Solo lo guardado en disco (sin mirar el entorno)."""
    path = settings_path(root)
    if not path.exists():
        return LLMSettings()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return LLMSettings()
    if not isinstance(raw, dict):
        return LLMSettings()
    provider = str(raw.get("provider") or "").strip().lower()
    settings = LLMSettings(
        provider=provider if provider in PROVIDERS else "",
        base_url=normalize_base_url(str(raw.get("base_url") or "")),
        model=str(raw.get("model") or "").strip(),
        api_key=str(raw.get("api_key") or "").strip(),
        ollama_url=normalize_base_url(str(raw.get("ollama_url") or "")),
    )
    if not settings.provider and settings.base_url and settings.model:
        settings.provider = "openai"
    return settings


def load(root: str | Path | None = None) -> LLMSettings:
    """Los ajustes efectivos: los guardados si hay un proveedor; si no, los del entorno.

    Si el usuario eligió un proveedor pero le falta la clave, se devuelven sus
    ajustes (así la UI puede pedirle la clave) en vez de los del entorno.
    """
    saved = load_file(root)
    if saved.provider:
        return saved
    env = _from_env()
    if saved.api_key and not env.api_key:
        env.api_key = saved.api_key
    return env


def _pick(new: object, old: str) -> str:
    """Valor nuevo si viene ( aunque sea vacío ), si no el anterior."""
    if new is None:
        return old
    return str(new or "").strip()


def save(root: str | Path | None = None, **values) -> LLMSettings:
    """Guarda los ajustes y devuelve los normalizados.

    `api_key` a `None` conserva la clave actual (la del archivo o la del
    entorno para ese proveedor); una cadena vacía la borra.
    """
    path = settings_path(root)
    current = load_file(root)
    env = _from_env()

    provider = values.get("provider", None)
    if provider is None:
        provider = current.provider
    provider = str(provider or "").strip().lower()
    if provider not in PROVIDERS:
        raise ValueError(f"proveedor de LLM desconocido: {provider!r}")

    base_url = _pick(values.get("base_url"), current.base_url)
    model = _pick(values.get("model"), current.model)
    ollama_url = _pick(values.get("ollama_url"), current.ollama_url)
    # El endpoint se guarda en su forma base: la app le agrega `/chat/completions`.
    base_url = normalize_base_url(base_url)
    ollama_url = normalize_base_url(ollama_url)

    api_key = values.get("api_key", None)
    provider_changed = provider != current.provider
    if provider_changed:
        # El endpoint y el modelo del proveedor anterior no sirven para el nuevo.
        if values.get("base_url") is None:
            base_url = DEFAULT_BASE_URL[provider]
        if values.get("model") is None:
            model = DEFAULT_MODEL[provider]
    if api_key is None:
        if provider_changed:
            # La clave del proveedor anterior no sirve para el nuevo.
            api_key = env.api_key if env.provider == provider else ""
        else:
            api_key = current.api_key or (env.api_key if env.provider == provider else "")
    api_key = str(api_key or "").strip()

    if not base_url:
        base_url = DEFAULT_BASE_URL[provider]
    if not model:
        model = DEFAULT_MODEL[provider]
    if provider == "ollama":
        if not ollama_url:
            ollama_url = base_url
    else:
        ollama_url = ""

    settings = LLMSettings(
        provider=provider,
        base_url=base_url,
        model=model,
        api_key=api_key,
        ollama_url=ollama_url,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(asdict(settings), ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return settings


def clear(root: str | Path | None = None) -> None:
    """Borra los ajustes guardados (vuelve a los del entorno)."""
    path = settings_path(root)
    if path.exists():
        path.unlink()
