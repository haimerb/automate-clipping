# 08 — Mapa de migración

## 1. Regla de oro

> Cada fase debe dejar el producto **usable y mejor** que antes de empezarla.
> Si una fase solo prepara el terreno, se mezcla con la anterior.

## 2. Fase 0 — Escritorio y base multi-tenant

**Objetivo**: que el producto se pueda usar como aplicación de escritorio y que
la tenancy exista en el modelo de datos.

| Trabajo | Ficheros | Riesgo |
|---|---|---|
| Shell Electron (main, preload, packaging, sidecar Python) | `desktop/**` (nuevo) | Bajo |
| Abstracción de transporte en el frontend (`API_BASE`) | `web/src/api.ts` | Bajo |
| Fix OAuth: callback vuelve a `/#/cuentas`; `state` firmado | `web/src/App.tsx`, `web/src/components/Accounts.tsx`, `backend/app/main.py` | Bajo |
| Tablas workspace/brand/channel/member + migración idempotente | `backend/app/users.py`, `backend/app/db.py` | Bajo |
| Endpoints `/api/v1/workspaces|brands|channels|members` | `backend/app/main.py` (o nuevo `api/routers/`) | Bajo |
| Selector workspace/canal en el header | `web/src/App.tsx` | Medio |
| `account` → ID (dual-read) en destinos y posts | `backend/app/publish.py`, `models.py`, `web/src/api.ts` | Medio |

**Criterios de salida**: la app arranca como escritorio en Windows y abre un
video de prueba de punta a punta; se pueden crear workspace/marca/canal desde
la API; un job puede publicarse en una cuenta concreta identificada por ID.

## 3. Fase 1 — Calidad del pipeline (el motivo de las quejas)

**Objetivo**: que el material generado sea publicable sin retoque manual.

| # | Trabajo | Ficheros | Impacto esperado |
|---|---|---|---|
| 1 | VAD en transcripción (`vad_filter=True`) + `silencedetect` para detectar pausas | `transcriber.py`, nuevo `audio.py` | Cortes con verdad de audio — **hecho** |
| 2 | Export que **elimina silencios internos** y opcionalmente fillers | `media.py` | Clips compactos — **hecho** (fillers quedan fuera de este PR) |
| 3 | Selector LLM **por lotes** con índice global + fallback por lote | `llm_scorer.py` | Cobertura de toda la grabación — **hecho** (lotes de 12 ventanas, numeración global, score 0-100) |
| 4 | TTS: caché por hash + SSML + perfil de voz por canal | `narration.py`, `ai_generate.py` | Consistencia y coste — **hecho** (caché por hash + `EDGETAPE_VOICE_<PLATFORM>`; SSML fuera: edge-tts no acepta SSML) |
| 5 | Storyboard explícito (plano, encuadre, duración, query, recurso) | `ai_generate.py` → `domain/storyboard.py` | Control y editabilidad — **hecho** (nuevo `storyboard.py`: el LLM devuelve plano+encuadre por escena, se persiste `storyboard.json` y hay `GET /api/jobs/{id}/storyboard` + panel en la UI; la edición del storyboard queda pendiente) |
| 6 | Imágenes: dimensiones al provider + smart crop + dedupe perceptual | `providers/images.py`, `materials.py` | Encuadre correcto |
| 7 | Miniaturas: plantillas con brand kit (fin del fútbol hardcodeado) | `media.py`, `branding.py` | Miniatura correcta por marca — **hecho** (nuevo `brand_kit.py`: el canal resuelve marca → kit; el job guarda un snapshot; miniaturas y avatar usan los colores de la marca, el estilo `clean` quita rayos/partículas y el balón de fútbol se sustituye por el logo o la inicial; editor del kit en la UI) |
| 8 | Publicación manual **encola** en la cola | `main.py`, `publish.py` | Reintentos y cuotas |
| 9 | `Clip.destinations` con consumidor real (ID de cuenta) | `publish.py`, `models.py` | Multi-destino real |
| 10 | Sub-títulos SRT/VTT + timings por palabra | `media.py`, `transcriber.py` | Accesibilidad y repurposing |
| 11 | Provider registry con NIM/Ollama/Groq + cuotas por provider | nuevo `providers/llm.py` | IA gratuita sostenible — **hecho** (ver `03-arquitectura.md` §3.1) |

**Criterios de salida**: un video de 1 hora produce clips de toda la duración
del material; los clips exportados no tienen silencios > 2 s; la miniatura no
contiene elementos de otra temática; el rerender reutiliza el TTS cacheado.

**Nota de compatibilidad**: el recorte de silencios se materializa con
`trim`/`atrim` + `concat`, no con `select`/`aselect`. En ffmpeg 8.0.x el
filtro `aselect` quedó como no-op al migrar al API `activate` (bug upstream
corregido en el commit `7411e902`), lo que dejaba el audio sin recortar y
desincronizado del video. `media.cut_clip` verifica además la sincronía A/V
del resultado y, si no cuadra, rehace el corte de forma lineal.

## 4. Fase 2 — Agentes, conocimiento y memoria

**Objetivo**: que el pipeline sea componible y que el conocimiento se acumule.

| Trabajo | Ficheros |
|---|---|
| `AgentSpec`, `AgentRun`, registry, runner | nuevo `backend/app/agents/` |
| `prompt_versions` en SQL + resolución por versión | `db.py`, `agents/` |
| `tool registry` + tools iniciales | `agents/tools.py` |
| `kg_nodes`/`kg_edges` + repositorio + API | `db.py`, nuevo `repo/kg.py` |
| Research Agent (`search_web`, `fetch_page`) + `kg_query` | `agents/research.py` |
| Fact Check Agent | `agents/factcheck.py` |
| `channel_memories`, `audience_profiles` | `db.py`, nuevo `repo/memory.py` |
| Embeddings + búsqueda híbrida (FTS5 + coseno) | `providers/embedding.py` |
| Pipeline de guion consume memoria + KG | `ai_generate.py` → `domain/script.py` |

**Criterios de salida**: el mismo tema en el mismo canal reutiliza ≥30 % de los
nodos existentes; cada guion sabe qué prompt/modelo lo produjo.

## 5. Fase 3 — Workflows, publicación nativa, analytics y aprendizaje

| Trabajo | Detalle |
|---|---|
| Motor de workflows (DAG) + `workflows`/`workflow_runs` | sobre la cola actual |
| Editor visual de workflows | `web/` (React Flow o propio) |
| `channel_targets` + fan-out multi-canal | publicación simultánea a N canales |
| Calendario / programación | `scheduled_at` en la cola |
| Conectores de métricas (YT/TikTok/Meta) | `performance_feedback` |
| Growth Agent + panel "Aprendizajes pendientes" + gate humano | learning loop |
| Monetization Agent | reglas por plataforma + estimación |
| X / LinkedIn / Blogs / Podcasts | nuevos adapters de publicación |
| Variantes por idioma y por canal en un job | `job.variants` |

## 6. Fase 4 — Enterprise / equipo

- Roles granulares y permisos por capacidad (Fase 0 los crea, Fase 4 los usa).
- SSO/OIDC, auditoría de acciones, política de retención de media.
- Instalador firmado, auto-update, telemetría opt-in.
- SDK de plugins (proveedores, tools, plantillas) + marketplace interno.
- Modo servidor para uso compartido en red local (equipos pequeños).

## 7. Dependencias entre fases

```
Fase 0 ──> Fase 1 ──> Fase 2 ──> Fase 3 ──> Fase 4
  │         │           │          │
  └─────────┴───────────┴──────────┴──> Mejoras transversales:
                                       i18n, observabilidad, docs, tests
```

- i18n puede empezar en Fase 1 (extraer `es` como catálogo base) y completarse
  en Fase 2/3.
- Observabilidad (tracing de pipeline, métricas Prometheus-lite) desde Fase 1:
  es lo que permite medir si las mejoras funcionan.

## 8. Qué se amplía, qué se sustituye (resumen)

| Pieza | Decisión | Fase |
|---|---|---|
| `ai_generate.py` (2.403 líneas) | Dividir en `domain/*` sin cambiar lógica | 1-2 |
| `main.py` (1.312 líneas, 50 endpoints) | Routers por dominio + `/api/v1` | 0-2 |
| `storage.py` (JSON) | Repositorio SQL + media en disco | 0-2 |
| `db._MIGRATIONS` a mano | Alembic | 1 |
| `scorer.py` / `llm_scorer.py` | Ampliar (VAD, lotes, Contexto) | 1 |
| `media.py` | Ampliar (silencios, SRT, plantillas) | 1 |
| `narration.py` | Ampliar (caché, SSML, perfiles) | 1 |
| `publish*.py` | Ampliar y corregir (cola, IDs) | 1 |
| `providers/*` | Ampliar (llm, embedding, asr, tts, vision) | 1-2 |
| `tasks.py` | Ampliar → motor de workflows | 3 |
| `web/src/components/*` | Reutilizar + selector workspace/canal + i18n | 0-3 |
| `web/src/api.ts` | Reutilizar + transporte configurable | 0 |
| Frontend entero | **No** se toca en estructura salvo lo indicado | — |
