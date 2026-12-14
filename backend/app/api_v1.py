"""API v1: workspaces, marcas, canales y cuentas con scoping multi-tenant.

Es la primera parte del contrato `docs/strategy/07-apis.md`: `/api/v1` es
canónico y `/api` sigue funcionando como alias. Los recursos de otro tenant
responden 404 (no 403), igual que el resto de la API.
"""

from __future__ import annotations

import json
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from .auth import get_current_user
from .db import get_db
from .models import (
    BrandCreate,
    BrandOut,
    ChannelCreate,
    ChannelOut,
    ContextOut,
    LinkedAccountCreate,
    LinkedAccountOut,
    MemberCreate,
    MemberOut,
    WorkspaceCreate,
    WorkspaceOut,
)
from .serializers import account_out
from .users import LinkedAccount, User
from .workspaces import (
    ROLES,
    Brand,
    Channel,
    Workspace,
    WorkspaceMember,
    ensure_personal_workspace,
    membership_role,
    require_workspace,
    slugify,
)

router = APIRouter(prefix="/api/v1", tags=["v1"])


def _brand_out(brand: Brand) -> BrandOut:
    try:
        kit = json.loads(brand.brand_kit_json) if brand.brand_kit_json else {}
    except json.JSONDecodeError:
        kit = {}
    return BrandOut(
        id=brand.id,
        workspace_id=brand.workspace_id,
        name=brand.name,
        slug=brand.slug,
        brand_kit=kit if isinstance(kit, dict) else {},
        created_at=brand.created_at,
    )


def _channel_out(channel: Channel) -> ChannelOut:
    try:
        profile = json.loads(channel.profile_json) if channel.profile_json else {}
    except json.JSONDecodeError:
        profile = {}
    return ChannelOut(
        id=channel.id,
        workspace_id=channel.workspace_id,
        brand_id=channel.brand_id,
        name=channel.name,
        slug=channel.slug,
        profile=profile if isinstance(profile, dict) else {},
        created_at=channel.created_at,
    )


def _workspace_out(workspace: Workspace, role: str) -> WorkspaceOut:
    return WorkspaceOut(
        id=workspace.id,
        name=workspace.name,
        role=role,
        created_at=workspace.created_at,
    )


def _user_workspaces(db: Session, user: User) -> list[WorkspaceOut]:
    members = db.scalars(
        select(WorkspaceMember).where(WorkspaceMember.user_id == user.id)
    ).all()
    out: list[WorkspaceOut] = []
    for member in members:
        workspace = db.get(Workspace, member.workspace_id)
        if workspace is not None:
            out.append(_workspace_out(workspace, member.role))
    out.sort(key=lambda w: w.created_at)
    return out


@router.get("/context", response_model=ContextOut)
def get_context(
    user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> ContextOut:
    """Contexto de trabajo: workspace actual, marcas, canales y cuentas.

    Es lo que la UI necesita para pintar el selector workspace → canal sin
    hacer cuatro llamadas.
    """
    workspace = ensure_personal_workspace(db, user)
    brands = db.scalars(
        select(Brand).where(Brand.workspace_id == workspace.id).order_by(Brand.created_at)
    ).all()
    channels = db.scalars(
        select(Channel).where(Channel.workspace_id == workspace.id).order_by(Channel.created_at)
    ).all()
    accounts = db.scalars(
        select(LinkedAccount)
        .where(LinkedAccount.user_id == user.id)
        .order_by(LinkedAccount.created_at)
    ).all()
    return ContextOut(
        workspace=_workspace_out(workspace, membership_role(db, workspace.id, user.id) or "owner"),
        workspaces=_user_workspaces(db, user),
        brands=[_brand_out(b) for b in brands],
        channels=[_channel_out(c) for c in channels],
        accounts=[account_out(a) for a in accounts],
    )


# ── workspaces ────────────────────────────────────────────────


@router.get("/workspaces", response_model=list[WorkspaceOut])
def list_workspaces(
    user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> list[WorkspaceOut]:
    ensure_personal_workspace(db, user)
    return _user_workspaces(db, user)


@router.post("/workspaces", response_model=WorkspaceOut, status_code=201)
def create_workspace(
    body: WorkspaceCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> WorkspaceOut:
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="El nombre del workspace no puede estar vacío")
    ensure_personal_workspace(db, user)
    workspace = Workspace(id=uuid.uuid4().hex, name=name)
    db.add(workspace)
    db.add(
        WorkspaceMember(
            workspace_id=workspace.id,
            user_id=user.id,
            role="owner",
        )
    )
    db.commit()
    db.refresh(workspace)
    return _workspace_out(workspace, "owner")


@router.get("/workspaces/{workspace_id}", response_model=WorkspaceOut)
def get_workspace(
    workspace_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> WorkspaceOut:
    workspace = require_workspace(db, user, workspace_id)
    role = membership_role(db, workspace_id, user.id) or "viewer"
    return _workspace_out(workspace, role)


@router.patch("/workspaces/{workspace_id}", response_model=WorkspaceOut)
def update_workspace(
    workspace_id: str,
    body: WorkspaceCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> WorkspaceOut:
    workspace = require_workspace(db, user, workspace_id, "workspace.read")
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="El nombre del workspace no puede estar vacío")
    workspace.name = name
    db.commit()
    db.refresh(workspace)
    role = membership_role(db, workspace_id, user.id) or "viewer"
    return _workspace_out(workspace, role)


@router.post("/workspaces/{workspace_id}/members", response_model=MemberOut, status_code=201)
def add_member(
    workspace_id: str,
    body: MemberCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MemberOut:
    require_workspace(db, user, workspace_id, "members.manage")
    if body.role not in ROLES:
        raise HTTPException(status_code=422, detail=f"Rol inválido: {body.role}")
    if db.get(User, body.user_id) is None:
        raise HTTPException(status_code=404, detail="usuario no encontrado")
    member = db.get(WorkspaceMember, (workspace_id, body.user_id))
    if member is None:
        member = WorkspaceMember(
            workspace_id=workspace_id,
            user_id=body.user_id,
            role=body.role,
        )
        db.add(member)
    else:
        member.role = body.role
    db.commit()
    db.refresh(member)
    return MemberOut(
        user_id=member.user_id,
        role=member.role,
        created_at=member.created_at,
    )


@router.delete(
    "/workspaces/{workspace_id}/members/{member_id}", status_code=204, response_model=None
)
def remove_member(
    workspace_id: str,
    member_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    require_workspace(db, user, workspace_id, "members.manage")
    member = db.get(WorkspaceMember, (workspace_id, member_id))
    if member is None:
        raise HTTPException(status_code=404, detail="miembro no encontrado")
    if member.user_id == user.id:
        raise HTTPException(status_code=422, detail="No podés quitarte a vos mismo del workspace")
    db.delete(member)
    db.commit()


# ── marcas ────────────────────────────────────────────────────


@router.get("/workspaces/{workspace_id}/brands", response_model=list[BrandOut])
def list_brands(
    workspace_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[BrandOut]:
    require_workspace(db, user, workspace_id)
    brands = db.scalars(
        select(Brand).where(Brand.workspace_id == workspace_id).order_by(Brand.created_at)
    ).all()
    return [_brand_out(b) for b in brands]


@router.post("/workspaces/{workspace_id}/brands", response_model=BrandOut, status_code=201)
def create_brand(
    workspace_id: str,
    body: BrandCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> BrandOut:
    require_workspace(db, user, workspace_id, "brands.manage")
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="El nombre de la marca no puede estar vacío")
    brand = Brand(
        id=uuid.uuid4().hex,
        workspace_id=workspace_id,
        name=name,
        slug=slugify(name),
        brand_kit_json=json.dumps(body.brand_kit, ensure_ascii=False) if body.brand_kit else None,
    )
    db.add(brand)
    db.commit()
    db.refresh(brand)
    return _brand_out(brand)


@router.get("/brands/{brand_id}", response_model=BrandOut)
def get_brand(
    brand_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> BrandOut:
    brand = db.get(Brand, brand_id)
    if brand is None:
        raise HTTPException(status_code=404, detail="marca no encontrada")
    require_workspace(db, user, brand.workspace_id)
    return _brand_out(brand)


@router.patch("/brands/{brand_id}", response_model=BrandOut)
def update_brand(
    brand_id: str,
    body: BrandCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> BrandOut:
    brand = db.get(Brand, brand_id)
    if brand is None:
        raise HTTPException(status_code=404, detail="marca no encontrada")
    require_workspace(db, user, brand.workspace_id, "brands.manage")
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="El nombre de la marca no puede estar vacío")
    brand.name = name
    brand.slug = slugify(name)
    if body.brand_kit is not None:
        brand.brand_kit_json = json.dumps(body.brand_kit, ensure_ascii=False)
    db.commit()
    db.refresh(brand)
    return _brand_out(brand)


# ── canales ───────────────────────────────────────────────────


@router.get("/workspaces/{workspace_id}/channels", response_model=list[ChannelOut])
def list_channels(
    workspace_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[ChannelOut]:
    require_workspace(db, user, workspace_id)
    channels = db.scalars(
        select(Channel).where(Channel.workspace_id == workspace_id).order_by(Channel.created_at)
    ).all()
    return [_channel_out(c) for c in channels]


@router.post("/workspaces/{workspace_id}/channels", response_model=ChannelOut, status_code=201)
def create_channel(
    workspace_id: str,
    body: ChannelCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ChannelOut:
    require_workspace(db, user, workspace_id, "brands.manage")
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="El nombre del canal no puede estar vacío")
    if body.brand_id and db.get(Brand, body.brand_id) is None:
        raise HTTPException(status_code=404, detail="marca no encontrada")
    channel = Channel(
        id=uuid.uuid4().hex,
        workspace_id=workspace_id,
        brand_id=body.brand_id,
        name=name,
        slug=slugify(name),
        profile_json=json.dumps(body.profile, ensure_ascii=False) if body.profile else None,
    )
    db.add(channel)
    db.commit()
    db.refresh(channel)
    return _channel_out(channel)


@router.get("/channels/{channel_id}", response_model=ChannelOut)
def get_channel(
    channel_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ChannelOut:
    channel = db.get(Channel, channel_id)
    if channel is None:
        raise HTTPException(status_code=404, detail="canal no encontrado")
    require_workspace(db, user, channel.workspace_id)
    return _channel_out(channel)


@router.patch("/channels/{channel_id}", response_model=ChannelOut)
def update_channel(
    channel_id: str,
    body: ChannelCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ChannelOut:
    channel = db.get(Channel, channel_id)
    if channel is None:
        raise HTTPException(status_code=404, detail="canal no encontrado")
    require_workspace(db, user, channel.workspace_id, "brands.manage")
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="El nombre del canal no puede estar vacío")
    channel.name = name
    channel.slug = slugify(name)
    if body.brand_id is not None:
        if db.get(Brand, body.brand_id) is None:
            raise HTTPException(status_code=404, detail="marca no encontrada")
        channel.brand_id = body.brand_id
    if body.profile is not None:
        channel.profile_json = json.dumps(body.profile, ensure_ascii=False)
    db.commit()
    db.refresh(channel)
    return _channel_out(channel)


# ── cuentas ───────────────────────────────────────────────────


@router.get("/accounts", response_model=list[LinkedAccountOut])
def list_accounts_v1(
    workspace_id: str | None = Query(default=None),
    channel_id: str | None = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[LinkedAccountOut]:
    ensure_personal_workspace(db, user)
    stmt = select(LinkedAccount).where(LinkedAccount.user_id == user.id)
    if workspace_id:
        require_workspace(db, user, workspace_id, "accounts.manage")
        stmt = stmt.where(LinkedAccount.workspace_id == workspace_id)
    if channel_id:
        stmt = stmt.where(LinkedAccount.channel_id == channel_id)
    accounts = db.scalars(stmt.order_by(LinkedAccount.created_at)).all()
    return [account_out(a) for a in accounts]


@router.post("/accounts", response_model=LinkedAccountOut, status_code=201)
def create_account_v1(
    body: LinkedAccountCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> LinkedAccountOut:
    workspace = ensure_personal_workspace(db, user)
    workspace_id = body.workspace_id or workspace.id
    require_workspace(db, user, workspace_id, "accounts.manage")
    if body.brand_id and db.get(Brand, body.brand_id) is None:
        raise HTTPException(status_code=404, detail="marca no encontrada")
    if body.channel_id:
        channel = db.get(Channel, body.channel_id)
        if channel is None or channel.workspace_id != workspace_id:
            raise HTTPException(status_code=404, detail="canal no encontrado")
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
        workspace_id=workspace_id,
        brand_id=body.brand_id,
        channel_id=body.channel_id,
    )
    db.add(account)
    db.commit()
    db.refresh(account)
    return account_out(account)


@router.patch("/accounts/{account_id}", response_model=LinkedAccountOut)
def update_account_v1(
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
    if account.workspace_id:
        require_workspace(db, user, account.workspace_id, "accounts.manage")
    account.platform = body.platform
    account.name = body.name.strip()
    account.handle = body.handle.strip()
    account.token = (body.token or "").strip() or None
    account.client_id = (body.client_id or "").strip() or None
    if body.client_secret:  # vacío = conservar el guardado
        account.client_secret = body.client_secret.strip()
    account.redirect_uri = (body.redirect_uri or "").strip() or None
    if body.workspace_id:
        require_workspace(db, user, body.workspace_id, "accounts.manage")
        account.workspace_id = body.workspace_id
    if body.brand_id is not None:
        if body.brand_id and db.get(Brand, body.brand_id) is None:
            raise HTTPException(status_code=404, detail="marca no encontrada")
        account.brand_id = body.brand_id or None
    if body.channel_id is not None:
        if body.channel_id:
            channel = db.get(Channel, body.channel_id)
            if channel is None:
                raise HTTPException(status_code=404, detail="canal no encontrado")
            account.channel_id = body.channel_id
        else:
            account.channel_id = None
    db.commit()
    db.refresh(account)
    return account_out(account)


@router.delete("/accounts/{account_id}", status_code=204, response_model=None)
def delete_account_v1(
    account_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    account = db.scalar(
        select(LinkedAccount).where(
            LinkedAccount.id == account_id, LinkedAccount.user_id == user.id
        )
    )
    if account is None:
        raise HTTPException(status_code=404, detail="cuenta no encontrada")
    if account.workspace_id:
        require_workspace(db, user, account.workspace_id, "accounts.manage")
    db.delete(account)
    db.commit()
