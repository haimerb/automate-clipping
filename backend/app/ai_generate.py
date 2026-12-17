from __future__ import annotations

"""Generación procedimental de video con IA como origen: el LLM investiga el tema,
escribe el guion y las queries visuales de cada escena, el TTS (edge-tts → gTTS)
lo narra y ffmpeg monta un video por escenas: tarjeta de título animada, b-roll
real con movimiento (Pexels/Pixabay), imagen del sujeto (Wikimedia), imagen IA sin
watermark (Cloudflare FLUX) o hero shot de video IA (HF ZeroGPU), con Ken Burns,
grade unificado, subtítulos por cláusula y música con ducking — vertical
(Shorts/Reels/TikTok) u horizontal (YouTube video largo).

Degradación en cascada (nunca queda muda ni silenciosa):
- sin TTS → el video sale sin voz (con música si se pidió);
- sin material del sujeto → stock → imagen IA → videogen → Wikimedia por oración
  → hero shots → fondos de marca variados;
- si el render por escenas falla → el render legacy de un solo fondo;
- cada degradación se registra en `warnings` y viaja al job (no falla en silencio).

El guion NO tiene degradación: sin LLM el job falla con `ScriptGenerationError`.
Un guion de respaldo determinístico era peor que un error — repetía el prompt
hasta 36 veces y llenaba el video de tarjetas de marca sin contenido útil.
"""

import asyncio
import json
import logging
import math
import os
import random
import re
import shutil
import subprocess
import time
from pathlib import Path

import httpx

from . import llm_config
from . import materials
from . import storyboard
from . import videogen
from .media import FFMPEG, FFPROBE, _emoji_strip, _find_font, probe_duration
from .narration import build_narration
from .providers import images as ai_images
from .providers import video as ai_video
from .scorer import _content_words
from .tts_cache import TtsCache, cache_key

logger = logging.getLogger(__name__)

# Duraciones aceptadas por /api/generate. Los verticales mantienen sus límites reales
# de publicación (lea scorer.FORMAT_LIMITS: shorts/tiktok ≤60, reels ≤90); YouTube
# (video largo) ofrece de 6 a 15 minutos.
GENERATE_DURATIONS = [15, 30, 60, 90, 120, 180, 360, 420, 480, 540, 600, 660, 720, 780, 840, 900]

# Piso del formato largo de YouTube (no se ofrecen longs de menos de 6 minutos).
YOUTUBE_MIN_LONG = 360.0

DEFAULT_VOICE = "es-MX-DaliaNeural"

# ~2.2 palabras/segundo en español hablado real (medido con edge-tts). El 2.6
# anterior sobrestimaba el habla: un video de 15s salía de 18s porque el TTS
# nunca se ajustaba a la duración pedida.
WORD_RATE = 2.2

# Palabras por escena. Medido contra gpt-oss-20b: se le piden 25 y escribe
# ~13, así que pedir 25 dejaba los formatos largos mudos a mitad (467 palabras
# para 360s). 14 equilibra las dos cosas: ~6s de plano por escena (ritmo normal
# en narrado largo) y un guion que sí llena la duración pedida.
WORDS_PER_SCENE = 14

# Escenas por llamada al LLM en formatos largos. Un solo request por los ~2000
# palabras de un video de 15 min no cabe en el presupuesto de tokens de Groq
# (gpt-oss se come el presupuesto en razonamiento y devuelve content vacío).
SCRIPT_BLOCK_SCENES = 8

# Techo de búsqueda de b-roll por escena del cuerpo, medido en un render real
# de 6 min: ~6s por escena entre la búsqueda (Pexels + Pixabay) y la descarga.
_BROLL_SECONDS_PER_SCENE = 6.0

# Una escena (oración + imagen) cada ~6-10s de video. El tope de 90 existe para
# que el render y la búsqueda de b-roll sigan siendo manejables en 15 minutos
# (88 búsquedas de stock en el peor caso) sin dejar planos de 15s.
SCENES_MIN = 4
SCENES_MAX = 90
SCENES_MAX_SENTENCES = 90

# La tarjeta de título y la end card no se comen el video: capped a 3s cada una.
CARD_SECONDS_MAX = 3.0
CARD_SECONDS_MIN = 1.5
CARD_DURATION_SHARE = 0.06

_EDGE = "#1E3A8A"
_MARK = "#FFC647"

# Estilos → paleta (fondo superior, fondo inferior, acento amarillo marcador)
_STYLE_PALETTES: dict[str, tuple[str, str, str]] = {
    "professional": (_EDGE, "#0B1026", _MARK),
    "cinematic": ("#0F1B3D", "#04060F", "#E8B33D"),
    "casual": ("#2E4B7C", "#131F38", "#FFB020"),
    "energetic": (_EDGE, "#5A1E38", _MARK),
}

_SCRIPT_SYSTEM = (
    "Eres un guionista experto en videos virales para YouTube (long y Shorts), "
    "TikTok, Facebook e Instagram Reels. Escribes guiones narrados en español "
    "directos al grano, con un gancho fuerte al inicio y frases cortas pensadas "
    "para locución. NUNCA uses inglés ni emojis en el guion. "
    "REGLA CRÍTICA: el guion debe caber en la duración pedida "
    "(≈2.2 palabras por segundo). "
    "Divide el guion en oraciones separadas por punto; cada oración será una "
    "escena del video con UN SOLO b-roll, así que una idea por oración, frases "
    "breves, autónomas y fáciles de acompañar con una imagen. "
    "Para cada oración produce además una 'query' visual en INGLÉS de 2 a 5 "
    "palabras (sustantivos concretos y filmables, sin texto) para buscar b-roll "
    "que ilustre esa escena. ANCLA la query al tema: incluye el sujeto visual "
    "del contexto (ej. 'boca juniors stadium', 'la bombonera crowd') o un "
    "término específico del tema; evita queries genéricas como 'people', "
    "'city' o 'success'. Puedes nombrar entidades reales (personas, clubes, "
    "lugares). "
    "Respondes SOLO con JSON válido, sin texto adicional."
)

_VOICE_MAP = {
    "es_mx_female": "es-MX-DaliaNeural",
    "es_mx_male": "es-MX-JorgeNeural",
    "es_es_female": "es-ES-ElviraNeural",
    "es_es_male": "es-ES-AlvaroNeural",
    "es_ar_female": "es-AR-ElenaNeural",
    "es_ar_male": "es-AR-TomasNeural",
}


def _resolve_voice(voice: str | None) -> str:
    if voice and voice in _VOICE_MAP:
        return _VOICE_MAP[voice]
    if voice and "-" in voice:
        return voice
    return DEFAULT_VOICE


# ── LLM (guion) ─────────────────────────────────────────────


class ScriptGenerationError(RuntimeError):
    """El LLM no entregó un guion utilizable. Falla el job en vez de inventar uno.

    Antes `write_script` caía a un guion determinístico que repetía el prompt
    hasta 36 veces: el job terminaba `done` con 74% de gradientes de marca y
    un b-roll buscado con palabras sin sentido. Ahora el error viaja al job.
    """


# Modelo por defecto cuando solo hay `EDGETAPE_GROQ_API_KEY`. Debe ser un modelo
# vigente: `gemma2-9b-it` fue dado de baja por Groq y devolvía 400.
GROQ_SCRIPT_MODEL = os.environ.get("EDGETAPE_GROQ_MODEL", "openai/gpt-oss-20b")

# Modelos que aceptan `reasoning_effort`. Fuera de esta lista el param puede
# devolver 400, así que se reintenta sin él.
_REASONING_MODELS = ("gpt-oss", "gpt-5", "o1", "o3", "o4", "deepseek-r1", "qwen3")

_DEFAULT_MAX_TOKENS = 4096
# Techo de salida por request. Los límites free de Groq (6K TPM) obligan a
# pedir poco: por eso el guion largo va por bloques y no en un solo request.
_MAX_TOKENS_CEILING = 2048


def _llm_endpoint(storage_root: Path | str | None = None) -> tuple[str, str, dict[str, str]] | None:
    """(url, modelo, headers) del LLM configurado, o None si no hay ninguno.

    Primero manda lo que el usuario guardó desde la app (`<storage>/llm.json`):
    la app de escritorio no lleva `.env`, así que sin eso no hay guion. Si no
    hay nada guardado, se usa el entorno como antes.
    """
    settings = llm_config.load_file(storage_root)
    if settings.configured:
        if settings.provider == "ollama":
            # Ollama habla el dialecto OpenAI en `/v1/chat/completions`.
            base = llm_config.normalize_base_url(settings.ollama_url or settings.base_url)
            return f"{base}/v1/chat/completions", settings.model, {"Content-Type": "application/json"}
        headers = {"Content-Type": "application/json"}
        if settings.api_key:
            headers["Authorization"] = f"Bearer {settings.api_key}"
        base = llm_config.normalize_base_url(settings.base_url)
        return f"{base}/chat/completions", settings.model, headers

    groq_key = os.environ.get("EDGETAPE_GROQ_API_KEY")
    llm_base = os.environ.get("EDGETAPE_LLM_BASE_URL")
    llm_model = os.environ.get("EDGETAPE_LLM_MODEL")
    llm_key = os.environ.get("EDGETAPE_LLM_API_KEY")
    if llm_base and llm_model:
        headers = {"Content-Type": "application/json"}
        if llm_key:
            headers["Authorization"] = f"Bearer {llm_key}"
        return f"{llm_base.rstrip('/')}/chat/completions", llm_model, headers
    if groq_key:
        return (
            "https://api.groq.com/openai/v1/chat/completions",
            GROQ_SCRIPT_MODEL,
            {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {groq_key}",
            },
        )
    return None


def _budget_tokens(max_tokens: int | None) -> int:
    if max_tokens is None or max_tokens <= 0:
        return _DEFAULT_MAX_TOKENS
    return max(512, min(_MAX_TOKENS_CEILING, int(max_tokens)))


def _complete(
    system: str,
    user: str,
    timeout: float = 60.0,
    max_tokens: int | None = None,
    storage_root: Path | str | None = None,
) -> str:
    """Chat OpenAI-compatible reutilizando la config del repo.

    Prioridad al endpoint remoto documentado en AGENTS.md (hoy `gpt-oss-20b` vía
    `EDGETAPE_LLM_BASE_URL` apuntando a Groq) y después a la clave Groq directa.

    Detalles que importan con modelos de razonamiento (gpt-oss):
    - manda `max_completion_tokens` explícito; el default de Groq (2048) lo
      consume íntegro el razonamiento y la respuesta llega con `content=""`.
    - manda `reasoning_effort="low"`; en `high` llegó a gastar 15.626 tokens.
    - trata `content` vacío o `finish_reason != "stop"` como ERROR. Antes
      devolvía `""` y el caller lo tomaba por un guion vacío.
    - un 400 (modelo dado de baja o param no soportado) no se reintenta.
    - 429 sí, con backoff exponencial (límites free: 30 RPM / 6K TPM).

    Levanta `ScriptGenerationError` si no hay credenciales o si el LLM no
    entrega contenido.
    """
    endpoint = _llm_endpoint(storage_root)
    if endpoint is None:
        raise ScriptGenerationError(
            "no hay LLM configurado: define EDGETAPE_LLM_BASE_URL + EDGETAPE_LLM_MODEL "
            "(o EDGETAPE_GROQ_API_KEY) para escribir el guion, o configúralo desde "
            "Cuentas → Modelo de lenguaje en la app"
        )
    url, model, headers = endpoint
    wants_reasoning = any(tag in model.lower() for tag in _REASONING_MODELS)
    payload: dict = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": 0.7,
        "max_completion_tokens": _budget_tokens(max_tokens),
    }
    if wants_reasoning:
        payload["reasoning_effort"] = "low"

    last_error = "respuesta vacía"
    with httpx.Client(timeout=timeout) as client:
        for attempt in range(5):
            resp = client.post(url, json=payload, headers=headers)
            if resp.status_code == 429:
                wait = (3 * (2 ** attempt)) + random.random() * 2
                logger.warning("LLM 429 en guion — retry %d en %.1fs", attempt + 1, wait)
                time.sleep(wait)
                continue
            if resp.status_code in (500, 502, 503, 504):
                # El free tier de NIM se satura (503 Overloaded) y los gateways
                # tiran 502/504: son errores transitorios, no del prompt.
                wait = min(2 * (2 ** attempt), 10) + random.random()
                logger.warning(
                    "LLM %d en guion — retry %d en %.1fs", resp.status_code, attempt + 1, wait
                )
                time.sleep(wait)
                continue
            if resp.status_code == 400 and "reasoning_effort" in payload:
                # endpoint OpenAI-compatible que no conoce el param: sin reintentar
                logger.info("el endpoint no acepta reasoning_effort; reintentando sin él")
                payload.pop("reasoning_effort")
                continue
            if resp.status_code >= 400:
                raise ScriptGenerationError(
                    f"el LLM respondió {resp.status_code}: {resp.text[:200]}"
                )
            data = resp.json()
            choice = (data.get("choices") or [{}])[0]
            content = (choice.get("message") or {}).get("content") or ""
            finish = choice.get("finish_reason")
            if content.strip():
                if finish == "length":
                    logger.warning(
                        "el LLM cortó la respuesta por presupuesto de tokens "
                        "(%d pedidos)", payload["max_completion_tokens"],
                    )
                return content
            last_error = f"finish_reason={finish!r}, content vacío"
            if finish == "length":
                # se agotó el presupuesto pensando: reintenta con el máximo
                if payload["max_completion_tokens"] < _MAX_TOKENS_CEILING:
                    payload["max_completion_tokens"] = _MAX_TOKENS_CEILING
                    last_error = "respuesta vacía por presupuesto de tokens"
                    continue
            break
    raise ScriptGenerationError(f"el LLM no devolvió guion ({last_error})")


def probe_llm(storage_root: Path | str | None = None) -> tuple[bool, str]:
    """Prueba mínima del LLM configurado: (ok, mensaje).

    No escribe guion ni toca el pipeline: es el botón "Probar" de la UI, para
    ver el error real (404 de modelo, 401, URL mal) sin fallar un job.
    """
    endpoint = _llm_endpoint(storage_root)
    if endpoint is None:
        return False, "no hay LLM configurado"
    url, model, headers = endpoint
    payload = {"model": model, "messages": [{"role": "user", "content": "ping"}], "max_tokens": 8}
    try:
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(url, json=payload, headers=headers)
    except Exception as exc:  # noqa: BLE001 — el probe nunca lanza
        return False, f"no se pudo conectar: {exc}"
    if resp.status_code >= 400:
        return False, f"HTTP {resp.status_code}: {resp.text[:200]}"
    return True, f"{model} respondió"


def _scene_count(duration: float) -> int:
    """Una escena cada ~WORDS_PER_SCENE palabras, acotada por el rango estable.

    Antes se dividía la duración entre 40s fijos, lo que para 360s daba 9 escenas
    de ~90 palabras cada una — imposible de ilustrar. Ahora una escena ≈ una
    idea, que es lo que necesita un b-roll.
    """
    words = max(40, int(duration * WORD_RATE))
    return max(SCENES_MIN, min(SCENES_MAX, round(words / WORDS_PER_SCENE)))


def _scene_blocks(nscenes: int) -> list[tuple[int, int]]:
    """Reparte las escenas en bloques de `SCRIPT_BLOCK_SCENES` para el LLM."""
    step = max(1, SCRIPT_BLOCK_SCENES)
    return [(i, min(i + step, nscenes)) for i in range(0, nscenes, step)]


_TOPIC_SYSTEM = (
    "Eres un investigador que prepara un video. Extraes del tema las entidades "
    "reales (personas, clubes, lugares, fechas) y hechos verificables que un "
    "guion no puede inventar. Respondes SOLO con JSON válido."
)

_TOPIC_PROMPT = (
    "Tema del video: {prompt}\n\n"
    "Devuelve un 'fact_sheet' breve y un 'visual_subject' que sirva para buscar "
    "imágenes reales del tema (el nombre propio más específico, o vacío si el "
    "tema es genérico). Incluye solo hechos que conozcas con seguridad; no "
    "inventes fechas ni resultados.\n\n"
    "Responde SOLO con JSON:\n"
    '{{"entities": ["..."], "facts": ["..."], "visual_subject": "..."}}'
)

# Cobertura mínima del tema para no publicar un guion que se va por las ramas.
_TOPIC_MIN_COVERAGE = 0.8


def _topic_min_coverage() -> float:
    try:
        return float(os.environ.get("EDGETAPE_TOPIC_MIN_COVERAGE", str(_TOPIC_MIN_COVERAGE)))
    except ValueError:
        return _TOPIC_MIN_COVERAGE


def _topic_plan(prompt: str, storage_root: Path | str | None = None) -> dict:
    """Entidades/hechos del tema. Si el LLM falla, heurística sin red."""
    if os.environ.get("EDGETAPE_TOPIC_PLAN", "1") == "0":
        return _topic_plan_fallback(prompt)
    try:
        raw = _complete(_TOPIC_SYSTEM, _TOPIC_PROMPT.format(prompt=prompt),
                        timeout=45.0, max_tokens=700, storage_root=storage_root)
        data = _loads_lenient(raw)
        entities = [str(e).strip() for e in (data.get("entities") or []) if str(e).strip()]
        facts = [str(f).strip() for f in (data.get("facts") or []) if str(f).strip()]
        subject = str(data.get("visual_subject") or "").strip()
        return {
            "entities": entities[:8],
            "facts": facts[:8],
            "visual_subject": subject or (entities[0] if entities else ""),
        }
    except Exception as exc:  # noqa: BLE001 — el plan de tema nunca tumba el guion
        logger.info("plan de tema sin LLM (%s); heurística", exc)
        return _topic_plan_fallback(prompt)


def _topic_plan_fallback(prompt: str) -> dict:
    quoted = re.findall(r"[\"“”']([^\"“”']{3,60})[\"“”']", prompt)
    caps = re.findall(r"\b(?:[A-ZÁÉÍÓÚÑ][\wÁÉÍÓÚÑáéíóúñ]+(?:\s+[A-ZÁÉÍÓÚÑ][\wÁÉÍÓÚÑáéíóúñ]+)*)", prompt)
    candidates = [q.strip() for q in quoted] + [c.strip() for c in caps]
    # "El", "La", "Un" al inicio no son entidades.
    candidates = [c for c in dict.fromkeys(candidates) if c.lower() not in {"el", "la", "los", "las", "un", "una"}]
    subject = candidates[0] if candidates else ""
    return {"entities": candidates[:8], "facts": [], "visual_subject": subject}


def _verify_topic(
    prompt: str, script: str, entities: list[str], duration: float | None = None,
    storage_root: Path | str | None = None,
) -> dict:
    """Puntúa cuánto cubre el guion el tema y qué falta. Nunca lanza."""
    if os.environ.get("EDGETAPE_TOPIC_QA", "1") == "0":
        return {"coverage": 1.0, "missing": [], "off_topic": []}
    short = bool(duration and duration <= 60)
    try:
        raw = _complete(
            "Eres un editor exigente. Evalúas si un guion responde al tema.",
            (
                f"Tema: {prompt}\n\nGuion:\n{script}\n\n"
                + (
                    "Este es un video CORTO (<=60s): no exijas cubrir todos los "
                    "hechos históricos; basta con que sea sobre el tema y "
                    "mencione al sujeto principal.\n\n"
                    if short else ""
                )
                + "Devuelve SOLO JSON: "
                '{"coverage": 0.0, "missing": ["..."], "off_topic": ["..."]}'
            ),
            timeout=45.0,
            max_tokens=600,
            storage_root=storage_root,
        )
        data = _loads_lenient(raw)
        coverage = float(data.get("coverage", 0.0))
        coverage = max(0.0, min(1.0, coverage))
        return {
            "coverage": coverage,
            "missing": [str(x) for x in (data.get("missing") or [])][:6],
            "off_topic": [str(x) for x in (data.get("off_topic") or [])][:6],
        }
    except Exception:  # noqa: BLE001
        if not entities:
            return {"coverage": 1.0, "missing": [], "off_topic": []}
        # En formatos cortos no se puede cubrir un fact sheet completo: basta
        # con mencionar el sujeto y un par de entidades clave.
        key = entities[:3] if short else entities
        hits = sum(1 for e in key if e.lower() in script.lower())
        coverage = hits / max(1, len(key))
        if short and hits:
            coverage = max(0.8, coverage)
        return {
            "coverage": coverage,
            "missing": [e for e in entities if e.lower() not in script.lower()][:6],
            "off_topic": [],
        }


_SCRIPT_PROMPT = (
    "Plataforma objetivo: {platform}\n"
    "Duración del video: {duration:.0f} segundos\n"
    "Estilo: {style}\n\n"
    "Tema: {prompt}\n\n"
    "{context}\n\n"
    "Instrucciones:\n"
    "1. Guion narrado en español de ≈{words} palabras, dividido en {nscenes} "
    "oraciones cortas para locución (una oración = una escena).\n"
    "2. Cada oración trata UNA sola idea y debe tener entre {wlo} y {whi} "
    "palabras. Es obligatorio: si te quedas corto, el video se queda mudo.\n"
    "3. Arranca con un gancho que enganche en los primeros 2 segundos.\n"
    "4. Termina con un cierre o call-to-action breve.\n"
    "5. Sin emojis, sin rótulos, solo el texto que se va a narrar.\n"
    "6. Usa los hechos y entidades del contexto cuando existan; no inventes "
    "fechas, resultados ni citas. Si no hay datos, narra el tema sin afirmar "
    "hechos dudosos.\n"
    "7. Devuelve 'queries': exactamente UNA keyword visual EN INGLÉS "
    "(2-5 palabras) por oración, en el MISMO orden y con la misma cantidad de "
    "elementos que oraciones. Ancla la query al sujeto visual del contexto "
    "(ej. 'boca juniors stadium crowd'); no uses queries genéricas.\n"
    "8. Devuelve 'shots': un objeto por oración, en el MISMO orden y con la "
    "misma cantidad que las oraciones, con el plano y el encuadre de la "
    "escena. 'plane' ∈ primer_plano | plano_medio | plano_general | detalle | "
    "b_roll; 'framing' ∈ estatico | pan | zoom_in | zoom_out | tilt | aereo. "
    "Usa primer_plano para la frase con impacto, detalle para datos "
    "concretos, plano_general para dar contexto y b_roll para el material de "
    "apoyo.\n\n"
    "Responde SOLO con JSON:\n"
    '{{"title": "<título efectivo y concreto>", "hook": "<gancho máx 60 caracteres>", '
    '"script": "<oración. Oración. Oración.>", "tags": ["tag1", "tag2"], '
    '"entities": ["..."], "visual_subject": "...", '
    '"queries": ["city skyline", "happy family", "..."], '
    '"shots": [{{"plane": "primer_plano", "framing": "estatico"}}, ...]}}'
)

# Los bloques 2..N sólo llevan escenas: el título, el gancho y los tags ya salen
# del primero. `prev` evita que el modelo repita lo que ya escribió.
_SCRIPT_BLOCK_PROMPT = (
    "Plataforma objetivo: {platform}\n"
    "Estilo: {style}\n"
    "Tema: {prompt}\n\n"
    "{context}\n\n"
    "Continuación del guion: estás escribiendo las escenas {first}-{last} "
    "de {nscenes} (bloque {block} de {nblocks}), en español.\n\n"
    "{prev}\n\n"
    "Instrucciones:\n"
    "1. Escribe EXACTAMENTE {count} oraciones nuevas, de entre {wlo} y {whi} "
    "palabras cada una (una idea por oración). Es obligatorio: si te quedas "
    "corto, el video se queda mudo en el medio.\n"
    "2. No repitas ni reformules lo ya escrito ni lo de los bloques anteriores.\n"
    "3. La última escena del bloque debe dejar el hilo abierto para continuar.\n"
    "4. Sin emojis, sin rótulos. Usa las entidades y hechos del contexto.\n"
    "5. 'queries': exactamente UNA keyword visual EN INGLÉS (2-5 palabras) por "
    "oración, en el MISMO orden y con la misma cantidad de elementos que "
    "oraciones. Ancla cada query al sujeto visual del contexto.\n"
    "6. 'shots': un objeto por oración, en el MISMO orden y con la misma "
    "cantidad que oraciones, con 'plane' (primer_plano | plano_medio | "
    "plano_general | detalle | b_roll) y 'framing' (estatico | pan | zoom_in | "
    "zoom_out | tilt | aereo).\n\n"
    "Responde SOLO con JSON:\n"
    '{{"script": "<oración. Oración.>", "queries": ["city skyline", "..."], '
    '"shots": [{{"plane": "plano_medio", "framing": "estatico"}}, ...]}}'
)

# Reintento cuando el bloque viene corto: sin esto el guion de 6 min salía con
# 467 palabras (212s de narración) y el video se quedaba mudo 148s.
_SHORT_BLOCK_RATIO = 0.65
_SHORT_BLOCK_RETRY = (
    "\n\nAVISO: tu respuesta anterior fue demasiado corta para el slot de tiempo "
    "de este bloque. Necesito ≈{words} palabras en total ({lo}-{hi} palabras "
    "por oración). Vuelve a escribir el bloque completo, sin acortar y sin "
    "resumir."
)


def _escape_inner_quotes(text: str) -> str:
    """Repara los dos errores de formato más comunes del LLM al emitir JSON.

    1. Comillas dobles sueltas dentro de un valor (`"dijo \\"hola\\""`): una
       comilla cierra el valor solo si —ignorando espacios— le sigue `,`, `}`,
       `]` o `:`; en cualquier otro caso es interior y va escapada.
    2. Saltos de línea y tabs crudos dentro del valor, que `json.loads` rechaza
       como caracteres de control.
    """
    out: list[str] = []
    i, n = 0, len(text)
    in_str = False
    while i < n:
        ch = text[i]
        if in_str and ch == "\\":
            out.append(text[i:i + 2])
            i += 2
            continue
        if ch == '"':
            if not in_str:
                in_str = True
                out.append(ch)
                i += 1
                continue
            # la comilla cierra el valor si el siguiente carácter (ignorando
            # espacios) es `,`, `}`, `]` o `:`; si no, es una comilla interior
            rest = text[i + 1:].lstrip()
            if rest and rest[0] in ",}]:":
                in_str = False
                out.append(ch)
            else:
                out.append('\\"')
            i += 1
            continue
        if in_str and ch == "\n":
            out.append("\\n")
            i += 1
            continue
        if in_str and ch == "\t":
            out.append("\\t")
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _loads_lenient(blob: str) -> dict:
    """`json.loads` tolerante a los errores de formato del LLM."""
    try:
        return json.loads(blob)
    except json.JSONDecodeError:
        pass
    repaired = _escape_inner_quotes(blob)
    # reparar trailing commas
    repaired = re.sub(r",\s*([}\]])", r"\1", repaired)
    try:
        return json.loads(repaired)
    except json.JSONDecodeError:
        pass
    # reparar comas perdidas entre campos: } "key":
    repaired2 = re.sub(r'}\s+"', '}, "', repaired)
    # separar campos sin coma: "valor" "clave":
    repaired2 = re.sub(r'"\s+"', '", "', repaired2)
    # separar con ; entre campos
    repaired2 = re.sub(r';\s+"', ', "', repaired2)
    # intentar clave sin dos puntos: "key" "value" (dentro de objeto)
    repaired2 = re.sub(r'"([^"]+)"\s+"([^"]+)"(?=\s*,|\s*})', r'"\1": "\2"', repaired2)
    try:
        return json.loads(repaired2)
    except json.JSONDecodeError:
        pass
    # último recurso: extraer por regex independientes
    out: dict = {}
    m = re.search(r'"script"\s*:\s*"((?:[^"\\]|\\.)*)"', blob, re.DOTALL)
    if m:
        out["script"] = m.group(1).replace('\\"', '"').replace('\\n', '\n').replace('\\t', '\t')
    m = re.search(r'"title"\s*:\s*"((?:[^"\\]|\\.)*)"', blob, re.DOTALL)
    if m:
        out["title"] = m.group(1).replace('\\"', '"')
    m = re.search(r'"hook"\s*:\s*"((?:[^"\\]|\\.)*)"', blob, re.DOTALL)
    if m:
        out["hook"] = m.group(1).replace('\\"', '"')
    tags: list[str] = []
    for mm in re.finditer(r'"tags"\s*:\s*\[(.*?)\]', blob, re.DOTALL):
        inner = mm.group(1)
        for t in re.findall(r'"((?:[^"\\]|\\.)*)"', inner):
            tags.append(t)
    out["tags"] = tags
    queries: list[str] = []
    for mm in re.finditer(r'"queries"\s*:\s*\[(.*?)\]', blob, re.DOTALL):
        inner = mm.group(1)
        for q in re.findall(r'"((?:[^"\\]|\\.)*)"', inner):
            queries.append(q)
    out["queries"] = queries
    if not out.get("script") or len(out.get("script", "")) < 5:
        raise ValueError("no JSON object found in LLM response")
    return out


def _parse_script_json(content: str) -> dict:
    # quitar solo los delimitadores ``` (con su lenguaje); el regex anterior
    # `re.sub(r"```[\s\S]*?```", ...)` se comía el JSON completo
    cleaned = re.sub(r"^[ \t]*```[a-zA-Z0-9_-]*[ \t]*$", "", content, flags=re.MULTILINE).strip()
    match = re.search(r"\{[\s\S]*\}", cleaned)
    if not match:
        raise ValueError("no JSON object found in LLM response")
    data = _loads_lenient(match.group(0))
    if not isinstance(data, dict):
        raise ValueError("LLM response is not a JSON object")
    script = str(data.get("script", "")).strip()
    if len(script) < 10:
        raise ValueError("LLM returned an empty script")
    queries = [
        " ".join(str(q).split())[:60]
        for q in (data.get("queries") or [])
        if str(q).strip()
    ]
    shots = _parse_shots(data.get("shots"))
    return {
        "title": str(data.get("title", ""))[:100],
        "hook": str(data.get("hook", ""))[:70],
        "script": script,
        "tags": [str(t).lower().strip() for t in (data.get("tags") or [])][:15],
        "queries": queries,
        "shots": shots,
        "entities": [str(e).strip() for e in (data.get("entities") or []) if str(e).strip()][:8],
        "visual_subject": str(data.get("visual_subject", "")).strip()[:80],
    }


def _parse_shots(raw: object) -> list[dict]:
    """Normaliza los `shots` del LLM (plano + encuadre por escena).

    El campo es opcional: si el modelo no lo manda, la lista queda vacía y el
    storyboard deriva el plano de la posición de la escena.
    """
    if not isinstance(raw, list):
        return []
    shots: list[dict] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        shots.append(
            {
                "plane": storyboard.normalize_plane(item.get("plane")),
                "framing": storyboard.normalize_framing(item.get("framing")),
                "query": " ".join(str(item.get("query") or "").split())[:60],
            }
        )
    return shots



def _script_sentences(script: str) -> list[str]:
    parts = re.split(r"(?<=[.!?¿¡])\s+|(?<=[.!?¿¡])(?=\"|\')", script)
    # una "escena" de una o dos palabras es un fragmento que ffmpeg muestra 1,2s
    sentences = [
        p.strip() for p in parts
        if p.strip() and _word_count(p.strip()) >= 3
    ]
    return sentences[:SCENES_MAX_SENTENCES]


def _word_count(text: str) -> int:
    return len(str(text).split())


_PLATFORM_NAMES = {
    "youtube_shorts": "YouTube Shorts",
    "youtube": "YouTube (video largo)",
    "tiktok": "TikTok",
    "facebook_reels": "Facebook Reels",
    "instagram_reels": "Instagram Reels",
}


def _block_budget(words: int) -> int:
    """Tokens de salida para un bloque. ~1.6 tokens/palabra en español + margen."""
    return int(words * 1.6) + 256


def _word_range(scene_words: int) -> tuple[int, int]:
    """Rango de palabras por oración que se le pide al LLM."""
    return max(12, int(scene_words * 0.7)), max(20, int(scene_words * 1.3))


def _ask_block(
    prompt: str, style: str, pname: str, nscenes: int, span: tuple[int, int],
    block_index: int, nblocks: int, words: int, total_words: int,
    scene_words: int, prev_sentences: list[str], prev_queries: list[str],
    context: str = "",
    storage_root: Path | str | None = None,
) -> tuple[dict, list[str], list[str], list[dict]]:
    """Pide un bloque de escenas al LLM.

    Devuelve (metadata, oraciones, queries, shots). Los `shots` traen el plano
    y el encuadre de cada escena (el storyboard); si el modelo no los manda,
    la lista viene vacía y el storyboard los deriva.

    Solo el primer bloque trae metadata (título, gancho, tags) y conoce el
    total del guion; los demás escriben su tramo a ciegas con el contexto de las
    últimas oraciones. Cada bloque se pide por separado: un fallo a la escena
    30 de 40 no tira el guion entero.

    Si el bloque vuelve corto (el modelo se queda en ~11 palabras por oración
    cuando se le piden 25) se reintenta una vez con el aviso explícito, porque un
    guion corto deja el video en silencio a partir de la mitad.
    """
    first, last = span
    count = last - first
    wlo, whi = _word_range(scene_words)
    if block_index == 0:
        head = (
            f"Este guion tiene {nscenes} escenas en total. Escribe SOLO las "
            f"primeras {count} ahora (≈{words} palabras); los bloques siguientes "
            f"escribirán el resto.\n\n"
            if nblocks > 1 else ""
        )
        base = head + _SCRIPT_PROMPT.format(
            platform=pname, duration=total_words / WORD_RATE,
            style=style or "professional", prompt=prompt, context=context or "",
            words=words, nscenes=nscenes, wlo=wlo, whi=whi,
        )
    else:
        tail = prev_sentences[-3:] if prev_sentences else []
        prev_context = ("Lo último que escribiste: " + " ".join(tail)) if tail else ""
        if prev_queries:
            prev_context += "\nQueries ya usadas (no las repitas): " + ", ".join(prev_queries[-6:])
        base = _SCRIPT_BLOCK_PROMPT.format(
            platform=pname, style=style or "professional", prompt=prompt,
            context=context or "",
            first=first + 1, last=last, nscenes=nscenes, block=block_index + 1,
            nblocks=nblocks, count=count, wlo=wlo, whi=whi,
            prev=prev_context or "(empiezas el guion)",
        )

    parsed: dict | None = None
    sentences: list[str] = []
    for attempt in range(2):
        user = base if attempt == 0 else base + _SHORT_BLOCK_RETRY.format(
            words=words, lo=wlo, hi=whi,
        )
        try:
            content = _complete(
                _SCRIPT_SYSTEM, user, timeout=90.0, max_tokens=_block_budget(words),
                storage_root=storage_root,
            )
            candidate = _parse_script_json(content)
        except ValueError as exc:
            # JSON malformado: es un fallo de formato, no de contenido. Con un
            # guion de 8 bloques, tirar los 7 buenos por este vale demasiado.
            if attempt == 0:
                logger.warning(
                    "bloque %d/%d con formato inválido (%s); reintentando",
                    block_index + 1, nblocks, exc,
                )
                continue
            raise ScriptGenerationError(
                f"bloque {block_index + 1}/{nblocks} de escenas ilegible: {exc}"
            ) from exc
        got_sentences = _script_sentences(candidate["script"])
        if not got_sentences:
            raise ScriptGenerationError("el bloque de escenas llegó vacío")
        parsed, sentences = candidate, got_sentences
        got = _word_count(candidate["script"])
        if got >= words * _SHORT_BLOCK_RATIO:
            break
        if attempt == 0:
            logger.info(
                "bloque %d/%d corto: %d palabras de ~%d pedidas; reintentando",
                block_index + 1, nblocks, got, words,
            )
        else:
            logger.warning(
                "bloque %d/%d sigue corto tras el reintento: %d de ~%d palabras",
                block_index + 1, nblocks, got, words,
            )

    # Las queries van por posición: si el modelo devuelve menos que oraciones
    # las últimas se quedan sin b-roll, así que se rellenan vacías (la escena
    # cae a la capa siguiente) en vez de desalinear todo el guion.
    queries = [str(q).strip()[:60] for q in (parsed.get("queries") or [])][: len(sentences)]
    queries += [""] * (len(sentences) - len(queries))
    # Los `shots` (plano + encuadre) son opcionales: si faltan, se rellenan con
    # el valor por defecto y la query de su posición.
    shots = [dict(s) for s in (parsed.get("shots") or [])][: len(sentences)]
    for i, shot in enumerate(shots):
        if not shot.get("query"):
            shot["query"] = queries[i]
    shots += [{"plane": "", "framing": "", "query": ""} for _ in range(len(sentences) - len(shots))]
    meta = (
        {"title": parsed.get("title", ""), "hook": parsed.get("hook", ""),
         "tags": parsed.get("tags", []), "entities": parsed.get("entities", []),
         "visual_subject": parsed.get("visual_subject", "")}
        if block_index == 0 else {}
    )
    return meta, sentences, queries, shots


def write_script(
    prompt: str, duration: float, style: str, platform: str,
    _tried_retry: bool = False,
    storage_root: Path | str | None = None,
) -> dict:
    """Guion del LLM para el prompt, por bloques de escenas.

    Un request único no sirve para formatos largos: los ~2000 palabras de un
    video de 15 min superan el presupuesto de Groq, y el modelo de razonamiento
    lo consume en `reasoning` y devuelve `content=""`. Por eso el guion se pide
    en bloques de `SCRIPT_BLOCK_SCENES` y se concatena.

    Antes de escribir, se extraen entidades/hechos del tema (fact sheet) para
    que el guion no invente y las búsquedas visuales puedan usar el nombre real
    del sujeto. Al final se verifica la cobertura del tema; si es muy baja en
    formatos cortos se regenera una vez.

    Sin LLM, o si algún bloque no entrega escenas, levanta
    `ScriptGenerationError` y el job falla: es preferible a un job `done` con
    un guion repetido y 74% de gradientes de marca.
    """
    pname = _PLATFORM_NAMES.get(platform, platform)
    total_words = max(10, int(duration * WORD_RATE))
    nscenes = _scene_count(duration)
    scene_words = max(12, round(total_words / nscenes))
    spans = _scene_blocks(nscenes)
    nblocks = len(spans)

    topic = _topic_plan(prompt, storage_root=storage_root)
    context_lines: list[str] = []
    if topic.get("entities"):
        context_lines.append("Entidades del tema: " + ", ".join(topic["entities"]))
    if topic.get("facts"):
        context_lines.append("Hechos verificados: " + "; ".join(topic["facts"]))
    if topic.get("visual_subject"):
        context_lines.append(f"Sujeto visual principal: {topic['visual_subject']}")
    context = "\n".join(context_lines) or "(sin datos adicionales; no inventes hechos)"

    sentences: list[str] = []
    queries: list[str] = []
    shots_raw: list[dict] = []
    meta: dict = {}
    warnings: list[str] = []
    for i, span in enumerate(spans):
        block_words = scene_words * (span[0 + 1] - span[0])
        try:
            got_meta, got_sentences, got_queries, got_shots = _ask_block(
                prompt, style, pname, nscenes, span, i, nblocks,
                block_words, total_words, scene_words, sentences, queries,
                context=context,
                storage_root=storage_root,
            )
        except ScriptGenerationError as exc:
            # Decisión de diseño: un bloque ilegible NO tira el guion entero.
            # Si ya acumulamos escenas, se sigue con lo bueno y se avisa; solo
            # abortamos si el primer bloque falla (guion = 0 escenas).
            if not sentences:
                raise
            msg = str(exc)
            warnings.append(
                f"bloque {i + 1}/{nblocks} ilegible: {msg}; "
                f"guion truncado en {len(sentences)} escenas"
            )
            logger.warning("bloque %d/%d ilegible; continuando con %d escenas previas",
                           i + 1, nblocks, len(sentences))
            continue
        except Exception as exc:  # noqa: BLE001
            if not sentences:
                raise ScriptGenerationError(
                    f"bloque {i + 1}/{nblocks} de escenas ilegible: {exc}"
                ) from exc
            warnings.append(
                f"bloque {i + 1}/{nblocks} error: {exc}; "
                f"guion truncado en {len(sentences)} escenas"
            )
            logger.warning("bloque %d/%d error (%s); continuando", i + 1, nblocks, exc)
            continue
        if i == 0:
            meta = got_meta
        sentences.extend(got_sentences)
        queries.extend(got_queries)
        shots_raw.extend(got_shots)

    if not sentences:
        raise ScriptGenerationError("el LLM no devolvió ninguna escena")

    script = " ".join(sentences)
    got_words = _word_count(script)
    # `sentences` se trunca a SCENES_MAX_SENTENCES: las queries se recortan al
    # MISMO tamaño, si no la última escena se queda con la query de otra.
    sentences = sentences[:SCENES_MAX_SENTENCES]
    queries = queries[: len(sentences)]
    shots_raw = shots_raw[: len(sentences)]
    entities = list(dict.fromkeys(
        [str(e).strip() for e in (meta.get("entities") or topic.get("entities") or [])
         if str(e).strip()]
    ))[:8]
    visual_subject = (
        str(meta.get("visual_subject") or "").strip()
        or str(topic.get("visual_subject") or "").strip()
        or (entities[0] if entities else "")
    )
    queries = _anchor_queries(queries, visual_subject)
    check = _verify_topic(prompt, script, entities, duration, storage_root=storage_root)
    coverage = float(check.get("coverage", 1.0))
    if coverage < _topic_min_coverage():
        msg = (
            f"cobertura del tema baja ({coverage:.0%})"
            + (f"; falta: {', '.join(check.get('missing') or [])}" if check.get("missing") else "")
        )
        if not _tried_retry and duration <= 180:
            logger.warning("%s; regenerando el guion una vez", msg)
            return write_script(
                prompt, duration, style, platform, _tried_retry=True,
                storage_root=storage_root,
            )
        warnings.append(msg)
        logger.warning("%s; se publica con aviso", msg)

    logger.info(
        "script en %d bloque(s): %d palabras, %d escenas (pedidas %d), "
        "cobertura del tema %.0f%%",
        nblocks, got_words, len(sentences), total_words, coverage * 100,
    )
    shots = []
    for i, sentence in enumerate(sentences):
        shot = shots_raw[i] if i < len(shots_raw) and isinstance(shots_raw[i], dict) else {}
        query = str(shot.get("query") or "").strip() or (
            queries[i] if i < len(queries) else ""
        )
        # Sin `shots` del LLM: la primera escena es el gancho y el resto b-roll.
        fallback_plane = "primer_plano" if i == 0 else "b_roll"
        shots.append(
            {
                "i": i,
                "sentence": sentence,
                "query": query,
                "plane": storyboard.normalize_plane(shot.get("plane"), fallback_plane),
                "framing": storyboard.normalize_framing(shot.get("framing")),
                "shot_type": "hook" if i == 0 else ("cta" if i == len(sentences) - 1 else "b-roll"),
            }
        )
    return {
        "title": (meta.get("title") or "").strip()[:100] or prompt[:100],
        "hook": (meta.get("hook") or "").strip()[:70] or sentences[0][:70],
        "script": script,
        "sentences": sentences,
        "tags": [str(t).lower().strip() for t in (meta.get("tags") or [])][:15],
        "queries": queries,
        "entities": entities,
        "visual_subject": visual_subject,
        "facts": topic.get("facts") or [],
        "topic_coverage": round(coverage, 3),
        "topic_missing": check.get("missing") or [],
        "shots": shots,
        "target_words": total_words,
        "spoken_seconds": got_words / WORD_RATE,
        "warnings": warnings,
    }


# ── TTS (voz) ───────────────────────────────────────────────


def _fit_audio(audio: str, target: float, out: Path) -> str | None:
    """Ajusta la locución a `target` segundos sin cortar palabras.

    Antes el video se estiraba a la duración real del TTS (`max(duration,
    audio_dur)`), así que un video de 15s salía de 18s y el de 360s podía
    perder el final de la narración. Ahora el audio se comprime con
    `atempo` (no altera el pitch) y se recorta al final como último recurso.
    """
    try:
        dur = probe_duration(audio)
    except Exception:  # noqa: BLE001
        return None
    if dur <= 0.5 or target <= 0.5:
        return None
    ratio = dur / target
    if ratio > 1.02:
        # audio más largo que el slot: acelerar (atempo admite 0.5-2.0 por
        # instancia, encadenado para ratios mayores)
        chain = []
        left = ratio
        while left > 2.0 and len(chain) < 4:
            chain.append("atempo=2.0")
            left /= 2.0
        chain.append(f"atempo={min(2.0, left):.4f}")
        af = f"aresample=48000,{','.join(chain)}"
        logger.info("locución %.1fs → %.1fs (acelerada x%.2f)", dur, target, ratio)
    elif ratio < 0.98:
        # audio más corto: rellenar con silencio hasta el final del video
        af = "aresample=48000,apad"
        logger.info("locución %.1fs → %.1fs (rellenada con silencio)", dur, target)
    else:
        return audio
    try:
        cmd = [
            FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
            "-i", audio, "-af", af, "-t", f"{target:.3f}",
            "-c:a", "aac", "-b:a", "128k", "-f", "mp4", str(out),
        ]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        if r.returncode == 0 and out.exists() and out.stat().st_size > 0:
            return str(out)
    except Exception as exc:  # noqa: BLE001
        logger.warning("no se pudo ajustar la locución a %.1fs: %s", target, exc)
    return None


async def _edge_tts_save(text: str, voice: str, out: Path, rate: str | None = None) -> None:
    import edge_tts

    kwargs = {}
    if rate:
        kwargs["rate"] = rate
    communicate = edge_tts.Communicate(text, voice, **kwargs)
    await communicate.save(str(out))


_LAST_TTS_PROVIDER: str | None = None


def _voice_for_platform(voice: str | None, platform: str | None = None) -> str:
    """Voz explícita del job > voz del canal > voz por defecto.

    El perfil por canal permite que un canal corporativo y uno de Shorts
    suenen distinto sin tocar cada job: `EDGETAPE_VOICE_TIKTOK=es-ES-ElviraNeural`
    y `EDGETAPE_VOICE_DEFAULT=es-MX-DaliaNeural`.
    """
    if voice:
        return _resolve_voice(voice)
    if platform:
        # La clave va en mayúsculas: en Linux las variables de entorno
        # distinguen mayúsculas (en Windows no) y el perfil debe funcionar en
        # ambos sistemas.
        env_key = "EDGETAPE_VOICE_" + str(platform).strip().upper().replace("-", "_")
        configured = os.environ.get(env_key, "").strip()
        if configured:
            return _resolve_voice(configured)
    default = os.environ.get("EDGETAPE_VOICE_DEFAULT", "").strip()
    if default:
        return _resolve_voice(default)
    return DEFAULT_VOICE


def build_voiceover(
    text: str,
    voice: str | None,
    out: Path,
    cache_root: Path | str | None = None,
) -> str | None:
    """Edge-TTS con respaldo gTTS; sin voz si ambos fallan o no están instalados.

    `EDGETAPE_TTS_PROVIDER=none` desactiva la síntesis (tests y renders sin voz).
    `EDGETAPE_TTS_RATE` ajusta la velocidad de edge-tts (ej. "+5%", "-5%").

    Con `cache_root` la locución se guarda en la caché por hash del texto: un
    rerender del mismo guion reutiliza el audio ya sintetizado.
    """
    global _LAST_TTS_PROVIDER
    _LAST_TTS_PROVIDER = None
    provider = os.environ.get("EDGETAPE_TTS_PROVIDER", "auto").strip().lower()
    if provider in {"none", "off", "0", "sin"}:
        return None
    target = _resolve_voice(voice)
    rate = os.environ.get("EDGETAPE_TTS_RATE") or None

    cache = TtsCache(cache_root)
    key = cache_key(text, target, rate)
    cached = cache.get(key)
    if cached is not None and not _cache_entry_is_stale(cached, provider):
        try:
            shutil.copyfile(cached.path, out)
            _LAST_TTS_PROVIDER = cached.provider or provider
            logger.info("voz desde caché (%s, %s)", _LAST_TTS_PROVIDER, target)
            return str(out)
        except OSError as exc:
            logger.warning("no se pudo copiar la voz cacheada (%s)", exc)

    if provider not in {"gtts"}:
        edge_error: Exception | None = None
        # edge-tts usa un WebSocket público: un fallo transitorio de red no
        # debe degradar TODA la locución a gTTS (voz robótica).
        for attempt in range(3):
            try:
                asyncio.run(_edge_tts_save(text, target, out, rate=rate))
                if out.exists() and out.stat().st_size > 0:
                    _LAST_TTS_PROVIDER = "edge"
                    cache.put(key, out, "edge", target, rate)
                    logger.info("voz edge-tts OK (%s)", target)
                    return str(out)
                raise RuntimeError("edge-tts devolvió archivo vacío")
            except Exception as exc:  # noqa: BLE001
                edge_error = exc
                if attempt < 2:
                    time.sleep(0.6 * (attempt + 1))
        logger.warning("edge-tts FAILED tras 3 intentos (%s); probando gTTS", edge_error)
    try:
        from gtts import gTTS

        gTTS(text=text, lang="es", slow=False).save(str(out))
        if out.exists() and out.stat().st_size > 0:
            _LAST_TTS_PROVIDER = "gtts"
            cache.put(key, out, "gtts", target, rate)
            logger.info("voz gTTS OK (respaldo robótico)")
            return str(out)
    except Exception as exc:  # noqa: BLE001
        logger.warning("gTTS FAILED (%s); video sin voz", exc)
    return None


def _cache_entry_is_stale(entry, configured_provider: str) -> bool:
    """Una entrada sintetizada con gTTS no debe fijar la voz degradada.

    Si el provider configurado no es gTTS explícito y edge-tts vuelve a estar
    disponible, la entrada se considera caduca y se vuelve a sintetizar.
    """
    if entry.provider != "gtts":
        return False
    if configured_provider == "gtts":
        return False
    try:
        import edge_tts  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


# ── Visuales (Pillow + ffmpeg) ──────────────────────────────


def _size_for(platform: str | None) -> tuple[int, int]:
    if platform == "youtube":
        return 1920, 1080  # horizontal (video largo)
    return 1080, 1920  # vertical (Shorts/TikTok/Reels)


def _load_font(size: int):
    from PIL import ImageFont

    font = _find_font()
    try:
        if font:
            return ImageFont.truetype(font, size)
        return ImageFont.load_default(size=size)
    except Exception:  # noqa: BLE001
        try:
            return ImageFont.load_default(size=size)
        except TypeError:
            return ImageFont.load_default()


def _wrap_measure(draw, text: str, fnt, max_w: int) -> list[str]:
    """Envuelve `text` en líneas que no superen max_w píxeles (por palabras)."""
    words = text.split()
    lines: list[str] = []
    cur = ""
    for w in words:
        cand = (cur + " " + w).strip()
        if draw.textlength(cand, font=fnt) <= max_w or not cur:
            cur = cand
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines or [""]


def _hex_to_rgb(color: str) -> tuple[int, int, int]:
    h = color.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def _lerp(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))  # type: ignore[return-value]


def _paint_gradient(w: int, h: int, style: str):
    """Fondo con gradiente vertical de marca + bandas diagonales translúcidas."""
    from PIL import Image, ImageDraw

    top, bottom, accent = _STYLE_PALETTES.get(style or "professional", _STYLE_PALETTES["professional"])
    c_top, c_bottom = _hex_to_rgb(top), _hex_to_rgb(bottom)

    img = Image.new("RGB", (w, h), c_top)
    draw = ImageDraw.Draw(img)
    for y in range(h):
        draw.line([(0, y), (w, y)], fill=_lerp(c_top, c_bottom, y / max(1, h - 1)))

    band = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    bd = ImageDraw.Draw(band)
    alpha = 26
    bd.polygon(
        [(0, int(h * 0.15)), (int(w * 0.42), 0), (int(w * 0.62), 0), (int(w * 0.20), int(h * 0.15))],
        fill=_hex_to_rgb(accent) + (alpha,),
    )
    bd.polygon(
        [(0, int(h * 0.52)), (int(w * 0.30), int(h * 0.34)), (int(w * 0.46), int(h * 0.34)), (int(w * 0.16), int(h * 0.52))],
        fill=_hex_to_rgb(accent) + (alpha,),
    )
    return Image.alpha_composite(img.convert("RGBA"), band).convert("RGB")


def _render_background(size: tuple[int, int], style: str, title: str, out: Path) -> Path:
    """Tarjeta de título: gradiente de marca 2× + gancho en MAYÚSCULAS."""
    from PIL import Image, ImageDraw

    base_w, base_h = size
    w, h = base_w * 2, base_h * 2
    accent = _STYLE_PALETTES.get(style or "professional", _STYLE_PALETTES["professional"])[2]
    img = _paint_gradient(w, h, style)
    draw = ImageDraw.Draw(img)

    text = _emoji_strip(title).upper()[:80]
    max_w = int(w * 0.86)
    fontsize = int(base_w * 0.16)
    fnt = _load_font(fontsize)
    while fnt.size > int(base_w * 0.08):
        lines = _wrap_measure(draw, text, fnt, max_w)
        if all(draw.textlength(line, font=fnt) <= max_w for line in lines) and len(lines) <= 3:
            break
        fnt = _load_font(fnt.size - 8)
    lines = _wrap_measure(draw, text, fnt, max_w)[:3]
    line_h = int(fnt.size * 1.12)
    total_h = line_h * len(lines)
    x0 = int(w * 0.07)
    y0 = int(h * 0.30) - total_h // 2
    for i, line in enumerate(lines):
        tw = draw.textlength(line, font=fnt)
        # subrayado marcador amarillo debajo del texto
        draw.rectangle(
            [int(x0 + tw + 14), y0 + int(fnt.size * 0.92), int(x0 + tw + 24), y0 + int(fnt.size * 1.04)],
            fill=_hex_to_rgb(accent) + (255,),
        )
        draw.text((x0, y0), line, font=fnt, fill="white",
                  stroke_width=max(2, int(fnt.size * 0.06)), stroke_fill=(0, 0, 0))
        y0 += line_h

    # etiqueta edgetape discreta
    tag_fnt = _load_font(max(14, int(base_w * 0.028)))
    tag = "edgetape · GENERADO CON IA"
    tag_w = draw.textlength(tag, font=tag_fnt)
    draw.text((w - tag_w - int(w * 0.05), h - int(base_h * 0.09)), tag,
              font=tag_fnt, fill=_hex_to_rgb(accent) + (200,))

    img.save(out, "PNG")
    return out


def _render_end_card(size: tuple[int, int], style: str, title: str | None, out: Path) -> Path:
    """Cierre: gradiente de marca con call-to-action y título del video."""
    from PIL import Image, ImageDraw

    base_w, base_h = size
    w, h = base_w * 2, base_h * 2
    accent = _STYLE_PALETTES.get(style or "professional", _STYLE_PALETTES["professional"])[2]
    img = _paint_gradient(w, h, style)
    draw = ImageDraw.Draw(img)

    cta = "SEGUÍ · COMENTÁ · COMPARTÍ"
    max_w = int(w * 0.86)
    fnt_cap = _load_font(int(base_w * 0.085))
    fnt_cta = _load_font(int(base_w * 0.10))
    y = int(h * 0.36)

    if title:
        cap = _emoji_strip(title).upper()[:80]
        lines = _wrap_measure(draw, cap, fnt_cap, max_w)[:3]
        line_h = int(fnt_cap.size * 1.14)
        for line in lines:
            tw = draw.textlength(line, font=fnt_cap)
            draw.rectangle(
                [int(w * 0.07) + tw + 14, y + int(fnt_cap.size * 0.92), int(w * 0.07) + tw + 24, y + int(fnt_cap.size * 1.04)],
                fill=_hex_to_rgb(accent) + (255,),
            )
            draw.text((int(w * 0.07), y), line, font=fnt_cap, fill="white",
                      stroke_width=2, stroke_fill=(0, 0, 0))
            y += line_h
    y += int(base_h * 0.03)
    ctw = draw.textlength(cta, font=fnt_cta)
    draw.text(((w - ctw) / 2, y), cta, font=fnt_cta, fill=_hex_to_rgb(accent) + (255,),
              stroke_width=2, stroke_fill=(10, 12, 24))

    tag_fnt = _load_font(max(14, int(base_w * 0.028)))
    tag = "edgetape"
    tag_w = draw.textlength(tag, font=tag_fnt)
    draw.text((w - tag_w - int(w * 0.05), h - int(base_h * 0.09)), tag,
              font=tag_fnt, fill=_hex_to_rgb(accent) + (200,))

    img.save(out, "PNG")
    return out


def _render_scene_gradient(size: tuple[int, int], style: str, variant: int, out: Path) -> Path:
    """Fondo de marca para escenas sin imagen (pasa las fallas por distintos matices)."""
    from PIL import Image, ImageDraw

    base_w, base_h = size
    w, h = base_w * 2, base_h * 2
    accent = _STYLE_PALETTES.get(style or "professional", _STYLE_PALETTES["professional"])[2]
    img = _paint_gradient(w, h, style)
    band = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    bd = ImageDraw.Draw(band)
    if variant % 2 == 0:
        pts = [(int(w * 0.15), h), (0, int(h * 0.55)), (0, int(h * 0.75)), (int(w * 0.30), h)]
    else:
        pts = [(w, int(h * 0.05)), (int(w * 0.62), 0), (int(w * 0.42), 0), (w, int(h * 0.25))]
    bd.polygon(pts, fill=_hex_to_rgb(accent) + (22,))
    img = Image.alpha_composite(img.convert("RGBA"), band).convert("RGB")
    img.save(out, "PNG")
    return out


def _cover_crop(img, target: tuple[int, int]):
    from PIL import Image

    tw, th = target
    scale = max(tw / img.width, th / img.height)
    nw, nh = round(img.width * scale), round(img.height * scale)
    img = img.resize((nw, nh), Image.LANCZOS)
    x = (nw - tw) // 2
    y = (nh - th) // 2
    return img.crop((x, y, x + tw, y + th))


def _darken(img, alpha: int = 66):
    from PIL import Image

    overlay = Image.new("RGBA", img.size, (4, 8, 20, alpha))
    return Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")


def _prepare_still(
    kind: str, image: Path | None, size: tuple[int, int], style: str,
    info: dict, scene_i: int, tmp: Path,
) -> Path:
    """Imagen quieta 2× (margen para el Ken Burns) de una escena."""
    if kind == "title":
        return _render_background(size, style, info.get("hook") or info.get("title") or "Video generado con IA", tmp / f"still_title{scene_i}.png")
    if kind == "end":
        return _render_end_card(size, style, info.get("title"), tmp / f"still_end{scene_i}.png")
    if image is not None:
        try:
            from PIL import Image

            img = Image.open(image).convert("RGB")
            img = _cover_crop(img, (size[0] * 2, size[1] * 2))
            img = _darken(img, 66)
            p = tmp / f"still_img{scene_i}.jpg"
            img.save(p, "JPEG", quality=88)
            return p
        except Exception:  # noqa: BLE001
            logger.warning("imagen de escena %d ilegible; gradiente de marca", scene_i)
    return _render_scene_gradient(size, style, scene_i, tmp / f"still_grad{scene_i}.png")


# ── Imágenes por escena (Wikimedia Commons) ──────────────────

_WIKIMEDIA_API = "https://commons.wikimedia.org/w/api.php"
_IMAGE_MIMES = {"image/jpeg", "image/png", "image/webp"}
# Wikimedia bloquea agentes genéricos (python-httpx) con 403; exige un UA descriptivo.
_UA = "edgetape-automate-clipping/1.0 (video clipping automation; +https://github.com/haimerb/automate-clipping)"


def _scene_query(text: str, limit: int = 3) -> str:
    words = list(dict.fromkeys(_content_words(text)))
    return " ".join(w[:18] for w in words[:limit])


def _anchor_queries(queries: list[str], subject: str) -> list[str]:
    """Prefija el sujeto visual a las queries genéricas del LLM.

    El LLM tiende a devolver "stadium crowd" o "young footballers" aunque el
    tema sea Boca Juniors. Sin este ancla el stock devuelve fútbol genérico y
    las escenas no se reconocen como del tema. Si la query ya nombra al sujeto
    o una entidad, se deja intacta.
    """
    subject = (subject or "").strip()
    if not subject:
        return list(queries)
    tokens = [
        t for t in re.findall(r"[a-záéíóúñ0-9]{3,}", subject.lower())
        if t not in {"del", "las", "los", "con", "por", "para"}
    ] or [subject.lower()]
    out: list[str] = []
    for raw in queries:
        q = (raw or "").strip()
        if not q:
            out.append(q)
            continue
        low = q.lower()
        if subject.lower() in low or any(t in low for t in tokens):
            out.append(q)
        else:
            out.append(f"{subject} {q}"[:90])
    return out


# Conectores y palabras que delatan una query en español: Pexels y Pixabay
# buscan en inglés, así que "saber hacer especial" no devuelve nada y la escena
# se queda con un gradiente de marca. Mejor un gradiente que un clip que no
# ilustra. No se filtran nombres propios: distinguirlos de un title case legítimo
# ("City Skyline at Night") daba más falsos positivos que aciertos.
_ES_QUERY_MARKERS = frozenset({
    # conectores y verbos
    "que", "para", "como", "porque", "sabes", "puedes", "puede", "quieres",
    "haces", "mira", "entender", "tienes", "nunca", "siempre", "cada",
    "hace", "poder", "quiere", "saber", "decir", "dices", "sirve", "saben",
    "cosas", "gente", "tambien", "asi", "mas", "muy", "entonces", "luego",
    "ahora", "hoy", "aqui", "pasos", "mismo", "momento", "ejemplo", "forma",
    "formas", "manera", "parte", "partes", "vez", "veces", "solo", "mejor",
    "peor", "grande", "pequeno", "anos", "millon", "millones",
    # sustantivos que el LLM escribe en español cuando se le escapa
    "panaderia", "peluqueria", "restaurante", "cafeteria", "supermercado",
    "farmacia", "gimnasio", "escuela", "hospital", "aula", "escritorio",
    "computadora", "celular", "personas", "historia", "ciudad", "pais",
    "videos", "cosas", "mundo", "temas", "tema", "ejemplos",
    # adjetivos
    "hermoso", "hermosa", "bonito", "bonita", "joven", "viejo", "rapido",
    "lento", "feliz", "triste", "calido", "frio", "grande", " pequeno",
})

# Stopwords en inglés: no ilustran nada en un buscador de stock.
_EN_STOPWORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "into", "you",
    "are", "was", "were", "his", "her", "its", "our", "their", "have",
    "has", "had", "not", "but", "can", "will", "your", "they", "them",
    "some", "than", "then", "when", "what", "which", "who", "how", "all",
})


# Gerundio español: la fuga más común cuando el LLM se le escapa el idioma y
# describe en vez de nombrar ("corriendo", "entendiendo"). El inglés
# prácticamente no termina así, así que la morfología cubre lo que una lista
# de palabras nunca alcanza.
_ES_GERUND_SUFFIXES = ("ando", "iendo", "ando,", "iendo,")


def is_usable_query(query: str) -> bool:
    """True si la query del LLM sirve para buscar b-roll en inglés.

    Rechaza stemmed keywords del guion en español: antes se enviaban tal cual a
    Pexels (`q=entender+historia+mirar`) y devolvían material que no ilustraba
    la escena. Tres filtros, de más barato a más caro:
    1. gerundio español (`-ando`/`-iendo`), por morfología;
    2. conectores/nouns en español de la lista;
    3. palabras tool función del inglés sin contenido visual.

    Solo se filtran aquí las queries del LLM; las de respaldo (_scene_query) se
    siguen usando para Wikimedia.
    """
    q = " ".join(str(query or "").split())
    if len(q) < 3:
        return False
    if not q.isascii():
        return False  # acentos o ñ: no es una query en inglés
    raw = [w for w in re.findall(r"[A-Za-z]+", q) if len(w) > 2]
    if not raw:
        return False
    lowered = [w.lower() for w in raw]
    if any(w.endswith(_ES_GERUND_SUFFIXES) for w in lowered):
        return False
    bad = _ES_QUERY_MARKERS | _EN_STOPWORDS
    # Los stopwords solo cuentan si van en minúsculas: en "Sunrise Over The
    # Beach" el "The" es parte de un title case legítimo.
    return not any(
        w in bad and not original[:1].isupper()
        for w, original in zip(lowered, raw)
    )


def _pick_image_info(pages: dict, want_landscape: bool) -> str | None:
    for page in pages.values():
        ii = (page.get("imageinfo") or [None])[0]
        if not ii:
            continue
        if ii.get("mime") not in _IMAGE_MIMES:
            continue
        w = int(ii.get("width") or 0)
        h = int(ii.get("height") or 0)
        if w < 640 or h < 640:
            continue
        if (want_landscape and h > w) or (not want_landscape and w > h):
            continue
        url = ii.get("thumburl") or ii.get("url")
        if url:
            return url
    return None


def _wiki_json(client: httpx.Client, host: str, params: dict, retries: int = 3) -> dict:
    """GET a la API de MediaWiki con reintentos.

    Wikimedia devuelve 403/429 de forma intermitente (WAF/IP de datacenter);
    un solo intento dejaba el video sin imágenes del sujeto y todo caía a stock
    genérico. Se reintenta con backoff antes de darlo por perdido.
    """
    last: Exception | None = None
    for attempt in range(max(1, retries)):
        try:
            resp = client.get(f"https://{host}/w/api.php", params=params)
            if resp.status_code in {403, 429, 500, 502, 503}:
                last = RuntimeError(f"{host} HTTP {resp.status_code}")
            else:
                resp.raise_for_status()
                data = resp.json()
                if isinstance(data, dict):
                    return data
                last = RuntimeError(f"{host} devolvió JSON inválido")
        except Exception as exc:  # noqa: BLE001
            last = exc
        if attempt + 1 < retries:
            time.sleep(0.6 * (attempt + 1))
    if last:
        raise last
    return {}


def _candidate_images(pages: dict, want_landscape: bool) -> list[str]:
    """URLs ordenadas por orientación y tamaño (acepta landscape y portrait).

    Antes se descartaban las imágenes que no coincidían con el aspecto destino;
    para un vertical eso eliminaba casi todo el material real del sujeto (las
    fotos de clubes/estadios suelen ser horizontales). El renderer recorta.
    """
    scored: list[tuple[int, int, int, str]] = []
    for page in (pages or {}).values():
        ii = (page.get("imageinfo") or [None])[0]
        if not ii or ii.get("mime") not in _IMAGE_MIMES:
            continue
        w, h = int(ii.get("width") or 0), int(ii.get("height") or 0)
        if w < 640 or h < 640:
            continue
        url = ii.get("thumburl") or ii.get("url")
        if not url:
            continue
        match = (w >= h) if want_landscape else (h >= w)
        scored.append((0 if match else 1, -min(w, h), -(w * h), url))
    scored.sort()
    return [row[3] for row in scored]


def _fetch_wikimedia_topic_images(
    topic: str, count: int, size: tuple[int, int], tmp: Path,
    client: httpx.Client | None = None, max_total: float = 45.0,
) -> list[Path]:
    """Imágenes reales del SUJETO del video (Commons/Wikipedia), no de la oración.

    Cascada: búsqueda en Commons → imagen principal de Wikipedia (es/en) →
    categorías de Commons. Cualquier fallo de red/WAF se reintenta y, si no hay
    material, el pipeline sigue con stock/IA (nunca rompe el job).
    """
    topic = (topic or "").strip()
    if not topic or count <= 0:
        return []
    if os.environ.get("EDGETAPE_TOPIC_IMAGES", "1") == "0":
        return []
    want_landscape = size[0] >= size[1]
    own = client is None
    out: list[Path] = []
    seen: set[str] = set()
    candidates: list[str] = []
    deadline = time.monotonic() + max_total

    def _add(urls) -> None:
        for url in urls:
            if url and url not in seen:
                seen.add(url)
                candidates.append(url)

    try:
        c = client or httpx.Client(
            timeout=12.0, headers={"User-Agent": _UA, "Accept": "application/json"},
        )
        try:
            # 1) Búsqueda directa en Commons (dos variantes de query).
            for search in (f"{topic} filetype:bitmap", topic):
                if len(candidates) >= count * 2 or time.monotonic() > deadline:
                    break
                try:
                    data = _wiki_json(c, "commons.wikimedia.org", {
                        "action": "query",
                        "generator": "search",
                        "gsrsearch": search,
                        "gsrnamespace": "6",
                        "gsrlimit": "40",
                        "prop": "imageinfo",
                        "iiprop": "url|size|mime",
                        "iiurlwidth": "1600",
                        "format": "json",
                    })
                except Exception as exc:  # noqa: BLE001
                    logger.warning("buscando el sujeto '%s' (%s); otra vía", topic, exc)
                    continue
                _add(_candidate_images(
                    (data.get("query") or {}).get("pages") or {}, want_landscape,
                ))

            # 2) Imagen principal de la página de Wikipedia (es primero).
            for host in ("es.wikipedia.org", "en.wikipedia.org"):
                if len(candidates) >= count or time.monotonic() > deadline:
                    break
                try:
                    data = _wiki_json(c, host, {
                        "action": "query",
                        "titles": topic,
                        "prop": "pageimages",
                        "piprop": "thumbnail|original",
                        "pithumbsize": "1600",
                        "format": "json",
                        "redirects": "1",
                    })
                except Exception:  # noqa: BLE001
                    continue
                for page in ((data.get("query") or {}).get("pages") or {}).values():
                    thumb = (page.get("thumbnail") or {}).get("source")
                    original = (page.get("original") or {}).get("source")
                    _add([u for u in (thumb, original) if u])

            # 3) Categorías de Commons: mucho más material del sujeto.
            if len(candidates) < count and time.monotonic() <= deadline:
                try:
                    data = _wiki_json(c, "commons.wikimedia.org", {
                        "action": "query",
                        "list": "search",
                        "srsearch": topic,
                        "srnamespace": "14",
                        "srlimit": "5",
                        "format": "json",
                    })
                    cats = [
                        x.get("title")
                        for x in ((data.get("query") or {}).get("search") or [])
                        if x.get("title")
                    ]
                    for cat in cats[:5]:
                        if len(candidates) >= count or time.monotonic() > deadline:
                            break
                        try:
                            members = _wiki_json(c, "commons.wikimedia.org", {
                                "action": "query",
                                "list": "categorymembers",
                                "cmtitle": cat,
                                "cmtype": "file",
                                "cmlimit": "30",
                                "format": "json",
                            })
                            titles = [
                                x.get("title")
                                for x in ((members.get("query") or {}).get("categorymembers") or [])
                                if x.get("title")
                            ]
                            if not titles:
                                continue
                            info = _wiki_json(c, "commons.wikimedia.org", {
                                "action": "query",
                                "titles": "|".join(titles[:50]),
                                "prop": "imageinfo",
                                "iiprop": "url|size|mime",
                                "iiurlwidth": "1600",
                                "format": "json",
                            })
                            _add(_candidate_images(
                                (info.get("query") or {}).get("pages") or {},
                                want_landscape,
                            ))
                        except Exception:  # noqa: BLE001
                            continue
                except Exception as exc:  # noqa: BLE001
                    logger.info("categorías de '%s' no disponibles (%s)", topic, exc)

            # Descargar candidatos hasta completar `count`.
            for url in candidates:
                if len(out) >= count or time.monotonic() > deadline:
                    break
                try:
                    image = c.get(url, timeout=20.0)
                except Exception:  # noqa: BLE001
                    continue
                ctype = (image.headers.get("content-type") or "").lower()
                if image.status_code != 200 or len(image.content) < 1024:
                    continue
                if "svg" in ctype or (ctype and not ctype.startswith("image/")):
                    continue
                p = tmp / f"topic_{len(out)}.img"
                p.write_bytes(image.content)
                out.append(p)
                logger.info(
                    "sujeto '%s': imagen %d de Wikimedia (%s)",
                    topic, len(out), url.rsplit("/", 1)[-1][:60],
                )
        finally:
            if own:
                c.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("imágenes del sujeto '%s' fuera de servicio (%s)", topic, exc)
    if not out:
        logger.warning("sin imágenes reales para '%s'; se usará stock genérico/IA", topic)
    return out


def _fetch_wikimedia_images(
    sentences: list[str], size: tuple[int, int], tmp: Path,
    max_total: float = 45.0, per_request: float = 10.0, client: httpx.Client | None = None,
) -> list[Path | None]:
    """Intenta una imagen real por oración; sin red/resultados → [None]*n (nunca rompe)."""
    n = len(sentences)
    if os.environ.get("EDGETAPE_AI_IMAGES", "1") == "0" or n <= 1:
        return [None] * n
    want_landscape = size[0] >= size[1]
    paths: list[Path | None] = [None] * n
    own = client is None
    try:
        c = client or httpx.Client(timeout=per_request, headers={"User-Agent": _UA})
        try:
            deadline = time.monotonic() + max_total
            for i, text in enumerate(sentences):
                if i == 0 or (i == n - 1 and n > 1):
                    continue  # título y cierre usan tarjetas de marca
                if time.monotonic() > deadline:
                    break
                words = list(dict.fromkeys(_content_words(text)))[:6]
                if not words:
                    continue
                url = None
                for k in (3, 2, 1):
                    query = " ".join(w[:18] for w in words[:k])
                    params = {
                        "action": "query",
                        "generator": "search",
                        "gsrsearch": f"{query} filetype:bitmap",
                        "gsrnamespace": "6",
                        "gsrlimit": "6",
                        "prop": "imageinfo",
                        "iiprop": "url|size|mime",
                        "iiurlwidth": "1600",
                        "format": "json",
                    }
                    data = _wiki_json(c, "commons.wikimedia.org", params)
                    pages = (data.get("query") or {}).get("pages") or {}
                    found = _candidate_images(pages, want_landscape)
                    url = found[0] if found else None
                    if url:
                        break
                if not url:
                    continue
                image = c.get(url)
                ctype = (image.headers.get("content-type") or "").lower()
                if image.status_code != 200 or "svg" in ctype:
                    continue
                if ctype and not ctype.startswith("image/"):
                    continue
                p = tmp / f"scene_{i}.img"
                p.write_bytes(image.content)
                if p.stat().st_size < 1024:
                    p.unlink()
                    continue
                paths[i] = p
                logger.info("escena %d: imagen de Wikimedia · %s", i, query)
        finally:
            if own:
                c.close()
    except Exception as exc:  # noqa: BLE001 — offline / timeouts / 429
        logger.warning("imágenes por escena fuera de servicio (%s); gradientes de marca", exc)
        return [None] * n
    return paths


def _fetch_scene_images(
    sentences: list[str], size: tuple[int, int], tmp: Path,
    max_total: float = 45.0, per_request: float = 10.0,
) -> list[Path | None]:
    """Compatibilidad: imágenes Wikimedia por oración (sin b-roll de stock)."""
    return _fetch_wikimedia_images(sentences, size, tmp, max_total, per_request)


def _try_videogen(
    pending: list[int],
    sentences: list[str],
    queries: list[str] | None,
    size: tuple[int, int],
    tmp: Path,
    assets: list[tuple[Path | None, bool]],
) -> list[int]:
    """Rellena con material generado por IA las escenas donde el stock falló.

    Va DESPUÉS del stock (gratis) y ANTES de Wikimedia. Es un proveedor de pago,
    así que se limita a `EDGETAPE_VIDEOGEN_MAX_SCENES` escenas (1 por defecto)
    para no quemar cuota. Nunca lanza: cualquier fallo cae a Wikimedia.
    """
    if not videogen.is_configured() or os.environ.get("EDGETAPE_VIDEOGEN", "1") == "0":
        return pending
    try:
        budget = max(0, int(os.environ.get("EDGETAPE_VIDEOGEN_MAX_SCENES", "1")))
    except ValueError:
        budget = 1
    if budget <= 0:
        return pending
    for i in pending[:budget]:
        prompt = (queries[i] if queries and i < len(queries) else "") or _scene_query(sentences[i])
        if not prompt:
            continue
        path, is_video = videogen.generate_asset(prompt, size, tmp / f"scene_{i}.asset")
        if path is not None:
            assets[i] = (path, is_video)
            logger.info("escena %d: material generado por IA · %s", i, prompt[:60])
    return [i for i in pending if assets[i][0] is None]


def _fetch_scene_media(
    sentences: list[str], queries: list[str] | None, size: tuple[int, int], tmp: Path,
    max_total: float | None = None, per_request: float = 12.0,
    topic: str | None = None, report: dict | None = None,
) -> list[tuple[Path | None, bool]]:
    """Material por escena con prioridad al SUJETO del video.

    Orden (de más relevante a más genérico):
    1. imágenes reales del sujeto (Wikimedia Commons del nombre propio);
    2. b-roll/fotos de stock para las escenas que el sujeto no cubre;
    3. imagen generada con IA (Cloudflare FLUX, sin watermark);
    4. proveedor de video IA configurado (`videogen`);
    5. imágenes por oración de Wikimedia;
    6. hero shots de video IA (HF ZeroGPU) sobre las imágenes ya elegidas.

    Devuelve (ruta, es_video) por oración; la ruta va SIN extensión (se re-probea).
    Nunca lanza: sin red/claves deja escenas en None para usar fondos de marca.
    """
    n = len(sentences)
    if os.environ.get("EDGETAPE_AI_IMAGES", "1") == "0" or n <= 1:
        return [(None, False)] * n
    if max_total is None:
        # MEDIDO: cada escena cuesta ~6s (búsqueda en Pexels + Pixabay y descarga
        # del asset). Con el estimate viejo de 2,5s el techo se agotaba en la
        # escena 22 de 57 y las 35 restantes salían en gradiente de marca.
        # 6s x 88 escenas = 528s, acotado a 540s (el peor caso es un video de 15 min).
        max_total = max(45.0, min(540.0, (n - 2) * _BROLL_SECONDS_PER_SCENE))
    want_landscape = size[0] >= size[1]
    assets: list[tuple[Path | None, bool]] = [(None, False)] * n
    body = list(range(1, n - 1 if n > 1 else n))
    if report is not None:
        report.setdefault("scenes", [{} for _ in range(n)])
        report.setdefault("providers", {})
        report["topic"] = topic or ""

    def _mark(i: int, path: Path | None, is_video: bool, provider: str, query: str = "") -> None:
        assets[i] = (path, is_video)
        if report is not None and path is not None:
            report["scenes"][i] = {
                "kind": "video" if is_video else "image",
                "provider": provider,
                "query": query,
                "path": str(path),
            }
            report["providers"][provider] = report["providers"].get(provider, 0) + 1

    with httpx.Client(timeout=per_request, headers={"User-Agent": _UA}) as client:
        deadline = time.monotonic() + max_total

        # 1) El sujeto del video manda: si hay nombre propio, sus imágenes reales
        #    se reparten entre las escenas antes de buscar stock genérico.
        topic_images: list[Path] = []
        if topic and body:
            topic_images = _fetch_wikimedia_topic_images(
                topic, len(body), size, tmp, client=client,
                max_total=min(45.0, max(10.0, max_total * 0.35)),
            )
            for idx, i in enumerate(body):
                if idx >= len(topic_images):
                    break
                _mark(i, topic_images[idx], False, "wikimedia-topic", topic)

        # 2) Stock para las escenas que el sujeto no cubrió.
        library = materials.build_library()
        rejected = 0
        if library is not None:
            for i in body:
                if assets[i][0] is not None:
                    continue
                if time.monotonic() > deadline:
                    logger.warning("tiempo de búsqueda de b-roll agotado en la escena %d", i)
                    break
                raw_q = queries[i] if queries and i < len(queries) else ""
                if raw_q and not is_usable_query(raw_q):
                    rejected += 1
                    logger.info(
                        "escena %d: query descartada (no es una keyword en inglés): %r",
                        i, raw_q[:50],
                    )
                    continue
                q = raw_q or _scene_query(sentences[i])
                if not q:
                    continue
                pick = library.take(library.search(q, want_landscape, client=client))
                if pick is None:
                    continue
                dest = tmp / f"scene_{i}.asset"
                if materials.download(client, pick, dest):
                    _mark(i, dest, pick.kind == "video", pick.provider, q)
                    logger.info("escena %d: %s %s · %s", i, pick.provider, pick.kind, q)

        if rejected:
            logger.warning(
                "%d de %d queries del LLM no eran filmables en inglés "
                "(se usaron fondos de marca en esas escenas)", rejected, max(0, n - 2),
            )

        pending = [i for i in body if assets[i][0] is None]

        # 3) Imagen generada con IA (sin watermark) para lo que el stock no cubrió.
        if pending and ai_images.is_configured():
            try:
                budget = max(0, int(os.environ.get("EDGETAPE_AI_IMAGE_MAX_SCENES", "24")))
            except ValueError:
                budget = 24
            for i in pending[:budget]:
                raw_q = queries[i] if queries and i < len(queries) else ""
                if raw_q and not is_usable_query(raw_q):
                    raw_q = ""
                q = raw_q or _scene_query(sentences[i]) or sentences[i][:60]
                prompt = f"{topic}, {q}" if topic and q else (q or sentences[i][:60])
                path = ai_images.generate_image(prompt, size, tmp / f"scene_{i}.ai")
                if path is not None:
                    _mark(i, path, False, "cloudflare-flux", q)
            pending = [i for i in body if assets[i][0] is None]

        # 4) Proveedor de video IA opcional (pago o free con token).
        if pending:
            pending = _try_videogen(pending, sentences, queries, size, tmp, assets)
            for i in range(n):
                if assets[i][0] is not None and report is not None:
                    if not report["scenes"][i]:
                        report["scenes"][i] = {
                            "kind": "video" if assets[i][1] else "image",
                            "provider": "videogen",
                            "query": queries[i] if queries and i < len(queries) else "",
                            "path": str(assets[i][0]),
                        }
                        report["providers"]["videogen"] = report["providers"].get("videogen", 0) + 1

        # 5) Imágenes por oración de Wikimedia.
        if pending:
            images = _fetch_wikimedia_images(
                sentences, size, tmp,
                max_total=max(5.0, deadline - time.monotonic()), client=client,
            )
            for i in pending:
                if images[i] is not None:
                    _mark(i, images[i], False, "wikimedia", _scene_query(sentences[i]))

    # 6) Hero shots: animar algunas imágenes con video IA (HF ZeroGPU, sin watermark).
    if ai_video.is_configured() and body:
        try:
            budget = max(0, int(os.environ.get("EDGETAPE_HERO_SHOTS", "3")))
        except ValueError:
            budget = 3
        heroes = [
            i for i in body
            if assets[i][0] is not None and not assets[i][1]
        ][:budget]
        for i in heroes:
            query = queries[i] if queries and i < len(queries) else ""
            prompt = f"{topic}, {query}" if topic and query else (query or sentences[i][:80])
            out = tmp / f"scene_{i}.hero.mp4"
            path = ai_video.image_to_video(Path(assets[i][0]), prompt, out)
            if path is not None:
                _mark(i, path, True, "hf-zerogpu", query)

    if report is not None:
        for i in range(n):
            if assets[i][0] is None and not report["scenes"][i]:
                report["scenes"][i] = {"kind": "gradient", "provider": "brand", "query": ""}
    return assets


# ── Montaje (ffmpeg) ────────────────────────────────────────


def _run_ffmpeg(cmd: list[str], timeout: int = 600) -> None:
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if result.returncode != 0:
        err = result.stderr.strip()[-2000:]
        if result.returncode < 0:
            err = f"{err} (terminado por señal {result.returncode} — probable falta de memoria)"
        raise RuntimeError(f"ffmpeg ai render failed (rc={result.returncode}): {err}")


def _grade_filter() -> str:
    """Grade sutil que unifica stock, fotos y FLUX. `EDGETAPE_GRADE=off` lo quita."""
    mode = os.environ.get("EDGETAPE_GRADE", "cinematic").strip().lower()
    if mode in {"none", "off", "0", ""}:
        return ""
    return "eq=contrast=1.05:saturation=1.06:brightness=0.01"


def _render_segment(still: Path, dur: float, variant: int, size: tuple[int, int], out: Path) -> None:
    """Ken Burns (zoom/paneo alternando) + grade sutil, sin fade a negro.

    El fade in/out por escena hacía que el video pareciera una presentación de
    diapositivas. Ahora las escenas se cortan limpias y solo el grade unifica
    el material (stock, foto, FLUX).
    """
    w, h = size
    frames = max(1, int(round(dur * 30.0)))
    if variant % 3 == 1:
        z, x = "1.15", f"(iw-iw/1.15)*on/{frames}"
    elif variant % 3 == 2:
        z, x = "1.15", f"(iw-iw/1.15)*(1-on/{frames})"
    else:
        z, x = "min(zoom+0.0006,1.15)", "iw/2-(iw/zoom/2)"
    y = "ih/2-(ih/zoom/2)" if variant % 3 == 0 else "ih/2-(ih/1.15/2)"
    zoom = f"zoompan=z='{z}':x='{x}':y='{y}':d=1:s={w}x{h}:fps=30"
    grade = _grade_filter()
    filters = f"{zoom},{grade + ',' if grade else ''}format=yuv420p"
    _run_ffmpeg([
        FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
        "-loop", "1", "-framerate", "30", "-t", f"{dur:.3f}", "-i", str(still),
        "-vf", filters, "-r", "30",
        "-c:v", "libx264", "-preset", "veryfast",
        "-f", "mp4", str(out),
    ])


def _render_segment_video(
    clip: Path, dur: float, variant: int, size: tuple[int, int], out: Path
) -> None:
    """Escena con b-roll real: escala/recorta al formato, loopea y funde.

    Se silencia el audio del clip y se limita la duración a la escena; el
    `-stream_loop -1` garantiza movimiento aunque el clip sea más corto.
    """
    w, h = size
    filters = [
        f"scale={w}:{h}:force_original_aspect_ratio=increase",
        f"crop={w}:{h}",
        "setsar=1",
        # Sin hflip: espejaba logos, texto y caras. Sin fades a negro por escena.
    ]
    grade = _grade_filter()
    if grade:
        filters.append(grade)
    filters.append("format=yuv420p")
    _run_ffmpeg([
        FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
        "-stream_loop", "-1", "-i", str(clip),
        "-an", "-vf", ",".join(filters), "-r", "30", "-t", f"{dur:.3f}",
        "-c:v", "libx264", "-preset", "veryfast",
        "-f", "mp4", str(out),
    ])


def _compose_scenes(
    segs: list[Path], captions: list[Path | None], audio: str | None,
    starts: list[float], ends: list[float], size: tuple[int, int],
    total: float, out: str | Path,
) -> Path:
    """Composición final POR ESCENA y concat con `-c copy`.

    Ensamblar un video de 6-15 min en un solo ffmpeg (base + varios bucles de
    caption + re-encode) desborda la memoria en máquinas limitadas (OOM → SIGKILL
    con rc -9 y stderr vacío). Aquí cada escena es un mp4 corto propio (memoria
    acotada) y el resultado se concatena por demuxer.
    """
    tmp = segs[0].parent if segs else Path(out).parent
    comps: list[Path] = []
    for i, seg in enumerate(segs):
        st = starts[i]
        en = ends[i]
        dur = max(0.5, en - st)
        inputs = [FFMPEG, "-y", "-hide_banner", "-loglevel", "error", "-i", str(seg)]
        cap_path = captions[i] if i < len(captions) else None
        cap_idx = None
        if cap_path is not None:
            cap_idx = 1
            inputs += ["-loop", "1", "-framerate", "30", "-t", f"{dur:.3f}", "-i", str(cap_path)]
        audio_idx = None
        if audio:
            audio_idx = cap_idx + 1 if cap_idx else 1
            inputs += ["-ss", f"{st:.3f}", "-t", f"{dur:.3f}", "-i", str(audio)]

        parts: list[str] = []
        prevv = "0:v"
        if cap_idx is not None:
            parts.append(f"[{cap_idx}:v]format=rgba[c{i}]")
            parts.append(f"[{prevv}][c{i}]overlay=0:0:enable='between(t,0,{dur:.3f})'[v{i}]")
            prevv = f"v{i}"
        parts.append(f"[{prevv}]format=yuv420p[vout]")
        if audio_idx is not None:
            parts.append(f"[{audio_idx}:a]aresample=48000[a{i}]")

        comp = tmp / f"_comp{i}.mp4"
        cmd = list(inputs) + ["-filter_complex", ";".join(parts), "-map", "[vout]"]
        if audio_idx is not None:
            cmd += ["-map", f"[a{i}]", "-c:a", "aac", "-b:a", "128k"]
        cmd += ["-c:v", "libx264", "-preset", "veryfast", "-r", "30",
                "-t", f"{dur:.3f}", "-f", "mp4", str(comp)]
        _run_ffmpeg(cmd)
        comps.append(comp)

    if len(comps) == 1:
        comps[0].replace(Path(out))
        return Path(out)

    lst = tmp / "_concat.txt"
    lst.write_text("".join(f"file '{c.resolve()}'\n" for c in comps), encoding="utf-8")
    _run_ffmpeg([
        FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
        "-f", "concat", "-safe", "0", "-i", str(lst),
        "-c:v", "copy", "-c:a", "aac", "-b:a", "128k",
        "-movflags", "+faststart", "-f", "mp4", str(out),
    ])
    if not Path(out).exists():
        raise RuntimeError("ffmpeg ai render no produjo archivo")
    # Los `_comp*.mp4` y la lista de concat son del tamaño del video final: si
    # caen fuera de `ai_tmp` nunca se limpian y cada job ocupa el doble.
    for leftover in [*comps, lst]:
        leftover.unlink(missing_ok=True)
    return Path(out)


def render_video(
    assets: list[Path], video_flags: list[bool], captions: list[Path | None], audio: str | None,
    starts: list[float], ends: list[float], size: tuple[int, int],
    total: float, out: str | Path, workdir: str | Path | None = None,
) -> Path:
    """Ensambla el video: b-roll/​Ken Burns + fade por escena → composición por
    escena (subtítulo + voz) → concat. Cada paso está acotado en memoria."""
    tmp_dir = Path(workdir) if workdir else Path(out).parent
    tmp_dir.mkdir(parents=True, exist_ok=True)
    segs: list[Path] = []
    for i, (asset, st, en) in enumerate(zip(assets, starts, ends)):
        dur = max(0.6, en - st)
        seg = tmp_dir / f"_seg{i}.mp4"
        if i < len(video_flags) and video_flags[i]:
            _render_segment_video(asset, dur, i, size, seg)
        else:
            _render_segment(asset, dur, i, size, seg)
        segs.append(seg)
    return _compose_scenes(segs, captions, audio, starts, ends, size, total, out)


def _render_legacy_single_bg(
    script_info: dict, sentences: list[str], audio: str | None,
    starts: list[float], ends: list[float], size: tuple[int, int],
    total: float, out: str | Path, tmp: Path,
) -> Path:
    """Respaldo al render previo (un solo fondo con subtítulos) si falla el de escenas."""
    bg = _render_background(size, "professional", script_info.get("hook") or script_info.get("title") or "", tmp / "bg.png")
    base = tmp / "_base.mp4"
    _run_ffmpeg([
        FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
        "-loop", "1", "-framerate", "30", "-t", f"{total:.3f}", "-i", str(bg),
        "-filter_complex",
        f"zoompan=z='min(zoom+0.0006,1.12)':d=1:"
        f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={size[0]}x{size[1]}:fps=30,format=yuv420p",
        "-t", f"{total:.3f}", "-c:v", "libx264", "-preset", "veryfast",
        "-f", "mp4", str(base),
    ])
    caps = _render_captions(sentences, size, tmp)
    slices: list[Path] = []
    for i, (st, en) in enumerate(zip(starts, ends)):
        sl = tmp / f"_slice{i}.mp4"
        _run_ffmpeg([
            FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
            "-ss", f"{st:.3f}", "-t", f"{max(0.5, en - st):.3f}", "-i", str(base),
            "-c:v", "copy", "-f", "mp4", str(sl),
        ])
        slices.append(sl)
    return _compose_scenes(slices, caps, audio, starts, ends, size, total, out)


# ── Subtítulos (lower-third) ────────────────────────────────


def _caption_text(sentence: str, max_chars: int = 90) -> str:
    """Texto breve para el subtítulo: primera cláusula, sin chip de keywords.

    El chip metía palabras sueltas en español sobre la imagen ("SABER HACER
    ESPECIAL") y el subtítulo completo ocupaba 3-4 líneas. Una cláusula corta se
    lee de un vistazo y acompaña a la voz en vez de competir con ella.
    """
    text = _emoji_strip(sentence).strip()
    if not text:
        return ""
    first = re.split(r"(?<=[,;:])\s+", text, maxsplit=1)[0].strip()
    if len(first) < 18 and len(text) > len(first):
        first = text
    if len(first) > max_chars:
        first = first[:max_chars].rsplit(" ", 1)[0].rstrip(" ,;:") + "…"
    return first


def _render_captions(
    sentences: list[str], size: tuple[int, int], out_dir: Path,
) -> list[Path | None]:
    """Tarjetas de subtítulo (PNG RGBA), una cláusula corta por escena.

    `EDGETAPE_SUBTITLE_MODE=none` desactiva los subtítulos quemados.
    """
    if os.environ.get("EDGETAPE_SUBTITLE_MODE", "clause").strip().lower() in {"none", "off", "0"}:
        return [None] * len(sentences)
    from PIL import Image, ImageDraw

    base_w, base_h = size
    paths: list[Path] = []
    for i, sentence in enumerate(sentences):
        out = out_dir / f"cap_{i}.png"
        img = Image.new("RGBA", (base_w, base_h), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        text = _caption_text(sentence)
        max_w = int(base_w * 0.82)
        fontsize = int(base_w * 0.052)
        fnt = _load_font(fontsize)
        while fnt.size > int(base_w * 0.034):
            lines = _wrap_measure(d, text, fnt, max_w)
            if all(d.textlength(l, font=fnt) <= max_w for l in lines) and len(lines) <= 2:
                break
            fnt = _load_font(fnt.size - 4)
        lines = _wrap_measure(d, text, fnt, max_w)[:2]
        line_h = int(fnt.size * 1.16)
        box_w = max_w + int(base_w * 0.05)
        box_h = line_h * len(lines) + int(base_h * 0.045)
        bx = (base_w - box_w) // 2
        by = int(base_h * 0.74)
        d.rounded_rectangle([bx, by, bx + box_w, by + box_h], radius=int(base_h * 0.012),
                            fill=(6, 12, 28, 190))
        d.rectangle([bx, by, bx + int(base_w * 0.012), by + box_h], fill=_hex_to_rgb(_MARK) + (255,))

        ty = by + int(base_h * 0.022)
        for line in lines:
            tw = d.textlength(line, font=fnt)
            d.text(((base_w - tw) / 2, ty), line, font=fnt, fill="white",
                   stroke_width=1, stroke_fill=(0, 0, 0))
            ty += line_h
        img.save(out, "PNG")
        paths.append(out)
    return paths


def _sentence_timings(
    sentences: list[str], total: float, head: float | None = None, tail: float | None = None,
) -> tuple[list[float], list[float]]:
    """Reparte `total` entre las escenas, proporcionalmente a sus palabras.

    `head`/`tail` fijan en segundos la tarjeta de título y la end card, para que
    no se coman el video: en un corto de 15s las dos se llevaban 7,5 de los 18s
    y el cuerpo quedaba sin tiempo. El resto se reparte entre las escenas de
    cuerpo. Sin `head`/`tail` (o con menos de 3 escenas) reparte todo igual.
    """
    n = len(sentences)
    if n <= 1:
        return [0.0], [total]
    head = float(head or 0.0)
    tail = float(tail or 0.0)
    if n >= 3 and head > 0 and tail > 0 and head + tail < total * 0.5:
        body = list(range(1, n - 1))
        weights = [max(1.0, float(len(sentences[i].split()))) for i in body]
        budget = total - head - tail
        scale = budget / sum(weights)
        segs = [max(1.2, w * scale) for w in weights]
        over = sum(segs) - budget
        for i in range(len(segs) - 1, -1, -1):
            if over <= 1e-6:
                break
            take = min(over, segs[i] - 1.2)
            segs[i] -= take
            over -= take
        segs = [head] + segs + [tail]
    else:
        weights = [max(1.0, float(len(s.split()))) for s in sentences]
        scale = total / sum(weights)
        segs = [max(1.2, w * scale) for w in weights]
        s = sum(segs)
        if s > total:
            segs = [x * total / s for x in segs]
    starts: list[float] = []
    ends: list[float] = []
    cur = 0.0
    for j, seg in enumerate(segs):
        starts.append(cur)
        cur += seg
        ends.append(cur if j < len(segs) - 1 else total)
    return starts, ends


def _card_seconds(duration: float) -> float:
    """Duración de la tarjeta de título y de la end card: 1,5s a 3s."""
    return min(CARD_SECONDS_MAX, max(CARD_SECONDS_MIN, duration * CARD_DURATION_SHARE))


# ── Música de fondo (opcional) ───────────────────────────────

_MUSIC_EXTS = {".mp3", ".m4a", ".wav", ".aac", ".ogg", ".opus", ".flac"}
_MUSIC_NONE = {"", "none", "sin", "sin_musica", "sin música", "off", "no", "0"}


def music_dir() -> Path:
    """Carpeta de pistas: `EDGETAPE_MUSIC_DIR` o `backend/assets/music`."""
    raw = os.environ.get("EDGETAPE_MUSIC_DIR")
    if raw:
        return Path(raw)
    return Path(__file__).resolve().parent.parent / "assets" / "music"


def list_music_tracks() -> list[str]:
    """Nombres de archivo de las pistas disponibles (vacío si no hay carpeta)."""
    d = music_dir()
    if not d.is_dir():
        return []
    return sorted(
        p.name for p in d.iterdir()
        if p.is_file() and p.suffix.lower() in _MUSIC_EXTS
    )


def _resolve_music(choice: str | None) -> Path | None:
    """Traduce la elección del usuario ("none" | "auto" | nombre de pista) a un archivo."""
    if choice is None:
        return None
    key = str(choice).strip()
    if key.lower() in _MUSIC_NONE:
        return None
    tracks = list_music_tracks()
    if not tracks:
        logger.warning("música solicitada pero no hay pistas en %s; se sigue sin música", music_dir())
        return None
    d = music_dir()
    if key.lower() == "auto":
        return d / random.choice(tracks)
    for name in tracks:
        if name == key or Path(name).stem.lower() == Path(key).stem.lower():
            return d / name
    logger.warning("pista '%s' no encontrada; se usa '%s'", key, tracks[0])
    return d / tracks[0]


def _mix_music(voice: str | None, total: float, music: Path, out: Path) -> str | None:
    """Mezcla la pista bajo la voz con ducking (baja cuando habla). Nunca lanza.

    Si el filtro de ducking no está disponible en el ffmpeg del sistema, se cae
    a la mezcla plana anterior con volumen bajo.
    """
    try:
        volume = os.environ.get("EDGETAPE_MUSIC_VOLUME", "0.22")
        ducking = os.environ.get("EDGETAPE_MUSIC_DUCKING", "1") != "0"
        if voice:
            inputs = ["-i", voice, "-stream_loop", "-1", "-i", str(music)]
        else:
            inputs = [
                "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
                "-stream_loop", "-1", "-i", str(music),
            ]
        graphs = []
        if voice and ducking:
            graphs.append(
                f"[1:a]volume=0.30[m];"
                "[0:a]asplit=2[v][sc];"
                "[m][sc]sidechaincompress=threshold=0.03:ratio=8:attack=20:release=350[d];"
                "[v][d]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[a]"
            )
        graphs.append(
            f"[1:a]volume={volume}[m];"
            "[0:a][m]amix=inputs=2:duration=longest:dropout_transition=0:normalize=0[a]"
        )
        for graph in graphs:
            try:
                _run_ffmpeg(
                    [FFMPEG, "-y", "-hide_banner", "-loglevel", "error", *inputs,
                     "-filter_complex", graph, "-map", "[a]", "-t", f"{total:.3f}",
                     "-c:a", "aac", "-b:a", "192k", "-f", "mp4", str(out)],
                    timeout=300,
                )
                if out.exists() and out.stat().st_size > 0:
                    logger.info("música de fondo agregada: %s", music.name)
                    return str(out)
            except Exception as exc:  # noqa: BLE001
                logger.info("mezcla con ducking no disponible (%s); probando plana", exc)
    except Exception as exc:  # noqa: BLE001 — la música es opcional
        logger.warning("mezcla de música falló (%s); se deja solo la voz", exc)
    return None


# ── Entrada usada por el pipeline ───────────────────────────


def generate_ai_video(
    meta: dict,
    meta_path: Path | None,
    source: str | Path,
    tmp: Path,
    cache_root: Path | str | None = None,
) -> dict:
    """Genera el video de origen a partir de generate_meta.json.

    Devuelve el guion (title/hook/script/sentences/tags) para construir el clip, y
    lo persiste también en `meta["script_gen"]` del propio generate_meta.json.
    """
    tmp = Path(tmp)
    tmp.mkdir(parents=True, exist_ok=True)
    prompt = (meta.get("prompt") or "").strip() or "Video generado con IA"
    duration = max(1.0, float(meta.get("duration", 30)))
    platform = meta.get("platform") or "youtube_shorts"
    style = meta.get("style") or "professional"
    voice = meta.get("voice")

    script_info = write_script(
        prompt, duration, style, platform, storage_root=cache_root
    )
    script_text = script_info["script"]
    logger.info("guion para IA (%.0fs): %d caracteres, %d escenas",
                duration, len(script_text), len(script_info["sentences"]))

    # Los avisos del guion (bloques ilegibles/truncados) viajan al job: un guion
    # truncado no puede degradarse en silencio.
    warnings: list[str] = list(script_info.get("warnings") or [])
    # Un guion corto deja el video en silencio al final: la duración pedida manda
    # pero el aviso viaja al job (no se estira el TTS para disimularlo).
    spoken = float(script_info.get("spoken_seconds") or 0.0)
    if spoken and spoken < duration * 0.7:
        warnings.append(
            f"el guion cubre {spoken:.0f}s de los {duration:.0f}s pedidos: "
            f"el final del video queda sin narración"
        )
    size = _size_for(platform)
    sentences = script_info["sentences"] or [script_text]
    n = len(sentences)

    # Narración por oración: duraciones reales, pausas medidas y sin atempo.
    narration = build_narration(
        sentences, _voice_for_platform(voice, platform), tmp, cache_root=cache_root
    )
    warnings.extend(narration.warnings)
    audio = narration.audio
    if audio and narration.total > 0.5:
        total = narration.total
        starts, ends = narration.starts, narration.ends
        if abs(total - duration) > max(1.0, duration * 0.15):
            warnings.append(
                f"duración real {total:.1f}s vs {duration:.0f}s pedidos "
                f"(la narración manda para no dejar aire muerto)"
            )
    else:
        audio = None
        total = duration
        # La tarjeta de título y la end card son cortas y el resto del video es
        # contenido: con 15s de duración no pueden quedarse con 7,5s cada una.
        card = _card_seconds(total) if n >= 3 else 0.0
        starts, ends = _sentence_timings(sentences, total, card, card)

    if narration.provider:
        script_info["tts_provider"] = narration.provider
        script_info["voice_used"] = narration.voice
    script_info["narration_seconds"] = round(total, 3)

    queries = script_info.get("queries") or []
    topic = script_info.get("visual_subject") or (
        (script_info.get("entities") or [None])[0]
    )
    report: dict = {}
    assets = _fetch_scene_media(
        sentences, queries, size, tmp, topic=topic, report=report,
    )
    # El storyboard: una escena por oración con su plano, encuadre y material.
    # El material se guarda por nombre (los temporales se limpian al final).
    script_info["storyboard"] = storyboard.build_from_script(
        script_info,
        timings=list(zip(starts, ends)),
        assets=[
            str(path_i.name) if i < len(assets) and assets[i][0] is not None else None
            for i in range(n)
        ],
        platform=platform,
    ).to_dict()
    video_count = sum(1 for _, is_v in assets if is_v)
    image_count = sum(1 for p, is_v in assets if p is not None and not is_v)
    stock_count = video_count + image_count
    if topic and not (report.get("providers") or {}).get("wikimedia-topic"):
        warnings.append(
            f"no se encontraron imágenes reales de '{topic}': "
            "el material puede verse genérico"
        )
    if video_count or image_count:
        logger.info(
            "material por escena: %d b-roll, %d imágenes, %d fondos (%d escenas)",
            video_count, image_count, n - video_count - image_count, n,
        )
    else:
        warnings.append("sin material de stock ni imágenes; se usaron fondos de marca")
        logger.info("sin material por escena — gradientes de marca (%d escenas)", n)
    # Más de la mitad en gradientes = el guion no trajo queries filmables: avisar.
    if n >= 5 and (n - stock_count) > n / 2:
        warnings.append(
            f"más de la mitad del video quedó en fondos de marca "
            f"({n - stock_count}/{n} escenas sin material de stock)"
        )

    music_path = _resolve_music(meta.get("music"))
    if music_path is not None:
        mixed = _mix_music(audio, total, music_path, tmp / "voice_music.m4a")
        if mixed:
            audio = mixed
        else:
            warnings.append("no se pudo mezclar la música de fondo")

    info = {"title": script_info.get("title") or prompt, "hook": script_info.get("hook") or prompt}
    paths: list[Path] = []
    video_flags: list[bool] = []
    for i in range(n):
        path_i, is_video = assets[i]
        if is_video and path_i is not None:
            paths.append(path_i)
            video_flags.append(True)
        else:
            paths.append(_prepare_still(
                "title" if i == 0 else ("end" if (i == n - 1 and n > 1) else "body"),
                path_i, size, style, info, i, tmp,
            ))
            video_flags.append(False)

    cap_pngs = _render_captions(sentences, size, tmp)
    overlays: list[Path | None] = [
        None if (i == 0 or (i == n - 1 and n > 1)) else cap_pngs[i]
        for i in range(n)
    ]

    try:
        render_video(paths, video_flags, overlays, audio, starts, ends, size, total, source, workdir=tmp)
    except Exception as exc:  # noqa: BLE001
        logger.warning("render por escenas FAILED (%s); reintentando con un solo fondo", exc)
        warnings.append("el montaje por escenas falló; se usó un único fondo animado")
        _render_legacy_single_bg(script_info, sentences, audio, starts, ends, size, total, source, tmp)

    try:
        rendered_dur = probe_duration(source)
        if rendered_dur <= 1.0:
            warnings.append("el video renderizado quedó vacío o demasiado corto")
    except Exception:  # noqa: BLE001
        warnings.append("no se pudo validar la duración del video renderizado")
    # Métricas de b-roll: antes solo vivían dentro del texto del warning, así que
    # no había forma de verificar el fix sin parsear texto en español.
    script_info["scene_count"] = n
    script_info["broll_count"] = video_count
    script_info["stock_image_count"] = image_count
    script_info["gradient_count"] = n - stock_count
    script_info["warnings"] = warnings

    # Reporte de procedencia: sin esto no se puede verificar de dónde salió cada
    # escena ni si el sujeto del video apareció de verdad.
    try:
        scenes = list(report.get("scenes") or [])
        report["requested_seconds"] = duration
        report["narration_seconds"] = round(total, 3)
        report["topic_coverage"] = script_info.get("topic_coverage")
        report["entities"] = script_info.get("entities") or []
        report["shots"] = script_info.get("shots") or []
        report["scenes"] = [
            {
                **(scenes[i] if i < len(scenes) else {}),
                "start": round(starts[i], 3),
                "end": round(ends[i], 3),
                "sentence": sentences[i],
                "query": queries[i] if i < len(queries) else "",
            }
            for i in range(n)
        ]
        (tmp.parent / "visual_report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8",
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("no se pudo escribir visual_report.json (%s)", exc)

    if meta_path is not None:
        try:
            stored = json.loads(meta_path.read_text(encoding="utf-8"))
            stored["script_gen"] = script_info
            meta_path.write_text(json.dumps(stored, ensure_ascii=False), encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass

    return script_info