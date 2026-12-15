from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import media
from app.brand_kit import BrandKit, kit_for_channel, parse_brand_kit
from app.main import create_app
from app.transcriber import MockTranscriber


# ── el kit ────────────────────────────────────────────────────


def test_parse_brand_kit_normalizes_colors_and_style() -> None:
    kit = parse_brand_kit(
        {
            "primary": "#00ff00",
            "accent": "secondary",
            "text": "#ABC",
            "style": "CLEAN",
            "tagline": "  Mi marca  ",
        }
    )
    assert kit.primary == "#00FF00"
    # alias: si no hay `accent`, se usa `secondary`
    assert kit.accent == "#FFC647"
    assert kit.text == "#ABC"
    assert kit.style == "clean"
    assert kit.tagline == "Mi marca"


def test_parse_brand_kit_falls_back_on_garbage() -> None:
    kit = parse_brand_kit({"primary": "no-es-un-color", "style": "inventado"})
    assert kit.primary == "#1E3A8A"
    assert kit.accent == "#FFC647"
    assert kit.style == "viral"


def test_parse_brand_kit_without_data() -> None:
    kit = parse_brand_kit(None)
    assert kit == BrandKit()


def test_kit_for_channel_without_channel_is_the_default() -> None:
    class _Db:
        def get(self, *_args):  # noqa: ANN001, ANN202
            raise AssertionError("no debería consultar la base sin canal")

    assert kit_for_channel(_Db(), None) == BrandKit()


def test_kit_for_channel_reads_the_brand_of_the_channel() -> None:
    class _Brand:
        brand_kit_json = '{"primary": "#112233", "style": "bold"}'

    class _Channel:
        brand_id = "b1"

    class _Db:
        def get(self, model, ident):  # noqa: ANN001, ANN202
            return _Channel() if ident == "c1" else _Brand()

    kit = kit_for_channel(_Db(), "c1")
    assert kit.primary == "#112233"
    assert kit.style == "bold"


# ── las miniaturas usan el kit ────────────────────────────────


def test_thumbnail_overlay_uses_the_kit_colors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def _fake_run(cmd, **kwargs):
        calls.append(cmd)
        Path(cmd[-1]).write_bytes(b"x")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(media.subprocess, "run", _fake_run)
    kit = BrandKit(primary="#00FF00", accent="#FF00FF", text="#FFFFFF")
    media.extract_thumbnail_with_overlay(
        tmp_path / "in.mp4", 1.0, tmp_path / "out.jpg", "un gancho",
        width=1080, height=1920, kit=kit,
    )
    assert calls, "no se ejecutó ffmpeg"
    vf = " ".join(calls[0])
    assert "#00FF00" in vf
    assert "#FF00FF" in vf


def test_thumbnail_overlay_without_kit_keeps_the_old_colors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def _fake_run(cmd, **kwargs):
        calls.append(cmd)
        Path(cmd[-1]).write_bytes(b"x")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(media.subprocess, "run", _fake_run)
    media.extract_thumbnail_with_overlay(
        tmp_path / "in.mp4", 1.0, tmp_path / "out.jpg", "un gancho",
        width=1080, height=1920,
    )
    vf = " ".join(calls[0])
    assert "#1E3A8A" in vf
    assert "#FFC647" in vf


def test_clean_style_does_not_draw_the_explosion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """El estilo `clean` deja la escena limpia: sin rayos ni partículas."""
    from PIL import Image

    base = Image.new("RGB", (360, 640), (10, 10, 10))
    viral = media._shorts_overlay(base, "HOOK", 0, (360, 640), BrandKit())
    clean = media._shorts_overlay(
        base, "HOOK", 0, (360, 640), BrandKit(style="clean")
    )

    def _painted_top(overlay: "Image.Image") -> int:
        """Pixeles pintados en la mitad superior: donde viven los rayos."""
        alpha = overlay.getchannel("A").crop((0, 0, overlay.width, overlay.height // 2))
        return sum(1 for value in alpha.tobytes() if value > 0)

    assert _painted_top(clean) < _painted_top(viral) / 3


# ── el job guarda el kit del canal ────────────────────────────


def _workspace_id(client: TestClient, headers: dict[str, str]) -> str:
    resp = client.get("/api/v1/context", headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()["workspace"]["id"]


def test_job_stores_the_brand_kit_of_the_channel(
    tmp_path: Path, auth_headers: dict[str, str]
) -> None:
    app = create_app(tmp_path / "storage", MockTranscriber())
    client = TestClient(app)
    workspace_id = _workspace_id(client, auth_headers)

    brand = client.post(
        f"/api/v1/workspaces/{workspace_id}/brands",
        headers=auth_headers,
        json={
            "name": "Marca Verde",
            "brand_kit": {"primary": "#00AA00", "accent": "#FFAA00", "style": "clean"},
        },
    )
    assert brand.status_code in (200, 201), brand.text
    brand_id = brand.json()["id"]

    channel = client.post(
        f"/api/v1/workspaces/{workspace_id}/channels",
        headers=auth_headers,
        json={"name": "Canal Verde", "brand_id": brand_id},
    )
    assert channel.status_code in (200, 201), channel.text
    channel_id = channel.json()["id"]

    resp = client.post(
        "/api/jobs",
        headers=auth_headers,
        data={"channel_id": channel_id},
        files={"file": ("video.mp4", b"fake", "video/mp4")},
    )
    assert resp.status_code == 202, resp.text
    kit = resp.json()["brand_kit"]
    assert kit["primary"] == "#00AA00"
    assert kit["accent"] == "#FFAA00"
    assert kit["style"] == "clean"


def test_job_without_channel_keeps_the_default_kit(
    tmp_path: Path, auth_headers: dict[str, str]
) -> None:
    app = create_app(tmp_path / "storage", MockTranscriber())
    client = TestClient(app)
    resp = client.post(
        "/api/jobs",
        headers=auth_headers,
        files={"file": ("video.mp4", b"fake", "video/mp4")},
    )
    assert resp.status_code == 202, resp.text
    assert resp.json()["brand_kit"]["primary"] == "#1E3A8A"


# ── el avatar de la marca ─────────────────────────────────────


def test_avatar_without_kit_keeps_the_soccer_ball(tmp_path: Path) -> None:
    from PIL import Image

    from app.branding import generate_avatar

    out = generate_avatar(tmp_path / "avatar.png", "FUTBOL VIRAL EDITS")
    img = Image.open(out).convert("RGB")
    # el balón blanco del avatar original está en la mitad inferior central
    cx, cy = img.width // 2, int(img.height * 0.74)
    ball = img.crop((cx - 80, cy - 80, cx + 80, cy + 80))
    assert any(
        px[0] > 230 and px[1] > 230 and px[2] > 230 for px in ball.getdata()
    ), "el avatar original ya no dibuja el balón"


def test_avatar_with_kit_uses_the_brand_colors(tmp_path: Path) -> None:
    from PIL import Image

    from app.branding import generate_avatar

    out = generate_avatar(
        tmp_path / "avatar.png", "Canal Verde",
        kit={"primary": "#00AA00", "accent": "#FFAA00", "style": "clean"},
    )
    img = Image.open(out).convert("RGB")
    # el anillo exterior usa el color de acento
    ring = int(img.width * 0.46)
    px = img.getpixel((img.width // 2 + ring, img.height // 2))
    assert px[0] > 200 and px[1] > 120 and px[2] < 80, px
