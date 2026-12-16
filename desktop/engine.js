"use strict";

/**
 * Bootstrap del motor local (FastAPI) para la app de escritorio.
 *
 * Vive aparte de `main.js` para que el mismo arranque se pueda usar desde la
 * app y desde la prueba E2E (`scripts/smoke.mjs`): si el smoke test levanta el
 * motor de otra forma, no verifica lo que el usuario tiene delante.
 *
 * En la app empaquetada el motor corre con el runtime incluido en `resources/`:
 *
 *   resources/python/   → Python standalone + dependencias del backend
 *   resources/ffmpeg/   → ffmpeg y ffprobe (el render los necesita en el PATH)
 *   resources/backend/  → el código del motor
 *
 * En desarrollo se usa el Python del sistema y el ffmpeg del PATH.
 */

const { spawn } = require("node:child_process");
const fs = require("node:fs");
const net = require("node:net");
const path = require("node:path");

const HEALTH_TIMEOUT_MS = 90_000;

/**
 * Puerto del motor en escritorio.
 *
 * Es fijo a propósito: el OAuth de YouTube/TikTok/Meta necesita un
 * `redirect_uri` estable que se pueda registrar en el panel del proveedor
 * (`http://127.0.0.1:8765/api/youtube/callback`). Con un puerto aleatorio el
 * redirect cambiaría en cada arranque y el consentimiento nunca casaría.
 */
const DEFAULT_PORT = Number(process.env.EDGETAPE_DESKTOP_PORT || 8765);

/** Rutas del runtime empaquetado dentro de un directorio de recursos. */
function enginePaths(resourcesDir) {
  const pythonDir = path.join(resourcesDir, "python");
  const candidates =
    process.platform === "win32"
      ? [path.join(pythonDir, "python.exe")]
      : [
          path.join(pythonDir, "bin", "python3"),
          path.join(pythonDir, "bin", "python3.12"),
        ];
  const python = candidates.find((candidate) => fs.existsSync(candidate)) || candidates[0];
  return {
    python,
    backendDir: path.join(resourcesDir, "backend"),
    ffmpegDir: path.join(resourcesDir, "ffmpeg"),
  };
}

/** ¿El runtime empaquetado está completo (python + ffmpeg)? */
function runtimeIsComplete(resourcesDir) {
  const { python, ffmpegDir } = enginePaths(resourcesDir);
  const ffmpeg = process.platform === "win32" ? "ffmpeg.exe" : "ffmpeg";
  return (
    fs.existsSync(python) && fs.existsSync(path.join(ffmpegDir, ffmpeg))
  );
}

function freePort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.unref();
    server.on("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const { port } = server.address();
      server.close(() => resolve(port));
    });
  });
}

/**
 * Puerto estable para el motor: el fijo si está libre, si no uno aleatorio
 * (el motor funciona ✗ pero el OAuth no ✗ → se avisa por consola ✓).
 */
async function stablePort(fixed = DEFAULT_PORT) {
  const server = net.createServer();
  server.unref();
  try {
    await new Promise((resolve, reject) => {
      server.once("error", reject);
      server.listen(fixed, "127.0.0.1", resolve);
    });
    await new Promise((resolve) => server.close(resolve));
    return { port: fixed, fixed: true };
  } catch {
    const port = await freePort();
    return { port, fixed: false };
  }
}

/** Añade el ffmpeg empaquetado al PATH del proceso hijo. */
function pathWithFfmpeg(env, ffmpegDir) {
  const key = process.platform === "win32" ? "Path" : "PATH";
  const current = env[key] || env.PATH || "";
  const parts = current.split(path.delimiter).filter(Boolean);
  const next = [ffmpegDir, ...parts.filter((p) => p !== ffmpegDir)];
  return { ...env, [key]: next.join(path.delimiter) };
}

/**
 * Levanta el motor y espera a que responda en /api/health.
 *
 * Devuelve `{ port, origin, process, stop }`. `stop()` mata el proceso hijo.
 */
async function startEngine(options = {}) {
  const {
    resourcesDir,
    userDataDir,
    env = {},
    python,
    backendDir,
    ffmpegDir,
    healthTimeoutMs = HEALTH_TIMEOUT_MS,
    extraEnv = {},
    onLog,
  } = options;

  const paths = resourcesDir ? enginePaths(resourcesDir) : {};
  const resolvedPython =
    python ||
    (paths.python && fs.existsSync(paths.python) ? paths.python : null) ||
    process.env.EDGETAPE_PYTHON ||
    (process.platform === "win32" ? "python" : "python3");
  const resolvedBackend = backendDir || paths.backendDir;
  const resolvedFfmpeg = ffmpegDir || paths.ffmpegDir;

  const { port, fixed } = await stablePort(options.port);
  if (!fixed) {
    console.warn(
      `[edgetape] el puerto ${options.port ?? DEFAULT_PORT} está ocupado: el motor usa ` +
        `${port}. El OAuth (YouTube/TikTok/Meta) no funcionará hasta que el puerto ` +
        `sea el mismo que registraste en el proveedor.`,
    );
  }
  const storage = path.join(userDataDir, "storage");
  fs.mkdirSync(storage, { recursive: true });
  const dbPath = path.join(userDataDir, "edgetape.db").replace(/\\/g, "/");

  let childEnv = {
    ...process.env,
    ...env,
    PYTHONUTF8: "1",
    PYTHONIOENCODING: "utf-8",
    EDGETAPE_STORAGE: storage,
    EDGETAPE_DATABASE_URL: `sqlite:///${dbPath}`,
    EDGETAPE_JWT_SECRET: process.env.EDGETAPE_JWT_SECRET || "edgetape-desktop-smoke-secret",
    // Sin Redis en escritorio: los jobs corren en un hilo del propio proceso.
    EDGETAPE_ASYNC_BACKEND: "inproc",
    ...extraEnv,
  };
  if (resolvedFfmpeg && fs.existsSync(resolvedFfmpeg)) {
    childEnv = pathWithFfmpeg(childEnv, resolvedFfmpeg);
  }

  const args = [
    "-m",
    "uvicorn",
    "app.main:app",
    "--host",
    "127.0.0.1",
    "--port",
    String(port),
  ];

  const child = spawn(resolvedPython, args, {
    cwd: resolvedBackend,
    env: childEnv,
    windowsHide: true,
  });

  const log = (stream) => (data) => {
    if (onLog) onLog(stream, data);
    else process[stream === "stderr" ? "stderr" : "stdout"].write(`[motor] ${data}`);
  };
  child.stdout?.on("data", log("stdout"));
  child.stderr?.on("data", log("stderr"));
  child.on("exit", (code) => {
    if (onLog) onLog("exit", `terminado (code=${code})`);
  });

  const deadline = Date.now() + healthTimeoutMs;
  let healthy = false;
  while (Date.now() < deadline) {
    if (child.exitCode !== null) break;
    try {
      const resp = await fetch(`http://127.0.0.1:${port}/api/health`);
      if (resp.ok) {
        healthy = true;
        break;
      }
    } catch {
      // todavía levanta
    }
    await new Promise((resolve) => setTimeout(resolve, 400));
  }

  if (!healthy) {
    child.kill();
    throw new Error(
      `El motor local no respondió a tiempo (revisa el runtime de Python y ffmpeg). Comando: ${resolvedPython} ${args.join(" ")}`,
    );
  }

  return {
    port,
    origin: `http://127.0.0.1:${port}`,
    process: child,
    stop() {
      if (child.exitCode === null) child.kill();
    },
  };
}

module.exports = {
  enginePaths,
  runtimeIsComplete,
  startEngine,
  freePort,
  stablePort,
  DEFAULT_PORT,
};
