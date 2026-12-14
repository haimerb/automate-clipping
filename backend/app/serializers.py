"""Serializadores compartidos entre los routers y los endpoints legacy."""

from __future__ import annotations

from .models import LinkedAccountOut
from .users import LinkedAccount


def account_out(account: LinkedAccount) -> LinkedAccountOut:
    """Serializa una cuenta vinculada sin exponer el client_secret."""
    return LinkedAccountOut(
        id=account.id,
        platform=account.platform,
        name=account.name,
        handle=account.handle,
        token=account.token,
        client_id=account.client_id,
        has_client_secret=bool(account.client_secret),
        redirect_uri=account.redirect_uri,
        workspace_id=account.workspace_id,
        brand_id=account.brand_id,
        channel_id=account.channel_id,
        created_at=account.created_at,
    )
