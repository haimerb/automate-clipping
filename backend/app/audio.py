"""Utilidades de audio para cortes limpios.

El export lineal se queda con todo lo que hay entre `start` y `end`,
silencios incluidos: una pausa de 8 segundos en medio del clip es tiempo
muerto que el espectador no perdona. Aquí se encapsula lo necesario para
detectar esos huecos y recortarlos de video y audio a la vez (sin
desincronizar):

1. `detect_silences`: pasa `silencedetect` de ffmpeg sobre el tramo del clip.
2. `keep_ranges`: convierte los silencios en los tramos a conservar.
3. `select_expression`: expresión `select`/`aselect` de ffmpeg que recorta
   exactamente esos tramos.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

FFMPEG = "ffmpeg"

DEFAULT_THRESHOLD_DB = -30.0
DEFAULT_MIN_SILENCE = 1.5

_SILENCE_START_RE = re.compile(r"silence_start:\s*(-?\d+(?:\.\d+)?)")
_SILENCE_END_RE = re.compile(r"silence_end:\s*(-?\d+(?:\.\d+)?)")

# Un tramo más corto que esto no compensa el corte: se descarta.
_MIN_KEEP = 0.05


def parse_silences(text: str) -> list[tuple[float, float]]:
    """Extrae los intervalos silenciosos de la salida de `silencedetect`.

    ffmpeg escribe una línea `silence_start: X` y, cuando termina el hueco,
    una `silence_end: Y | silence_duration: Z`. Los tiempos son los del
    stream filtrado (0 en el punto de corte).
    """
    silences: list[tuple[float, float]] = []
    start: float | None = None
    for line in text.splitlines():
        match = _SILENCE_START_RE.search(line)
        if match:
            start = float(match.group(1))
            continue
        match = _SILENCE_END_RE.search(line)
        if match and start is not None:
            end = float(match.group(1))
            if end > start:
                silences.append((start, end))
            start = None
    return silences


def detect_silences(
    path: str | Path,
    start: float | None = None,
    end: float | None = None,
    threshold_db: float = DEFAULT_THRESHOLD_DB,
    min_duration: float = DEFAULT_MIN_SILENCE,
) -> list[tuple[float, float]]:
    """Silencios del audio de `path`, en tiempos absolutos del archivo.

    Con `-ss` antes de `-i` ffmpeg busca en la entrada y el stream filtrado
    empieza en 0, así que los tiempos que devuelve `silencedetect` son
    relativos al corte: se les suma el offset para volver al tiempo del
    archivo.
    """
    cmd = [FFMPEG, "-hide_banner", "-nostats"]
    offset = 0.0
    if start is not None:
        offset = max(0.0, float(start))
        cmd += ["-ss", f"{offset:.3f}"]
    cmd += ["-i", str(path)]
    if end is not None and start is not None:
        cmd += ["-t", f"{max(0.0, float(end) - offset):.3f}"]
    cmd += ["-af", f"silencedetect=n={threshold_db}dB:d={min_duration}", "-f", "null", "-"]

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.SubprocessError):
        return []
    if result.returncode != 0:
        return []
    return [(s + offset, e + offset) for s, e in parse_silences(result.stderr)]


def keep_ranges(
    start: float, end: float, silences: list[tuple[float, float]]
) -> list[tuple[float, float]]:
    """Tramos de `[start, end]` que quedan tras quitar los silencios.

    Devuelve los tramos con voz, en orden. Si todo el rango es silencio (o
    no hay silencios) devuelve el rango completo.
    """
    if end <= start:
        return []
    cursor = start
    ranges: list[tuple[float, float]] = []
    for silence_start, silence_end in sorted(silences):
        s = max(silence_start, start)
        e = min(silence_end, end)
        if e <= s:
            continue
        if s > cursor:
            ranges.append((cursor, min(s, end)))
        cursor = max(cursor, e)
    if cursor < end:
        ranges.append((cursor, end))
    ranges = [(a, b) for a, b in ranges if b - a > _MIN_KEEP]
    return ranges or [(start, end)]


def select_expression(ranges: list[tuple[float, float]], offset: float = 0.0) -> str:
    """Expresión `select` de ffmpeg que deja solo los tramos indicados.

    Los tiempos se expresan relativos al corte (`offset`), porque con `-ss`
    antes de `-i` el stream filtrado empieza en 0. Las comas van escapadas
    porque el parser de filtros las usa como separador.
    """
    parts = []
    for start, end in ranges:
        a = max(0.0, start - offset)
        b = max(0.0, end - offset)
        parts.append(f"between(t\\,{a:.3f}\\,{b:.3f})")
    return "+".join(parts)


def removed_seconds(start: float, end: float, silences: list[tuple[float, float]]) -> float:
    """Cuánto tiempo de silencio se quitaría del tramo `[start, end]`."""
    total = 0.0
    for silence_start, silence_end in silences:
        s = max(silence_start, start)
        e = min(silence_end, end)
        if e > s:
            total += e - s
    return round(total, 3)
