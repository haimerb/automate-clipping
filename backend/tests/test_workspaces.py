"""Tests del multi-tenant (Fase 0): workspaces, marcas, canales y cuentas."""

from __future__ import annotations

import tempfile

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.users import LinkedAccount
from app.workspaces import Workspace, WorkspaceMember, role_can


@pytest.fixture(scope="module")
def client() -> TestClient:
    return TestClient(create_app(tempfile.mkdtemp(prefix="edgetape-test-ws-")))


@pytest.fixture(scope="module")
def other_client() -> TestClient:
    """Un segundo navegador/usuario, para probar el aislamiento entre tenants."""
    return TestClient(create_app(tempfile.mkdtemp(prefix="edgetape-test-ws2-")))


def _register(client: TestClient, email: str) -> dict[str, str]:
    resp = client.post(
        "/api/auth/register",
        json={"email": email, "password": "secret123", "name": email.split("@")[0]},
    )
    assert resp.status_code in (200, 201), resp.text
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _user_id(client: TestClient, headers: dict) -> str:
    return client.get("/api/auth/me", headers=headers).json()["id"]


def test_registro_crea_workspace_personal(client: TestClient, auth_headers: dict) -> None:
    resp = client.get("/api/v1/context", headers=auth_headers)
    assert resp.status_code == 200, resp.text
    ctx = resp.json()
    assert ctx["workspace"]["role"] == "owner"
    assert ctx["workspace"]["name"].startswith("Personal")
    assert any(w["id"] == ctx["workspace"]["id"] for w in ctx["workspaces"])


def test_crear_workspace_y_asignar_cuenta(client: TestClient, auth_headers: dict) -> None:
    ws = client.post("/api/v1/workspaces", json={"name": "Agencia"}, headers=auth_headers)
    assert ws.status_code == 201, ws.text
    ws_id = ws.json()["id"]

    acc = client.post(
        "/api/v1/accounts",
        json={"platform": "youtube", "name": "Canal agencia", "workspace_id": ws_id},
        headers=auth_headers,
    )
    assert acc.status_code == 201, acc.text
    assert acc.json()["workspace_id"] == ws_id

    listed = client.get(f"/api/v1/accounts?workspace_id={ws_id}", headers=auth_headers)
    assert listed.status_code == 200
    assert [a["id"] for a in listed.json()] == [acc.json()["id"]]

    ch = client.post(
        f"/api/v1/workspaces/{ws_id}/channels",
        json={"name": "Deportes", "profile": {"tone": "directo"}},
        headers=auth_headers,
    )
    assert ch.status_code == 201, ch.text
    channel_id = ch.json()["id"]
    assert ch.json()["profile"] == {"tone": "directo"}

    moved = client.patch(
        f"/api/v1/accounts/{acc.json()['id']}",
        json={
            "platform": "youtube",
            "name": "Canal agencia",
            "channel_id": channel_id,
        },
        headers=auth_headers,
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["channel_id"] == channel_id


def test_otro_usuario_no_ve_el_workspace(
    client: TestClient, other_client: TestClient, auth_headers: dict
) -> None:
    other_headers = _register(other_client, "ajeno@edgetape.dev")
    mine = client.get("/api/v1/workspaces", headers=other_headers)
    assert mine.status_code == 200
    assert mine.json()  # al menos el personal

    ws = client.post("/api/v1/workspaces", json={"name": "Privado"}, headers=other_headers)
    assert ws.status_code == 201
    ws_id = ws.json()["id"]

    # El workspace ajeno no se puede leer ni listar marcas/canales.
    assert client.get(f"/api/v1/workspaces/{ws_id}", headers=auth_headers).status_code == 404
    assert client.get(f"/api/v1/workspaces/{ws_id}/brands", headers=auth_headers).status_code == 404
    assert client.get(f"/api/v1/workspaces/{ws_id}/channels", headers=auth_headers).status_code == 404
    # Y las cuentas del workspace ajeno tampoco aparecen para el otro usuario.
    accounts = client.get(f"/api/v1/accounts?workspace_id={ws_id}", headers=auth_headers)
    assert accounts.status_code == 404, accounts.text


def test_rol_y_permisos_por_capability() -> None:
    assert role_can("owner", "members.manage")
    assert not role_can("admin", "members.manage")
    assert role_can("editor", "content.create")
    assert not role_can("editor", "accounts.manage")
    assert role_can("analyst", "analytics.read")
    assert not role_can("analyst", "content.publish")
    assert role_can("viewer", "workspace.read")
    assert not role_can("viewer", "content.create")


def test_miembro_con_rol_no_puede_gestionar_marcas(
    client: TestClient, other_client: TestClient
) -> None:
    owner_headers = _register(other_client, "owner2@edgetape.dev")
    editor_headers = _register(other_client, "editor@edgetape.dev")
    editor_id = _user_id(other_client, editor_headers)

    ws = other_client.post(
        "/api/v1/workspaces", json={"name": "Equipo"}, headers=owner_headers
    )
    assert ws.status_code == 201
    ws_id = ws.json()["id"]

    added = other_client.post(
        f"/api/v1/workspaces/{ws_id}/members",
        json={"user_id": editor_id, "role": "editor"},
        headers=owner_headers,
    )
    assert added.status_code == 201, added.text

    # El editor puede leer el workspace pero no crear marcas ni gestionar miembros.
    assert other_client.get(f"/api/v1/workspaces/{ws_id}", headers=editor_headers).status_code == 200
    brands = other_client.post(
        f"/api/v1/workspaces/{ws_id}/brands", json={"name": "X"}, headers=editor_headers
    )
    assert brands.status_code == 403, brands.text
    members = other_client.post(
        f"/api/v1/workspaces/{ws_id}/members",
        json={"user_id": editor_id, "role": "owner"},
        headers=editor_headers,
    )
    assert members.status_code == 403, members.text


def test_cuenta_ajena_no_se_puede_tocar(other_client: TestClient) -> None:
    headers = _register(other_client, "intruso@edgetape.dev")
    resp = other_client.get("/api/v1/accounts", headers=headers)
    assert resp.status_code == 200
    assert resp.json() == []


def test_cuentas_existentes_se_asignan_al_workspace_personal(
    client: TestClient, auth_headers: dict
) -> None:
    """Una cuenta creada por el endpoint legacy queda en el workspace personal."""
    resp = client.post(
        "/api/accounts",
        json={"platform": "tiktok", "name": "Legacy"},
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["workspace_id"]

    ctx = client.get("/api/v1/context", headers=auth_headers)
    assert any(a["id"] == resp.json()["id"] for a in ctx.json()["accounts"])


def test_esquema_multi_tenant() -> None:
    """Las columnas y tablas del multi-tenant existen en el modelo."""
    assert "workspace_id" in LinkedAccount.__table__.columns
    assert "brand_id" in LinkedAccount.__table__.columns
    assert "channel_id" in LinkedAccount.__table__.columns
    assert Workspace.__tablename__ == "workspaces"
    assert WorkspaceMember.__tablename__ == "workspace_members"
