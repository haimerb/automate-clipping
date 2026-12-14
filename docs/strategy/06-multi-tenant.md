# 06 — Multi-tenant, multi-canal y multi-marca

## 1. Jerarquía

```
Workspace (tenant)
 ├── members (user_id, role)
 ├── brands
 │    ├── brand kit (paleta, tipografías, logos, plantillas, tono, voces)
 │    └── channels
 │         ├── channel profile (avatar, banner, personalidad, prompt base, voz, estilo, objetivos)
 │         ├── channel targets (idioma × plataforma × cuenta)
 │         ├── linked accounts (OAuth)
 │         ├── memoria + KG del canal
 │         └── jobs / clips / posts
 └── workflows, agents, prompt_versions, agent_runs (scoped al workspace)
```

## 2. Modelo SQL (Fase 0)

```sql
CREATE TABLE workspaces (
  id TEXT PRIMARY KEY, name TEXT NOT NULL,
  created_at TEXT NOT NULL, settings_json TEXT
);

CREATE TABLE workspace_members (          -- implementada como `workspace_members`
  workspace_id TEXT NOT NULL, user_id TEXT NOT NULL,
  role TEXT NOT NULL,              -- owner|admin|editor|analyst|viewer
  created_at TEXT NOT NULL,
  PRIMARY KEY (workspace_id, user_id)
);

CREATE TABLE brands (
  id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL,
  name TEXT NOT NULL, slug TEXT NOT NULL,
  brand_kit_json TEXT,             -- paleta, tipografías, logos, plantillas, tono, voces
  created_at TEXT NOT NULL
);

CREATE TABLE channels (
  id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, brand_id TEXT,
  name TEXT NOT NULL, slug TEXT NOT NULL,
  profile_json TEXT,               -- personalidad, prompt base, voz, estilo visual, objetivos
  created_at TEXT NOT NULL
);

ALTER TABLE linked_accounts ADD COLUMN workspace_id TEXT;
ALTER TABLE linked_accounts ADD COLUMN brand_id TEXT;
ALTER TABLE linked_accounts ADD COLUMN channel_id TEXT;
```

**Compatibilidad**: las columnas nuevas son nullable. Las cuentas existentes
quedan asignadas al workspace personal del usuario (migración idempotente en
`db._MIGRATIONS`, que ya es el mecanismo del proyecto).

**Estado (Fase 0, PR #72)**: implementado en `backend/app/workspaces.py`
(modelos + capabilities) y `backend/app/api_v1.py` (router `/api/v1` con
`context`, `workspaces`, `brands`, `channels` y `accounts` scoped). El
workspace personal se crea de forma perezosa (`ensure_personal_workspace`) al
registrarse, al iniciar sesión o al pedir `/api/v1/context`, y ahí se asignan
las cuentas que quedaron huérfanas. La tabla se llama `workspace_members` (no
`members`) para no chocar con nombres genéricos.


## 3. Cambio de identidad: de "nombre" a "ID"

Hoy `linked_accounts.name` es la identidad que viaja por el sistema
(`Clip.destinations[].account`, `PlatformPost.account`, `Job.auto_publish_account`).
Eso rompe idempotencia, cuotas y trazabilidad.

**Decisión (ADR-005)**: `account` pasa a ser el **ID** de `linked_accounts`.
Durante la transición se mantiene `account_name` como campo legacy en
`clips_destinations` y `posts` para no romper datos ni UIs.

**Estado (PR #74)**: implementado. `PlatformPost.account` es el ID y
`PlatformPost.account_name` el nombre legible; `UploadTask.account_id` y las
cuotas de la cola (`plataforma:<id>`) también usan el ID. La lectura es
dual-read: `publish_one` acepta ID o nombre, así que los destinos guardados
antes del cambio siguen funcionando. El frontend guarda el ID en
`Clip.destinations[].account` y muestra el nombre resuelto.

Consecuencias resueltas:
- idempotencia de publicación (`publish.py:44`) con clave `(clip, platform, account_id)`;
- cuota por cuenta con `owner_id`/workspace (`publish_queue.py:180`);
- `Clip.destinations` pasa a tener consumidor real;
- se puede distinguir "Mundo Podcast" de "Mundo Podcast (2)".

## 4. Aislamiento y autorización

- Toda entidad de negocio lleva `workspace_id`.
- Toda consulta filtra por `workspace_id` del contexto de la request.
- Roles → capacidades:

| Capacidad | owner | admin | editor | analyst | viewer |
|---|---|---|---|---|---|
| workspace.read | ✓ | ✓ | ✓ | ✓ | ✓ |
| content.create | ✓ | ✓ | ✓ | | |
| content.publish | ✓ | ✓ | ✓ | | |
| accounts.manage | ✓ | ✓ | | | |
| brands.manage | ✓ | ✓ | | | |
| analytics.read | ✓ | ✓ | ✓ | ✓ | |
| agents.run | ✓ | ✓ | ✓ | | |
| workflows.manage | ✓ | ✓ | | | |
| members.manage | ✓ | ✓ | | | |

- La API de la UI ya devuelve **404** (no 403) ante recursos ajenos
  (`main.py:207-211`): se conserva ese comportamiento.
- El token JWT actual (12 h, HS256, sin refresh) se amplía con `workspace_ids`
  y roles; para desktop, la sesión vive en el keychain del SO.

## 5. Multi-canal en el flujo

Un **canal** es la identidad de producción. Cada job pertenece a un canal y a
un workspace:

```
workspace → brand → channel → job → clips → posts → performance_feedback
```

Reglas:
- El pipeline hereda del canal: voz, estilo, idioma, brand kit, cuentas por
  destino, límites de plataforma.
- Un mismo job puede producir variantes por idioma/canal: `variants` del job
  (hoy el job produce 1 clip en `generate`; en Fase 3 se generaliza).
- Los destinos son **por canal**: `channel_targets` define qué plataformas y
  qué cuentas se usan por defecto → "publicar en todos mis canales" deja de ser
  un flujo especial.

## 6. Multi-marca

El **brand kit** es el contrato entre la marca y el motor:

```json
{
  "palette": {"primary": "#1E3A8A", "accent": "#FFC647", "background": "#0B0E14"},
  "fonts": {"display": "Hanken Grotesk", "mono": "Fragment Mono"},
  "logos": {"square": "media/brand/logo.png", "wide": "media/brand/banner.png"},
  "templates": {"thumbnail": "lower-third-v2", "intro": "none", "outro": "cta-1"},
  "tone": "directo, sin rodeos, español rioplatense",
  "voices": ["es-AR-...Neural"],
  "restricted": ["música con copyright", "menciones políticas"],
  "cta": "Suscribite al canal"
}
```

Hoy la marca vive hardcodeada: `web/src/theme.ts:33` (paleta), `media.py:379`
(miniatura con fútbol), `ai_generate.py:88-97` (4 paletas), `Branding.tsx:24`
(nombre por defecto). La migración es: **extraer cada uno de esos valores a
`brand_kit_json` con fallback al valor actual**, para no romper nada.

## 7. Multi-idioma

Hoy todo es español hardcodeado (~470 strings) y las voces son `es-MX/es-AR/es-ES`.

Plan:
1. `i18next` + `react-i18next` en el frontend, con el catálogo `es` como base
   (extracción automática de los literales existentes).
2. `locale` en `channel_targets` (por destino).
3. Pipeline: guion → TTS → subtítulos → SEO → copy en el locale del destino.
4. Knowledge graph: facts con `locale` y traducción cuando se reutilizan.
5. Formatos: fechas/números/moneda por locale (hoy fijados a `es`/`es-AR`).

Prioridad: **en** (mercado mayor) → **pt-BR** → **de/fr**.

## 8. Multi-equipo

- `members` + roles por workspace.
- Actividad por actor: `agent_runs.actor_id`, `posts.created_by`.
- Asignación de trabajo: `jobs.assigned_to` (opcional).
- Revisión/aprobación: un clip puede quedar en `pending_review` antes de
  publicar (gate humano, mismo patrón que el learning loop).

## 9. Impacto en la UI

- Selector global **workspace → marca → canal** en el header (persistente).
- Todo lo que hoy asume "mi cuenta" pasa a ser "mi canal".
- El wizard pasa a tener un paso inicial "Workspace/Canal" solo si hay >1.
- El dashboard agrega por canal y por workspace.
- El panel de memoria y el de aprendizajes pendientes son pantallas nuevas.

## 10. Orden de implementación

| Paso | Contenido | Riesgo |
|---|---|---|
| 1 | Tablas + migración idempotente + endpoints `/api/v1/workspaces|brands|channels` | Bajo |
| 2 | Asignación de cuentas a workspace/canal (sin cambiar la UI) | Bajo |
| 3 | Selector en el header + scoping de jobs | Medio |
| 4 | `account` → ID en destinos y posts (con dual-read) | Medio |
| 5 | Roles y capacidades | Medio |
| 6 | Brand kit como dato (migración de hardcodes) | Medio |
| 7 | i18n | Alto (≈470 strings) |
| 8 | Equipos: asignación, actividad, revisión | Medio |
