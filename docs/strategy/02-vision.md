# 02 — Visión del producto

## 1. Norte

> **Un sistema operativo para creadores de contenido**: desde un tema hasta la
> publicación y el aprendizaje, multi-marca, multi-canal, multi-idioma y
> multi-equipo, desde una sola aplicación de escritorio.

No vendemos "recortar videos". Vendemos **la línea de producción completa** de
una marca, con memoria de lo que funcionó.

## 2. De qué.va el producto hoy → de qué va

| Hoy | Mañana |
|---|---|
| Un usuario, N cuentas | Workspace → marcas → canales → equipos con roles |
| Un pipeline fijo de 2 ramas (`upload`/`generate`) | 13 etapas componibles y configurables |
| Un guion por job | Storyboard editable + base de conocimiento reutilizable |
| Material de stock por job | Biblioteca de assets por marca, con memoria |
| Publicación manual | Workflow de publicación con calendario y fan-out |
| Métricas a mano | Ingestión de métricas + learning loop |

## 3. Pipeline de 13 etapas

```
INVESTIGACIÓN      fuentes, hechos, citas, grafo        → Research/ Knowledge/ Fact-check
PLANIFICACIÓN      ángulo, audiencia, formato, duración  → Planning
GUION              estructura, hook, ritmo, CTA         → Script/ Story
STORYBOARD         plano, encuadre, duración, query      → Storyboard
RECURSOS           imagen/video/foto por plano           → Image/ Video
NARRACIÓN          voz, tono, pausas, música             → Voice
VIDEO              render por storyboard + brand kit     → Video
CLIPS              cortes con verdad de audio            → Clip Extraction
SEO                título, descripción, tags, hashtags  → SEO
PUBLICACIÓN        multi-canal, cola, calendario        → Publishing
ANALÍTICAS         vistas, retención, interacción       → Analytics
OPTIMIZACIÓN       qué funcionó → qué cambia mañana      → Growth/ Monetization
```

**Regla de diseño**: cada etapa es un **agente** con entrada/salida tipada,
versionada y registrada. El pipeline es la composición por defecto de esos
agentes; un workflow de usuario es otra composición.

## 4. Multi-canal / multi-marca / multi-idioma / multi-equipo

### Canal
Es la unidad de identidad y de memoria: avatar, banner, paleta, tipografías,
personalidad, prompt base, voz, estilo visual, objetivos, audiencia, idiomas,
cuentas conectadas, memoria y knowledge graph.

Un canal produce contenido; una marca agrupa canales; un workspace agranda
marcas; un equipo opera dentro de un workspace.

### Marca
Define el **brand kit** consumible por el render: paleta, tipografías, logos,
plantillas de miniatura,Lower-thirds, intro/outro, tono de copy, voces
permitidas, restrictions (qué no mencionar). Hoy el tema está hardcodeado en
`web/src/theme.ts` y en funciones del render; la marca lo vuelve dato.

### Idioma
El idioma es una propiedad del **canal por destino** (un canal puede emitir en
es y en en). Afecta a: guion, TTS, subtítulos, SEO y copy de publicación.
Se implementa con i18n en el frontend (`i18next`) + `locale` en el pipeline
(+BCP 47 en `channel_targets`).

### Equipo
Roles: `owner`, `admin`, `editor`, `analyst`, `viewer`. Permisos por capacidad
(no por endpoint): `workspace.read`, `content.create`, `content.publish`,
`accounts.manage`, `billing.read`.

## 5. No-goals (para no derivar)

- **No** ser un editor NLE completo (competir con Premiere/Resolve).
- **No** ser una suite de ofimática (Docs/Sheets) — la evidencia multimedia es
  el objeto central, el resto son widgets.
- **No** un SaaS multi-tenant con billing porGB en el MVP: desktop-first.
- **No** reescribir el motor de render ni los clientes de publicación.
- **No** un "chat con IA" genérico: la IA trabaja **dentro** de un pipeline
  determinista y auditable.

## 6. Métricas norte

| Métrica | Objetivo (V1) | Por qué |
|---|---|---|
| Clips publicables sin edición manual | > 70 % | Mide la calidad real del pipeline. |
| Tiempo de tema → primer video | < 8 min | Mide la velocidad del pipeline. |
| Coste por video generado | < 0,30 € (gratuitos) | Viabilidad económica. |
| Tasa de fallo duro (job sin salida utilizable) | < 2 % | Fiabilidad. |
| Publicaciones automáticas con resultado correcto | > 60 % | Prueba del learning loop. |
| Reutilización de knowledge graph | > 30 % de los topics | Eficiencia del conocimiento. |

## 7. La app de escritorio

**Por qué escritorio**: el creator trabaja con archivos locales, y  videos
largos, y renderiza localmente (ffmpeg, TTS, stock). El escritorio da acceso
directo al disco, rendimiento, funcionamiento offline y **coste cero de
infraestructura** (clave para un producto free-tier-first).

**Responsabilidades del shell Electron**:
- ciclo de vida del motor local (sidecar Python) y del worker de jobs;
- diálogos nativos (abrir carpeta de destino, guardar export);
- notificaciones de fin de job;
- cifrado de secretos con `safeStorage` (API keys, tokens OAuth);
- auto-update y telemetría opt-in.

**Responsabilidades de la web**: todo el producto (UI + API + motor). La misma
SPA sirve para navegador y escritorio; no habrá dos aplicaciones.

## 8. Estrategia de IA gratuita y sostenible

| Necesidad | Opción gratuita prioritaria | Alternativa |
|---|---|---|
| Razonamiento / guion / research | **NVIDIA NIM** (OpenAI-compatible, créditos) | Groq, Ollama local, OpenAI-compatible |
| Embeddings + rerank | **NVIDIA NIM** (`nv-embed` / rerank) | Ollama embeddings, FTS5 local |
| ASR | Groq Whisper / faster-whisper local | NVIDIA Parakeet (verificar disponibilidad) |
| TTS | **edge-tts** | Piper local (offline), gTTS (último recurso) |
| Imágenes | Wikimedia + Pexels/Pixabay | FLUX vía Cloudflare (cuota), HF ZeroGPU (6/día) |
| Video IA | HF image-to-video (6/día) | videogen (HF/Replicate/FAL, de pago) |

Regla: **el registry de providers** (ver [`03-arquitectura.md`](03-arquitectura.md))
expone capacidades, cuota y coste por proveedor, y el pipeline degrada en
cascada cuando uno se agota — hoy esa lógica existe dispersa en el código.
