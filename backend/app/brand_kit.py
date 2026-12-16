"""Brand kit: la identidad visual de una marca (colores, estilo, logo).

El `brand_kit` de una marca se guardaba como un dict libre en SQL y no lo
usaba nadie: las miniaturas llevaban colores y un balón de fútbol hardcodeados.
Este módulo le da forma (un catálogo corto y validado) y lo resuelve desde el
canal para que cada job和别人 snapshot de la marca con la que se creó.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass

STYLES = ("viral", "clean", "bold")

DEFAULT_PRIMARY = "#1E3A8A"
DEFAULT_ACCENT = "#FFC647"
DEFAULT_TEXT = "#FFFFFF"

_HEX_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")

_ALIASES = {
    "primary": ("primary", "color", "primary_color", "color_primario"),
    "accent": ("accent", "secondary", "highlight", "color_secundario"),
    "text": ("text", "text_color", "color_texto"),
    "style": ("style", "template", "estilo"),
    "font": ("font", "font_file", "tipografia"),
    "logo": ("logo", "logo_path", "logo_file"),
    "tagline": ("tagline", "lema"),
}


@dataclass(frozen=True)
class BrandKit:
    """La identidad visual que se aplica a las miniaturas de una marca."""

    primary: str = DEFAULT_PRIMARY
    accent: str = DEFAULT_ACCENT
    text: str = DEFAULT_TEXT
    style: str = "viral"
    font: str | None = None
    logo: str | None = None
    tagline: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def _hex(value: object, default: str) -> str:
    """Un color hex válido (`#RGB` o `#RRGGBB`) o el default."""
    raw = str(value or "").strip()
    if _HEX_RE.match(raw):
        return raw.upper() if len(raw) == 7 else raw.upper()
    return default


def _pick(raw: dict, key: str) -> object:
    for alias in _ALIASES[key]:
        if alias in raw and raw[alias] not in (None, ""):
            return raw[alias]
    return None


def _text_or_none(value: object) -> str | None:
    raw = str(value).strip() if value else ""
    return raw or None


def parse_brand_kit(raw: dict | None) -> BrandKit:
    """Normaliza un `brand_kit` libre a un `BrandKit` con valores válidos.

    Un kit incompleto o con colores raros no rompe nada: cada campo cae a su
    default, así que el render siempre tiene una paleta usable.
    """
    data = raw if isinstance(raw, dict) else {}
    style = str(_pick(data, "style") or "viral").strip().lower()
    if style not in STYLES:
        style = "viral"
    return BrandKit(
        primary=_hex(_pick(data, "primary"), DEFAULT_PRIMARY),
        accent=_hex(_pick(data, "accent"), DEFAULT_ACCENT),
        text=_hex(_pick(data, "text"), DEFAULT_TEXT),
        style=style,
        font=_text_or_none(_pick(data, "font")),
        logo=_text_or_none(_pick(data, "logo")),
        tagline=str(_pick(data, "tagline") or "").strip()[:120],
    )


def kit_to_dict(kit: BrandKit) -> dict:
    """El kit como dict (lo que se guarda en el job y en la marca)."""
    return kit.to_dict()


def kit_for_brand(brand) -> BrandKit:
    """El kit de una marca de SQL (`Brand`), con el JSON tolerante a fallos."""
    raw_json = getattr(brand, "brand_kit_json", None)
    if not raw_json:
        return parse_brand_kit(None)
    try:
        raw = json.loads(raw_json)
    except (TypeError, json.JSONDecodeError):
        return parse_brand_kit(None)
    return parse_brand_kit(raw if isinstance(raw, dict) else None)


def kit_for_channel(db, channel_id: str | None) -> BrandKit:
    """El kit del canal (canal -> marca -> kit).

    Sin canal, sin marca o con una marca sin kit: el kit por defecto.
    """
    from .workspaces import Brand, Channel

    if not channel_id:
        return parse_brand_kit(None)
    channel = db.get(Channel, channel_id)
    if channel is None:
        return parse_brand_kit(None)
    if not channel.brand_id:
        return parse_brand_kit(None)
    brand = db.get(Brand, channel.brand_id)
    if brand is None:
        return parse_brand_kit(None)
    return kit_for_brand(brand)
