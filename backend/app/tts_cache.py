"""Caché de locución por hash del texto.

Sintetizar la misma frase dos veces cuesta tiempo y red, y el resultado puede
sonar distinto si el provider cambió entre medias. Aquí la clave es el hash de
(texto, voz y velocidad), así que un rerender del mismo guion reutiliza el
audio ya sintetizado: sin llamadas al provider y siempre con la misma voz.

La caché vive en `<storage>/tts_cache/` (compartida entre jobs) con un
archivo por entrada:

- `<hash>.mp3`: el audio sintetizado.
- `<hash>.json`: metadatos (proveedor, voz, velocidad, fecha).

Las entradas viejas se borran con `python -m app.cleanup --days 30`.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

CACHE_DIR_NAME = "tts_cache"
_META_SUFFIX = ".json"
_AUDIO_SUFFIX = ".mp3"


@dataclass(frozen=True)
class CachedAudio:
    """Entrada de la caché lista para reutilizar."""

    path: Path
    provider: str
    voice: str
    rate: str | None
    created_at: float


def cache_key(text: str, voice: str, rate: str | None = None) -> str:
    """Clave estable de una locución (texto + voz + velocidad)."""
    payload = "\x1f".join([voice or "", rate or "", str(text)])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class TtsCache:
    """Caché de audio de locución sobre disco."""

    def __init__(self, root: Path | str | None = None) -> None:
        self.root = Path(root) / CACHE_DIR_NAME if root else None

    @property
    def enabled(self) -> bool:
        return self.root is not None

    def _paths(self, key: str) -> tuple[Path, Path]:
        assert self.root is not None
        return (
            self.root / f"{key}{_AUDIO_SUFFIX}",
            self.root / f"{key}{_META_SUFFIX}",
        )

    def get(self, key: str) -> CachedAudio | None:
        """Entrada cacheada de la clave, o None si no está (o está corrupta)."""
        if self.root is None:
            return None
        audio_path, meta_path = self._paths(key)
        if not audio_path.exists() or audio_path.stat().st_size == 0:
            return None
        provider = ""
        voice = ""
        rate: str | None = None
        created_at = audio_path.stat().st_mtime
        if meta_path.exists():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                provider = str(meta.get("provider") or "")
                voice = str(meta.get("voice") or "")
                rate = meta.get("rate")
                created_at = float(meta.get("created_at") or created_at)
            except (OSError, ValueError, TypeError):
                provider = ""
        return CachedAudio(
            path=audio_path,
            provider=provider,
            voice=voice,
            rate=str(rate) if rate else None,
            created_at=created_at,
        )

    def put(
        self,
        key: str,
        source: Path,
        provider: str,
        voice: str,
        rate: str | None = None,
    ) -> CachedAudio | None:
        """Guarda el audio sintetizado en la caché."""
        if self.root is None:
            return None
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            audio_path, meta_path = self._paths(key)
            tmp = audio_path.with_suffix(".tmp")
            shutil.copyfile(source, tmp)
            tmp.replace(audio_path)
            meta_path.write_text(
                json.dumps(
                    {
                        "provider": provider,
                        "voice": voice,
                        "rate": rate or "",
                        "created_at": time.time(),
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
        except OSError:
            return None
        return CachedAudio(
            path=audio_path,
            provider=provider,
            voice=voice,
            rate=rate,
            created_at=time.time(),
        )

    def sweep(self, max_age_days: float = 30.0) -> dict[str, int]:
        """Borra las entradas más viejas que `max_age_days`. Devuelve el conteo."""
        if self.root is None or not self.root.is_dir():
            return {"files": 0, "bytes": 0}
        now = time.time()
        removed = 0
        freed = 0
        for path in list(self.root.glob(f"*{_AUDIO_SUFFIX}")) + list(
            self.root.glob(f"*{_META_SUFFIX}")
        ):
            try:
                age = now - path.stat().st_mtime
            except OSError:
                continue
            if max_age_days > 0 and age < max_age_days * 86400:
                continue
            try:
                freed += path.stat().st_size
                path.unlink()
                removed += 1
            except OSError:
                continue
        return {"files": removed, "bytes": freed}
