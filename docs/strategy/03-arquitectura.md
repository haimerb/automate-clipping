# 03 — Arquitectura objetivo

## 1. Principios

1. **Evolutiva**: cada fase entrega valor por sí sola y deja la siguiente más
   barata. Nada se reescribe sin una razón medida.
2. **Desktop-first y local-first**: el motor, los datos y la media viven en la
   máquina del usuario. La nube es una opción, no un requisito.
3. **API-first**: toda capacidad (agente, workflow, canal, brand) se expone como
   API versionada. La UI es un cliente más.
4. **Determinista y auditable**: cada pieza generada guarda prompt, modelo,
   parámetros, coste y latencia. Un resultado se puede reproducir y comparar.
5. **Degradación explícita**: cada capa que cae deja un aviso structured en el
   `job.warnings` (se mantiene `Job.warning` como string-compatible).
6. **Un solo pipeline**: no habrá una implementación "desktop" y otra "web".

## 2. Vista de capas

```
┌─────────────────────────────────────────────────────────────────┐
│ desktop/ (Electron)                                             │
│  main: spawn/ supervise del motor, diálogos, safeStorage,       │
│        notificaciones, auto-update                               │
│  preload: contextBridge (API_BASE, file dialogs, openExternal)  │
└───────────────┬─────────────────────────────────────────────────┘
                │ carga http://127.0.0.1:<puerto>/  (same-origin)
┌───────────────▼─────────────────────────────────────────────────┐
│ web/ (React + Vite + MUI v9) — SPA única, navegador y escritorio │
└───────────────┬─────────────────────────────────────────────────┘
                │ REST /api/v1 · SSE · MCP · webhooks
┌───────────────▼─────────────────────────────────────────────────┐
│ API (FastAPI) — routers por dominio, OpenAPI por tags           │
├─────────────────────────────────────────────────────────────────┤
│ domain/ — lógica de producto, sin framework                      │
│  research · script · storyboard · assets · voice · render ·      │
│  clips · seo · publish · analytics · growth                      │
├─────────────────────────────────────────────────────────────────┤
│ agents/ — runtime: prompt registry, tools, budgets, agent_runs   │
├─────────────────────────────────────────────────────────────────┤
│ adapters/ — llm · embedding · asr · tts · vision · stock · social│
├─────────────────────────────────────────────────────────────────┤
│ infra/ — repo (SQL) · media (disco) · queue · secrets · config   │
└─────────────────────────────────────────────────────────────────┘
```

## 3. Reparto de responsabilidades

| Paquete | Contenido | Origen |
|---|---|---|
| `app/domain/<stage>.py` | Una etapa = funciones puras + dataclasses de entrada/salida | Se **extrae** de `ai_generate.py`/`processing.py` sin cambiar lógica |
| `app/agents/` | `Agent` (prompt + schema + tools + budget), `registry`, `runner` | Nuevo |
| `app/providers/` | Ya existe `images.py`/`video.py`; se añade `llm.py`, `embedding.py`, `asr.py`, `tts.py`, `vision.py` | Nuevo + reutilizado |
| `app/repo/` | Repositorios SQL por agregado (workspace, brand, channel, job, clip, post, kg, memory, prompts, runs) | Sustituye a `storage.py` (JSON) |
| `app/media_store/` | Abstracción del media en disco (hoy `storage.py` + `media.py` hardcodean rutas) | Extraído |
| `app/api/routers/` | `auth`, `workspaces`, `brands`, `channels`, `jobs`, `clips`, `agents`, `workflows`, `publish`, `analytics`, `kg`, `memory`, `mcp` | Extraído de `main.py` |
| `app/queue/` | Wrapper de Celery + backend local (thread/DB) | Envuelve `tasks.py` |
| `app/providers/social/*` | Ya existen `youtube_publish.py`, `tiktok_publish.py`, `meta_publish.py` | Reutilizado |

### 3.1 Registry de providers de LLM (implementado en Fase 1)

`app/providers/llm.py` es el **único punto de entrada** a los modelos de
lenguaje. El selector de clips (`llm_scorer.py`) y la metadata viral
(`viral.py`) ya no implementan su propio cliente HTTP: ambos consumen el
registry, que normaliza las APIs heterogéneas y decide a quién llamar.

```python
registry = build_registry(storage_root)      # orden: EDGETAPE_LLM_PROVIDERS
resp = registry.complete(system, user)        # cae al siguiente si uno falla
resp.provider                                 # "nvidia" | "groq" | "ollama" | "openai"
```

| Provider | API | Configuración | Notas |
|---|---|---|---|
| NVIDIA NIM | OpenAI-compatible (`integrate.api.nvidia.com/v1`) | `NVIDIA_API_KEY` / `EDGETAPE_NIM_API_KEY`, `EDGETAPE_NIM_MODEL` | Principal: créditos gratuitos |
| Groq | OpenAI-compatible (`api.groq.com/openai/v1`) | `EDGETAPE_GROQ_API_KEY`, `EDGETAPE_GROQ_MODEL` | Respaldo con cadena de modelos (`*_FALLBACK_MODELS`) ante 400 |
| Ollama | `/api/chat` nativo | `EDGETAPE_OLLAMA_URL`, `EDGETAPE_OLLAMA_MODEL` | Local, sin coste; probe desactivable (`EDGETAPE_OLLAMA_PROBE=0`) |
| OpenAI-compatible | `/chat/completions` | `EDGETAPE_LLM_BASE_URL`, `EDGETAPE_LLM_MODEL`, `EDGETAPE_LLM_API_KEY` | Cualquier endpoint (vLLM, Together,LM Studio…) |

**Reglas**:

- **Fallback en cascada**: si un provider falla (red, 4xx, 5xx tras retries) se
  prueba el siguiente; un 400 por modelo decomisionado rota al modelo de
  respaldo sin reintentar (no se pierde la cadena por un modelo retirado).
- **Cuota por provider**: `ProviderQuota` cuenta peticiones y tokens por día y
  persiste en `<storage>/llm_usage.json`; si un provider agotó su cuota se
  salta sin llamar (`EDGETAPE_LLM_MAX_REQUESTS_PER_DAY` y
  `EDGETAPE_LLM_MAX_REQUESTS_<PROVIDER>`).
- **Sin providers ⇒ heurístico**: el pipeline nunca se rompe por falta de IA;
  los selectores y la metadata caen al heurístico local.
- **Auditable**: cada respuesta trae `provider` y `model`, que quedan en el log
  del job para saber qué modelo generó cada clip.

## 4. Persistencia

**Decisión**: la media sigue en disco; **los metadatos pasan a SQL**.

| Dato | Hoy | Mañana |
|---|---|---|
| `users`, `linked_accounts` | SQL | SQL + `workspace_id`, `brand_id`, `channel_id` |
| `workspaces`, `brands`, `channels`, `members` | — | SQL nuevo |
| `jobs`, `clips`, `posts` | JSON | SQL (`jobs`, `clips`, `posts`, `clips_destinations`) + media en disco |
| `agent_runs`, `prompt_versions` | — | SQL nuevo |
| `kg_nodes`, `kg_edges` | — | SQL nuevo (+ embeddings) |
| `channel_memories`, `audience_profile`, `performance_feedback` | — | SQL nuevo |
| `workflows`, `workflow_runs` | — | SQL nuevo |
| Media (video/audio/imágenes) | Disco | Disco (igual) + `media_store` con rutas por workspace |

**Motivo**: analytics, learning loop, knowledge graph y multi-tenant necesitan
consultar y agregar; con JSON eso es "leer todos los ficheros y filtrar en
Python" (`storage.py:177-216`).

**Motor**: SQLite por defecto (local-first, cero instalación) y PostgreSQL
cuando haya equipo o servidor. `db.py` ya soporta ambos; se cambia
`create_all` a **Alembic** (`db.py:39-61` hoy son ALTER TABLE idempotentes a mano).

**Búsqueda**: SQLite FTS5 local (suficiente para el KG de un canal). Meilisearch
solo si el workspace crece a escala de equipo — decisión diferida.

## 5. Sustituciones del stack del PROMP

| PROMP | Decisión | Sustituto local-first | Cuándo se reconsidera |
|---|---|---|---|
| Next.js | ❌ no | Se mantiene Vite SPA (`HashRouter`) | Si el producto necesita SEO/SSR público (no es el caso) |
| Tailwind + shadcn/ui | ⏸ diferido | Se mantiene MUI v9 con tokens semánticos | Si el coste de multi-marca en MUI supera el de reescribir el layout |
| Go | ❌ no (ahora) | Python sigue siendo el motor | Si el control-plane crece tanto que Python estorba (servicio de scheduler) |
| Clean Architecture / DDD | 🟡 como guía | Capas `domain/adapters/infra` + agregados | — |
| Event Driven | 🟡 parcial | Eventos de dominio en `agent_runs` + outbox table | Con N servicios |
| PostgreSQL | 🟡 opción | SQLite por defecto | Equipos / servidor |
| Redis | 🟡 opcional | Cola local (hilo/SQLite) para desktop | Multi-proceso |
| MinIO | ❌ no | Disco local (`backend/storage/`) | Media pesada multiusuario |
| NATS | ❌ no | Bus de eventos en proceso + outbox | Multi-servicio |
| Temporal | ❌ no (ahora) | Motor de workflows DAG propio sobre la cola actual | Si los workflows necesitan multi-día, compensation y billions de retries |
| Meilisearch | ❌ no | SQLite FTS5 | Escala |
| Remotion | ⏸ opcional | ffmpeg actual (más ligero, sin Node) | Si se necesitan plantillas animadas complejas |
| FFmpeg | ✅ se mantiene | — | — |
| Docker | ✅ se mantiene (dev/deploy) | — | — |
| Kubernetes | ❌ no | No aplica a desktop | Solo si hay un servicio cloud multi-tenant |

**Justificación**: el PROMP describe un SaaS multi-tenant de nube; el producto
decidido es desktop local-first. Aplicar el stack literal obligaría a reescribir
10.611 líneas de Python y 24 TSX para obtenerothelial_los mismos resultados con
más infraestructura. La estrategia evolutiva entrega el mismo producto con 3-4
veces menos esfuerzo y sin perder lo que ya funciona.

## 6. API y eventos

- `/api/v1/*` con routers por dominio; `/api/*` actual se mantiene como alias
  durante la transición (compatibilidad con el frontend y con n8n ya configurado).
- **SSE** (`/api/v1/jobs/{id}/events`) para progreso: hoy el frontend hace
  polling a 700 ms sin backoff (`api.ts:591`), lo que en desktop es ruido de red.
- **MCP**: los agentes y workflows se exponen como tools MCP para que OpenCode,
  Claude Desktop o n8n los invoquen.
- **Webhooks**: `job.completed`, `clip.ready`, `publish.completed`,
  `publish.failed`, `agent.run.completed` → base de n8n/LangFlow.
- **Eventos de dominio** persistidos en `outbox` → replay y auditoría.

## 7. Seguridad local

| Riesgo | Mitigación |
|---|---|
| Tokens OAuth en texto plano (`users.py:28`) | Cifrado con clave del sistema operativo vía Electron `safeStorage`; clave por workspace |
| API keys en `.env` | Secreto en keychain del SO; `.env` solo para desarrollo |
| `state` OAuth sin ligar a sesión (`main.py:607`) | `state` = HMAC de `account_id + user_id + nonce` con expiración |
| Media firmada con `EDGETAPE_JWT_SECRET` | Mantener; el secreto vive en el keychain |
| Upload 2 GiB (`main.py:179`) | Límite por workspace + antivirus opcional |

## 8. ADRs (decisiones registradas)

| # | Decisión | Estado | Motivo |
|---|---|---|---|
| ADR-001 | Electron como shell | Aceptado | Reutiliza la SPA y el backend tal cual |
| ADR-002 | Python se queda como motor | Aceptado | 10.611 líneas de lógica ya afinada |
| ADR-003 | SQL para metadatos, disco para media | Aceptado | Analytics y KG necesitan consulta |
| ADR-004 | SQLite local, Postgres opcional | Aceptado | Local-first sin instalación |
| ADR-005 | `account` pasa de nombre a ID | Aceptado | Arregla idempotencia, cuotas y destinos |
| ADR-006 | Workflows: DAG propio, no Temporal | Aceptado | Temporal no aporta en local-first |
| ADR-007 | Un solo prompt registry en BD | Aceptado | Habilita A/B, replay y auditoría |
| ADR-008 | Agentes como etapas del pipeline, no sistema paralelo | Aceptado | Evita duplicar lógica |
| ADR-009 | API `/api/v1` + alias `/api` | Aceptado | Compatibilidad |
| ADR-010 | No migrar a Go/Next.js/Tailwind en el roadmap corto | Aceptado | Coste/beneficio |
