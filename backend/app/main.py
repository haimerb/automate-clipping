from __future__ import annotations

import os
import time
import uuid
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from .auth import (
    create_token,
    get_current_user,
    get_current_user_media,
    hash_password,
    oauth_state,
    verify_media_token,
    verify_oauth_state,
    verify_password,
)
from . import ai_generate as aigen
from . import llm_config
from .api_v1 import router as api_v1_router
from .brand_kit import parse_brand_kit
from .db import get_db, init_db
from . import publish as pubmod
from . import meta_publish as metapub
from . import tiktok_publish as tiktok_pub
from . import youtube_publish as ytpub
from .llm_scorer import build_clip_selector
from .media import extract_thumbnail
from .ratelimit import SlidingWindowLimiter, parse_rate
from .scorer import _limits_for
from .models import (
    Clip,
    ClipUpdate,
    DashboardStats,
    GenerateRequest,
    Job,
    JobSettings,
    LinkedAccountCreate,
    LinkedAccountOut,
    LoginRequest,
    MetadataUpdate,
    PlatformPost,
    PlatformTotals,
    PostCreate,
    PublishAllRequest,
    PublishClipRequest,
    PublishResult,
    RecentPost,
    RegenerateRequest,
    RegisterRequest,
    ThumbnailSelect,
    TokenResponse,
    UserOut,
    BrandingCreate,
    BrandingInfo,
)
from .processing import export_clip
from .serializers import account_out
from .storage import JobStore
from .tasks import enqueue_auto_publish, enqueue_job
from .transcriber import build_transcriber
from .users import LinkedAccount, User
from .workspaces import ensure_personal_workspace
from .youtube import is_downloadable_url, is_youtube_url

BACKEND_DIR = Path(__file__).resolve().parent.parent
DEFAULT_STORAGE = BACKEND_DIR / "storage"


def _resolve_storage(storage_root: str | Path | None) -> JobStore:
    """Construye el JobStore y falla al arrancar si la ruta de storage no sirve.

    Una ruta con prefijo de otra plataforma (`C:/...` en un contenedor Linux)
    `mkdir()` bien y solo revienta más tarde, dentro de ffmpeg, con un
    "Protocol not found" que el pipeline reportaba como video de prueba. Es
    mucho más barato detectinglo al levantar la API.
    """
    configured = storage_root or os.environ.get("EDGETAPE_STORAGE") or DEFAULT_STORAGE
    root = Path(configured).expanduser()
    if not root.is_absolute():
        raise RuntimeError(
            f"EDGETAPE_STORAGE debe ser una ruta absoluta del sistema actual, no "
            f"{str(configured)!r}. Si es un contenedor Linux y el valor parece Windows "
            "(C:/...), o al revés, ffmpeg fallará en cada job con 'Protocol not found' "
            "y el pipeline caerá a un video de prueba."
        )
    return JobStore(root)


class YoutubeRequest(BaseModel):
    url: str
    # Canal del work context: define el brand kit del job (miniaturas).
    channel_id: str | None = None


class LLMSettingsIn(BaseModel):
    """Ajustes del LLM que llegan desde la UI.

    `api_key` a `None` conserva la clave ya guardada; una cadena vacía la
    borra. La clave nunca vuelve por la API: solo se informa si hay alguna.
    """

    provider: str | None = None
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None
    ollama_url: str | None = None


def _brand_kit_for(db, channel_id: str | None) -> dict:
    """El brand kit del canal (o el kit por defecto si no hay canal)."""
    from .brand_kit import kit_for_channel, kit_to_dict

    try:
        return kit_to_dict(kit_for_channel(db, channel_id))
    except Exception:  # noqa: BLE001 — sin brand kit es un job normal
        return {}


def _build_dashboard(store: JobStore, owner_id: str) -> DashboardStats:
    stats = DashboardStats()
    recent: list[RecentPost] = []
    for job in store.list_jobs(owner_id):
        stats.jobs += 1
        clips = store.get_clips(job.id)
        stats.clips += len(clips)
        titles = {c.id: c.title for c in clips}
        for post in store.get_posts(job.id):
            stats.posts += 1
            if post.status == "publicado":
                stats.publicados += 1
            stats.total_views += post.views
            stats.total_likes += post.likes
            stats.total_earnings += post.earnings
            tot = stats.by_platform.setdefault(post.platform, PlatformTotals())
            tot.posts += 1
            tot.views += post.views
            tot.likes += post.likes
            tot.earnings += post.earnings
            recent.append(
                RecentPost(
                    post_id=post.id,
                    job_id=job.id,
                    clip_id=post.clip_id,
                    title=titles.get(post.clip_id, job.filename),
                    platform=post.platform,
                    status=post.status,
                    url=post.url,
                    views=post.views,
                    likes=post.likes,
                    earnings=post.earnings,
                    currency=post.currency,
                )
            )
    stats.recent_posts = sorted(recent, key=lambda r: r.post_id, reverse=True)[:20]
    return stats


def _account_out(account: LinkedAccount) -> LinkedAccountOut:
    """Alias legacy: el serializador compartido vive en `app.serializers`."""
    return account_out(account)


def create_app(storage_root: str | Path | None = None, transcriber=None, selector=None) -> FastAPI:
    import logging
    logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s")

    store = _resolve_storage(storage_root)
    tsc = transcriber or build_transcriber()
    sel = selector or build_clip_selector(store.root)
    init_db()

    app = FastAPI(title="ClipForge", version="0.1.0")
    app.state.store = store
    app.include_router(api_v1_router)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # ── límites de abuso ───────────────────────────────
    rate_disabled = os.environ.get("EDGETAPE_RATE_LIMIT", "1").strip().lower() in {
        "0",
        "false",
        "no",
        "off",
    }
    auth_max, auth_window = parse_rate(os.environ.get("EDGETAPE_AUTH_RATE_LIMIT", "20/min"))
    jobs_max, jobs_window = parse_rate(os.environ.get("EDGETAPE_JOBS_RATE_LIMIT", "30/hour"))
    auth_limiter = SlidingWindowLimiter(0 if rate_disabled else auth_max, auth_window or 60.0)
    jobs_limiter = SlidingWindowLimiter(0 if rate_disabled else jobs_max, jobs_window or 3600.0)

    try:
        max_upload_bytes = int(os.environ.get("EDGETAPE_MAX_UPLOAD_BYTES", str(2 * 1024**3)))
    except ValueError:
        max_upload_bytes = 2 * 1024**3

    def _client_ip(request: Request) -> str:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            return forwarded.split(",")[0].strip()
        return request.client.host if request.client else "unknown"

    def _enforce(limiter: SlidingWindowLimiter, key: str) -> None:
        allowed, retry_after = limiter.hit(key)
        if not allowed:
            raise HTTPException(
                status_code=429,
                detail="Demasiadas peticiones; probá de nuevo en un momento",
                headers={"Retry-After": str(int(retry_after) + 1)},
            )

    def auth_rate_limit(request: Request) -> None:
        _enforce(auth_limiter, f"auth:{_client_ip(request)}")

    def jobs_rate_limit(
        request: Request, user: User = Depends(get_current_user)
    ) -> None:
        _enforce(jobs_limiter, f"jobs:{user.id}")

    def owned_job(job_id: str, user_id: str) -> Job:
        job = store.get_job(job_id)
        if job is None or job.owner_id != user_id:
            raise HTTPException(status_code=404, detail="job not found")
        return job

    def owned_clip(job: Job, clip_id: str) -> Clip:
        clip = next((c for c in store.get_clips(job.id) if c.id == clip_id), None)
        if clip is None:
            raise HTTPException(status_code=404, detail="clip not found")
        return clip

    @app.post("/api/jobs/{job_id}/transcription", response_model=Job)
    async def receive_transcription(
        job_id: str, request: Request
    ) -> Job:
        """Receive transcription segments from Colab or external service."""
        # Verify secret token
        secret = os.environ.get("EDGETAPE_COLAB_SECRET")
        if secret:
            auth_header = request.headers.get("Authorization", "")
            if auth_header != f"Bearer {secret}":
                raise HTTPException(status_code=401, detail="Invalid secret")

        job = store.get_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="job not found")

        body = await request.json()
        segments = body.get("segments", [])
        if not segments:
            raise HTTPException(status_code=400, detail="No segments provided")

        # Store transcription
        import json
        job_dir = store.job_dir(job_id)
        job_dir.mkdir(parents=True, exist_ok=True)
        (job_dir / "transcription.json").write_text(
            json.dumps(segments, ensure_ascii=False), encoding="utf-8"
        )

        # Continue pipeline: scoring → metadata → export
        from .processing import run_job
        await run_job(job_id, store, tsc, sel)

        return store.get_job(job_id)

    @app.get("/api/jobs/{job_id}/task")
    async def colab_job_task(job_id: str, request: Request) -> dict:
        """Información mínima del job para Colab/agentes externos (sin JWT).

        Protegido por `EDGETAPE_COLAB_SECRET` si está configurado; expone solo
        el estado, la URL fuente y el nombre, lo necesario para transcribir.
        """
        secret = os.environ.get("EDGETAPE_COLAB_SECRET")
        if secret:
            auth_header = request.headers.get("Authorization", "")
            if auth_header != f"Bearer {secret}":
                raise HTTPException(status_code=401, detail="Invalid secret")

        job = store.get_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="job not found")
        return {
            "job_id": job.id,
            "status": job.status,
            "filename": job.filename,
            "source": job.source,
            "source_url": job.source_url,
        }

    @app.get("/api/health")
    def health() -> dict:
        try:
            import yt_dlp  # noqa: F401

            yt = True
        except ImportError:
            yt = False
        return {
            "ok": True,
            "version": app.version,
            "transcriber": tsc.name,
            "scorer": sel.name,
            "youtube": yt,
        }

    # ── auth ──────────────────────────────────────────

    @app.post("/api/auth/register", response_model=TokenResponse, status_code=201)
    def register(
        body: RegisterRequest,
        db: Session = Depends(get_db),
        _rl: None = Depends(auth_rate_limit),
    ) -> TokenResponse:
        email = body.email.strip().lower()
        if not email or "@" not in email:
            raise HTTPException(status_code=422, detail="Email inválido")
        if len(body.password) < 6:
            raise HTTPException(status_code=422, detail="La contraseña debe tener al menos 6 caracteres")
        if db.scalar(select(User).where(User.email == email)) is not None:
            raise HTTPException(status_code=409, detail="Ese email ya está registrado")
        user = User(
            id=uuid.uuid4().hex,
            email=email,
            name=body.name.strip() or email.split("@")[0],
            password_hash=hash_password(body.password),
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        ensure_personal_workspace(db, user)
        return TokenResponse(access_token=create_token(user), user=UserOut(**user.__dict__))

    @app.post("/api/auth/login", response_model=TokenResponse)
    def login(
        body: LoginRequest,
        db: Session = Depends(get_db),
        _rl: None = Depends(auth_rate_limit),
    ) -> TokenResponse:
        email = body.email.strip().lower()
        user = db.scalar(select(User).where(User.email == email))
        if user is None or not verify_password(body.password, user.password_hash):
            raise HTTPException(status_code=401, detail="Email o contraseña incorrectos")
        ensure_personal_workspace(db, user)
        return TokenResponse(access_token=create_token(user), user=UserOut(**user.__dict__))

    @app.get("/api/auth/me", response_model=UserOut)
    def me(user: User = Depends(get_current_user)) -> UserOut:
        return UserOut(**user.__dict__)

    # ── cuentas vinculadas ────────────────────────────

    @app.get("/api/accounts", response_model=list[LinkedAccountOut])
    def list_accounts(
        user: User = Depends(get_current_user), db: Session = Depends(get_db)
    ) -> list[LinkedAccountOut]:
        accounts = db.scalars(
            select(LinkedAccount)
            .where(LinkedAccount.user_id == user.id)
            .order_by(LinkedAccount.created_at)
        )
        return [_account_out(a) for a in accounts]

    @app.get("/api/accounts/{account_id}", response_model=LinkedAccountOut)
    def get_account(
        account_id: str,
        user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> LinkedAccountOut:
        account = db.scalar(
            select(LinkedAccount).where(
                LinkedAccount.id == account_id, LinkedAccount.user_id == user.id
            )
        )
        if account is None:
            raise HTTPException(status_code=404, detail="cuenta no encontrada")
        return _account_out(account)

    @app.post("/api/accounts", response_model=LinkedAccountOut, status_code=201)
    def create_account(
        body: LinkedAccountCreate,
        user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> LinkedAccountOut:
        workspace = ensure_personal_workspace(db, user)
        account = LinkedAccount(
            id=uuid.uuid4().hex,
            user_id=user.id,
            platform=body.platform,
            name=body.name.strip(),
            handle=body.handle.strip(),
            token=(body.token or "").strip() or None,
            client_id=(body.client_id or "").strip() or None,
            client_secret=(body.client_secret or "").strip() or None,
            redirect_uri=(body.redirect_uri or "").strip() or None,
            workspace_id=body.workspace_id or workspace.id,
            brand_id=body.brand_id,
            channel_id=body.channel_id,
        )
        db.add(account)
        db.commit()
        db.refresh(account)
        return _account_out(account)

    @app.patch("/api/accounts/{account_id}", response_model=LinkedAccountOut)
    def update_account(
        account_id: str,
        body: LinkedAccountCreate,
        user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> LinkedAccountOut:
        account = db.scalar(
            select(LinkedAccount).where(
                LinkedAccount.id == account_id, LinkedAccount.user_id == user.id
            )
        )
        if account is None:
            raise HTTPException(status_code=404, detail="cuenta no encontrada")
        account.platform = body.platform
        account.name = body.name.strip()
        account.handle = body.handle.strip()
        account.token = (body.token or "").strip() or None
        account.client_id = (body.client_id or "").strip() or None
        if body.client_secret:  # vacío = conservar el guardado
            account.client_secret = body.client_secret.strip()
        account.redirect_uri = (body.redirect_uri or "").strip() or None
        if body.workspace_id:
            account.workspace_id = body.workspace_id
        if body.brand_id is not None:
            account.brand_id = body.brand_id or None
        if body.channel_id is not None:
            account.channel_id = body.channel_id or None
        db.commit()
        db.refresh(account)
        return _account_out(account)

    @app.delete("/api/accounts/{account_id}", status_code=204, response_model=None)
    def delete_account(
        account_id: str,
        user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
    ):
        account = db.scalar(
            select(LinkedAccount).where(
                LinkedAccount.id == account_id, LinkedAccount.user_id == user.id
            )
        )
        if account is None:
            raise HTTPException(status_code=404, detail="cuenta no encontrada")
        db.delete(account)
        db.commit()

    # ── marca del canal (banner + avatar) ────────────

    def _branding_dir(user_id: str) -> Path:
        return Path(store.root) / "branding" / user_id

    def _branding_info(user_id: str) -> BrandingInfo:
        bdir = _branding_dir(user_id)
        meta_path = bdir / "meta.json"
        meta: dict = {}
        if meta_path.exists():
            try:
                import json as _json
                meta = _json.loads(meta_path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                meta = {}
        return BrandingInfo(
            channel_name=meta.get("channel_name") or "FUTBOL VIRAL EDITS",
            tagline=meta.get("tagline") or "",
            background_url=meta.get("background_url"),
            created_at=meta.get("created_at"),
            banner_exists=(bdir / "banner.jpg").exists(),
            avatar_exists=(bdir / "avatar.png").exists(),
            banner_url="/api/channel/branding/banner" if (bdir / "banner.jpg").exists() else None,
            avatar_url="/api/channel/branding/avatar" if (bdir / "avatar.png").exists() else None,
        )

    @app.post("/api/channel/branding", response_model=BrandingInfo, status_code=201)
    def generate_branding(
        body: BrandingCreate,
        user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> BrandingInfo:
        from .branding import generate_channel_assets

        bdir = _branding_dir(user.id)
        bdir.mkdir(parents=True, exist_ok=True)
        kit = _brand_kit_for(db, body.channel_id)
        try:
            meta = generate_channel_assets(
                bdir,
                channel_name=body.channel_name,
                tagline=body.tagline,
                background_url=body.background_url,
                kit=kit or None,
            )
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=f"no se pudo generar la marca: {exc}")
        import json as _json
        (bdir / "meta.json").write_text(_json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        return _branding_info(user.id)

    @app.get("/api/channel/branding", response_model=BrandingInfo)
    def get_branding(user: User = Depends(get_current_user)) -> BrandingInfo:
        return _branding_info(user.id)

    @app.get("/api/channel/branding/banner")
    def get_banner(user: User = Depends(get_current_user_media)) -> FileResponse:
        bdir = _branding_dir(user.id)
        path = bdir / "banner.jpg"
        if not path.exists():
            raise HTTPException(status_code=404, detail="el banner no está generado")
        return FileResponse(path, media_type="image/jpeg")

    @app.get("/api/channel/branding/avatar")
    def get_avatar(user: User = Depends(get_current_user_media)) -> FileResponse:
        bdir = _branding_dir(user.id)
        path = bdir / "avatar.png"
        if not path.exists():
            raise HTTPException(status_code=404, detail="el avatar no está generado")
        return FileResponse(path, media_type="image/png")

    # ── generación con IA ─────────────────────────────

    @app.post("/api/generate", status_code=202)
    async def generate_video(
        body: GenerateRequest,
        user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
        _rl: None = Depends(jobs_rate_limit),
    ) -> dict:
        if not body.prompt.strip():
            raise HTTPException(status_code=422, detail="El prompt no puede estar vacío")
        if body.duration not in aigen.GENERATE_DURATIONS:
            raise HTTPException(
                status_code=422,
                detail=f"Duración inválida: usa {', '.join(str(d) for d in aigen.GENERATE_DURATIONS)} segundos",
            )
        min_d, max_d = _limits_for(body.platform)
        if body.duration > max_d:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Duración {body.duration}s supera el máximo de {body.platform} ({max_d:.0f}s)"
                ),
            )
        if body.platform == "youtube" and body.duration < aigen.YOUTUBE_MIN_LONG:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"YouTube video largo parte de {aigen.YOUTUBE_MIN_LONG:.0f}s "
                    "(6 minutos); usá un formato vertical para piezas cortas"
                ),
            )
        auto_account: str | None = None
        if body.auto_publish:
            account = None
            if body.account_id:
                account = db.scalar(
                    select(LinkedAccount).where(
                        LinkedAccount.id == body.account_id,
                        LinkedAccount.user_id == user.id,
                    )
                )
            if account is None:
                raise HTTPException(
                    status_code=422, detail="auto_publish requiere una cuenta destino válida"
                )
            auto_account = account.name
        job = store.create_job(
            f"IA: {body.prompt[:50]}",
            source="generate",
            source_url=None,
            owner_id=user.id,
        )
        job.brand_kit = _brand_kit_for(db, body.channel_id)
        store.save_job(job)
        job_dir = store.job_dir(job.id)
        job_dir.mkdir(parents=True, exist_ok=True)
        meta = {
            "prompt": body.prompt,
            "duration": body.duration,
            "style": body.style,
            "platform": body.platform,
            "voice": body.voice,
            "music": body.music,
            "auto_publish": body.auto_publish,
            "account_id": body.account_id,
            "auto_publish_account": auto_account,
        }
        import json
        (job_dir / "generate_meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        if os.environ.get("EDGETAPE_ASYNC_BACKEND") == "celery":
            enqueue_job(job.id, str(store.root))
        else:
            from .processing import run_job as _run
            await _run(job.id, store, tsc, sel)
        return {"job_id": job.id, "status": "queued"}

    @app.get("/api/music")
    def music_tracks(user: User = Depends(get_current_user)) -> dict:
        """Pistas de fondo disponibles para el generador (mp3/m4a/wav/ogg)."""
        return {"tracks": aigen.list_music_tracks()}

    # ── LLM configurable desde la app ────────────────────

    def _llm_payload() -> dict:
        """Estado del LLM para la UI. La clave nunca sale de acá."""
        saved = llm_config.load_file(store.root)
        settings = llm_config.load(store.root)
        return {
            **settings.public(),
            "providers": list(llm_config.PROVIDERS),
            "defaults": dict(llm_config.DEFAULT_MODEL),
            "default_base_urls": dict(llm_config.DEFAULT_BASE_URL),
            "source": "app" if saved.provider else "env",
        }

    @app.get("/api/settings/llm")
    def llm_settings(user: User = Depends(get_current_user)) -> dict:
        """Proveedor, modelo y endpoint del LLM, y si hay clave guardada.

        La app de escritorio no lleva `.env`, así que sin esto no hay guion:
        el ajuste vive en `<storage>/llm.json` y se edita desde la UI.
        """
        return _llm_payload()

    @app.put("/api/settings/llm")
    def update_llm_settings(
        body: LLMSettingsIn,
        user: User = Depends(get_current_user),
    ) -> dict:
        """Guarda el proveedor, el modelo, el endpoint y la clave del LLM."""
        values = body.model_dump()
        provider = str(values.pop("provider") or "").strip().lower()
        if not provider:
            # Sin proveedor se borra lo guardado: vuelve la configuración del entorno.
            llm_config.clear(store.root)
            return _llm_payload()
        try:
            llm_config.save(store.root, provider=provider, **values)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        return _llm_payload()

    @app.delete("/api/settings/llm")
    def reset_llm_settings(user: User = Depends(get_current_user)) -> dict:
        """Borra los ajustes guardados (vuelve a los del entorno)."""
        llm_config.clear(store.root)
        return _llm_payload()

    @app.post("/api/settings/llm/test")
    def test_llm_settings(user: User = Depends(get_current_user)) -> dict:
        """Prueba mínima del modelo configurado, sin generar guion.

        Devuelve el error real del proveedor (404 de modelo, 401, URL mal) para
        que el usuario no descubra el problema recién cuando falla un job.
        """
        ok, message = aigen.probe_llm(store.root)
        if not ok:
            raise HTTPException(status_code=400, detail=message)
        return {"ok": True, "message": message}

    # ── publicación real en YouTube ──────────────────

    @app.get("/api/oauth/redirects")
    def oauth_redirects(request: Request) -> dict:
        """Los `redirect_uri` que usa el backend, derivados de esta request.

        Es lo que hay que registrar **carácter por carácter** en el panel de
        Google Cloud (YouTube), TikTok o Meta. En escritorio el motor escucha
        siempre en el mismo puerto, así que el valor no cambia entre arranques.
        """
        base = str(request.base_url).rstrip("/")
        return {
            "youtube": f"{base}/api/youtube/callback",
            "tiktok": f"{base}/api/tiktok/callback",
            "meta": f"{base}/api/meta/callback",
        }

    @app.get("/api/accounts/{account_id}/youtube/auth")
    def youtube_auth_url(
        account_id: str,
        request: Request,
        user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> dict:
        account = db.scalar(
            select(LinkedAccount).where(
                LinkedAccount.id == account_id, LinkedAccount.user_id == user.id
            )
        )
        if account is None:
            raise HTTPException(status_code=404, detail="cuenta no encontrada")
        if account.platform != "youtube":
            raise HTTPException(status_code=400, detail="La cuenta no es de YouTube")
        derived_uri = f"{str(request.base_url).rstrip('/')}/api/youtube/callback"
        creds = ytpub.creds_for(account, redirect_uri=derived_uri)
        if creds is None:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Faltan las credenciales de YouTube (client_id y client_secret). "
                    "Regístralas en el formulario de la cuenta (Google Cloud → Credenciales "
                    "de OAuth) o define EDGETAPE_YT_CLIENT_ID y EDGETAPE_YT_CLIENT_SECRET. "
                    "Sin ellas igual puedes usar el respaldo con enlace a Studio."
                ),
            )
        return {
            "auth_url": ytpub.auth_url(oauth_state(account.id, user.id), creds),
            "redirect_uri": creds.redirect_uri,
        }

    @app.get("/api/youtube/callback")
    def youtube_callback(
        code: str,
        state: str,
        request: Request,
        db: Session = Depends(get_db),
    ) -> RedirectResponse:
        parsed = verify_oauth_state(state)
        if parsed is None:
            return RedirectResponse("/#/cuentas?youtube=error", status_code=302)
        account = db.get(LinkedAccount, parsed[0])
        if account is None or account.user_id != parsed[1] or account.platform != "youtube":
            return RedirectResponse("/#/cuentas?youtube=error", status_code=302)
        derived_uri = f"{str(request.base_url).rstrip('/')}/api/youtube/callback"
        creds = ytpub.creds_for(account, redirect_uri=derived_uri)
        if creds is None:
            return RedirectResponse("/#/cuentas?youtube=error", status_code=302)
        try:
            refresh_token = ytpub.exchange_code(code, creds)
        except Exception:  # noqa: BLE001
            return RedirectResponse("/#/cuentas?youtube=error", status_code=302)
        account.token = refresh_token
        db.commit()
        return RedirectResponse("/#/cuentas?youtube=connected", status_code=302)

    @app.get("/api/accounts/{account_id}/tiktok/auth")
    def tiktok_auth_url(
        account_id: str,
        request: Request,
        user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> dict:
        account = db.scalar(
            select(LinkedAccount).where(
                LinkedAccount.id == account_id, LinkedAccount.user_id == user.id
            )
        )
        if account is None:
            raise HTTPException(status_code=404, detail="cuenta no encontrada")
        if account.platform != "tiktok":
            raise HTTPException(status_code=400, detail="La cuenta no es de TikTok")
        derived_uri = f"{str(request.base_url).rstrip('/')}/api/tiktok/callback"
        creds = tiktok_pub.creds_for(account, redirect_uri=derived_uri)
        if creds is None:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Faltan las credenciales de TikTok (client_key y client_secret de tu app "
                    "de TikTok for Developers). Regístralas en el formulario de la cuenta o "
                    "define EDGETAPE_TIKTOK_CLIENT_KEY y EDGETAPE_TIKTOK_CLIENT_SECRET."
                ),
            )
        return {
            "auth_url": tiktok_pub.auth_url(oauth_state(account.id, user.id), creds),
            "redirect_uri": creds.redirect_uri,
        }

    @app.get("/api/tiktok/callback")
    def tiktok_callback(
        code: str,
        state: str,
        request: Request,
        db: Session = Depends(get_db),
    ) -> RedirectResponse:
        parsed = verify_oauth_state(state)
        if parsed is None:
            return RedirectResponse("/#/cuentas?tiktok=error", status_code=302)
        account = db.get(LinkedAccount, parsed[0])
        if account is None or account.user_id != parsed[1] or account.platform != "tiktok":
            return RedirectResponse("/#/cuentas?tiktok=error", status_code=302)
        derived_uri = f"{str(request.base_url).rstrip('/')}/api/tiktok/callback"
        creds = tiktok_pub.creds_for(account, redirect_uri=derived_uri)
        if creds is None:
            return RedirectResponse("/#/cuentas?tiktok=error", status_code=302)
        try:
            payload = tiktok_pub.exchange_code(code, creds)
        except Exception:  # noqa: BLE001
            return RedirectResponse("/#/cuentas?tiktok=error", status_code=302)
        refresh_token = payload.get("refresh_token")
        if not refresh_token:
            return RedirectResponse("/#/cuentas?tiktok=error", status_code=302)
        account.token = str(refresh_token)
        db.commit()
        return RedirectResponse("/#/cuentas?tiktok=connected", status_code=302)

    @app.get("/api/accounts/{account_id}/meta/auth")
    def meta_auth_url(
        account_id: str,
        request: Request,
        user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> dict:
        account = db.scalar(
            select(LinkedAccount).where(
                LinkedAccount.id == account_id, LinkedAccount.user_id == user.id
            )
        )
        if account is None:
            raise HTTPException(status_code=404, detail="cuenta no encontrada")
        if account.platform not in ("facebook", "instagram"):
            raise HTTPException(
                status_code=400, detail="La cuenta no es de Facebook ni de Instagram"
            )
        derived_uri = f"{str(request.base_url).rstrip('/')}/api/meta/callback"
        creds = metapub.creds_for(account, redirect_uri=derived_uri)
        if creds is None:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Faltan las credenciales de Meta (client_id y client_secret de tu app en "
                    "developers.facebook.com). Regístralas en el formulario de la cuenta o "
                    "define EDGETAPE_META_CLIENT_ID y EDGETAPE_META_CLIENT_SECRET."
                ),
            )
        return {
            "auth_url": metapub.auth_url(oauth_state(account.id, user.id), creds),
            "redirect_uri": creds.redirect_uri,
        }

    @app.get("/api/meta/callback")
    def meta_callback(
        code: str,
        state: str,
        request: Request,
        db: Session = Depends(get_db),
    ) -> RedirectResponse:
        """Facebook Login → Page Access Token + cuenta de Instagram business."""
        parsed = verify_oauth_state(state)
        if parsed is None:
            return RedirectResponse("/#/cuentas?meta=error", status_code=302)
        account = db.get(LinkedAccount, parsed[0])
        if account is None or account.user_id != parsed[1] or account.platform not in ("facebook", "instagram"):
            return RedirectResponse("/#/cuentas?meta=error", status_code=302)
        derived_uri = f"{str(request.base_url).rstrip('/')}/api/meta/callback"
        creds = metapub.creds_for(account, redirect_uri=derived_uri)
        if creds is None:
            return RedirectResponse("/#/cuentas?meta=error", status_code=302)
        try:
            user_token = metapub.exchange_code(code, creds)
            targets = metapub.list_targets(user_token)
        except Exception:  # noqa: BLE001
            return RedirectResponse("/#/cuentas?meta=error", status_code=302)
        if not targets:
            return RedirectResponse("/#/cuentas?meta=empty", status_code=302)
        if account.platform == "instagram":
            match = next((t for t in targets if t["ig_user_id"]), None)
            if match is None:
                return RedirectResponse("/#/cuentas?meta=no_instagram", status_code=302)
            account.handle = match["ig_user_id"]
            account.name = f"@{match['ig_username']}" if match["ig_username"] else account.name
        else:
            match = targets[0]
            account.handle = match["page_id"]
            account.name = match["page_name"] or account.name
        account.token = match["page_token"]
        db.commit()
        return RedirectResponse("/#/cuentas?meta=connected", status_code=302)

    # ── jobs ──────────────────────────────────────────

    @app.post("/api/jobs", status_code=202)
    async def create_job(
        file: UploadFile = File(...),
        channel_id: str | None = Form(default=None),
        user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
        _rl: None = Depends(jobs_rate_limit),
    ) -> Job:
        job = store.create_job(file.filename or "upload", owner_id=user.id)
        job.brand_kit = _brand_kit_for(db, channel_id)
        store.save_job(job)
        dest = store.upload_path(job.id)
        declared = file.headers.get("content-length") if file.headers else None
        if declared and declared.isdigit() and int(declared) > max_upload_bytes:
            store.delete_job(job.id)
            raise HTTPException(
                status_code=413,
                detail=f"El archivo supera el límite de {max_upload_bytes // (1024**2)} MB",
            )
        written = 0
        try:
            with dest.open("wb") as fh:
                while chunk := await file.read(1024 * 1024):
                    written += len(chunk)
                    if written > max_upload_bytes:
                        raise HTTPException(
                            status_code=413,
                            detail=(
                                "El archivo supera el límite de "
                                f"{max_upload_bytes // (1024**2)} MB"
                            ),
                        )
                    fh.write(chunk)
        except Exception:
            store.delete_job(job.id)
            raise
        enqueue_job(job.id, str(store.root))
        # Se devuelve el job en memoria: releerlo del disco puede fallar si la
        # tarea ya está reescribiendo `job.json` (carrera de lectura).
        return job

    @app.post("/api/jobs/youtube", status_code=202, response_model=Job)
    async def create_youtube_job(
        body: YoutubeRequest,
        user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
        _rl: None = Depends(jobs_rate_limit),
    ) -> Job:
        if not is_youtube_url(body.url.strip()):
            raise HTTPException(status_code=400, detail="La URL no parece ser de YouTube")
        job = store.create_job(
            "video de YouTube", source="youtube", source_url=body.url.strip(), owner_id=user.id
        )
        job.brand_kit = _brand_kit_for(db, body.channel_id)
        store.save_job(job)
        enqueue_job(job.id, str(store.root))
        return job

    @app.post("/api/jobs/url", status_code=202, response_model=Job)
    async def create_url_job(
        body: YoutubeRequest,
        user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
        _rl: None = Depends(jobs_rate_limit),
    ) -> Job:
        """Crea job desde cualquier URL descargable (YouTube, Twitch, Zoom, Vimeo, …).

        yt-dlp resuelve el extractor del sitio en tiempo de descarga.
        """
        url = body.url.strip()
        if not is_downloadable_url(url):
            raise HTTPException(status_code=400, detail="La URL no es válida (debe ser http/https)")
        job = store.create_job(
            "video desde URL", source="url", source_url=url, owner_id=user.id
        )
        job.brand_kit = _brand_kit_for(db, body.channel_id)
        store.save_job(job)
        enqueue_job(job.id, str(store.root))
        return job

    @app.get("/api/jobs", response_model=list[Job])
    def list_jobs(user: User = Depends(get_current_user)) -> list[Job]:
        jobs = store.list_jobs(user.id)
        return sorted(jobs, key=lambda j: (j.created_at, j.filename), reverse=True)

    @app.get("/api/jobs/{job_id}", response_model=Job)
    def get_job(job_id: str, user: User = Depends(get_current_user)) -> Job:
        return owned_job(job_id, user.id)

    @app.get("/api/jobs/{job_id}/storyboard")
    def get_storyboard(job_id: str, user: User = Depends(get_current_user)) -> dict:
        """Guion visual del job: una escena por idea narrada.

        Si el job no tiene storyboard guardado (por ejemplo, un job antiguo),
        se deriva de sus clips para no devolver un 404 vacío.
        """
        from .storyboard import Storyboard, build_from_clips

        job = owned_job(job_id, user.id)
        raw = store.get_storyboard(job.id)
        if raw:
            return Storyboard.from_dict(raw).to_dict()
        clips = store.get_clips(job.id)
        if not clips:
            raise HTTPException(status_code=404, detail="El job no tiene storyboard")
        platform = job.platform or "youtube_shorts"
        return build_from_clips(clips, duration=job.duration or 0.0, platform=platform).to_dict()

    @app.get("/api/jobs/{job_id}/clips", response_model=list[Clip])
    def list_clips(job_id: str, user: User = Depends(get_current_user)) -> list[Clip]:
        job = owned_job(job_id, user.id)
        clips = store.get_clips(job.id)
        needs_update = any(not c.description for c in clips)
        if needs_update and clips and job.status == "done":
            from .processing import _extract_thumbnails, _infer_platform
            from .viral import build_metadata_generator, generate_clip_metadata
            gen = build_metadata_generator(store.root)
            platform = _infer_platform(job.duration or 0.0, job.source_url)
            found = [
                {"id": c.id, "script": c.script, "title": "", "line": c.line,
                 "duration": c.duration, "start": c.start, "end": c.end, "score": c.score}
                for c in clips
            ]
            found = generate_clip_metadata(gen, found, platform)
            for orig, updated in zip(clips, found):
                orig.title = updated.get("title", orig.title)
                orig.description = updated.get("description", "")
                orig.tags = updated.get("tags", [])
            source = store.source_path(job.id)
            if source.exists():
                exports = store.exports_dir(job.id)
                exports.mkdir(parents=True, exist_ok=True)
                _extract_thumbnails(
                    source, clips, exports, kit=parse_brand_kit(job.brand_kit)
                )
            store.save_clips(job.id, clips)
        return clips

    @app.patch("/api/jobs/{job_id}", response_model=Job)
    def patch_job_settings(
        job_id: str, body: JobSettings, user: User = Depends(get_current_user)
    ) -> Job:
        job = owned_job(job_id, user.id)
        was_auto = job.auto_publish
        job.auto_publish = body.auto_publish
        job.auto_publish_platform = body.auto_publish_platform
        job.auto_publish_account = body.auto_publish_account
        store.save_job(job)
        # Si se activa auto_publish por primera vez y el job ya está listo,
        # disparar publicación para los clips que ya estaban marcados.
        if body.auto_publish and not was_auto and job.status == "done":
            for clip in store.get_clips(job.id):
                if clip.publish:
                    enqueue_auto_publish(
                        job.id, clip.id, str(store.root),
                        body.auto_publish_platform, body.auto_publish_account,
                    )
        return job

    @app.post("/api/jobs/{job_id}/regenerate")
    async def regenerate_job(
        job_id: str, body: RegenerateRequest, user: User = Depends(get_current_user)
    ) -> dict:
        """Vuelve a renderizar un job `generate` con el motor actual.

        Los jobs generados antes del b-roll/música quedaban con escenas vacías y no
        había forma de mejorarlos: `reprocess` solo rehace la metadata viral. Aquí
        se archiva la fuente previa en `previous/` (por si el nuevo render sale
        peor), se limpian clips y exports, y se reencola el pipeline completo.
        """
        job = owned_job(job_id, user.id)
        if job.source != "generate":
            raise HTTPException(
                status_code=409, detail="Solo los jobs generados con IA se pueden regenerar"
            )
        if job.status in ("queued", "processing", "downloading", "exporting"):
            raise HTTPException(status_code=409, detail="El job todavía se está procesando")

        job_dir = store.job_dir(job.id)
        meta_path = job_dir / "generate_meta.json"
        if not meta_path.exists():
            raise HTTPException(status_code=404, detail="El job no tiene metadata de generación")
        import json

        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        from .ai_generate import GENERATE_DURATIONS

        for field in ("music", "style", "voice"):
            value = getattr(body, field)
            if value is not None and str(value).strip():
                meta[field] = str(value).strip()
        if body.duration is not None:
            if body.duration not in GENERATE_DURATIONS:
                raise HTTPException(
                    status_code=422,
                    detail=f"duración inválida; valores: {', '.join(map(str, GENERATE_DURATIONS))}",
                )
            meta["duration"] = body.duration
        meta.pop("script_gen", None)  # guion nuevo: también nuevas queries de b-roll
        meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

        store.archive_source(job.id)
        store.save_clips(job.id, [])
        store.exports_dir(job.id).mkdir(parents=True, exist_ok=True)
        job.status = "queued"
        job.progress = 0
        job.warning = None
        store.save_job(job)

        if os.environ.get("EDGETAPE_ASYNC_BACKEND") == "celery":
            enqueue_job(job.id, str(store.root))
        else:
            from .processing import run_job as _run

            await _run(job.id, store, tsc, sel)
        return {"job_id": job.id, "status": job.status}

    @app.delete("/api/jobs/{job_id}/media")
    def delete_job_media(job_id: str, user: User = Depends(get_current_user)) -> dict:
        """Libera disco: borra fuente, exports y versiones previas del job.

        El job sigue en el listado con sus clips, posts y metadata (se puede volver
        a renderizar con `/regenerate`), pero ya no ocupa espacio con el video.
        """
        job = owned_job(job_id, user.id)
        if job.status in ("queued", "processing", "downloading", "exporting"):
            raise HTTPException(status_code=409, detail="El job todavía se está procesando")
        freed = store.purge_media(job.id)
        return {"job_id": job.id, "freed_bytes": freed}

    @app.post("/api/jobs/{job_id}/reprocess", response_model=list[Clip])
    async def reprocess_job_clips(
        job_id: str, user: User = Depends(get_current_user)
    ) -> list[Clip]:
        """Regenera metadata viral (título, descripción, tags) y miniaturas
        para los clips existentes de un job terminado."""
        from .processing import _extract_thumbnails, _infer_platform
        from .viral import build_metadata_generator, generate_clip_metadata

        job = owned_job(job_id, user.id)
        if job.status != "done":
            raise HTTPException(status_code=409, detail="Solo se pueden reprocesar jobs terminados")
        clips = store.get_clips(job.id)
        if not clips:
            raise HTTPException(status_code=404, detail="El job no tiene clips")

        metadata_gen = build_metadata_generator(store.root)
        platform = _infer_platform(job.duration or 0.0, job.source_url)
        found = [
            {
                "id": c.id,
                "script": c.script,
                "title": "",  # hint vacío para forzar generación nueva
                "line": c.line,
                "duration": c.duration,
                "start": c.start,
                "end": c.end,
                "score": c.score,
            }
            for c in clips
        ]
        found = generate_clip_metadata(metadata_gen, found, platform)

        for orig, updated in zip(clips, found):
            orig.title = updated.get("title", orig.title)
            orig.description = updated.get("description", "")
            orig.tags = updated.get("tags", [])

        source = store.source_path(job.id)
        if source.exists():
            exports = store.exports_dir(job.id)
            exports.mkdir(parents=True, exist_ok=True)
            _extract_thumbnails(
                source, clips, exports, kit=parse_brand_kit(job.brand_kit)
            )

        store.save_clips(job.id, clips)
        return clips

    @app.post("/api/jobs/{job_id}/publish-all", response_model=list[PublishResult])
    async def publish_all(
        job_id: str, body: PublishAllRequest, user: User = Depends(get_current_user)
    ) -> list[PublishResult]:
        import asyncio

        job = owned_job(job_id, user.id)
        if job.status != "done":
            raise HTTPException(status_code=409, detail="El video aún no está listo para publicar")

        marked = [c for c in store.get_clips(job.id) if c.publish]
        if not marked:
            return []

        sem = asyncio.Semaphore(3)

        async def _publish_one(clip):
            async with sem:
                try:
                    post = await pubmod.publish_one(store, job, clip, body.platform, body.account)
                    if post:
                        return PublishResult(clip_id=clip.id, status="ok", post=post)
                    return PublishResult(clip_id=clip.id, status="skipped")
                except Exception as exc:  # noqa: BLE001
                    return PublishResult(clip_id=clip.id, status="error", error=str(exc))

        results = await asyncio.gather(*[_publish_one(c) for c in marked])
        return list(results)

    @app.post(
        "/api/jobs/{job_id}/clips/{clip_id}/publish", response_model=PlatformPost, status_code=201
    )
    async def publish_clip(
        job_id: str,
        clip_id: str,
        body: PublishClipRequest,
        user: User = Depends(get_current_user),
    ) -> PlatformPost:
        job = owned_job(job_id, user.id)
        if job.status != "done":
            raise HTTPException(status_code=409, detail="El video aún no está listo para publicar")
        clip = owned_clip(job, clip_id)
        post = await pubmod.publish_one(store, job, clip, body.platform, body.account)
        if post is None:
            existing = next(
                (
                    p
                    for p in store.get_posts(job.id)
                    if p.clip_id == clip_id and p.platform == body.platform
                ),
                None,
            )
            if existing is not None:
                return existing
            raise HTTPException(status_code=409, detail="El clip ya fue publicado o no se pudo publicar")
        return post

    @app.get("/api/jobs/{job_id}/clips/{clip_id}/thumb")
    def clip_thumb(
        job_id: str, clip_id: str, user: User = Depends(get_current_user_media)
    ) -> FileResponse:
        job = owned_job(job_id, user.id)
        clip = owned_clip(job, clip_id)
        src = store.source_path(job.id)
        if not src.exists():
            raise HTTPException(status_code=404, detail="fuente no disponible")
        thumbs = store.job_dir(job.id) / "thumbs"
        thumbs.mkdir(parents=True, exist_ok=True)

        # Use selected thumbnail if available
        if clip.thumbnail:
            out = thumbs / clip.thumbnail
            if out.exists():
                return FileResponse(out, media_type="image/jpeg")

        # Fallback to clip index-based thumbnail
        out = thumbs / f"{clip.id}.jpg"
        if not out.exists():
            at = (clip.start + clip.end) / 2
            try:
                extract_thumbnail(src, at, out)
            except Exception:  # noqa: BLE001
                raise HTTPException(status_code=500, detail="no se pudo generar la miniatura")
        return FileResponse(out, media_type="image/jpeg")

    @app.get("/api/jobs/{job_id}/clips/{clip_id}/thumbs")
    def clip_thumbs(
        job_id: str, clip_id: str, user: User = Depends(get_current_user)
    ) -> dict:
        """Return available thumbnails for a clip."""
        job = owned_job(job_id, user.id)
        clip = owned_clip(job, clip_id)
        thumbs_dir = store.job_dir(job.id) / "thumbs"

        # Generate multiple thumbnails if not already done
        if not clip.thumbnails:
            src = store.source_path(job.id)
            if src.exists():
                from .media import extract_multiple_thumbnails
                hook = " ".join((clip.line or clip.title).split())
                filenames = extract_multiple_thumbnails(
                    src, clip.start, clip.end, thumbs_dir, clip.id, text=hook,
                    kit=parse_brand_kit(job.brand_kit),
                )
                if filenames:
                    clip.thumbnails = filenames
                    clip.thumbnail = filenames[0]
                    store.update_clip(job.id, clip.id,
                                      thumbnails=filenames, thumbnail=filenames[0])

        thumbnails = []
        for i, fname in enumerate(clip.thumbnails):
            thumbnails.append({
                "index": i,
                "url": f"/api/jobs/{job_id}/clips/{clip_id}/thumb?name={fname}",
                "selected": i == clip.thumbnail_index,
            })

        return {"thumbnails": thumbnails, "selected_index": clip.thumbnail_index}

    @app.patch("/api/jobs/{job_id}/clips/{clip_id}/thumbnail")
    def select_thumbnail(
        job_id: str, clip_id: str, body: ThumbnailSelect, user: User = Depends(get_current_user)
    ) -> Clip:
        """Select which thumbnail to use for a clip."""
        job = owned_job(job_id, user.id)
        clip = owned_clip(job, clip_id)
        if body.thumbnail_index < 0 or body.thumbnail_index >= len(clip.thumbnails):
            raise HTTPException(status_code=400, detail="Índice de miniatura inválido")
        clip.thumbnail_index = body.thumbnail_index
        clip.thumbnail = clip.thumbnails[body.thumbnail_index]
        store.update_clip(job.id, clip.id,
                          thumbnail_index=body.thumbnail_index,
                          thumbnail=clip.thumbnail)
        return clip

    @app.patch("/api/jobs/{job_id}/clips/{clip_id}/metadata", response_model=Clip)
    def update_clip_metadata(
        job_id: str, clip_id: str, body: MetadataUpdate, user: User = Depends(get_current_user)
    ) -> Clip:
        """Update title, description, and tags for a clip."""
        job = owned_job(job_id, user.id)
        clip = owned_clip(job, clip_id)
        updates = {}
        if body.title is not None:
            updates["title"] = body.title[:100]
        if body.description is not None:
            updates["description"] = body.description[:2000]
        if body.tags is not None:
            updates["tags"] = [t.lower().strip() for t in body.tags][:15]
        if updates:
            store.update_clip(job.id, clip_id, **updates)
            clip = owned_clip(job, clip_id)
        return clip

    @app.patch("/api/jobs/{job_id}/clips/{clip_id}", response_model=Clip)
    def set_clip_publish(
        job_id: str, clip_id: str, body: ClipUpdate, user: User = Depends(get_current_user)
    ) -> Clip:
        job = owned_job(job_id, user.id)
        updates = {}
        if body.publish is not None:
            updates["publish"] = body.publish
        if body.thumbnail_index is not None:
            updates["thumbnail_index"] = body.thumbnail_index
            clip = owned_clip(job, clip_id)
            if body.thumbnail_index < len(clip.thumbnails):
                updates["thumbnail"] = clip.thumbnails[body.thumbnail_index]
        if body.destinations is not None:
            updates["destinations"] = body.destinations
        if body.title is not None:
            updates["title"] = body.title[:100]
        if body.description is not None:
            updates["description"] = body.description[:2000]
        if body.tags is not None:
            updates["tags"] = [t.lower().strip() for t in body.tags][:15]

        clip = store.update_clip(job.id, clip_id, **updates)
        if clip is None:
            raise HTTPException(status_code=404, detail="clip not found")
        if body.publish and job.auto_publish and job.status == "done":
            enqueue_auto_publish(
                job.id, clip.id, str(store.root),
                job.auto_publish_platform, job.auto_publish_account,
            )
        return clip

    @app.post("/api/jobs/{job_id}/clips/{clip_id}/export", response_model=Clip)
    async def export(job_id: str, clip_id: str, user: User = Depends(get_current_user)) -> Clip:
        job = owned_job(job_id, user.id)
        clip = await export_clip(job.id, clip_id, store, platform=job.platform)
        if clip is None:
            raise HTTPException(status_code=404, detail="clip not found or job not done")
        return clip

    @app.get("/api/jobs/{job_id}/clips/{clip_id}/download")
    def download(job_id: str, clip_id: str, user: User = Depends(get_current_user_media)) -> FileResponse:
        job = owned_job(job_id, user.id)
        clip = owned_clip(job, clip_id)
        if not clip.exported or not clip.export_name:
            raise HTTPException(status_code=404, detail="clip not exported")
        path = store.exports_dir(job.id) / clip.export_name
        if not path.exists():
            raise HTTPException(status_code=404, detail="export file missing")
        return FileResponse(path, filename=clip.export_name, media_type="video/mp4")

    @app.get("/api/jobs/{job_id}/clips/{clip_id}/preview")
    def preview(job_id: str, clip_id: str, user: User = Depends(get_current_user_media)) -> FileResponse:
        job = owned_job(job_id, user.id)
        clip = owned_clip(job, clip_id)
        if not clip.exported or not clip.export_name:
            raise HTTPException(status_code=404, detail="clip not exported")
        path = store.exports_dir(job.id) / clip.export_name
        if not path.exists():
            raise HTTPException(status_code=404, detail="export file missing")
        return FileResponse(path, media_type="video/mp4")

    @app.get("/api/public/clips/{job_id}/{clip_id}/{token}.mp4")
    def public_clip(job_id: str, clip_id: str, token: str) -> FileResponse:
        """Clip exportado con link firmado, para que Meta (Instagram Reels) lo descargue.

        No pide `Authorization` porque los servidores de Meta no pueden mandar el
        Bearer del usuario; la firma HMAC con EDGETAPE_JWT_SECRET es lo que autoriza.
        """
        if not verify_media_token(token, "clip", job_id, clip_id):
            raise HTTPException(status_code=404, detail="clip no encontrado")
        clip = store.get_clips(job_id)
        match = next((c for c in clip if c.id == clip_id), None)
        if match is None or not match.exported or not match.export_name:
            raise HTTPException(status_code=404, detail="clip not exported")
        path = store.exports_dir(job_id) / match.export_name
        if not path.exists():
            raise HTTPException(status_code=404, detail="export file missing")
        return FileResponse(path, media_type="video/mp4")

    @app.get("/api/dashboard", response_model=DashboardStats)
    def dashboard(
        user: User = Depends(get_current_user), db: Session = Depends(get_db)
    ) -> DashboardStats:
        stats = _build_dashboard(store, user.id)
        stats.accounts = len(
            list(db.scalars(select(LinkedAccount).where(LinkedAccount.user_id == user.id)))
        )
        return stats

    @app.get("/api/jobs/{job_id}/platforms", response_model=list[PlatformPost])
    def list_posts(job_id: str, user: User = Depends(get_current_user)) -> list[PlatformPost]:
        job = owned_job(job_id, user.id)
        return store.get_posts(job.id)

    @app.post(
        "/api/jobs/{job_id}/clips/{clip_id}/platforms", response_model=PlatformPost, status_code=201
    )
    def create_post(
        job_id: str, clip_id: str, body: PostCreate, user: User = Depends(get_current_user)
    ) -> PlatformPost:
        job = owned_job(job_id, user.id)
        owned_clip(job, clip_id)
        return store.create_post(job.id, clip_id, **body.model_dump())

    @app.patch("/api/jobs/{job_id}/platforms/{post_id}", response_model=PlatformPost)
    def update_post(
        job_id: str, post_id: str, body: PostCreate, user: User = Depends(get_current_user)
    ) -> PlatformPost:
        job = owned_job(job_id, user.id)
        post = store.update_post(job.id, post_id, **body.model_dump())
        if post is None:
            raise HTTPException(status_code=404, detail="post not found")
        return post

    @app.delete("/api/jobs/{job_id}/platforms/{post_id}", status_code=204, response_model=None)
    def delete_post(job_id: str, post_id: str, user: User = Depends(get_current_user)):
        job = owned_job(job_id, user.id)
        if not store.delete_post(job.id, post_id):
            raise HTTPException(status_code=404, detail="post not found")

    @app.get("/api/jobs/{job_id}/publish-queue")
    def get_publish_queue(job_id: str, user: User = Depends(get_current_user)) -> dict:
        job = owned_job(job_id, user.id)
        from .publish_queue import get_queue_manager
        qm = get_queue_manager(store)
        job_tasks = qm.get_pending_for_job(job_id)
        return {
                "pending": len(job_tasks),
                "tasks": [
                    {
                        "clip_id": t.clip_id,
                        "platform": t.platform,
                        "account": t.account_id,
                        "retries": t.retries,
                        "status": "queued" if t.next_retry_at <= time.time() else "waiting",
                        "next_retry": t.next_retry_at if t.next_retry_at > time.time() else None,
                    }
                    for t in job_tasks
                ],
                "account_quotas": qm.get_status_summary()["account_quotas"],
        }

    # ── frontend construido (web/dist) ────────────────
    dist = BACKEND_DIR.parent / "web" / "dist"
    if dist.exists() and dist.is_dir():
        app.mount("/", StaticFiles(directory=str(dist), html=True), name="web")
    else:
        @app.get("/")
        def root() -> dict:
            return {
                "name": "ClipForge",
                "docs": "/docs",
                "hint": "Frontend no construido. Ejecuta 'cd web && pnpm build'.",
            }

    return app


app = create_app()
