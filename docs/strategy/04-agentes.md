# 04 — Sistema de agentes

## 1. Principio

> Un agente es una **etapa tipada y versionada** del pipeline, con registro de
> ejecución. No es un chat, no es un planner autónomo.

El sistema actual ya contiene la lógica de 10 de los 17 agentes del PROMP,
escrita como funciones. El trabajo es **encarnarlos** con contrato, registro y
evaluación, no reescribirlos.

## 2. Contrato de agente

```python
@dataclass(frozen=True)
class AgentSpec:
    name: str                      # "script"
    version: str                   # semver del prompt+esquema
    input_model: type[BaseModel]
    output_model: type[BaseModel]
    tools: tuple[str, ...]         # nombres de tools registradas
    budget: Budget                 # tokens, llamadas, segundos, coste
    fallback: str | None           # id del agente/heurístico de reserva
```

```python
@dataclass
class AgentRun:
    id: str
    agent: str
    version: str
    job_id: str | None
    workspace_id: str
    channel_id: str | None
    provider: str                  # "nvidia", "groq", "ollama", "heuristic"
    model: str
    prompt_hash: str
    input_digest: str
    output: dict
    warnings: list[str]
    tokens_in: int | None
    tokens_out: int | None
    cost_estimate: float
    latency_ms: int
    started_at: datetime
    finished_at: datetime
```

Los runs se persisten en `agent_runs` y son la base de: replay, comparación de
prompts, coste real, y learning loop.

## 3. Prompt registry

Hoy los prompts viven en constantes de código (`ai_generate.py:99,292,359,399,
429,454`, `llm_scorer.py:19`, `viral.py:19`) y no se pueden comparar ni auditar.

**Nuevo**: tabla `prompt_versions`:

```
prompt_versions(id, agent, version, system_prompt, user_template,
                input_schema, output_schema, provider, model,
                params_json, created_at, author, notes)
```

- El prompt se resuelve por `(agent, agent_version)`; la versión del agente
  apunta a una fila de `prompt_versions`.
- Cada `AgentRun` guarda `prompt_hash` → se puede saber exactamente qué prompt
  generó cada pieza.
- Permite **A/B** de prompts (hook vs otro hook) con comparación de métricas.

## 4. Tool registry

Tools = funciones Python con contrato de entrada/salida, registradas por
nombre y permitidas por rol.

```python
@tool(name="search_web", cost=0.0, requires=["research"])
def search_web(query: str, limit: int = 5) -> list[Source]: ...
```

Catálogo inicial (todo local/gratuito):

| Tool | Uso | Origen |
|---|---|---|
| `search_web` | Research Agent | SearXNG local / DuckDuckGo lite / proveedor con créditos |
| `fetch_page` | Research Agent | `httpx` + extracción de texto |
| `kg_query` | Knowledge Agent | grafo local + FTS5 |
| `embed` | Knowledge/SEO | provider de embeddings |
| `llm_complete` | varios | registry de providers |
| `image_search` | Image Agent | Wikimedia/Pexels/Pixabay (ya existen) |
| `image_generate` | Image Agent | FLUX (ya existe `providers/images.py`) |
| `video_generate` | Video Agent | HF/videogen (ya existen) |
| `tts_synthesize` | Voice Agent | edge-tts/gTTS (existe `narration.py`) |
| `asr_transcribe` | Clip Agent | Groq/faster-whisper (existe `transcriber.py`) |
| `ffprobe` / `ffmpeg` | varios | wrapper de `media.py` |
| `publish_to` | Publishing Agent | `publish.py` y demas |
| `fetch_metrics` | Analytics Agent | APIs de plataformas (nuevo) |

## 5. Catálogo de agentes

| Agente | Entrada | Salida | Estado | Implementación prevista |
|---|---|---|---|---|
| **Research** | tema, idioma, audiencia | `sources[]`, `facts[]`, `citas` | 🟡 | Nuevo: `search_web` + `fetch_page` + NIM |
| **Knowledge** | research, canal | nodos/aristas del grafo | 🔴 | Nuevo (ver `05-knowledge.md`) |
| **Fact Check** | facts, fuentes | facts verificados + flags | 🟡 | Nuevo: segundo LLM con citaciones + regla de confianza |
| **Script** | facts, plan, voz, idioma | `Script` (bloques, hook, CTA) | 🟢 | `ai_generate._SCRIPT_*` (`:399-459`) |
| **Story** | script | estructura narrativa + ritmo | 🟡 | Nuevo: encaja con el "bloque" actual |
| **Storyboard** | story, brand kit | `Storyboard` (planos) | 🟡 | Extraer de `ai_generate.py:840-861` + campos nuevos |
| **Image** | storyboard, brand | assets por plano | 🟢 | Cascada existente (`ai_generate.py:1655-1817`) |
| **Voice** | storyboard, perfil de voz | audio por plano + duración | 🟢 | `narration.py` + caché + SSML |
| **Video** | storyboard, assets, audio | mp4 | 🟢 | `ai_generate.py:1840-1983` |
| **Clip Extraction** | transcripción + audio | clips con cortes reales | 🟡 | `scorer.py` + `llm_scorer.py` + VAD/silencios (Fase 1) |
| **Thumbnail** | clip, brand kit | 5 candidatos + selección | 🟡 | `media.py:563-614` sin hardcode de fútbol |
| **SEO** | clip, channel | título, descripción, tags, hashtags | 🟢 | `viral.py` + trends |
| **Publishing** | clip, destinos | estados de publicación | 🟢 | `publish.py` + cola |
| **Analytics** | posts, plataformas | métricas, retención | 🔴 | Nuevo: ingestión por API |
| **Growth** | analytics, memoria | recomendaciones | 🔴 | Nuevo: learning loop |
| **Monetization** | analytics, reglas | estimaciones, ajustes | 🔴 | Nuevo: modelo simple + reglas por plataforma |

## 6. Orquestación

El orquestador ejecuta un **DAG** de agentes. Cada nodo:

- declara entradas (artefactos de nodos previos) y salida (artefacto);
- tiene política de reintento y presupuesto;
- hereda el contexto del workspace/canal;
- **degrada**: si falla y hay fallback, el fallback produce el artefacto y se
  registra un warning.

```
run_workflow(workflow_id, inputs) -> WorkflowRun
  └─ por cada nodo en orden topológico:
       agent.run(input) -> AgentRun + artefacto
```

Ejecución: **cola local** (Celery actual o hilo con SQLite) → en Fase 3, DAG
visual editable.

## 7. Evaluación y calidad

Sin evaluación, "mejorar el guion" es cuestión de ojo. Se añaden:

- **Golden sets**: 10-20 transcripciones con clips marcados como buenos.
- **Métricas offline**: cobertura de entidades, density de gancho, overlap con
  ground truth, duración obeyed, coherencia con el topic.
- **Regresión**: cada cambio de prompt se evalúa contra el golden set antes de
  mergearse (CI opcional; hoy la CI es pytest + vitest).

## 8. Seguridad de los agentes

- Un agente **no** publica sin pasar por `Publishing` + cola + cuota.
- Un agente **no** ejecuta ffmpeg con argumentos construidos por LLM (whitelist
  de filtros).
- Herramientas con coste (búsqueda, generación de video) requieren aprobación
  o presupuesto del workspace.
- Todo tool call queda en `agent_runs` (auditable).
