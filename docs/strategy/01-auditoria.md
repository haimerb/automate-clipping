# 01 — Auditoría del proyecto actual

Base factual sobre la que se decide. Todo lo que sigue se verificó leyendo el
código (referencias `archivo:línea`). Si algo cambia, la auditoría cambia: el
código manda sobre este documento.

## 1. Estado general

| Métrica | Valor |
|---|---|
| Módulos Python (`backend/app`) | 32 archivos · 10.611 líneas |
| Frontend (`web/src`) | 24 TS/TSX (22 prod + 2 test) |
| Endpoints REST | 50 rutas `/api` (+ 1 estática) declaradas **sin `APIRouter`**, todas en `backend/app/main.py:219-1294` |
| Tests | 26 archivos · ~5.943 líneas · ~280 funciones `test_*` |
| Dependencias | 16 pineadas en `backend/requirements.txt` + 1 opcional (`requirements-ai.txt`) |
| Tablas SQL | **2** (`users`, `linked_accounts`) — `backend/app/users.py:15-37` |
| Persistencia de negocio | JSON en disco (`backend/storage/{job_id}/`) — `backend/app/storage.py:186-282` |
| Líneas de los 5 módulos mayores | `ai_generate.py` 2.403 · `main.py` 1.312 · `media.py` 618 · `viral.py` 487 · `publish_queue.py` 478 |

## 2. Fortalezas (se reutilizan tal cual)

1. **Pipeline de render maduro**: composición por escenas con `zoompan`, grade,
   captions, TTS y música con ducking (`ai_generate.py:1840-1983`), con fallback
   a fondo animado si falla (`ai_generate.py:2349`).
2. **Cascada de recursos con degradación explícita**: Wikimedia → Pexels/Pixabay
   → FLUX → videogen → Wikimedia por oración → hero shot → fondo de marca
   (`ai_generate.py:1655-1817`), con cuotas y `Job.warning` como contrato.
3. **Publicación real a 4 plataformas**: YouTube v3 resumable, TikTok Content
   Posting API, Facebook + IG Reels, con cola persistente, reintentos, backoff y
   cuotas por cuenta (`publish_queue.py:71-461`, `youtube_publish.py`,
   `tiktok_publish.py`, `meta_publish.py`).
4. **Fallbacks de IA bien resueltos**: `Protocol` de proveedor en `llm_scorer.py:28`
   y `viral.py:74`; un `400` de Groq rota a modelos vigentes sin reintentar
   (`viral.py:69,154`); transcripción con 3 niveles (`transcriber.py`).
5. **Módulo de adaptadores ya separado**: `providers/images.py` (Cloudflare
   FLUX) y `providers/video.py` (HF image-to-video) ya son adaptadores puros
   con `Path` de salida — patrón a replicar.
6. **Frontera de API limpia**: `web/src/api.ts` centraliza todo el tráfico; **0
   componentes hacen `fetch` directo** → mover la API no toca la UI.
7. **Tests de red simulada**: `httpx.MockTransport` y `sys.modules` para yt-dlp;
   `conftest.py` fuerza SQLite y desactiva red → la suite corre sin servicios.
8. **Contrato de degradación sin silencios**: `Job.warning` acumula avisos de
   todas las capas (`ai_generate.py` → `processing.py` → `main.py`).

## 3. Limitaciones y deuda técnica (priorizada)

### P0 — Rompen la calidad percibida (el motivo de las quejas)

| # | Problema | Evidencia | Impacto |
|---|---|---|---|
| 1 | El selector LLM **solo ve los primeros 30×90 s = 45 min** y en un único request gigante | `llm_scorer.py:16,143` | En grabaciones largas, el 70% del material **nunca se analiza**. Explica clips "inconsistentes". |
| 2 | Whisper con `vad_filter=False` | `transcriber.py:106` | No hay verdad de voz: los cortes no siguen los turnos de diálogo ni descartan música/ruido. |
| 3 | Export = corte lineal `ffmpeg -ss/-t` | `media.py:88-139` | Las pausas muertas y silencios quedan **dentro** del clip. |
| 4 | TTS **sin caché** (`_fit_audio` existe sin callers) | `ai_generate.py:871` | Re-sintetiza todo en cada render: coste, latencia y voz inconsistente entre rerenders. |
| 5 | Sin SSML ni perfil de voz por canal; `EDGETAPE_TTS_RATE` global | `narration.py:68` | Todas las marcas suenan igual. |
| 6 | FLUX no recibe dimensiones; crop ciego al centro | `providers/images.py:51`, `ai_generate.py:1159` | Imágenes mal encuadradas o deformadas al objetivo. |
| 7 | Miniaturas con fútbol hardcodeado; "varianza de brillo" que suma `YAVG` | `media.py:379,192` | Miniatura incorrecta para temas no deportivos; selección por brillo medio, no por varianza. |
| 8 | La API de publicación **no usa la cola** (semáforo propio) | `main.py:999-1054` | La publicación manual se salta reintentos, cuotas y rotación. |
| 9 | `Clip.destinations` **no tiene consumidor** | `models.py:55`, `main.py:1166` | La selección multi-destino del frontend no llega al backend. |
| 10 | Idempotencia frágil: compara por **nombre** de cuenta y solo estado `publicado` | `publish.py:44,115` | Reintentar con `account=None` duplica publicación; posts `listo` no se detectan. |
| 11 | Cuota de cola indexada por `platform:account_name` sin `owner_id` | `publish_queue.py:180` | Dos usuarios con cuentas homónimas comparten cuota. |

### P1 — Bloquean la visión de plataforma

| # | Problema | Evidencia |
|---|---|---|
| 12 | Sin entidad de marca/canal/equipo: "canal" = `LinkedAccount` | `users.py:15-37`, `api.ts:138` |
| 13 | Sin versionado de prompts ni registro de runs | `ai_generate.py:99` (prompts en código) |
| 14 | Sin embeddings, grafo de conocimiento ni memoria por canal | — (no existe) |
| 15 | Sin motor de workflows ni DAG configurable | `tasks.py` (2 tareas Celery fijas) |
| 16 | Analíticas **manuales**: no hay ingestión de métricas de plataformas | `main.py:1243-1272`, `models.py:67` |
| 17 | Sin learning loop, A/B ni feedback de resultados al guion | — (no existe) |
| 18 | Sin storyboard explícito (encuadre/tiempo/recurso) | `ai_generate.py:840` |
| 19 | Sin i18n (~470 strings en español hardcodeado) | `api.ts:610`, `Upload.tsx:97` |
| 20 | Tema no parametrizable por marca (73 hex/rgba literales) | `theme.ts:33`, `App.tsx:215` |

### P2 — Deuda estructural

| # | Problema | Evidencia |
|---|---|---|
| 21 | `main.py` con 50 endpoints sin `APIRouter` | `main.py:219-1294` |
| 22 | `ai_generate.py`: 2.403 líneas mezclando guion, storyboard, assets, TTS y render | `ai_generate.py` |
| 23 | Jobs/clips/posts en JSON, escritura **no atómica** (a diferencia de la cola) | `storage.py:198,245` |
| 24 | Sin Alembic: migraciones idempotentes a mano en `db._MIGRATIONS` | `db.py:39-61` |
| 25 | OAuth tokens y `client_secret` **en texto plano**; `LinkedAccountOut` devuelve el token al cliente | `users.py:28-36`, `main.py:134` |
| 26 | `state` OAuth = `account.id` sin ligar a la sesión JWT | `main.py:607,661,717` |
| 27 | Callback OAuth redirige a `/?youtube=connected` → ruta `Upload`, no `Accounts` | `main.py:607`, `App.tsx:377` |
| 28 | Rate limit por proceso (no compartido entre workers) | `ratelimit.py:1-6` |
| 29 | Cuotas de proveedores en JSON global con `threading.Lock` (no multiproceso) | `quota.py:23-50` |
| 30 | `gradio_client` requerido por el provider HF **no está en requirements** | `providers/video.py:60` |

## 4. Mapa del pipeline actual (13 etapas de la visión)

| Etapa | Estado | Dónde |
|---|---|---|
| Investigación | 🟡 parcial: entidades/facts del modelo, **sin fuentes ni citas** | `ai_generate.py:292-347` |
| Planificación | 🟡 parcial: escenas, palabras, bloques, plataformas | `ai_generate.py:275-289,614-721` |
| Guion | 🟢 LLM-first por bloques + QA de cobertura (umbral 0,8) | `ai_generate.py:724-865` |
| Storyboard | 🟡 implícito: query visual + tipo por oración | `ai_generate.py:840-861` |
| Generación de recursos | 🟢 cascada de 7 capas con cuotas | `ai_generate.py:1655-1817` |
| Narración | 🟢 edge-tts → gTTS → sin voz, con duraciones reales | `narration.py:160-291` |
| Video | 🟢 render procedural por escenas | `ai_generate.py:1840-1983` |
| Extracción de clips | 🟡 upload/URL sí; `generate` fabrica 1 clip | `processing.py:262-312`, `ai_generate.py:178-241` |
| SEO | 🟡 título/descripción/tags + 1 tendencia | `viral.py:281-408`, `trends.py:210` |
| Publicación | 🟡 4 plataformas, sin calendario ni fan-out por canal | `publish.py:162-317` |
| Analíticas | 🔴 manual (CRUD de posts) | `main.py:1243-1272` |
| Optimización | 🔴 no existe | — |

## 5. Capa de agentes: qué hay y qué falta

**Existe**: prompts de sistema en `ai_generate.py:99,292,359,399,429,454`,
`llm_scorer.py:19`, `viral.py:19`. Protocols de proveedor. Feature flags por env.

**Falta**: registry de prompts con versión, registro de runs, tool registry,
presupuestos, métricas por etapa, replay y evaluación comparativa.

Los 17 agentes del PROMP **no son un sistema paralelo**: la mayoría encapsula
lógica que ya existe. Ver [`04-agentes.md`](04-agentes.md).

## 6. Reutilización vs sustitución

| Módulo | Decisión | Motivo |
|---|---|---|
| `scorer.py`, `media.py`, `materials.py`, `providers/*`, `youtube_publish.py`, `tiktok_publish.py`, `meta_publish.py`, `branding.py`, `youtube.py` | **Reutilizar** | Funciones puras o adaptadores sin acoplamiento a FastAPI/SQL. |
| `ai_generate.py` | **Ampliar y dividir** | La lógica vale; el monolito no. Extraer por etapa sin cambiar comportamiento. |
| `llm_scorer.py`, `viral.py` | **Ampliar** | Añadir batching de ventanas, registro de runs, registry de providers. |
| `narration.py` | **Ampliar** | Caché, SSML, perfiles de voz. |
| `publish.py`, `publish_queue.py` | **Ampliar y corregir** | Encolar también la publicación manual; IDs en vez de nombres. |
| `storage.py` (JSON) | **Sustituir por repositorio con SQL** | Los jobs/clips/posts necesitan consulta, agregación y analytics. Se mantiene el **media en disco**. |
| `main.py` | **Dividir** | `APIRouter` por dominio + `/api/v1` + OpenAPI por tags. |
| `db.py` (migraciones a mano) | **Sustituir por Alembic** | Multi-tenant + KG + memoria exigen migraciones versionadas. |
| `tasks.py` (2 tareas Celery) | **Ampliar** | Base del motor de workflows (DAG local). |
| `models.py` (Pydantic) | **Reutilizar** | DTOs existentes pasan a ser contratos versionados. |
| `web/src/components/*` | **Reutilizar** | La UI vale; se le añade selector de workspace/canal, i18n y tema por marca. |

## 7. Estado del frontend para escritorio

- SPA Vite + `HashRouter` + MUI v9; **0 `fetch` directo** en componentes; API
  centralizada en `api.ts`; build estático servido por FastAPI en `/`.
- Fricciones de escritorio: `/api` relativa (requiere cargar desde el servidor,
  no `file://`), CORS limitado a `:5173` (`main.py:160`), token JWT en
  `localStorage` sin cifrar, descargas con `<a download>` sin diálogo nativo,
  OAuth en la misma ventana, `target="_blank"` sin handler externo.
- 21 tests (18 de `publishLogic`, 3 de `Publish`); sin cobertura de `App`,
  `api.ts`, `Upload`, `Accounts`, `Dashboard`.

## 8. Conclusión de la auditoría

El proyecto **no está mal construido**: el pipeline de render, la publicación y
la degradación explícita son activos reales. El problema es que la **capa
intelectual** (qué se corta, qué se dice, qué se ve) está simplificada —una
consulta al LLM, un score heurístico, una query visual— y por eso el resultado
"pobre y cambiante". La estrategia correcta es **profundizar esa capa**, no
reemplazarla.
