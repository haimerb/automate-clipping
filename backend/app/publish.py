from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

from sqlalchemy import select

from . import youtube_publish as yt
from . import meta_publish as meta
from . import tiktok_publish as tiktok_pub
from .auth import media_token
from .db import SessionLocal
from .media import extract_best_thumbnail
from .models import Clip, Job, PlatformPost
from .processing import export_clip
from .publish_queue import get_queue_manager, UploadTask
from .storage import JobStore
from .users import LinkedAccount

logger = logging.getLogger(__name__)

STUDIO_UPLOAD_URL = "https://www.youtube.com/upload"

PLATFORM_UPLOAD_URLS = {
    "youtube_shorts": STUDIO_UPLOAD_URL,
    "youtube": STUDIO_UPLOAD_URL,
    "tiktok": "https://www.tiktok.com/upload",
    "facebook_reels": "https://www.facebook.com/reels/create",
    "instagram_reels": "https://www.instagram.com/reels/create",
    "otros": None,
}

PLATFORM_ACCOUNT_MAP = {
    "youtube_shorts": "youtube",
    "youtube": "youtube",
    "tiktok": "tiktok",
    "facebook_reels": "facebook",
    "instagram_reels": "instagram",
    "otros": "otros",
}

PUBLISHED_STATUSES = {"publicado"}


def public_base_url() -> str | None:
    """Dominio público del deploy (HF Space, dominio propio). Vacío = sin URL pública."""
    return (os.environ.get("EDGETAPE_PUBLIC_BASE_URL") or "").rstrip("/") or None


def public_clip_url(job_id: str, clip_id: str) -> str | None:
    """Link firmado al clip exportado, para que Meta pueda descargarlo.

    Instagram (Reels) exige una `video_url` pública: sin `EDGETAPE_PUBLIC_BASE_URL`
    no se puede automatizar y el post queda como `manual`.
    """
    base = public_base_url()
    if not base:
        return None
    token = media_token("clip", job_id, clip_id)
    return f"{base}/api/public/clips/{job_id}/{clip_id}/{token}.mp4"


def _resolve_thumbnail(store: JobStore, job: Job, clip: Clip) -> Path | None:
    if clip.thumbnail:
        p = store.exports_dir(job.id) / clip.thumbnail
        if p.exists():
            return p
        p2 = store.job_dir(job.id) / "thumbs" / clip.thumbnail
        if p2.exists():
            return p2
    for pattern in [f"{clip.id}_thumb.jpg", f"{clip.id}_thumb_0.jpg"]:
        for d in [store.exports_dir(job.id), store.job_dir(job.id) / "thumbs"]:
            p = d / pattern
            if p.exists():
                return p
    source = store.source_path(job.id)
    if not source.exists():
        return None
    try:
        out = store.exports_dir(job.id) / f"{clip.id}_thumb.jpg"
        out.parent.mkdir(parents=True, exist_ok=True)
        extract_best_thumbnail(source, clip.start, clip.end, out)
        return out if out.exists() else None
    except Exception:
        return None


def _job_description(clip: Clip) -> str:
    if clip.description:
        return clip.description
    text = clip.script.strip() or clip.line.strip()
    tags = " ".join(f"#{t}" for t in clip.tags[:8]) if clip.tags else "#shorts #clip #viral"
    return f"{text[:300]}\n\n{tags}"


def _platform_account(
    store: JobStore, job: Job, platform: str, account: str | None
) -> LinkedAccount | None:
    """Resuelve la cuenta destino.

    `account` es el ID de `linked_accounts` (ADR-005). Por compatibilidad
    (dual-read) también acepta el nombre, que es lo que guardaban los
    destinos y las colas anteriores al cambio.
    """
    platform_key = PLATFORM_ACCOUNT_MAP.get(platform, "otros")
    db = SessionLocal()
    try:
        q = select(LinkedAccount).where(
            LinkedAccount.user_id == job.owner_id,
            LinkedAccount.platform == platform_key,
        )
        if account:
            by_id = db.scalar(q.where(LinkedAccount.id == account).limit(1))
            if by_id is not None:
                return by_id
            return db.scalar(q.where(LinkedAccount.name == account).limit(1))
        return db.scalar(q.order_by(LinkedAccount.created_at))
    finally:
        db.close()


def _resolve_account_id(accounts: list[LinkedAccount], account: str | None) -> str | None:
    """Traduce el destino (ID o nombre legacy) al ID de la cuenta."""
    if not account:
        return None
    for acc in accounts:
        if acc.id == account:
            return acc.id
    for acc in accounts:
        if acc.name == account:
            return acc.id
    return None


def _already_published(
    store: JobStore,
    job_id: str,
    clip_id: str,
    platform: str,
    account_id: str | None = None,
    account_name: str | None = None,
) -> bool:
    """Idempotencia por (clip, plataforma, cuenta).

    Se comparan el ID y el nombre para que los posts anteriores al ADR-005
    (que guardaban el nombre) sigan evitando la republicación.
    """
    for p in store.get_posts(job_id):
        if p.clip_id != clip_id or p.platform != platform:
            continue
        if p.status not in PUBLISHED_STATUSES:
            continue
        if account_id and p.account == account_id:
            return True
        if account_name and (p.account == account_name or p.account_name == account_name):
            return True
        if not account_id and not account_name and not p.account:
            return True
    return False


def _is_refresh_token(token: str) -> bool:
    return token.startswith("1//")


def _extract_api_error(exc: Exception) -> tuple[int, str]:
    """Extrae (status_code, reason) de una excepción httpx/API (de cualquier plataforma)."""
    reason = getattr(exc, "reason", "")
    status = getattr(exc, "status_code", 0)
    response = getattr(exc, "response", None)
    if response is not None:
        status = getattr(response, "status_code", status)
        try:
            body = response.json()
            errors = ((body or {}).get("error") or {}).get("errors") or []
            if errors:
                reason = errors[0].get("reason", reason)
        except Exception:
            pass
    return status, reason


def _notify_upload_failure(
    store: JobStore, platform: str, account_id: str | None, status_code: int, reason: str
) -> None:
    """Registra fallos relevantes (rate-limit/cuota) en la cola persistente para
    que la rotación y el backoff funcionen igual que con YouTube."""
    if not account_id:
        return
    if status_code in (400, 429, 403) and reason:
        from .publish_queue import get_queue_manager
        get_queue_manager(store).record_upload(
            platform, account_id, False, status_code, reason=reason
        )


async def publish_one(
    store: JobStore,
    job: Job,
    clip: Clip,
    platform: str = "youtube_shorts",
    account: str | None = None,
) -> PlatformPost | None:
    """Publica un clip.

    `account` es el ID de la cuenta (`linked_accounts.id`); por compatibilidad
    también se acepta el nombre (dual-read).
    """
    linked = _platform_account(store, job, platform, account)
    account_id = linked.id if linked else account
    account_name = linked.name if linked else None

    if _already_published(store, job.id, clip.id, platform, account_id, account_name):
        return None

    from .scorer import _limits_for

    max_duration = _limits_for(platform)[1]
    clip = await export_clip(
        job.id, clip.id, store, max_duration=max_duration, platform=platform,
    )
    if clip is None:
        return None
    path = store.exports_dir(job.id) / clip.export_name
    if not path.exists():
        return None

    token = (linked.token if linked else None) or ""
    creds = yt.creds_for(linked)
    upload_limit_hit = False

    is_youtube = platform in ("youtube_shorts", "youtube")
    if is_youtube and token and _is_refresh_token(token) and creds is not None:
        try:
            video = await yt.upload_video(
                str(path), clip.title, _job_description(clip), token, creds,
                tags=clip.tags[:15] if clip.tags else None,
            )
        except Exception as exc:  # noqa: BLE001
            status_code, reason = _extract_api_error(exc)
            if status_code == 400 and reason == "uploadLimitExceeded":
                upload_limit_hit = True
                from .publish_queue import get_queue_manager
                get_queue_manager(store).record_upload(
                    platform, account_id or "", False, 400,
                    reason="uploadLimitExceeded",
                )
            logger.warning(
                "subida a YouTube falló (%s %s); usando respaldo",
                status_code, reason or exc,
            )
            video = None
        if video:
            thumb_path = _resolve_thumbnail(store, job, clip)
            if thumb_path is not None:
                logger.info("subiendo miniatura a YouTube: %s", thumb_path)
                ok = await yt.set_thumbnail(video["id"], str(thumb_path), token, creds)
                if ok:
                    logger.info("miniatura subida exitosamente a YouTube para %s", video["id"])
                else:
                    logger.warning("no se pudo subir miniatura a YouTube para %s", video["id"])
            else:
                logger.warning("no se encontró miniatura para clip %s", clip.id)
            return store.create_post(
                job.id, clip.id,
                platform=platform,
                status="publicado",
                url=video["url"],
                method="youtube_api",
                account=account_id,
                account_name=account_name,
            )

    account_name = linked.name if linked else None

    # ── TikTok (Content Posting API) ──────────────────────────────────────
    if platform == "tiktok" and token and not token.startswith("1//"):
        tkcreds = tiktok_pub.creds_for(linked)
        if tkcreds is not None:
            try:
                tk_result = await tiktok_pub.upload_video(
                    str(path), clip.title, _job_description(clip), token, tkcreds
                )
            except Exception as exc:  # noqa: BLE001
                status_code, reason = _extract_api_error(exc)
                _notify_upload_failure(store, platform, account_id, status_code, reason)
                logger.warning(
                    "subida a TikTok falló (%s %s); usando respaldo",
                    status_code, reason or exc,
                )
                tk_result = None
            if tk_result:
                from .publish_queue import get_queue_manager
                get_queue_manager(store).record_upload(platform, account_id or "", True)
                return store.create_post(
                    job.id, clip.id,
                    platform=platform,
                    status="publicado",
                    url=tk_result.get("url"),
                    method="tiktok_api",
                    account=account_id,
                    account_name=account_name,
                )

    # ── Facebook / Instagram (Graph API) ──────────────────────────────────
    if platform in ("facebook_reels", "instagram_reels"):
        target_id = (linked.handle if linked else None) or None
        manual_error = None
        if token and target_id:
            try:
                if platform == "facebook_reels":
                    meta_result = await meta.publish_to_facebook(
                        target_id, token, str(path), clip.title, _job_description(clip)
                    )
                    manual_error = None
                else:
                    meta_result = await meta.publish_to_instagram(
                        target_id, token,
                        public_clip_url(job.id, clip.id),
                        clip.title,
                    )
                    if meta_result is None:
                        manual_error = (
                            "Instagram requiere una URL pública del video: define "
                            "EDGETAPE_PUBLIC_BASE_URL con el dominio del deploy para que "
                            "Meta pueda descargarlo; si no, súbelo manualmente desde la app."
                        )
            except Exception as exc:  # noqa: BLE001
                status_code, reason = _extract_api_error(exc)
                _notify_upload_failure(store, platform, account_id, status_code, reason)
                logger.warning(
                    "subida a %s falló (%s %s); usando respaldo",
                    platform, status_code, reason or exc,
                )
                meta_result = None
            if meta_result:
                from .publish_queue import get_queue_manager
                get_queue_manager(store).record_upload(platform, account_id or "", True)
                return store.create_post(
                    job.id, clip.id,
                    platform=platform,
                    status="publicado",
                    url=meta_result.get("url"),
                    method="meta_api",
                    account=account_id,
                    account_name=account_name,
                )
    else:
        manual_error = None

    return store.create_post(
        job.id, clip.id,
        platform=platform,
        status="listo",
        url=PLATFORM_UPLOAD_URLS.get(platform),
        method="manual",
        account=account_id,
        account_name=account_name,
        error=(
            "Límite diario del canal alcanzado (uploadLimitExceeded). "
            "Sube el video manualmente en YouTube Studio o espera a mañana."
            if upload_limit_hit else manual_error
        ),
    )


async def publish_all(
    store: JobStore, job: Job, platform: str = "youtube_shorts", account: str | None = None
) -> list[PlatformPost]:
    qm = get_queue_manager(store)

    from .db import SessionLocal
    from .users import LinkedAccount
    from sqlalchemy import select

    db = SessionLocal()
    try:
        linked_accounts = db.scalars(select(LinkedAccount).where(
            LinkedAccount.user_id == job.owner_id,
            LinkedAccount.platform == PLATFORM_ACCOUNT_MAP.get(platform, "otros")
        )).all()
    finally:
        db.close()

    marked = [c for c in store.get_clips(job.id) if c.publish]
    tasks = []
    for clip in marked:
        target_id = _resolve_account_id(linked_accounts, account)
        if not target_id:
            best = qm.get_best_account(platform, linked_accounts)
            target_id = best.id if best else None

        # Si hay cuentas vinculadas pero ninguna disponible ahora mismo
        # (cooldown / rate-limit / cuota del día), encolamos igualmente con la
        # primera cuenta: process_queue espera el delay y reintenta.
        if not target_id and linked_accounts:
            target_id = linked_accounts[0].id

        if not target_id:
            store.create_post(job.id, clip.id, platform=platform, status="listo",
                            url=PLATFORM_UPLOAD_URLS.get(platform), method="manual")
            continue

        task = UploadTask(
            job_id=job.id,
            clip_id=clip.id,
            platform=platform,
            account_id=target_id,
            priority=clip.index,
        )
        tasks.append(task)

    if tasks:
        qm.enqueue_many(tasks)

    # In test mode (inproc), process synchronously
    import os
    if os.environ.get("EDGETAPE_ASYNC_BACKEND") == "inproc":
        def _get_accounts():
            return linked_accounts
        await qm.process_queue(store, publish_one, _get_accounts)
        # Return the created posts
        created_posts = []
        for clip in marked:
            posts = store.get_posts(job.id)
            for p in posts:
                if p.clip_id == clip.id and p.platform == platform:
                    created_posts.append(p)
        return created_posts

    async def _process():
        def _get_accounts():
            return linked_accounts
        await qm.process_queue(store, publish_one, _get_accounts)

    asyncio.create_task(_process())

    return []


async def auto_publish_clip(
    store: JobStore, job_id: str, clip_id: str,
    platform: str = "youtube_shorts", account: str | None = None,
) -> None:
    job = store.get_job(job_id)
    if job is None or not job.auto_publish or job.status != "done":
        return
    clip = next((c for c in store.get_clips(job_id) if c.id == clip_id), None)
    if clip is None or not clip.publish:
        return

    qm = get_queue_manager(store)

    from .db import SessionLocal
    from .users import LinkedAccount
    from sqlalchemy import select

    db = SessionLocal()
    try:
        linked_accounts = db.scalars(select(LinkedAccount).where(
            LinkedAccount.user_id == job.owner_id,
            LinkedAccount.platform == PLATFORM_ACCOUNT_MAP.get(platform, "otros")
        )).all()
    finally:
        db.close()

    target_id = _resolve_account_id(linked_accounts, account)
    if not target_id:
        best = qm.get_best_account(platform, linked_accounts)
        target_id = best.id if best else None

    # Mismo fix que publish_all: hay cuentas, solo en cooldown → encolar y
    # dejar que process_queue espere el MIN_DELAY_BETWEEN_UPLOADS.
    if not target_id and linked_accounts:
        target_id = linked_accounts[0].id

    if not target_id:
        store.create_post(job.id, clip.id, platform=platform, status="listo",
                        url=PLATFORM_UPLOAD_URLS.get(platform), method="manual")
        return

    task = UploadTask(
        job_id=job_id,
        clip_id=clip_id,
        platform=platform,
        account_id=target_id,
        priority=clip.index,
    )
    qm.enqueue(task)

    async def _process():
        def _get_accounts():
            return linked_accounts
        await qm.process_queue(store, publish_one, _get_accounts)

    await _process()