"""Workspaces, marcas y canales: la capa multi-tenant (Fase 0).

Jerarquía: `Workspace → Brand → Channel`. Cada cuenta vinculada puede quedar
asignada a un workspace (obligatorio para que exista) y, opcionalmente, a una
marca y a un canal.

Las tablas son nuevas: `create_all` las crea solas. Las columnas nuevas de
`linked_accounts` (`workspace_id`, `brand_id`, `channel_id`) sí son nullable y
se agregan con `ALTER TABLE` en `db._MIGRATIONS`.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import String, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from .db import Base
from .users import LinkedAccount, User


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Workspace(Base):
    __tablename__ = "workspaces"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[str] = mapped_column(String(64), default=_now)
    settings_json: Mapped[str | None] = mapped_column(String(4096))


class WorkspaceMember(Base):
    __tablename__ = "workspace_members"

    workspace_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    role: Mapped[str] = mapped_column(String(32), default="owner")
    created_at: Mapped[str] = mapped_column(String(64), default=_now)


class Brand(Base):
    __tablename__ = "brands"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(120))
    slug: Mapped[str] = mapped_column(String(120), index=True)
    brand_kit_json: Mapped[str | None] = mapped_column(String(8192))
    created_at: Mapped[str] = mapped_column(String(64), default=_now)


class Channel(Base):
    __tablename__ = "channels"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(36), index=True)
    brand_id: Mapped[str | None] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(120))
    slug: Mapped[str] = mapped_column(String(120), index=True)
    profile_json: Mapped[str | None] = mapped_column(String(8192))
    created_at: Mapped[str] = mapped_column(String(64), default=_now)


ROLES = ("owner", "admin", "editor", "analyst", "viewer")

CAPABILITIES: dict[str, set[str]] = {
    "owner": {
        "workspace.read",
        "content.create",
        "content.publish",
        "accounts.manage",
        "brands.manage",
        "analytics.read",
        "agents.run",
        "workflows.manage",
        "members.manage",
    },
    "admin": {
        "workspace.read",
        "content.create",
        "content.publish",
        "accounts.manage",
        "brands.manage",
        "analytics.read",
        "agents.run",
        "workflows.manage",
    },
    "editor": {
        "workspace.read",
        "content.create",
        "content.publish",
        "analytics.read",
        "agents.run",
    },
    "analyst": {"workspace.read", "analytics.read"},
    "viewer": {"workspace.read"},
}


def role_can(role: str, capability: str) -> bool:
    return capability in CAPABILITIES.get(role, set())


def membership_role(db: Session, workspace_id: str, user_id: str) -> str | None:
    """Rol del usuario en el workspace, o None si no es miembro."""
    member = db.get(WorkspaceMember, (workspace_id, user_id))
    return member.role if member else None


def ensure_personal_workspace(db: Session, user: User) -> Workspace:
    """Workspace personal del usuario (idempotente).

    Todo usuario tiene al menos un workspace: es el que recibe sus cuentas
    vinculadas por defecto. Se crea la primera vez que se necesita (registro,
    login, o primera lectura de la API v1) para no tener que migrar usuarios
    existentes con SQL.
    """
    member = db.scalars(
        select(WorkspaceMember).where(WorkspaceMember.user_id == user.id)
    ).first()
    if member is not None:
        workspace = db.get(Workspace, member.workspace_id)
        if workspace is not None:
            _assign_orphan_accounts(db, user, workspace)
            return workspace
    workspace = Workspace(id=uuid.uuid4().hex, name=f"Personal — {user.name or user.email}")
    db.add(workspace)
    db.add(
        WorkspaceMember(
            workspace_id=workspace.id,
            user_id=user.id,
            role="owner",
            created_at=_now(),
        )
    )
    db.commit()
    db.refresh(workspace)
    _assign_orphan_accounts(db, user, workspace)
    return workspace


def _assign_orphan_accounts(db: Session, user: User, workspace: Workspace) -> None:
    """Las cuentas que existían antes del multi-tenant caen en el personal."""
    orphans = db.scalars(
        select(LinkedAccount).where(
            LinkedAccount.user_id == user.id,
            LinkedAccount.workspace_id.is_(None),
        )
    ).all()
    if not orphans:
        return
    for account in orphans:
        account.workspace_id = workspace.id
    db.commit()


def require_workspace(
    db: Session,
    user: User,
    workspace_id: str,
    capability: str = "workspace.read",
) -> Workspace:
    """Devuelve el workspace si el usuario es miembro con el capability pedido.

    Recursos ajenos devuelven 404 (no 403): es la convención del resto de la
    API para no filtrar la existencia de recursos de otros tenants.
    """
    workspace = db.get(Workspace, workspace_id)
    role = membership_role(db, workspace_id, user.id)
    if workspace is None or role is None:
        raise HTTPException(status_code=404, detail="workspace no encontrado")
    if not role_can(role, capability):
        raise HTTPException(status_code=403, detail="no tenés permiso para esta acción")
    return workspace


def slugify(name: str) -> str:
    base = "".join(c if c.isalnum() else "-" for c in name.strip().lower())
    return "-".join(part for part in base.split("-") if part) or "sin-nombre"
