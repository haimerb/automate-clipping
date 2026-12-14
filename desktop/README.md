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

- **Python 3.10+** con las dependencias del backend (`pip install -r backend/requirements.txt`).
- **ffmpeg + ffprobe** en el PATH (el render y los cortes los usa el motor).
- **Node 20+** para instalar el shell.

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
| Base de datos (SQLite) | `%APPDATA%/edgetape-desktop/edgetape.db` |
| Secreto de la app (cifrado con `safeStorage`) | `%APPDATA%/edgetape-desktop/secret.bin` |

En desarrollo se usan los mismos datos que el backend local si definís
`EDGETAPE_STORAGE` / `EDGETAPE_DATABASE_URL` en el entorno (tienen prioridad
sobre los valores por defecto del shell).

## Build del frontend

La UI que sirve el motor es `web/dist`, así que hay que compilarlo antes:

```bash
cd web && pnpm install && pnpm build
```

## Empaquetado (Windows)

```bash
cd desktop
pnpm dist          # instalador NSIS en desktop/release/
```

`electron-builder` copia `backend/` y `web/dist` como recursos. **Pendiente**
para el instalador real: empaquetar un runtime de Python (por ejemplo con
PyInstaller) en `resources/python/`, porque hoy el motor usa el Python del
sistema.

## Limitaciones conocidas (Fase 0)

- El login de OAuth se abre dentro de la ventana (no en el navegador del
  sistema): al volver, la app detecta el resultado y lleva a **Cuentas**.
  En Fase 3 se puede abrir una ventana de login propia.
- Meta y TikTok exigen un redirect `https` público; en escritorio hay que
  exponer el `127.0.0.1` con un túnel o configurar el redirect de la app.
- No hay auto-update todavía (el `dist` genera el instalador a mano).
