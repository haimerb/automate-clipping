# 10 — Riesgos y recomendaciones

## 1. Riesgos técnicos

| # | Riesgo | Prob. | Impacto | Mitigación | Señal temprana |
|---|---|---|---|---|---|
| R1 | **OAuth en escritorio**: TikTok/Meta exigen redirect `https` público; Google y TikTok tienen reglas distintas por modo | Alta | Alta | Loopback `127.0.0.1` para Google; túnel opcional (cloudflared) para Meta/TikTok; `state` firmado con expiración | Primer callback real fallando en dev |
| R2 | **Cuotas de IA gratuita**: NIM/Groq limitan RPM/TPM y retiran modelos | Alta | Media | Provider registry con fallback, caché agresiva (TTS, embeddings, research), jobs fuera de pico | 429/400 de modelo |
| R3 | **Spaghetti en `ai_generate.py`** (2.403 líneas) al añadir agentes | Media | Alta | Dividir por etapa en Fase 1 **antes** de meter agentes; tests por etapa | Diff > 300 líneas en un archivo |
| R4 | **Migración de datos**: JSON → SQL con usuarios y jobs existentes | Media | Alta | Dual-read, migración idempotente, export/import, script de verificación | Conteos que no cuadran |
| R5 | **Doble motor** (web y escritorio) que se diverjan | Media | Media | Una sola SPA + un solo backend; el shell no tiene lógica de negocio | Lógica en `desktop/` |
| R6 | **Secretos en claro** (OAuth tokens, API keys) | Alta | Alta | `safeStorage` del SO + cifrado por workspace; `.env` solo en dev | Revisión de `users.py:28` |
| R7 | **Coste de render** al activar audio real y clips sin silencios (re-encode) | Media | Media | ffmpeg con preset rápido, processing por lote, queue con concurrencia adaptativa | Tiempo de job > 2× |
| R8 | **Calidad de Cuts**: VAD puede cortar respiraciones o palabras | Media | Media | Ajustes finos (min silence, padding) + golden set + evaluación | Clips con final de palabra cortado |
| R9 | **Prompts versionados sin evaluación** → mejoras a ciegas | Media | Alta | Golden set (10-20 casos) + métricas offline antes de cambiar un prompt | "Antes funcionaba mejor" sin datos |
| R10 | **Deuda de UI**: rediseño de Tailwind/shadcn a destiempo | Media | Media | ADR-010: no migrar ahora; multi-marca vía tokens semánticos | Queja de "toca 40 ficheros para un color" |
| R11 | **Instalador Windows** (firma, AV, permisos) | Media | Media | Empaquetar con electron-builder; firma con cert de OV; documentar exclusiones | Falsos positivos de Defender |
| R12 | **Dependencia de un solo proveedor** (Groq decommissionó modelos) | Media | Alta | Ya resuelto en `viral.py:69`; replicar en el registry | `400 model_decommissioned` |
| R13 | **Scope creep**: 13 etapas × 17 agentes × 8 plataformas | Alta | Alta | Reglas de no-goals (`02-vision.md`); fases con criterio de salida; MVP acotado | Phase 1 dragging |
| R14 | **Pérdida de contexto en sesiones largas de desarrollo** | Media | Media | `docs/strategy/` + `AGENTS.md` actualizado + criterios de salida por fase |—" |

## 2. Riesgos de producto

| # | Riesgo | Mitigación |
|---|---|---|
| P1 | El usuario no cambia de herramienta porque la app de escritorio "pesa" | Instalar < 2 min, arranque < 10 s, media local sin subir a la nube |
| P2 | La calidad sigue sin mejorar lo suficiente y se percibe como "IA genérica" | Fase 1 como gate: no pasar a agentes sin cumplir los criterios de salida de calidad |
| P3 | Multi-canal/multimarca se percibe como complejidad innecesaria para el usuario solo | El selector tiene un default (último usado) y se puede ocultar si hay 1 |
| P4 | El learning loop asusta (la IA cambia sola) | Gate humano explícito + historial visible de lo aprendido |
| P5 | Competir con plataformas de social ya programadas | No publicar "en su lugar": publicar con datos propios y aprender |

## 3. Recomendaciones estratégicas

1. **Prioridad absoluta: Fase 1 (calidad) antes que la arquitectura nova.**
   El mayor riesgo del producto no es la arquitectura, es que el material
   generado no sea publicable. Un pipeline que corta bien y muestra imágenes
   coherentes vale más que diez agentes.
2. **Electron + el backend actual, sin reescribir.** La tentación del stack
   del PROMP (Go, Next.js, Temporal, K8s) es real: todo eso optimiza un
   SaaS multi-tenant con carga. Aquí hay **un usuario por máquina**.
3. **La memoria y el grafo son la moat real.** La parte difícil de replicar no
   es renderizar: es el conocimiento acumulado por canal y el learning loop.
   Empezar pronto (Fase 2) compensa.
4. **Datos > features.** El producto ya tiene 50 endpoints y 26 archivos de
   test; lo que le falta es **profundidad de datos** (métricas, memoria,
   provenance). Priorizar ingestión de métricas desde la Fase 1.
5. **Todo agente debe ser auditable.** `agent_runs` desde el primer día: es lo
   que permite A/B de prompts, control de coste y confianza del usuario.
6. **Provider registry antes que más providers.** Hoy la lógica de fallback
   está dispersa (Groq en `viral.py`, stock en `materials.py`, imágenes en
   `ai_generate.py`): centralizarla reduce el coste de integrar NIM/Ollama.
7. **Métricas de producto desde el primer release.** Sin viewers/likes/ganancias
   reales, el learning loop del año que viene no tendrá con qué trabajar.
8. **Free-tier como restricción de diseño, no como un lujo.**
   La cascada de degradación que ya existe (`Job.warning`) es un activo: la
   plataforma debe funcionar con 0 € y avisar qué se perdió.
9. **Conservar el motor procedural y añadir storyboard, no al revés.** El
   render actual (`zoompan` + escenas) es sólido; el storyboard lo hace
   controlable y editable.
10. **Un solo PR = un cambio verificable.** El repo ya tiene CI con pytest +
    vitest; cada fase se divide en PRs con criterio de aceptación medible.

## 4. Decisiones ya tomadas (recap)

| Decisión | Elección | Motivo |
|---|---|---|
| Shell | Electron | Reutiliza SPA y backend tal cual |
| Stack | Evolutivo (Python) | Sin reescritura; Go/Temporal/K8s no aportan en local-first |
| Ejecución | Local-first | Coste cero, offline, acceso al disco |
| IA | NIM + Ollama + Groq | Gratuito; NIM es OpenAI-compatible (encaja con `EDGETAPE_LLM_*`) |
| Contrato | API first + MCP + webhooks | Integrable con n8n/LangFlow/OpenCode |
| Datos | SQL para metadatos, disco para media | Analytics, KG y multi-tenant necesitan consulta |
| Identidad de cuentas | `account` → ID | Arregla idempotencia, cuotas y destinos |
| Agents | Etapas tipadas y versionadas, no sistema paralelo | Evita duplicar lógica |
