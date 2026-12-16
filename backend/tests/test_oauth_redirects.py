"""Los `redirect_uri` de OAuth se derivan de la request: la UI los muestra."""
from __future__ import annotations

from fastapi.testclient import TestClient


def test_oauth_redirects_devuelve_los_uri_de_cada_plataforma() -> None:
    from app.main import create_app
    from app.transcriber import MockTranscriber
    import tempfile

    app = create_app(tempfile.mkdtemp(prefix="edgetape-oauth-"), MockTranscriber())
    client = TestClient(app)
    resp = client.get("/api/oauth/redirects")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    base = str(client.base_url).rstrip("/")
    assert data["youtube"] == f"{base}/api/youtube/callback"
    assert data["tiktok"] == f"{base}/api/tiktok/callback"
    assert data["meta"] == f"{base}/api/meta/callback"


def test_oauth_redirects_no_requiere_autenticacion() -> None:
    """La pantalla de vincular cuenta se pinta antes de tener sesión."""
    from app.main import create_app
    from app.transcriber import MockTranscriber
    import tempfile

    app = create_app(tempfile.mkdtemp(prefix="edgetape-oauth-"), MockTranscriber())
    client = TestClient(app)
    assert client.get("/api/oauth/redirects").status_code == 200
