"""Cortes sin silencios: detección, rangos y export con huecos eliminados.

El fixture genera un video con un tramo mudo en medio (3 s de tono, 4 s de
silencio, 3 s de tono) para comprobar que el export recorta el hueco y
mantiene audio y video sincronizados.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from app.audio import (
    detect_silences,
    keep_ranges,
    parse_silences,
    removed_seconds,
    select_expression,
)
from app.media import cut_clip, probe_duration

pytestmark = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe required",
)


def test_parse_silences_de_la_salida_de_ffmpeg() -> None:
    log = """
[Parsed_silencedetect_0 @ 0x1] silence_start: 3.999909
[Parsed_silencedetect_0 @ 0x1] silence_end: 7.000113 | silence_duration: 3.000204
[Parsed_silencedetect_0 @ 0x1] silence_start: 12.5
[Parsed_silencedetect_0 @ 0x1] silence_end: 14.0 | silence_duration: 1.5
"""
    silences = parse_silences(log)
    assert silences == [(3.999909, 7.000113), (12.5, 14.0)]


def test_parse_silences_ignora_lineas_sin_pareja() -> None:
    assert parse_silences("silence_start: 2.0\nalgo ruido\n") == []


def test_keep_ranges_quita_el_silencio_interno() -> None:
    ranges = keep_ranges(0.0, 12.0, [(3.0, 7.0)])
    assert ranges == [(0.0, 3.0), (7.0, 12.0)]


def test_keep_ranges_sin_silencios_devuelve_el_tramo_completo() -> None:
    assert keep_ranges(0.0, 12.0, []) == [(0.0, 12.0)]


def test_keep_ranges_ignora_silencios_fuera_del_tramo() -> None:
    ranges = keep_ranges(10.0, 20.0, [(0.0, 5.0), (22.0, 30.0)])
    assert ranges == [(10.0, 20.0)]


def test_select_expression_usa_tiempos_relativos_al_corte() -> None:
    expr = select_expression([(10.0, 13.0), (17.0, 22.0)], offset=10.0)
    assert expr == "between(t\\,0.000\\,3.000)+between(t\\,7.000\\,12.000)"


def test_removed_seconds_suma_el_hueco() -> None:
    assert removed_seconds(0.0, 12.0, [(3.0, 7.0)]) == 4.0
    assert removed_seconds(0.0, 5.0, [(3.0, 7.0)]) == 2.0


@pytest.fixture(scope="module")
def video_con_silencio(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("audio") / "con_silencio.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc2=duration=12:size=320x240:rate=25",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=12",
            "-af", "volume=enable='between(t,3,7)':volume=0",
            "-c:v", "libx264", "-preset", "veryfast",
            "-c:a", "aac", "-shortest",
            str(path),
        ],
        check=True,
    )
    return path


def test_detect_silences_encuentra_el_hueco(video_con_silencio: Path) -> None:
    silences = detect_silences(
        video_con_silencio, 0.0, 12.0, threshold_db=-30.0, min_duration=1.0
    )
    assert silences
    start, end = silences[0]
    assert 2.5 <= start <= 4.5
    assert 6.0 <= end <= 7.5


def test_detect_silences_usa_tiempos_absolutos(video_con_silencio: Path) -> None:
    silences = detect_silences(
        video_con_silencio, 2.0, 12.0, threshold_db=-30.0, min_duration=1.0
    )
    assert silences
    start, _ = silences[0]
    # el hueco real está en 3-7 s del archivo: con offset 2 sigue en ~3
    assert 2.5 <= start <= 4.5


def _ffmpeg_version() -> str:
    result = subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True)
    return result.stdout.splitlines()[0] if result.stdout else "desconocida"


def _audio_probe(path: Path) -> tuple[int, str, str]:
    result = subprocess.run(
        [
            "ffprobe", "-v", "error", "-select_streams", "a:0",
            "-show_entries", "stream=index", "-of", "json", str(path),
        ],
        capture_output=True, text=True,
    )
    return result.returncode, result.stdout, result.stderr


def test_sondeo_de_audio_encuentra_la_pista(video_con_silencio: Path) -> None:
    rc, stdout, stderr = _audio_probe(video_con_silencio)
    assert rc == 0, f"ffprobe rc={rc} stderr={stderr!r} stdout={stdout!r}"
    assert json.loads(stdout).get("streams"), f"sin pistas de audio: {stdout!r}"


def test_export_sin_silencios_quita_el_hueco(video_con_silencio: Path, tmp_path: Path) -> None:
    out = tmp_path / "limpio.mp4"
    cut_clip(
        video_con_silencio, 0.0, 12.0, out, mode="original",
        remove_silence=True, min_silence=1.0,
    )
    duracion = probe_duration(out)
    silences = detect_silences(
        video_con_silencio, 0.0, 12.0, threshold_db=-30.0, min_duration=1.0
    )
    rc, stdout, stderr = _audio_probe(video_con_silencio)
    assert 7.0 <= duracion <= 9.5, (
        f"dur={duracion} silences={silences} probe_rc={rc} probe={stdout!r} "
        f"probe_err={stderr!r} ffmpeg={_ffmpeg_version()}"
    )


def test_export_normal_conserva_el_hueco(video_con_silencio: Path, tmp_path: Path) -> None:
    out = tmp_path / "lineal.mp4"
    cut_clip(video_con_silencio, 0.0, 12.0, out, mode="original")
    duracion = probe_duration(out)
    assert 11.0 <= duracion <= 13.0


def test_export_sin_silencios_mantiene_audio_y_video_sincronizados(
    video_con_silencio: Path, tmp_path: Path
) -> None:
    out = tmp_path / "sincronizado.mp4"
    cut_clip(
        video_con_silencio, 0.0, 12.0, out, mode="original",
        remove_silence=True, min_silence=1.0,
    )
    result = subprocess.run(
        [
            "ffprobe", "-v", "error", "-show_entries", "stream=codec_type,duration",
            "-of", "json", str(out),
        ],
        check=True, capture_output=True, text=True,
    )
    streams = json.loads(result.stdout)["streams"]
    duraciones = {s["codec_type"]: float(s["duration"]) for s in streams if "duration" in s}
    assert "video" in duraciones and "audio" in duraciones
    assert abs(duraciones["video"] - duraciones["audio"]) < 0.5, (
        f"duraciones={duraciones} ffmpeg={_ffmpeg_version()}"
    )


def test_opciones_de_silencio_por_defecto(monkeypatch) -> None:
    from app.processing import _silence_options

    monkeypatch.delenv("EDGETAPE_REMOVE_SILENCE", raising=False)
    monkeypatch.delenv("EDGETAPE_MIN_SILENCE", raising=False)
    monkeypatch.delenv("EDGETAPE_SILENCE_THRESHOLD_DB", raising=False)
    opciones = _silence_options()
    assert opciones["remove_silence"] is True
    assert opciones["min_silence"] == 1.5
    assert opciones["silence_threshold_db"] == -30.0


def test_opciones_de_silencio_se_pueden_desactivar(monkeypatch) -> None:
    from app.processing import _silence_options

    monkeypatch.setenv("EDGETAPE_REMOVE_SILENCE", "0")
    assert _silence_options() == {}


def test_export_clip_pasa_las_opciones_de_silencio(tmp_path, monkeypatch) -> None:
    """El export del pipeline recorta los silencios (salvo que se desactive)."""
    import asyncio

    from app.models import Clip, Job
    from app.processing import export_clip
    from app.storage import JobStore

    store = JobStore(tmp_path)
    store.job_dir("j1").mkdir(parents=True, exist_ok=True)
    store.save_job(
        Job(
            id="j1", filename="src.mp4", status="done", duration=60.0,
            platform="youtube", created_at="2026-01-01T00:00:00",
        )
    )
    store.save_clips(
        "j1",
        [
            Clip(
                id="c1", index=1, start=0.0, end=30.0, duration=30.0,
                title="t", line="l", script="s", score=1.0,
            )
        ],
    )
    llamadas: list[dict] = []

    def _fake_cut(source, start, end, out, mode, caption=None, **kwargs):
        llamadas.append(kwargs)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"\x00" * 1024)

    monkeypatch.setattr("app.processing.cut_clip", _fake_cut)
    monkeypatch.delenv("EDGETAPE_REMOVE_SILENCE", raising=False)
    asyncio.run(export_clip("j1", "c1", store, platform="youtube"))
    assert llamadas and llamadas[-1]["remove_silence"] is True
