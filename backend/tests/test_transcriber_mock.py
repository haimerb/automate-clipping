"""El transcript mock debe dejar siempre al menos un clip publicable.

La semilla es `crc32(ruta)` y la ruta del job lleva un uuid: si el primer
bloque de ganchos queda corto, el heurístico no encuentra ningún clip y el job
termina con 0 clips (fallo flaky en CI).
"""
from __future__ import annotations

import tempfile
from pathlib import Path

from app.scorer import HOOK_WORDS, _content_words, detect_clips
from app.transcriber import MockTranscriber


def test_mock_siempre_deja_un_clip() -> None:
    """Da igual la ruta: el guion simulado siempre deja clips publicables."""
    tsc = MockTranscriber()
    duration = 90.0
    with tempfile.TemporaryDirectory() as tmp:
        for i in range(50):
            path = Path(tmp) / f"video-{i}.mp4"
            path.write_bytes(b"x")
            segments = tsc.transcribe(str(path), duration)
            clips = detect_clips(segments, platform="youtube")
            assert clips, f"la ruta {i} dejó el job sin clips"


def test_el_mock_es_determinista() -> None:
    """Dos rutas distintas dan el mismo guion (la semilla no depende del path)."""
    tsc = MockTranscriber()
    a = tsc.transcribe("/tmp/un/video.mp4", 90.0)
    b = tsc.transcribe("/tmp/otro/video-2.mp4", 90.0)
    assert [s["text"] for s in a] == [s["text"] for s in b]


def test_las_frases_de_gancho_llevan_palabra_gancho() -> None:
    """El heurístico solo abre un clip si la frase tiene palabra-gancho."""
    tsc = MockTranscriber()
    segments = tsc.transcribe("/tmp/video.mp4", 90.0)
    ganchos = [s for s in segments if "Clave" in s["text"] or "Secreto" in s["text"]
               or "Error común" in s["text"] or "importante" in s["text"]
               or "Dato" in s["text"]]
    assert ganchos
    for seg in ganchos:
        assert set(_content_words(seg["text"])) & HOOK_WORDS


def test_el_primer_bloque_de_ganchos_dura_al_menos_30s() -> None:
    tsc = MockTranscriber()
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "video.mp4"
        path.write_bytes(b"x")
        segments = tsc.transcribe(str(path), 90.0)
    # el primer bloque son las frases de gancho consecutivas
    bloque = 0.0
    for seg in segments:
        if seg["end"] - bloque > 25.0:
            break
        bloque = seg["end"]
    assert bloque >= 30.0, bloque
