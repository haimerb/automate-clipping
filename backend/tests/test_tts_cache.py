"""Caché de locución por hash y voz por canal.

La caché evita volver a sintetizar la misma frase (rerenders, jobs que comparten
guion) y garantiza la misma voz entre renders. La voz por canal permite que
cada plataforma tenga su perfil sin tocar cada job.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from app import ai_generate as aig
from app.tts_cache import CachedAudio, TtsCache, cache_key


def _fake_edge(text: str, voice: str, out: Path, rate: str | None = None) -> None:
    out.write_bytes(b"id3" + text.encode("utf-8")[:64])


def test_cache_key_depende_del_texto_la_voz_y_la_velocidad() -> None:
    base = cache_key("Hola", "es-MX-DaliaNeural", "+0%")
    assert base == cache_key("Hola", "es-MX-DaliaNeural", "+0%")
    assert base != cache_key("Hola otra", "es-MX-DaliaNeural", "+0%")
    assert base != cache_key("Hola", "es-ES-ElviraNeural", "+0%")
    assert base != cache_key("Hola", "es-MX-DaliaNeural", "+10%")


def test_cache_put_y_get_roundtrip(tmp_path: Path) -> None:
    cache = TtsCache(tmp_path)
    source = tmp_path / "voz.mp3"
    source.write_bytes(b"id3audio")

    key = cache_key("Hola", "es-MX-DaliaNeural")
    assert cache.get(key) is None
    cache.put(key, source, "edge", "es-MX-DaliaNeural", "+0%")

    found = cache.get(key)
    assert found is not None
    assert found.provider == "edge"
    assert found.voice == "es-MX-DaliaNeural"
    assert found.path.exists()
    meta = json.loads((tmp_path / "tts_cache" / f"{key}.json").read_text(encoding="utf-8"))
    assert meta["provider"] == "edge"


def test_cache_sin_raiz_no_hace_nada(tmp_path: Path) -> None:
    cache = TtsCache(None)
    assert cache.enabled is False
    assert cache.get("abc") is None
    assert cache.put("abc", tmp_path / "x.mp3", "edge", "v") is None


def test_cache_sweep_borra_las_entradas_viejas(tmp_path: Path) -> None:
    cache = TtsCache(tmp_path)
    source = tmp_path / "voz.mp3"
    source.write_bytes(b"id3audio")
    key = cache_key("Vieja", "v")
    cache.put(key, source, "edge", "v")
    old = time.time() - 60 * 86400
    for path in (tmp_path / "tts_cache").iterdir():
        import os

        os.utime(path, (old, old))

    result = cache.sweep(max_age_days=30)
    assert result["files"] == 2
    assert cache.get(key) is None


def test_build_voiceover_reutiliza_la_cache(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("EDGETAPE_TTS_PROVIDER", "edge")
    calls = {"n": 0}

    async def _edge(text, voice, out, rate=None):
        calls["n"] += 1
        _fake_edge(text, voice, out, rate)

    monkeypatch.setattr(aig, "_edge_tts_save", _edge)
    cache_root = tmp_path / "storage"
    first = tmp_path / "a.mp3"
    second = tmp_path / "b.mp3"

    assert aig.build_voiceover("Hola mundo", "es-MX-DaliaNeural", first, cache_root=cache_root)
    assert aig._LAST_TTS_PROVIDER == "edge"
    assert aig.build_voiceover("Hola mundo", "es-MX-DaliaNeural", second, cache_root=cache_root)
    assert aig._LAST_TTS_PROVIDER == "edge"

    assert calls["n"] == 1  # la segunda vez vino de la caché
    assert second.read_bytes() == first.read_bytes()


def test_cache_con_otra_voz_no_se_reutiliza(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("EDGETAPE_TTS_PROVIDER", "edge")
    calls = {"n": 0}

    async def _edge(text, voice, out, rate=None):
        calls["n"] += 1
        _fake_edge(text, voice, out, rate)

    monkeypatch.setattr(aig, "_edge_tts_save", _edge)
    cache_root = tmp_path / "storage"
    aig.build_voiceover("Hola", "es-MX-DaliaNeural", tmp_path / "a.mp3", cache_root=cache_root)
    aig.build_voiceover("Hola", "es-ES-ElviraNeural", tmp_path / "b.mp3", cache_root=cache_root)
    assert calls["n"] == 2


def test_entrada_gtts_se_invalida_si_edge_esta_disponible(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("EDGETAPE_TTS_PROVIDER", "auto")
    cache = TtsCache(tmp_path)
    key = cache_key("Hola", "es-MX-DaliaNeural")
    source = tmp_path / "voz.mp3"
    source.write_bytes(b"id3gtts")
    cache.put(key, source, "gtts", "es-MX-DaliaNeural")

    monkeypatch.setitem(__import__("sys").modules, "edge_tts", object())
    assert aig._cache_entry_is_stale(cache.get(key), "auto") is True
    assert aig._cache_entry_is_stale(cache.get(key), "gtts") is False


def test_entrada_edge_no_se_invalida(tmp_path: Path) -> None:
    cache = TtsCache(tmp_path)
    key = cache_key("Hola", "es-MX-DaliaNeural")
    source = tmp_path / "voz.mp3"
    source.write_bytes(b"id3edge")
    cache.put(key, source, "edge", "es-MX-DaliaNeural")
    assert aig._cache_entry_is_stale(cache.get(key), "auto") is False


def test_voz_por_canal_desde_el_entorno(monkeypatch) -> None:
    monkeypatch.setenv("EDGETAPE_VOICE_TIKTOK", "es-ES-ElviraNeural")
    monkeypatch.setenv("EDGETAPE_VOICE_DEFAULT", "es-AR-ElenaNeural")
    assert aig._voice_for_platform(None, "tiktok") == "es-ES-ElviraNeural"
    assert aig._voice_for_platform(None, "youtube_shorts") == "es-AR-ElenaNeural"


def test_la_voz_explicita_manda_sobre_el_canal(monkeypatch) -> None:
    monkeypatch.setenv("EDGETAPE_VOICE_TIKTOK", "es-ES-ElviraNeural")
    assert aig._voice_for_platform("es_mx_male", "tiktok") == "es-MX-JorgeNeural"


def test_sin_configuracion_usa_la_voz_por_defecto(monkeypatch) -> None:
    monkeypatch.delenv("EDGETAPE_VOICE_TIKTOK", raising=False)
    monkeypatch.delenv("EDGETAPE_VOICE_DEFAULT", raising=False)
    assert aig._voice_for_platform(None, "tiktok") == aig.DEFAULT_VOICE


@pytest.fixture(autouse=True)
def _sin_cache_global(monkeypatch):
    monkeypatch.delenv("EDGETAPE_STORAGE", raising=False)


def test_el_cli_de_limpieza_barre_la_cache(tmp_path: Path, monkeypatch) -> None:
    import argparse
    import os

    from app import cleanup

    cache_root = tmp_path / "storage"
    cache = TtsCache(cache_root)
    source = tmp_path / "voz.mp3"
    source.write_bytes(b"id3audio")
    key = cache_key("Hola", "v")
    cache.put(key, source, "edge", "v")
    old = time.time() - 60 * 86400
    for path in (cache_root / "tts_cache").iterdir():
        os.utime(path, (old, old))

    ns = argparse.Namespace(
        storage=str(cache_root), days=0.0, keep=0, job=None, cache_days=30.0
    )
    monkeypatch.setattr(cleanup.argparse.ArgumentParser, "parse_args", lambda self: ns)
    assert cleanup.main() == 0
    assert cache.get(key) is None
