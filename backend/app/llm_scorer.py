from __future__ import annotations

import json
import logging
import math
import os
import re
from pathlib import Path
from typing import Callable, Protocol

import httpx

from .providers.llm import OpenAICompatibleProvider, ProviderRegistry, build_registry
from .scorer import TOP_N, _TOKEN_RE, _limits_for, detect_clips

logger = logging.getLogger(__name__)

WINDOW_SEC = 90.0
BATCH_WINDOWS = 12
MAX_WINDOWS = 200
MAX_TEXT = 900

SYSTEM_PROMPT = (
    "Eres el selector de clips de una herramienta de recorte de audio y video. "
    "Dada una ventana de transcripción de una grabación larga, elige los momentos "
    "que funcionarían mejor como clips independientes: pasajes específicos, "
    "emocionales, sorprendentes o instructivos. Nunca elijas conversación trivial, "
    "logística o saludos. Valora cada clip del 0 al 100 según su potencial para "
    "funcionar como clip independiente."
)


class ClipSelector(Protocol):
    name: str

    def select_clips(
        self, segments: list[dict], duration: float, top_n: int = TOP_N,
        platform: str | None = None,
    ) -> list[dict]: ...


class HeuristicSelector:
    name = "heuristic"

    def select_clips(
        self, segments: list[dict], duration: float, top_n: int = TOP_N,
        platform: str | None = None,
    ) -> list[dict]:
        return detect_clips(segments, top_n, platform)


class LLMClipSelector:
    def __init__(self, model: str | None = None, base_url: str | None = None,
                 api_key: str | None = None, client: httpx.Client | None = None) -> None:
        self.model = model or os.environ.get("EDGETAPE_LLM_MODEL") or "gpt-4o-mini"
        self.base_url = (base_url or os.environ.get("EDGETAPE_LLM_BASE_URL")
                         or "https://api.openai.com/v1").rstrip("/")
        self.api_key = api_key if api_key is not None else os.environ.get("EDGETAPE_LLM_API_KEY")
        self._provider = OpenAICompatibleProvider(
            name="openai",
            model=self.model,
            base_url=self.base_url,
            api_key=self.api_key,
            client=client,
        )

    @property
    def name(self) -> str:
        return f"llm-{self.model}"

    def select_clips(
        self, segments: list[dict], duration: float, top_n: int = TOP_N,
        platform: str | None = None,
    ) -> list[dict]:
        windows = _build_windows(segments)
        if not windows:
            return []
        return _select_batched(self._complete, windows, duration, top_n, platform)

    def _complete(self, prompt: str) -> str:
        resp = self._provider.complete(SYSTEM_PROMPT, prompt, temperature=0.2)
        return resp.content


class RegistryClipSelector:
    """Selector de clips vía el registry de providers (NIM → Groq → Ollama...).

    Si el provider activo falla, se prueba el siguiente; si ninguno responde,
    `select_clips_safely` cae al heurístico.
    """

    def __init__(self, registry: ProviderRegistry) -> None:
        self.registry = registry

    @property
    def name(self) -> str:
        return "llm-registry"

    def select_clips(
        self, segments: list[dict], duration: float, top_n: int = TOP_N,
        platform: str | None = None,
    ) -> list[dict]:
        windows = _build_windows(segments)
        if not windows:
            return []
        return _select_batched(self._complete, windows, duration, top_n, platform)

    def _complete(self, prompt: str) -> str:
        resp = self.registry.complete(SYSTEM_PROMPT, prompt, temperature=0.2)
        logger.info("clips seleccionados por %s (%s)", resp.provider, resp.model)
        return resp.content


def select_clips_safely(
    selector: ClipSelector, segments: list[dict], duration: float,
    top_n: int = TOP_N, platform: str | None = None,
) -> list[dict]:
    try:
        return selector.select_clips(segments, duration, top_n, platform)
    except Exception as exc:  # noqa: BLE001
        logger.warning("selector %s failed (%s); using heuristic", selector.name, exc)
        return detect_clips(segments, top_n, platform)


def build_clip_selector(storage_root: Path | str | None = None) -> ClipSelector:
    """Selector con la cadena de providers configurada (heurístico si no hay).

    El orden de preferencia se controla con `EDGETAPE_LLM_PROVIDERS`
    (NIM → Groq → Ollama → OpenAI por defecto).
    """
    registry = build_registry(storage_root)
    if registry.available():
        return RegistryClipSelector(registry)
    return HeuristicSelector()


def _build_windows(segments: list[dict], window_sec: float = WINDOW_SEC) -> list[dict]:
    windows: list[dict] = []
    for seg in segments:
        if not windows or seg["start"] - windows[-1]["start"] >= window_sec:
            windows.append({"start": seg["start"], "end": seg["end"], "segs": []})
        current = windows[-1]
        current["end"] = max(current["end"], seg["end"])
        current["segs"].append(seg)
    return _fit_windows(windows)


def _fit_windows(windows: list[dict], max_windows: int = MAX_WINDOWS) -> list[dict]:
    """Reduce el número de ventanas sin perder cobertura.

    Si hay más ventanas que el máximo, se fusionan de dos en dos (y así
    sucesivamente): la grabación entera sigue cubierta, solo que con ventanas
    más grandes. Es lo que permite clips de toda la duración del material en
    lugar de solo el principio.
    """
    while len(windows) > max_windows:
        merged: list[dict] = []
        for i in range(0, len(windows), 2):
            first = windows[i]
            second = windows[i + 1] if i + 1 < len(windows) else None
            if second is None:
                merged.append(first)
                continue
            merged.append({
                "start": first["start"],
                "end": second["end"],
                "segs": first["segs"] + second["segs"],
            })
        windows = merged
    return windows


def _batch_windows(windows: list[dict], size: int = BATCH_WINDOWS) -> list[list[dict]]:
    """Divide las ventanas en lotes para no mandar un prompt gigante."""
    return [windows[i:i + size] for i in range(0, len(windows), size)]


def _fmt_ts(seconds: float) -> str:
    total = max(0, int(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _fmt_windows(windows: list[dict], offset: int = 0) -> str:
    """Formatea las ventanas con su índice global (`W1`, `W2`...)."""
    lines = []
    for i, w in enumerate(windows, 1):
        index = i + offset
        text = " ".join(s["text"] for s in w["segs"])
        if len(text) > MAX_TEXT:
            text = text[:MAX_TEXT] + "…"
        lines.append(f"W{index} [{_fmt_ts(w['start'])} - {_fmt_ts(w['end'])}]: {text}")
    return "\n".join(lines)


def _build_prompt(windows: list[dict], duration: float, top_n: int,
                  offset: int = 0) -> str:
    first = offset + 1
    last = offset + len(windows)
    return (
        f"Duración de la grabación: {_fmt_ts(duration)}.\n"
        f"Ventanas de transcripción (W{first} a W{last}):\n"
        f"{_fmt_windows(windows, offset)}\n\n"
        f"Elige los {top_n} mejores momentos de ESTE TRAMO para cortar como "
        "clips independientes.\n"
        "Devuelve SOLO un arreglo JSON de objetos, cada uno con los campos:\n"
        '{"window": <número de ventana 1-based>, "title": "<título corto y llamativo>", '
        '"quote": "<cita corta y exacta de esa ventana>", "reason": "<una línea>", '
        '"score": <valoración del 0 al 100>}'
    )


def _select_batched(
    complete: Callable[[str], str],
    windows: list[dict],
    duration: float,
    top_n: int,
    platform: str | None = None,
) -> list[dict]:
    """Selecciona clips por lotes, con numeración global de ventanas.

    Cada lote se resuelve por separado (para que el prompt quepa en el
    contexto de los providers gratuitos) y lleva su numeración global, de
    modo que el índice que devuelve el LLM sea inequívoco. Si un lote falla,
    ese tramo se resuelve con el heurístico y el resto sigue con LLM.
    """
    batches = _batch_windows(windows)
    if not batches:
        return []
    per_batch = max(1, math.ceil(top_n / len(batches)))
    clips: list[dict] = []
    offset = 0
    for index, batch in enumerate(batches):
        try:
            prompt = _build_prompt(batch, duration, per_batch, offset=offset)
            selections = _parse_response(complete(prompt))
            clips.extend(
                _to_clips(selections, batch, per_batch, platform, offset=offset)
            )
        except Exception as exc:  # noqa: BLE001 — un lote no tumba el resto
            logger.warning(
                "lote %d/%d sin respuesta válida del LLM (%s): heurístico para ese tramo",
                index + 1, len(batches), exc,
            )
            segments = [s for w in batch for s in w["segs"]]
            clips.extend(_normalize_scores(detect_clips(segments, per_batch, platform)))
        offset += len(batch)
    return _rank_clips(clips, top_n)


def _normalize_scores(clips: list[dict]) -> list[dict]:
    """Normaliza los scores heurísticos (suma por segmento) a escala 0..1."""
    if not clips:
        return []
    top = max(float(c.get("score") or 0.0) for c in clips)
    if top <= 0:
        return clips
    for clip in clips:
        clip["score"] = round(float(clip.get("score") or 0.0) / top, 3)
    return clips


def _clip_score(value: object) -> float:
    """Score del LLM (0-100) normalizado a 0..1."""
    try:
        score = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.5
    if score > 1.0:
        score = score / 100.0
    return max(0.0, min(1.0, score))


def _rank_clips(clips: list[dict], top_n: int) -> list[dict]:
    """Se quedan los `top_n` mejores clips (por score) ordenados en el tiempo."""
    best: dict[tuple[float, float], dict] = {}
    for clip in clips:
        key = (round(float(clip["start"]), 2), round(float(clip["end"]), 2))
        current = best.get(key)
        if current is None or float(clip.get("score") or 0) > float(current.get("score") or 0):
            best[key] = clip
    ordered = sorted(
        best.values(), key=lambda c: (-float(c.get("score") or 0), c["start"])
    )
    ordered = ordered[:top_n]
    ordered.sort(key=lambda c: c["start"])
    return ordered


def _parse_response(content: str) -> list[dict]:
    match = re.search(r"\[[\s\S]*\]", content)
    if not match:
        raise ValueError("no JSON array found in LLM response")
    data = json.loads(match.group(0))
    if not isinstance(data, list):
        raise ValueError("LLM response is not a JSON array")
    return data


def _best_segment(segs: list[dict], quote: str) -> dict:
    if not quote:
        return segs[0]
    quote_words = set(_TOKEN_RE.findall(quote.lower()))
    if not quote_words:
        return segs[0]

    def overlap(seg: dict) -> int:
        return len(quote_words & set(_TOKEN_RE.findall(seg["text"].lower())))

    return max(segs, key=overlap)


def _to_clips(selections: list[dict], windows: list[dict], top_n: int,
              platform: str | None = None, offset: int = 0) -> list[dict]:
    _, MAX_LEN = _limits_for(platform)
    clips: list[dict] = []
    for sel in selections:
        if not isinstance(sel, dict):
            continue
        idx = sel.get("window")
        if not isinstance(idx, int):
            continue
        local = idx - 1 - offset
        if not (0 <= local < len(windows)):
            continue
        window = windows[local]
        quote = str(sel.get("quote") or "").strip()
        title = str(sel.get("title") or "").strip() or "Momento clave"

        seg = _best_segment(window["segs"], quote)
        start = seg["start"]
        end = min(seg["end"] + 10.0, window["end"])
        for nxt in window["segs"]:
            if nxt["start"] <= seg["end"]:
                continue
            if nxt["start"] >= end:
                break
            end = min(end, max(end, nxt["end"]))
        if end - start < 8.0:
            for nxt in window["segs"]:
                if nxt["start"] > seg["end"] and nxt["end"] <= window["end"]:
                    end = min(end + (nxt["end"] - nxt["start"]), window["end"])
                    if end - start >= 8.0:
                        break
        if end - start < 6.0:
            continue
        end = min(end, start + MAX_LEN)
        script = " ".join(
            s["text"] for s in window["segs"]
            if s["start"] >= start - 0.5 and s["end"] <= end + 0.5
        )
        clips.append({
            "start": round(start, 3),
            "end": round(end, 3),
            "duration": round(end - start, 3),
            "title": title,
            "line": quote or script[:120],
            "script": script,
            "score": _clip_score(sel.get("score")),
        })

    clips.sort(key=lambda c: c["start"])
    merged: list[dict] = []
    for clip in clips:
        if merged and clip["start"] < merged[-1]["end"]:
            previous = merged[-1]
            previous["end"] = min(max(previous["end"], clip["end"]), previous["start"] + MAX_LEN)
            previous["duration"] = round(previous["end"] - previous["start"], 3)
            previous["score"] = max(float(previous.get("score") or 0), float(clip.get("score") or 0))
            continue
        merged.append(clip)
    for c in merged:
        c["end"] = min(c["end"], c["start"] + MAX_LEN)
        c["duration"] = round(c["end"] - c["start"], 3)
    return merged[:top_n]