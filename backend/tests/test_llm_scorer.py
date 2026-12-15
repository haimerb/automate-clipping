from __future__ import annotations

import httpx
import pytest

from app.llm_scorer import (
    BATCH_WINDOWS,
    MAX_WINDOWS,
    HeuristicSelector,
    LLMClipSelector,
    RegistryClipSelector,
    _best_segment,
    _build_prompt,
    _build_windows,
    _fit_windows,
    _parse_response,
    _select_batched,
    _to_clips,
    build_clip_selector,
    select_clips_safely,
)


def _seg(start: float, end: float, text: str) -> dict:
    return {"start": start, "end": end, "text": text}


def _samples() -> list[dict]:
    return [
        _seg(0.0, 8.0, "Hablábamos del horario de la semana y de la logística de siempre."),
        _seg(9.0, 18.0, "La conclusión clave es que nuestro primer lanzamiento fracasó por completo y lo reconstruimos."),
        _seg(19.0, 27.0, "Luego pasamos a cómo reaccionó el cliente ante la nueva campaña."),
        _seg(100.0, 110.0, "El mejor consejo que recibimos fue empezar pensando en la audiencia."),
        _seg(112.0, 120.0, "Y después cerramos el programa con las despedidas de siempre."),
    ]


def test_windows_chunk_by_span() -> None:
    windows = _build_windows(_samples())
    assert len(windows) == 2
    assert windows[0]["start"] == 0.0
    assert windows[1]["start"] == 100.0
    assert len(windows[0]["segs"]) == 3
    assert len(windows[1]["segs"]) == 2


def test_prompt_mentions_windows_and_top_n() -> None:
    prompt = _build_prompt(_build_windows(_samples()), 120.0, 3)
    assert "W1 [" in prompt and "W2 [" in prompt
    assert "3 mejores momentos" in prompt
    assert '"window"' in prompt


def test_parse_response_handles_extra_text() -> None:
    content = 'Aquí tienes:\n[{"window": 2, "title": "El lanzamiento fallido", "quote": "empezar pensando en la audiencia", "reason": "específico y emocional"}]\nListo.'
    data = _parse_response(content)
    assert data[0]["window"] == 2


def test_parse_response_raises_without_array() -> None:
    with pytest.raises(ValueError):
        _parse_response("sin json aquí")


def test_best_segment_matches_quote() -> None:
    window = _build_windows(_samples())[0]
    best = _best_segment(window["segs"], "lanzamiento fracasó por completo")
    assert best["start"] == 9.0


def test_to_clips_maps_and_merges() -> None:
    windows = _build_windows(_samples())
    selections = [
        {"window": 2, "title": "Empieza con la audiencia", "quote": "empezar pensando en la audiencia", "reason": ""},
        {"window": 1, "title": "El lanzamiento fallido", "quote": "lanzamiento fracasó por completo", "reason": ""},
    ]
    clips = _to_clips(selections, windows, top_n=5)
    assert len(clips) == 2
    assert clips[0]["start"] < clips[1]["start"]
    for clip in clips:
        assert clip["title"]
        assert clip["line"]
        assert clip["duration"] >= 6.0
        assert clip["script"]


def test_to_clips_ignores_bad_windows() -> None:
    windows = _build_windows(_samples())
    clips = _to_clips([{"window": 99, "title": "x", "quote": "", "reason": ""}], windows, top_n=5)
    assert clips == []


def _mock_llm_client(selections: list[dict]) -> httpx.Client:
    import json

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps(selections)}}],
            },
        )

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_llm_selector_end_to_end() -> None:
    client = _mock_llm_client([
        {"window": 1, "title": "El lanzamiento fallido", "quote": "lanzamiento fracasó por completo", "reason": ""},
    ])
    selector = LLMClipSelector(model="test-model", api_key="k", client=client)
    assert selector.name == "llm-test-model"

    clips = selector.select_clips(_samples(), 120.0, top_n=3)
    assert clips
    assert clips[0]["title"] == "El lanzamiento fallido"
    assert clips[0]["start"] >= 9.0


def test_llm_selector_sends_expected_request() -> None:
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = request.read().decode()
        captured["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json={"choices": [{"message": {"content": "[]"}}]})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    selector = LLMClipSelector(model="m", base_url="https://example.com/v1", api_key="secret", client=client)
    selector.select_clips(_samples(), 120.0, top_n=2)

    assert captured["auth"] == "Bearer secret"
    assert '"model":"m"' in captured["body"]
    assert '"role":"system"' in captured["body"]


def test_select_clips_safely_falls_back_on_error() -> None:
    class Broken:
        name = "broken"

        def select_clips(self, segments, duration, top_n=10):
            raise RuntimeError("LLM down")

    clips = select_clips_safely(Broken(), _samples(), 120.0, top_n=3)
    assert clips  # heuristic fallback produced clips
    assert all(c["start"] < c["end"] for c in clips)


def test_heuristic_selector_matches_detect_clips() -> None:
    sel = HeuristicSelector()
    assert sel.name == "heuristic"
    assert sel.select_clips(_samples(), 120.0)


def test_build_clip_selector_defaults_to_heuristic(monkeypatch) -> None:
    for var in (
        "EDGETAPE_LLM_MODEL",
        "EDGETAPE_LLM_API_KEY",
        "EDGETAPE_LLM_BASE_URL",
        "NVIDIA_API_KEY",
        "EDGETAPE_NIM_API_KEY",
        "EDGETAPE_GROQ_API_KEY",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("EDGETAPE_OLLAMA_PROBE", "0")
    selector = build_clip_selector()
    assert isinstance(selector, HeuristicSelector)


def test_build_clip_selector_uses_llm_when_configured(monkeypatch) -> None:
    monkeypatch.setenv("EDGETAPE_LLM_MODEL", "my-model")
    selector = build_clip_selector()
    assert isinstance(selector, RegistryClipSelector)
    assert selector.registry.providers[0].model == "my-model"


def _long_samples(count: int = 30, step: float = 100.0) -> list[dict]:
    """Segmentos repartidos a lo largo de toda la grabación."""
    return [
        _seg(i * step, i * step + 20.0, f"El error principal del tramo {i} fue de launching")
        for i in range(count)
    ]


def _first_window_of(prompt: str) -> int:
    """Primer índice global de ventana mentioned en el prompt."""
    import re

    match = re.search(r"\(W(\d+) a W\d+\)", prompt)
    assert match, prompt
    return int(match.group(1))


def test_las_ventanas_cubren_toda_la_grabacion() -> None:
    segments = _long_samples(400)
    windows = _build_windows(segments)
    assert len(windows) <= MAX_WINDOWS
    assert windows[0]["start"] == 0.0
    assert windows[-1]["end"] == segments[-1]["end"]
    assert windows[-1]["segs"][-1] is segments[-1]


def test_fit_windows_fusiona_sin_perder_cobertura() -> None:
    segments = _long_samples(30)
    windows = _build_windows(segments)
    fitted = _fit_windows(windows, max_windows=8)
    assert len(fitted) == 8
    assert fitted[0]["start"] == windows[0]["start"]
    assert fitted[-1]["end"] == windows[-1]["end"]


def test_el_prompt_lleva_la_numeracion_global() -> None:
    windows = _build_windows(_long_samples(30))
    prompt = _build_prompt(windows[12:24], 3000.0, 2, offset=12)
    assert "W13 [" in prompt
    assert "W24 [" in prompt
    assert "W12 [" not in prompt
    assert "W25 [" not in prompt


def test_to_clips_interpreta_el_indice_global() -> None:
    windows = _build_windows(_long_samples(30))
    batch = windows[12:24]
    selections = [{
        "window": 13, "title": "Tramo 13", "quote": "error principal del tramo 12",
        "reason": "", "score": 80,
    }]
    clips = _to_clips(selections, batch, top_n=5, offset=12)
    assert len(clips) == 1
    assert clips[0]["start"] == batch[0]["segs"][0]["start"]
    assert clips[0]["score"] == 0.8


def test_select_batched_una_llamada_por_lote() -> None:
    segments = _long_samples(30)
    windows = _build_windows(segments)
    prompts: list[str] = []

    def complete(prompt: str) -> str:
        prompts.append(prompt)
        index = _first_window_of(prompt)
        return (
            f'[{{"window": {index}, "title": "x", "quote": "error principal", '
            '"reason": "", "score": 50}]'
        )

    clips = _select_batched(complete, windows, 3000.0, top_n=3)
    assert len(prompts) == 3  # 30 ventanas en lotes de 12
    assert len(clips) >= 1
    assert all("score" in p for p in prompts)


def test_select_batched_cubre_el_final_de_la_grabacion() -> None:
    segments = _long_samples(30)
    windows = _build_windows(segments)

    def complete(prompt: str) -> str:
        index = _first_window_of(prompt)
        return (
            f'[{{"window": {index}, "title": "x", "quote": "error principal", '
            '"reason": "", "score": 50}]'
        )

    clips = _select_batched(complete, windows, 3000.0, top_n=3)
    # El último lote es el que cubre el final del material.
    assert max(c["start"] for c in clips) > 2000.0


def test_lote_fallido_cae_al_heuristico_sin_tumbar_el_resto() -> None:
    segments = _long_samples(30)
    windows = _build_windows(segments)
    llamadas = {"n": 0}

    def complete(prompt: str) -> str:
        llamadas["n"] += 1
        if llamadas["n"] == 2:
            raise RuntimeError("provider caído")
        index = _first_window_of(prompt)
        return (
            f'[{{"window": {index}, "title": "x", "quote": "error principal", '
            '"reason": "", "score": 90}]'
        )

    clips = _select_batched(complete, windows, 3000.0, top_n=5)
    assert llamadas["n"] == 3
    assert clips
    # El lote fallido aporta clips heurísticos del final de la grabación.
    assert max(c["start"] for c in clips) > 2000.0


def test_el_score_decide_los_clips_finales() -> None:
    segments = _long_samples(30)
    windows = _build_windows(segments)

    def complete(prompt: str) -> str:
        if "W1 a W12" in prompt:
            return '[{"window": 1, "title": "flojo", "quote": "error principal", "reason": "", "score": 10}]'
        return '[{"window": 25, "title": "fuerte", "quote": "error principal del tramo 24", "reason": "", "score": 95}]'

    clips = _select_batched(complete, windows, 3000.0, top_n=1)
    assert len(clips) == 1
    assert clips[0]["title"] == "fuerte"
    assert clips[0]["score"] == 0.95


def test_llm_selector_una_peticion_por_lote() -> None:
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        requests.append(request.read().decode())
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "[]"}}]},
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    selector = LLMClipSelector(model="m", api_key="k", client=client)
    selector.select_clips(_long_samples(30), 3000.0, top_n=3)
    assert len(requests) == 3
    assert BATCH_WINDOWS == 12
