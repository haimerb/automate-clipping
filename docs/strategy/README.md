# Estrategia de producto y arquitectura — edgetape

Documento índice del plan estratégico del proyecto. Todo lo que aquí se decide
está respaldado por auditoría del código real (no por intuición).

## Propósito

Transformar `automate-clipping` de una herramienta que recorta videos en clips
a una **plataforma de producción, gestión, optimización y distribución de
contenido multimedia impulsada por IA**, con **aplicación de escritorio**
(local-first) y **API first**.

Regla rectora: **no reescribir**. Se reutiliza lo que funciona, se amplía lo que
es aprovechable, se sustituye solo lo que está en la lista de deuda técnica
documentada en `01-auditoria.md`.

## Decisiones fundacionales

| Decisión | Elección | Motivo |
|---|---|---|
| Shell | **Electron** | Reutiliza la SPA Vite+MUI tal cual (`HashRouter`, `/api` relativa, `web/dist`); menor riesgo y camino más corto a escritorio. |
| Stack | **Evolutivo** (Python/FastAPI se queda) | 10.611 líneas de Python con el pipeline ya afinado. Go/Temporal/NATS/K8s son de nube multi-tenant: no aportan en local-first. |
| Ejecución | **Local-first** | Motor, datos y media en la máquina del usuario. La nube es opcional (sync, equipos, publicación). |
| IA | **NVIDIA NIM + Ollama + Groq** (gratuitos) | NIM es OpenAI-compatible: encaja con `EDGETAPE_LLM_*` ya existente. |
| Contrato | **API first** (`/api/v1` + MCP + webhooks) | Habilita n8n, LangFlow, OpenCode, MCP y sistemas externos sin lógica duplicada. |

## Documentos

| Fichero | Contenido | Entregable PROMP |
|---|---|---|
| [`PROMP.md`](PROMP.md) | Prompt maestro de la estrategia (verbatim) | — |
| [`01-auditoria.md`](01-auditoria.md) | Auditoría: fortalezas, limitaciones, deuda técnica, reutilización, riesgos | 1, 6 |
| [`02-vision.md`](02-vision.md) | Visión del producto, pipeline de 13 etapas, no-goals | 2, 15, 16, 17 |
| [`03-arquitectura.md`](03-arquitectura.md) | Arquitectura objetivo, capas, ADRs, stack y sus sustituciones | 3, 4, 19 |
| [`04-agentes.md`](04-agentes.md) | Runtime de agentes, catálogo de 17 agentes, prompt registry | 6, 7 |
| [`05-knowledge.md`](05-knowledge.md) | Knowledge graph, memoria por canal, learning loop | 8, 9 |
| [`06-multi-tenant.md`](06-multi-tenant.md) | Workspaces, marcas, canales, equipos, roles, i18n | 10, 11, 12 |
| [`07-apis.md`](07-apis.md) | `/api/v1`, MCP, webhooks, SSE, compatibilidad | 13 |
| [`08-migracion.md`](08-migracion.md) | Qué se reutiliza, amplía o sustituye; fases y criterios de salida | 4, 5 |
| [`09-roadmap.md`](09-roadmap.md) | Roadmap por fases, MVP/V1/Enterprise, complejidad | 14, 15, 16, 17, 18 |
| [`10-riesgos.md`](10-riesgos.md) | Riesgos técnicos y estrategias de mitigación | 19, 20 |

## Cómo se ejecuta el PROMP

El prompt maestro ([`PROMP.md`](PROMP.md)) es la fuente de verdad del encargo.
Para ejecutarlo:

1. Crear issue con el alcance parcial a resolver (`Closes #N`).
2. Rama desde `main`: `feature/<tema>`.
3. Leer [`01-auditoria.md`](01-auditoria.md) y verificar cada afirmación contra el
   código antes de proponer nada (el código manda sobre el documento).
4. Producir el entregable pedido y actualizar el índice de este README.
5. PR con CI verde → squash merge a `main` → borrar rama.

## Estado

| Fase | Estado | Documento |
|---|---|---|
| Auditoría | ✅ completada (2026-12-14) | `01-auditoria.md` |
| Fase 0 — escritorio + base multi-tenant | 🚧 en curso | `08-migracion.md` |
| Fase 1 — calidad del pipeline | ⏭ planificada | `08-migracion.md` |
| Fases 2-4 | ⏭ planificadas | `09-roadmap.md` |
