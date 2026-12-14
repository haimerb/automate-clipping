# 05 — Knowledge Graph y memoria

## 1. Knowledge Graph

### 1.1 Objetivo

Convertir el conocimiento generado por un canal en **capital reutilizable**: un
tema posterior puede apoyarse en lo ya investigado, verificado y publicado.

Ejemplo del encargo:

```
Proyecto Montauk → Camp Hero → MKUltra → CIA → Guerra Fría → Stargate
```

### 1.2 Modelo de datos

```sql
kg_nodes(
  id, workspace_id, channel_id NULL,   -- NULL = conocimiento compartido del workspace
  kind,          -- entity | fact | concept | person | place | event | source | claim
  name,          -- etiqueta canónica
  slug,
  aliases_json,  -- nombres alternativos para matching
  summary,
  confidence,    -- 0..1
  provenance_json, -- [{"url":..., "title":..., "retrieved_at":..., "quote":...}]
  embedding,     -- vector (blob) o referencia a la tabla de embeddings
  status,        -- draft | verified | contradicted
  created_at, updated_at
)

kg_edges(
  id, workspace_id,
  src_id, dst_id,
  relation,      -- part_of | related_to | caused | mentions | cites | contradicts
  confidence,
  provenance_json,
  created_at
)
```

Índices: `slug` por workspace, `kind`, `embedding` (FTS5 para texto;
similaridad por coseno en Python para el volumen de un canal).

### 1.3 Construcción

1. **Research Agent** devuelve `facts[]` con `source` y `quote`.
2. **Normalización**: cada fact → nodo `claim`; sus entidades → nodos `entity`;
   se resuelven aliases con coincidencia difusa (token overlap + embedding).
3. **Relaciones**: el LLM propone aristas typed; se validan contra los nodos
   existentes (no se crea arista si `src` o `dst` no existen).
4. **Fact Check**: un nodo `claim` pasa a `verified` si ≥2 fuentes independientes
   lo sostienen; a `contradicted` si hay conflicto; queda `draft` si no.
5. **Persistencia**: todo con `provenance`. Un nodo sin fuente no se usa en
   guiones (regla dura).

### 1.4 Reutilización

- Al generar un guion, el Research Agent **primero consulta el grafo** del
  workspace/canal: si el tema y sus entidades ya existen, el prompt se enriquece
  con el resumen y las fuentes conocidas → menos investigación y más consistencia.
- Las entidades con `status=verified` se inyectan como "hechos conocidos" y el
  modelo no debe contradecirlos sin aportar fuente nueva.
- Métrica: % de nodos reutilizados en lugar de recreados.

### 1.5 Deuda a cerrar antes

El `_TOPIC_SYSTEM` actual (`ai_generate.py:292-306`) ya produce entidades y
facts: es el **semilla** del grafo. Se evolutiona: mismo prompt, salida
estructurada con `provenance`, persistencia en `kg_nodes`.

## 2. Memoria persistente por canal

### 2.1 Qué es la memoria

Cuatro capas, todas por `channel_id`:

| Capa | Tabla | Contenido | Vida |
|---|---|---|---|
| **Factual** | `channel_memories` | hechos, preferencias, restricciones, tono | larga |
| **Episódica** | `channel_history` | qué se produjo, con qué prompt, qué resultado | larga |
| **Semántica** | `kg_nodes` (channel) | grafo del canal | larga |
| **Desempeño** | `performance_feedback` | qué funcionó (métricas por clip/publicación) | media |

### 2.2 `channel_memories`

```sql
channel_memories(
  id, workspace_id, channel_id,
  kind,          -- audience | style | constraint | fact | do | avoid | language
  key,           -- p.ej. "hook_style", "cta", "audience_age"
  value,         -- texto/JSON
  source,        -- user | agent | analytics
  confidence, weight,
  created_at, updated_at
)
```

Ejemplos reales:
- `kind=constraint, key="avoid", value="no mencionar reviews de crisis"` (lo fija el
  usuario en CUENTAS).
- `kind=style, key="hook_style", value="pregunta directa en 3s"`.
- `kind=audience, key="age", value="25-34"`.

### 2.3 Perfil de audiencia

```sql
audience_profiles(
  id, workspace_id, channel_id,
  segment,            -- "nicho", "edad", "plataforma"
  traits_json,
  sample_size,
  confidence,
  updated_at
)
```

Se construye con: declaración del usuario + métricas agregadas + respuestas de
comentarios (si hay ingestión). El Growth Agent lo usa para ajustar formato,
tono y duración.

### 2.4 Learning loop

```
publish → metrics ingest → performance_feedback
       → Growth Agent (propone)  → memoria (aprobado) → próximo job usa memoria
```

**Gate humano obligatorio**: las propuestas de memoria se muestran en la UI
("Aprendizajes pendientes") y el usuario las aprueba, edita o descarta. Nada
cambia el comportamiento automáticamente sin ser acepta por la persona. Esto
evita el clásico "la IA aprende a hacer cosas raras".

Bucle opcional: además se puede optimiza automáticamente solo lo que no altera
el branding (p.ej. elegir entre 2 hooks ya aprobados, título SEO).

### 2.5 `performance_feedback`

```sql
performance_feedback(
  id, workspace_id, channel_id, job_id, clip_id, post_id NULL,
  platform, published_at,
  views, likes, comments, shares, watch_time_s, retention_pct NULL,
  earnings, currency,
  metrics_json,        -- payload crudo de la API de la plataforma
  fetched_at
)
```

Base para: ranking de formatos, detección de qué plataformas rindió, y
detección de anomalías (publicación que cayó).

## 3. Ingestión de métricas

Falta por completo (hoy es CRUD manual, `main.py:1243-1272`). Diseño:

| Plataforma | Fuente | Cadencia |
|---|---|---|
| YouTube | YouTube Analytics API + Data API (videos/analytics) | cada 6 h |
| TikTok | TikTok Business API (video list/query) | cada 12 h |
| Instagram/Meta | Instagram Graph API (media insights) | cada 12 h |
| Facebook | Facebook Graph API (video insights) | cada 12 h |
| Propio | Webhook de "clip published" +UTM | inmediato |

Implementación: un agente `Analytics` periódico (cola) que escribe
`performance_feedback`, con **idempotencia** por `(post_id, fetched_at_day)` y
guarda el payload crudo para re-procesar.

## 4. Embeddings y búsqueda

- Provider de embeddings: NVIDIA NIM (`nv-embed`) con fallback a Ollama local.
- Índice: tabla `embeddings(entity_id, model, dim, vector BLOB)` + FTS5 para
  coincidencia textual. Búsqueda híbrida (texto + vector) para el Research.
- Coste: free/embebido local. Sin dependencia de Meilisearch en el MVP.

## 5. Trabajo de Fase 2 (orden)

1. `kg_nodes`/`kg_edges` + repositorio + API de consulta.
2. Research Agent con `search_web`/`fetch_page` + `kg_query`.
3. `channel_memories` + `audience_profiles` + panel de memoria en la UI.
4. Embeddings + búsqueda híbrida.
5. `performance_feedback` + agente Analytics + conectores de métricas.
6. Growth Agent + panel "Aprendizajes pendientes" + gate humano.
7. Integración: el pipeline de guion consume memoria y KG.
