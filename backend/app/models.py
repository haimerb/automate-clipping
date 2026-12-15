from __future__ import annotations

from pydantic import BaseModel


class Job(BaseModel):
    id: str
    filename: str
    owner_id: str | None = None
    source: str = "upload"
    source_url: str | None = None
    status: str = "queued"
    progress: int = 0
    error: str | None = None
    warning: str | None = None
    duration: float | None = None
    transcriber: str | None = None
    scorer: str | None = None
    clip_count: int = 0
    post_count: int = 0
    auto_publish: bool = False
    auto_publish_platform: str = "youtube_shorts"
    # ID de la cuenta (`linked_accounts.id`); por compatibilidad, el nombre.
    auto_publish_account: str | None = None
    # Plataforma para la que se creó/clippeó el job. Es la que manda en el
    # export (orientación y duración máxima): `youtube` sale horizontal y sin
    # recortar a 60s, `youtube_shorts` vertical. Antes esta info vivía solo en
    # `generate_meta.json` — invisible para el paso de publicar, que acababa
    #_publicando un video horizontal de 6 min como Short de 60s.
    platform: str = "youtube_shorts"
    # Snapshot del brand kit con el que se creó el job: las miniaturas deben
    # verse igual aunque la marca cambie después.
    brand_kit: dict = {}
    created_at: str


class Clip(BaseModel):
    id: str
    index: int
    start: float
    end: float
    duration: float
    title: str
    line: str
    script: str
    score: float
    description: str = ""
    tags: list[str] = []
    thumbnail: str | None = None
    thumbnails: list[str] = []
    thumbnail_index: int = 0
    exported: bool = False
    export_name: str | None = None
    # Para qué plataforma se cortó `export_name`. Sin esto, un clip ya exportado
    # como Short (60s, vertical) se reutilizaba tal cual al publicar en YouTube
    # (900s, horizontal): el early-return de `export_clip` solo comparaba duración.
    export_platform: str | None = None
    publish: bool = False
    destinations: list[dict] = []


PLATFORMS = [
    "youtube_shorts",
    "tiktok",
    "facebook_reels",
    "instagram_reels",
    "otros",
]


class PlatformPost(BaseModel):
    id: str
    clip_id: str
    platform: str = "otros"
    status: str = "no_publicado"
    url: str | None = None
    views: int = 0
    likes: int = 0
    comments: int = 0
    earnings: float = 0.0
    currency: str = "USD"
    # `account` es el ID de `linked_accounts` (ADR-005): el nombre se renombra,
    # el ID no. `account_name` queda para mostrar y para leer posts anteriores
    # al cambio.
    account: str | None = None
    account_name: str | None = None
    method: str = "manual"
    error: str | None = None
    updated_at: str


class PlatformTotals(BaseModel):
    posts: int = 0
    views: int = 0
    likes: int = 0
    earnings: float = 0.0


class RecentPost(BaseModel):
    post_id: str
    job_id: str
    clip_id: str
    title: str
    platform: str
    status: str
    url: str | None = None
    views: int = 0
    likes: int = 0
    earnings: float = 0.0
    currency: str = "USD"


class DashboardStats(BaseModel):
    jobs: int = 0
    clips: int = 0
    posts: int = 0
    publicados: int = 0
    total_views: int = 0
    total_likes: int = 0
    total_earnings: float = 0.0
    by_platform: dict[str, PlatformTotals] = {}
    recent_posts: list[RecentPost] = []
    accounts: int = 0


class UserOut(BaseModel):
    id: str
    email: str
    name: str


class RegisterRequest(BaseModel):
    email: str
    password: str
    name: str = ""


class LoginRequest(BaseModel):
    email: str
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut


class LinkedAccountOut(BaseModel):
    id: str
    platform: str
    name: str
    handle: str
    token: str | None = None
    client_id: str | None = None
    has_client_secret: bool = False
    redirect_uri: str | None = None
    workspace_id: str | None = None
    brand_id: str | None = None
    channel_id: str | None = None
    created_at: str


class LinkedAccountCreate(BaseModel):
    platform: str
    name: str
    handle: str = ""
    token: str | None = None
    client_id: str | None = None
    client_secret: str | None = None
    redirect_uri: str | None = None
    workspace_id: str | None = None
    brand_id: str | None = None
    channel_id: str | None = None


class WorkspaceOut(BaseModel):
    id: str
    name: str
    role: str = "owner"
    created_at: str


class WorkspaceCreate(BaseModel):
    name: str


class MemberOut(BaseModel):
    user_id: str
    role: str
    created_at: str


class MemberCreate(BaseModel):
    user_id: str
    role: str = "editor"


class BrandOut(BaseModel):
    id: str
    workspace_id: str
    name: str
    slug: str
    brand_kit: dict = {}
    created_at: str


class BrandCreate(BaseModel):
    name: str
    brand_kit: dict | None = None


class ChannelOut(BaseModel):
    id: str
    workspace_id: str
    brand_id: str | None = None
    name: str
    slug: str
    profile: dict = {}
    created_at: str


class ChannelCreate(BaseModel):
    name: str
    brand_id: str | None = None
    profile: dict | None = None


class ContextOut(BaseModel):
    """Contexto de trabajo: lo que la UI necesita para pintar el selector."""

    workspace: WorkspaceOut
    workspaces: list[WorkspaceOut] = []
    brands: list[BrandOut] = []
    channels: list[ChannelOut] = []
    accounts: list[LinkedAccountOut] = []


class JobSettings(BaseModel):
    auto_publish: bool = False
    auto_publish_platform: str = "youtube_shorts"
    # ID de la cuenta (`linked_accounts.id`); por compatibilidad, el nombre.
    auto_publish_account: str | None = None


class PublishAllRequest(BaseModel):
    platform: str = "youtube_shorts"
    # ID de la cuenta (`linked_accounts.id`). Por compatibilidad también acepta
    # el nombre (dual-read): los destinos guardados antes del ADR-005.
    account: str | None = None


class PublishClipRequest(BaseModel):
    platform: str = "youtube_shorts"
    # ID de la cuenta (`linked_accounts.id`) o, por compatibilidad, el nombre.
    account: str | None = None


class PostCreate(BaseModel):
    platform: str = "otros"
    status: str = "no_publicado"
    url: str | None = None
    views: int = 0
    likes: int = 0
    comments: int = 0
    earnings: float = 0.0
    currency: str = "USD"
    account: str | None = None
    account_name: str | None = None
    method: str = "manual"


class GenerateRequest(BaseModel):
    prompt: str
    duration: int = 30
    style: str = "professional"
    platform: str = "youtube_shorts"
    voice: str = "es_mx_female"
    music: str = "none"
    auto_publish: bool = False
    account_id: str | None = None
    # Canal del work context: define el brand kit con el que se crean las
    # miniaturas del job.
    channel_id: str | None = None


class RegenerateRequest(BaseModel):
    """Overrides opcionales al volver a renderizar un job generado con IA."""

    music: str | None = None
    style: str | None = None
    voice: str | None = None
    duration: int | None = None


class MetadataUpdate(BaseModel):
    title: str | None = None
    description: str | None = None
    tags: list[str] | None = None


class ThumbnailSelect(BaseModel):
    thumbnail_index: int


class ClipUpdate(BaseModel):
    publish: bool | None = None
    thumbnail_index: int | None = None
    destinations: list[dict] | None = None
    title: str | None = None
    description: str | None = None
    tags: list[str] | None = None


class PublishResult(BaseModel):
    clip_id: str
    status: str  # "ok" | "error" | "skipped"
    post: PlatformPost | None = None
    error: str | None = None


class BrandingCreate(BaseModel):
    channel_name: str = "FUTBOL VIRAL EDITS"
    tagline: str = "Resúmenes virales de fútbol"
    background_url: str | None = None
    """Canal del work context: define el brand kit (colores) de la marca."""
    channel_id: str | None = None


class BrandingInfo(BaseModel):
    channel_name: str = "FUTBOL VIRAL EDITS"
    tagline: str = ""
    background_url: str | None = None
    created_at: str | None = None
    banner_exists: bool = False
    avatar_exists: bool = False
    banner_url: str | None = None
    avatar_url: str | None = None
