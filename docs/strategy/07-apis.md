# 07 — Diseño de APIs

## 1. Principios

- **API first**: la UI es un cliente. Cualquier acción posible en la UI es
  posible por API (y al revés).
- **Versionado**: `/api/v1` canónico; `/api` actual se mantiene como alias
  durante la transición (el frontend y las automatizaciones ya configuradas no
  se rompen).
- **Contratos tipados**: Pydantic (`backend/app/models.py`) como fuente única;
  OpenAPI generado; MCP exposing the same operations.
- **Errores estructurados**: `{error: {code, message, details, retryable}}`.
  Hoy el frontend solo lee `detail` (`web/src/api.ts:193-208`).
- **Progreso push**: SSE en vez de polling a 700 ms.

## 2. Superficie actual (50 endpoints, sin routers)

Hoy todo vive en `backend/app/main.py:219-1294`. Se reorganiza en routers por
dominio sin cambiar URLs:

```
/api/auth/*        register, login, me
/api/accounts/*    CRUD cuentas vinculadas + OAuth auth/callback
/api/channel/*     branding (→ /api/v1/channels/{id}/brand-kit en Fase 3)
/api/generate      creación de job IA
/api/music         pistas
/api/jobs/*        jobs, clips, export, download, preview, regenerate, reprocess
/api/clips/*       thumbs, thumbnail, metadata, publish, platforms
/api/dashboard     agregados
/api/public/*      media firmada
```

## 3. API v1 nueva

### 3.1 Workspace / marcas / canales

```
GET    /api/v1/workspaces
POST   /api/v1/workspaces
GET    /api/v1/workspaces/{ws}
PATCH  /api/v1/workspaces/{ws}
POST   /api/v1/workspaces/{ws}/members
DELETE /api/v1/workspaces/{ws}/members/{user_id}

GET    /api/v1/workspaces/{ws}/brands
POST   /api/v1/workspaces/{ws}/brands
GET    /api/v1/brands/{brand}
PATCH  /api/v1/brands/{brand}
GET    /api/v1/brands/{brand}/brand-kit
PUT    /api/v1/brands/{brand}/brand-kit

GET    /api/v1/workspaces/{ws}/channels
POST   /api/v1/workspaces/{ws}/channels
GET    /api/v1/channels/{ch}
PATCH  /api/v1/channels/{ch}
GET    /api/v1/channels/{ch}/profile
PUT    /api/v1/channels/{ch}/profile          # personalidad, prompt base, voz, estilo, objetivos
GET    /api/v1/channels/{ch}/targets          # idioma × plataforma × cuenta
PUT    /api/v1/channels/{ch}/targets
```

### 3.2 Cuentas (linked) — migración a ID

```
GET    /api/v1/accounts?workspace_id=&channel_id=
POST   /api/v1/accounts                       # devuelve id; account_name legacy
PATCH  /api/v1/accounts/{id}
DELETE /api/v1/accounts/{id}
GET    /api/v1/accounts/{id}/oauth/{platform} # url de autorización
```

### 3.3 Jobs y pipeline

```
POST   /api/v1/jobs                           # multipart / url / generate (unificado)
GET    /api/v1/jobs?workspace_id=&channel_id=&status=&limit=
GET    /api/v1/jobs/{id}
PATCH  /api/v1/jobs/{id}                      # cancelar, reasignar, editar objetivo
DELETE /api/v1/jobs/{id}
GET    /api/v1/jobs/{id}/events               # SSE: progreso por etapa
GET    /api/v1/jobs/{id}/stages               # estado por etapa del pipeline
GET    /api/v1/jobs/{id}/clips
POST   /api/v1/jobs/{id}/regenerate
POST   /api/v1/jobs/{id}/media/purge
GET    /api/v1/jobs/{id}/storyboard           # storyboard editable
PATCH  /api/v1/jobs/{id}/storyboard/{shot}    # editar plano y re-renderizar
```

### 3.4 Clips y media

```
POST   /api/v1/clips/{id}/export              # max_duration, formato, account_id
GET    /api/v1/clips/{id}/preview              # Range
GET    /api/v1/clips/{id}/download
GET    /api/v1/clips/{id}/thumbs
PUT    /api/v1/clips/{id}/thumbnail
PATCH  /api/v1/clips/{id}/metadata
PUT    /api/v1/clips/{id}/destinations         # [{platform, account_id}]
```

### 3.5 Agentes, workflows y knowledge

```
GET    /api/v1/agents                         # catálogo
POST   /api/v1/agents/{name}/run              # ejecución puntual (herramienta)
GET    /api/v1/agents/runs?job_id=
GET    /api/v1/agents/runs/{run_id}
GET    /api/v1/prompts?agent=
POST   /api/v1/prompts                        # nueva versión
GET    /api/v1/workflows
POST   /api/v1/workflows
GET    /api/v1/workflows/{id}/runs
POST   /api/v1/workflows/{id}/run
GET    /api/v1/knowledge/nodes?workspace_id=&q=
GET    /api/v1/knowledge/edges?node_id=
GET    /api/v1/channels/{ch}/memory
PUT    /api/v1/channels/{ch}/memory/{id}      # aprobar/editar memoria
GET    /api/v1/channels/{ch}/insights         # aprendizajes pendientes
```

### 3.6 Publicación y analytics

```
POST   /api/v1/publish                        # encola (no ejecuta en línea)
GET    /api/v1/publish/queue?workspace_id=
POST   /api/v1/posts/{id}/metrics              # ingestión manual o por agente
GET    /api/v1/analytics/summary?workspace_id=&channel_id=&from=&to=
GET    /api/v1/analytics/posts/{post_id}
```

## 4. Eventos y webhooks

Eventos de dominio persistidos en `outbox` y expuestos por SSE y webhook:

| Evento | Payload mínimo |
|---|---|
| `job.queued` | `job_id, workspace_id, channel_id` |
| `job.stage.completed` | `job_id, stage, agent, version, duration_ms` |
| `job.completed` | `job_id, clip_ids, warnings[]` |
| `job.failed` | `job_id, stage, error` |
| `clip.ready` | `clip_id, job_id, duration, thumbnail_url` |
| `publish.completed` | `post_id, platform, account_id, url` |
| `publish.failed` | `post_id, platform, error, retryable` |
| `agent.run.completed` | `run_id, agent, provider, model, cost, latency_ms` |

Webhook: `POST https://<host>/api/v1/webhooks/{workspace_id}` con firma HMAC,
reintentos exponenciales y dead-letter.

## 5. MCP

Servidor MCP local (expuesto por el backend) con tools:

```
edgetape.create_job(topic, channel_id, duration, platform)
edgetape.get_job(job_id)
edgetape.list_clips(job_id)
edgetape.export_clip(clip_id, format)
edgetape.publish_clip(clip_id, targets[])
edgetape.run_agent(agent, input)
edgetape.run_workflow(workflow_id, inputs)
edgetape.search_knowledge(query, workspace_id)
edgetape.get_insights(channel_id)
```

Esto habilita el uso desde OpenCode, Claude Desktop, LangFlow y n8n
(este último vía HTTP + webhook).

## 6. Compatibilidad y migración

| Estrategia | Detalle |
|---|---|
| Alias | `/api/*` sirve los mismos handlers que `/api/v1/*` durante la transición |
| Dual-read | `account` acepta ID o nombre; se resuelve por ID y se escribe ID |
| Versionado de eventos | `event.version` en el payload |
| Deprecación | `/api` se marca `deprecated` en OpenAPI; se retira en V1 |

## 7. Errores

```json
{
  "error": {
    "code": "quota_exceeded",
    "message": "Límite diario de la cuenta alcanzado (6/6).",
    "details": {"platform": "youtube", "account_id": "acc_123"},
    "retryable": true,
    "retry_after_s": 3600
  }
}
```

Códigos iniciales: `unauthorized`, `forbidden`, `not_found`, `validation_error`,
`quota_exceeded`, `rate_limited`, `provider_unavailable`, `provider_quota`,
`unsupported_media`, `render_failed`, `publish_failed`.

## 8. OpenAPI y SDK

- OpenAPI por tags: `auth`, `workspaces`, `brands`, `channels`, `accounts`,
  `jobs`, `clips`, `agents`, `workflows`, `knowledge`, `publish`, `analytics`.
- `api.ts` del frontend se genera (o se tipa) contra el esquema → el frontend
  deja de duplicar las URLs a mano (hoy las tiene en `api.ts` y en componentes).
