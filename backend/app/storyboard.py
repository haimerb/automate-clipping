"""Guion visual (storyboard): una escena por idea narrada.

El motor ya sabia que decir (el guion) y que clip sacar, pero no que se ve en
cada plano: la query visual que pide el LLM se perdia en el render. Este
modulo define la escena —plano, encuadre, recurso— y la arma desde las dos
fuentes que ya existen: el guion generado por IA y los clips de un job de
subida.

El storyboard es un documento de revision: no reemplaza al render, lo explica.
Por eso los valores de plano y encuadre estan normalizados a un catalogo
corto (con alias en espanol e ingles) para que la UI pueda filtrar y el LLM
no invente etiquetas nuevas.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

PLANES = ("primer_plano", "plano_medio", "plano_general", "detalle", "b_roll")
FRAMINGS = ("estatico", "pan", "zoom_in", "zoom_out", "tilt", "aereo")

DEFAULT_PLANE = "plano_medio"
DEFAULT_FRAMING = "estatico"

_PLANE_ALIASES = {
    "primer plano": "primer_plano",
    "primer_plano": "primer_plano",
    "close up": "primer_plano",
    "closeup": "primer_plano",
    "plano medio": "plano_medio",
    "plano_medio": "plano_medio",
    "medium": "plano_medio",
    "plano general": "plano_general",
    "plano_general": "plano_general",
    "general": "plano_general",
    "wide": "plano_general",
    "detalle": "detalle",
    "macro": "detalle",
    "b roll": "b_roll",
    "b-roll": "b_roll",
    "broll": "b_roll",
    "b_roll": "b_roll",
}

_FRAMING_ALIASES = {
    "estatico": "estatico",
    "static": "estatico",
    "fijo": "estatico",
    "pan": "pan",
    "paneo": "pan",
    "barrido": "pan",
    "zoom in": "zoom_in",
    "zoom_in": "zoom_in",
    "zoom": "zoom_in",
    "acercamiento": "zoom_in",
    "zoom out": "zoom_out",
    "zoom_out": "zoom_out",
    "alejamiento": "zoom_out",
    "tilt": "tilt",
    "inclinacion": "tilt",
    "aereo": "aereo",
    "aerial": "aereo",
    "drone": "aereo",
}


def normalize_plane(value: str | None, default: str = DEFAULT_PLANE) -> str:
    """Normaliza un plano a `PLANES`; si no se reconoce, cae al default."""
    raw = str(value or "").strip().lower()
    if not raw:
        return default
    if raw in PLANES:
        return raw
    return _PLANE_ALIASES.get(raw, default)


def normalize_framing(value: str | None, default: str = DEFAULT_FRAMING) -> str:
    """Normaliza un encuadre a `FRAMINGS`; si no se reconoce, cae al default."""
    raw = str(value or "").strip().lower()
    if not raw:
        return default
    if raw in FRAMINGS:
        return raw
    return _FRAMING_ALIASES.get(raw, default)


@dataclass
class Scene:
    """Una escena: un tramo con una idea narrada y un plano."""

    index: int
    start: float = 0.0
    end: float = 0.0
    narration: str = ""
    plane: str = DEFAULT_PLANE
    framing: str = DEFAULT_FRAMING
    query: str = ""
    asset: str | None = None
    title: str = ""

    @property
    def duration(self) -> float:
        return max(0.0, round(float(self.end) - float(self.start), 3))

    def to_dict(self) -> dict:
        data = asdict(self)
        data["duration"] = self.duration
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "Scene":
        return cls(
            index=int(data.get("index", 0)),
            start=float(data.get("start", 0.0) or 0.0),
            end=float(data.get("end", 0.0) or 0.0),
            narration=str(data.get("narration") or ""),
            plane=normalize_plane(data.get("plane")),
            framing=normalize_framing(data.get("framing")),
            query=str(data.get("query") or ""),
            asset=data.get("asset") or None,
            title=str(data.get("title") or ""),
        )


@dataclass
class Storyboard:
    """El guion visual completo de un job."""

    title: str = ""
    platform: str = "youtube_shorts"
    duration: float = 0.0
    source: str = "clips"
    scenes: list[Scene] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "title": self.title,
            "platform": self.platform,
            "duration": round(float(self.duration or 0.0), 3),
            "source": self.source,
            "scenes": [scene.to_dict() for scene in self.scenes],
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Storyboard":
        raw_scenes = data.get("scenes")
        scenes = [
            Scene.from_dict(raw)
            for raw in (raw_scenes if isinstance(raw_scenes, list) else [])
            if isinstance(raw, dict)
        ]
        return cls(
            title=str(data.get("title") or ""),
            platform=str(data.get("platform") or "youtube_shorts"),
            duration=float(data.get("duration") or 0.0),
            source=str(data.get("source") or "clips"),
            scenes=scenes,
        )


def _timings_for(count: int, duration: float) -> list[tuple[float, float]]:
    """Reparte la duración en `count` tramos iguales."""
    if count <= 0:
        return []
    total = max(0.0, float(duration or 0.0))
    step = total / count if total > 0 else 0.0
    return [(round(i * step, 3), round((i + 1) * step, 3)) for i in range(count)]


def build_from_script(
    script_info: dict,
    timings: list[tuple[float, float]] | None = None,
    assets: list[str | None] | None = None,
    platform: str = "youtube_shorts",
) -> Storyboard:
    """Arma el storyboard de un guion generado por IA.

    `script_info` es la salida de `write_script` (oraciones + shots). `timings`
    son los tramos reales de la narración; si no vienen, la duración se reparte
    en partes iguales. `assets` son los archivos de imagen/video ya bajados.
    """
    sentences = [str(s) for s in (script_info.get("sentences") or [])]
    shots = script_info.get("shots") or []
    if not sentences:
        sentences = [str(script_info.get("script") or "")] if script_info.get("script") else []

    duration = float(script_info.get("narration_seconds") or 0.0)
    if not duration and timings:
        duration = max((end for _, end in timings), default=0.0)
    if not duration:
        duration = float(script_info.get("spoken_seconds") or 0.0)

    spans = list(timings) if timings else _timings_for(len(sentences), duration)

    scenes: list[Scene] = []
    for i, sentence in enumerate(sentences):
        shot = shots[i] if i < len(shots) and isinstance(shots[i], dict) else {}
        start, end = spans[i] if i < len(spans) else (0.0, 0.0)
        plane = normalize_plane(shot.get("plane"))
        framing = normalize_framing(shot.get("framing"))
        if not shot:
            # Sin shots del LLM: la primera escena es el gancho y el resto b-roll.
            plane = "primer_plano" if i == 0 else "b_roll"
        scenes.append(
            Scene(
                index=i + 1,
                start=start,
                end=end,
                narration=sentence,
                plane=plane,
                framing=framing,
                query=str(shot.get("query") or ""),
                asset=(assets[i] if assets and i < len(assets) else None),
                title=str(shot.get("title") or ""),
            )
        )

    return Storyboard(
        title=str(script_info.get("title") or ""),
        platform=platform,
        duration=duration,
        source="ai",
        scenes=scenes,
    )


def build_from_clips(clips: list, duration: float = 0.0, platform: str = "youtube_shorts") -> Storyboard:
    """Arma el storyboard de un job de subida a partir de sus clips.

    Cada clip es una escena. El plano se deduce de su posición (el primero es
    el gancho) porque el material original no tiene esa información.
    """
    scenes: list[Scene] = []
    for i, clip in enumerate(clips or []):
        get = clip.get if isinstance(clip, dict) else lambda key, default=None: getattr(clip, key, default)
        thumbnail = get("thumbnail", None)
        scenes.append(
            Scene(
                index=i + 1,
                start=float(get("start", 0.0) or 0.0),
                end=float(get("end", 0.0) or 0.0),
                narration=str(get("line", "") or get("script", "") or ""),
                plane="primer_plano" if i == 0 else "plano_medio",
                framing=DEFAULT_FRAMING,
                query="",
                asset=thumbnail,
                title=str(get("title", "") or ""),
            )
        )
    total = duration or max((scene.end for scene in scenes), default=0.0)
    return Storyboard(
        title="",
        platform=platform,
        duration=total,
        source="clips",
        scenes=scenes,
    )
