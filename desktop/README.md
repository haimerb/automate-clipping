# App de escritorio (Electron)

Shell de escritorio para Edgetape. **No es una segunda implementación**: el
proceso principal levanta el motor FastAPI local como proceso hijo y abre la
UI contra él, de modo que la SPA (`web/`) y la API siguen siendo las mismas.

```
┌─ Electron ───────────────────────────────┐
│ main.js                                  │
│  ├─ spawn: python -m uvicorn app.main    │
│  │         (127.0.0.1:<puerto libre>)    │
│  ├─ espera /api/health                   │
│  └─ loadURL http://127.0.0.1:<puerto>/   │
│        └─ el backend sirve web/dist      │
└───────────────────────────────────────────┘
```

## Requisitos

- **Node 20+** para instalar el shell.
- En **desarrollo**: Python 3.10+ con las dependencias del backend
  (`pip install -r backend/requirements.txt`) y ffmpeg + ffprobe en el PATH.
  En la app **empaquetada** no hace falta nada de esto: viaja el runtime.

En desarrollo el shell usa el Python del sistema. Para elegir otro:
`EDGETAPE_PYTHON=/ruta/a/python`.

## Desarrollo

```bash
cd desktop
pnpm install
pnpm start          # abre la app y levanta el motor local
```

El motor escribe en el perfil del usuario (nada en el repo):

| Dato | Ruta (Windows) |
|---|---|
| Media (jobs, exports, miniaturas) | `%APPDATA%/edgetape-desktop/storage` |
| Ajustes del modelo de lenguaje | `%APPDATA%/edgetape-desktop/storage/llm.json` |
| Base de datos (SQLite) | `%APPDATA%/edgetape-desktop/edgetape.db` |
| Secreto de la app (cifrado con `safeStorage`) | `%APPDATA%/edgetape-desktop/secret.bin` |

En desarrollo se usan los mismos datos que el backend local si definís
`EDGETAPE_STORAGE` / `EDGETAPE_DATABASE_URL` en el entorno (tienen prioridad
sobre los valores por defecto del shell).

### Puerto y OAuth

El motor escucha **siempre en el puerto 8765** (`EDGETAPE_DESKTOP_PORT` lo
cambia). Es fijo a propósito: el `redirect_uri` del OAuth
(`http://127.0.0.1:8765/api/youtube/callback`) tiene que ser **estable** para
poder registrarlo en Google Cloud / TikTok / Meta. Si el puerto está ocupado,
el motor arranca en otro libre y avisa por consola: el OAuth no funcionará
hasta registrar el URI con ese puerto.

La pantalla **Cuentas → Vincular cuenta** muestra el `redirect_uri` exacto que
usa el backend (`GET /api/oauth/redirects`) para que se copie tal cual.

### Modelo de lenguaje (sin `.env`)

El instalable nunca lleva secretos, así que el motor arranca **sin modelo de
lenguaje**: sin él no se puede escribir el guion y los videos con IA fallan.

Se configura desde la UI: **Cuentas → Modelo de lenguaje** (o desde el aviso
que sale en la pestaña **IA** de la pantalla de producción). Elegís proveedor
(Groq, NVIDIA NIM, Ollama local u OpenAI-compatible), modelo, endpoint y clave.
Queda guardado en `%APPDATA%/edgetape-desktop/storage/llm.json`; la clave nunca
se devuelve por la API (solo se informa si hay alguna).

En un servidor el `.env` sigue mandando (`EDGETAPE_LLM_*`,
`EDGETAPE_GROQ_API_KEY`, `EDGETAPE_NIM_API_KEY`, `EDGETAPE_OLLAMA_URL`): si
guardás algo en la UI, lo guardado en la app tiene prioridad.

## Build del frontend

La UI que sirve el motor es `web/dist`, así que hay que compilarlo antes:

```bash
cd web && pnpm install && pnpm build
```

## Runtime empaquetado (sidecar)

Para que el instalador funcione en una máquina **sin Python ni ffmpeg**, el
runtime se construye y se empaqueta:

```
resources/
  python/   → Python standalone (relocatable) + requirements del backend
  ffmpeg/   → ffmpeg y ffprobe
  backend/  → el motor
  web/dist/ → la UI que sirve el motor
```

```bash
cd desktop
pnpm runtime          # descarga Python standalone + ffmpeg y compila el motor
pnpm test             # tests del runtime (descarga con reintentos, extracción)
pnpm smoke            # prueba E2E con ese runtime (motor + job + export)
pnpm dist             # instalador NSIS en desktop/release/
```

`pnpm runtime` usa:

- **Python**: build *install_only* de [python-build-standalone](https://github.com/astral-sh/python-build-standalone)
  (3.12, el mismo que valida la CI) + `pip install -r backend/requirements.txt`.
- **ffmpeg**: build estático de [gyan.dev](https://www.gyan.dev/ffmpeg/builds/)
  (Windows) o de [johnvansickle.com](https://johnvansickle.com/ffmpeg/)
  (Linux). macOS no tiene build portable en el script: instalá ffmpeg con brew.

Flags útiles: `--platform linux|win32`, `--skip-python`, `--skip-ffmpeg`,
`--out <dir>`.

## Prueba E2E (smoke)

`pnpm smoke` levanta el motor **con el runtime empaquetado** y recorre el
camino completo: health, UI, registro, subida de un video de prueba generado
con el ffmpeg incluido, job completo y export del clip. Es lo que verifica que
el instalador sirve en una máquina limpia.

Sin runtime construido usa el Python del sistema (y avisa), así que también
sirve como prueba rápida en desarrollo.

## Empaquetado (Windows)

```bash
cd desktop
pnpm runtime && pnpm dist   # instalador NSIS en desktop/release/
```

`electron-builder` copia `backend/`, `web/dist/` y el runtime
(`build/runtime/{python,ffmpeg}`) como recursos. El `.env` del repo queda
**excluido** a propósito: el instalador nunca lleva secretos.

## Limitaciones conocidas (Fase 0)

- El login de OAuth se abre dentro de la ventana (no en el navegador del
  sistema): al volver, la app detecta el resultado y lleva a **Cuentas**.
  En Fase 3 se puede abrir una ventana de login propia.
- Meta y TikTok exigen un redirect `https` público; en escritorio hay que
  exponer el `127.0.0.1` con un túnel o configurar el redirect de la app.
- No hay auto-update todavía (el `dist` genera el instalador a mano).
- El instalador ronda los 200 MB comprimidos (Python + ffmpeg + motor).
