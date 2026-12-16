# 09 — Roadmap

Estimaciones en **días-persona de un dev senior** (1 dev). Con 2 devs, el
calendario se reduce ~40 % (no lineal por el solapamiento de revisión).

## 1. Roadmap por fases

| Fase | Alcance | Esfuerzo | Calendario (1 dev) |
|---|---|---|---|
| **Fase 0** | Escritorio + base multi-tenant | 15-20 d | 3-4 semanas |
| **Fase 1** | Calidad del pipeline (el gap crítico) | 30-40 d | 6-8 semanas |
| **Fase 2** | Agentes + knowledge graph + memoria | 35-45 d | 7-9 semanas |
| **Fase 3** | Workflows + multi-canal + analytics + learning | 45-60 d | 9-12 semanas |
| **Fase 4** | Enterprise/equipo + plataforma de extensiones | 30-40 d | 6-8 semanas |

Total estimado: **155-205 d** hasta V1 (≈7-10 meses de 1 dev; ≈4-5 meses con
2 devs). Enterprise: +2-3 meses.

## 2. Hitos de producto

### MVP — "Se usa en mi escritorio y sale material publicable"

**Definición de hecho**: un creador instala la app, elige un tema, obtiene un
video vertical con voz, b-roll coherente con el tema, miniatura de su marca y
publica a un canal; y sube una grabación larga y obtiene clips con cortes
limpios.

Incluye:
- Shell Electron (Windows primero) + motor local — **hecho** (runtime Python +
  ffmpeg empaquetados, smoke E2E en CI).
- Pipeline `generate` con NIM/Ollama, TTS con caché, storyboard explícito,
  brand kit básico, miniaturas por plantilla — **hecho** (la edición del
  storyboard y el smart crop de imágenes quedan fuera).
- Clips: VAD + eliminación de silencios + lotes del selector LLM — **hecho**.
- Publicación a YouTube/TikTok/Meta con cola y reintentos — **parcial**: los
  destinos están, la cola con reintentos para la publicación manual está
  pendiente.
- Workspace/brand/channel + selector — **hecho**.

**No incluye**: equipos, i18n completo, KG, learning loop, editor visual.

**Métrica de éxito**: ≥70 % de clips publicables sin edición manual.

**Estado**: release `v0.2.0` (ver `docs/releases/v0.2.0.md`).

### V1 — "Es una plataforma"

- Workflows configurables + editor visual.
- Knowledge graph + memoria por canal + panel de aprendizajes.
- Analytics con ingestión real de métricas + Growth/Monetization agents.
- Multi-canal con fan-out y calendario.
- i18n (es/en/pt-BR).
- MCP + webhooks operativos (n8n, LangFlow, OpenCode).

**Métricas**: coste/video < 0,30 €, fallo duro < 2 %, ≥60 % de publicaciones
automáticas con resultado positivo, ≥30 % de nodos reutilizados.

### Enterprise — "Es operable por un equipo"

- Roles y permisos por capacidad, auditoría, SSO.
- Instalador firmado, auto-update, telemetría opt-in.
- Modo servidor para red local, sync multi-dispositivo.
- SDK de plugins (proveedores, tools, plantillas) y marketplace interno.
- Multi-idioma completo, X/LinkedIn/Blogs/Podcasts.

## 3. Estimación de complejidad

| Módulo | Complejidad | Notas |
|---|---|---|
| Shell Electron + sidecar | M | Empaquetado y ciclo de vida en Windows |
| Transporte API configurable | S | 2 ficheros |
| Schema multi-tenant + endpoints | S-M | SQL simple, migración idempotente |
| `account` → ID | M | Toca publicación, quotas, UI |
| VAD + cortes con verdad de audio | M | Silero + ffmpeg; hay que medir |
| Export sin silencios | M | Re-encodear; coste de CPU |
| Lotes del selector LLM | S-M | Reintentos y merge de resultados |
| Caché TTS + SSML | S-M | SSML depende del provider |
| Storyboard explícito | M | Cambio de contrato de render |
| Templates de miniatura | M | Motor de plantillas simple |
| Provider registry | M | Normalizar APIs heterogéneas |
| Runtime de agentes | L | Es la pieza que habilita todo lo demás |
| Knowledge graph | L | Matching de entidades + provenance |
| Memoria + learning loop | L | Diseñar el gate humano bien |
| Motor de workflows | L | DAG + reintentos + estado |
| Editor visual de workflows | M | UX
| Conectores de métricas | M | APIs heterogéneas y con permisos |
| Internacionalización | M (mucho volumen) | ~470 strings |
| Equipos/roles | M | |
| Go / Temporal / NATS / K8s | XL | **No previsto** en este roadmap |

## 4. Equipo mínimo

| Rol | Dedicación | Por qué |
|---|---|---|
| Backend/AI (1) | 100 % | Pipeline, agentes, providers |
| Frontend (1) | 100 % (desde Fase 2) | UI, i18n, editor de workflows |
| QA/DevOps (0.5) | 50 % | CI, instalador, matrices Windows/macOS/Linux |

En Fase 0-1 el mismo dev cubre backend + frontend.

## 5. Dependencias externas

| Dependencia | Riesgo | Mitigación |
|---|---|---|
| NVIDIA NIM (créditos gratuitos) | Cuotas y modelos deprecados | Registry con fallback a Groq/Ollama; caché |
| YouTube/TikTok/Meta APIs | Cambios de política, cuotas de canal | Fallback manual ya existente; cola y reintentos |
| edge-tts | Puede cambiar o caerse | gTTS y Piper local como fallback |
| ffmpeg | Versiones con filtros distintos | Fijar versión en la imagen Docker y en el instalador |
| Electron | Tamaño del instalador y Updates | electron-builder + publicación en GitHub Releases |

## 6. Cómo medimos el progreso

Instrumentación mínima desde Fase 1 (`agent_runs` + `job.stages`):

- clips detectados por minuto de material;
- % de clips con ≥1 s de silencio interno tras el fix;
- ratio de uso de provider y coste por video;
- % de videos con warning (calidad de degradación);
- tiempo por etapa (para detectar cuellos);
- % de publicaciones automáticas sin intervención manual.

## 7. Decisiones que conviene revisar en cada fase

| Fase | Decisión a revisar |
|---|---|
| 1 | ¿Sigue siendo útil Python para el motor, o el coste de `ai_generate` obliga a otro lenguaje? |
| 2 | ¿El runtime de agentes justifies su complejidad, o un DAG determinista basta? |
| 3 | ¿Temporal/NATS aportan cuando haya N workspaces en servidor? |
| 4 | ¿El modelo multi-tenant en local (SQLite) aguanta o hay que exigir Postgres? |
