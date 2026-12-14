"use strict";

/**
 * Proceso principal de la app de escritorio (Electron).
 *
 * Responsabilidades:
 *  - levantar el motor local (FastAPI) como proceso hijo;
 *  - esperar a que esté sano y abrir la UI contra él (same-origin: `/api`
 *    relativa, OAuth y media siguen funcionando sin cambios);
 *  - datos y secretos en el perfil del usuario (nada en el repo);
 *  - abrir enlaces externos en el navegador del sistema.
 */

const { app, BrowserWindow, dialog, ipcMain, safeStorage, shell } = require("electron");
const { spawn } = require("node:child_process");
const crypto = require("node:crypto");
const fs = require("node:fs");
const net = require("node:net");
const path = require("node:path");

const IS_PACKAGED = app.isPackaged;
const RESOURCES = IS_PACKAGED ? process.resourcesPath : path.resolve(__dirname, "..");
const BACKEND_DIR = path.join(RESOURCES, "backend");
const HEALTH_TIMEOUT_MS = 90_000;

let mainWindow = null;
let backendProcess = null;
let backendPort = null;
let backendOrigin = null;

function userDataDir() {
  return app.getPath("userData");
}

function ensureDir(dir) {
  fs.mkdirSync(dir, { recursive: true });
  return dir;
}

/** Secreto de la app: cifrado con el keychain del sistema cuando está disponible. */
async function loadOrCreateSecret() {
  const file = path.join(userDataDir(), "secret.bin");
  const asyncAvailable =
    typeof safeStorage.isAsyncEncryptionAvailable === "function" &&
    (await safeStorage.isAsyncEncryptionAvailable());
  if (fs.existsSync(file)) {
    try {
      const raw = fs.readFileSync(file);
      if (asyncAvailable) return await safeStorage.decryptStringAsync(raw);
      if (safeStorage.isEncryptionAvailable()) return safeStorage.decryptString(raw);
      return raw.toString("utf8");
    } catch {
      // archivo corrupto: se regenera
    }
  }
  const secret = crypto.randomBytes(32).toString("hex");
  try {
    let payload;
    if (asyncAvailable) {
      payload = await safeStorage.encryptStringAsync(secret);
    } else if (safeStorage.isEncryptionAvailable()) {
      payload = safeStorage.encryptString(secret);
    } else {
      payload = Buffer.from(secret, "utf8");
    }
    fs.writeFileSync(file, payload, { mode: 0o600 });
  } catch {
    // si no se puede guardar, el secreto vive solo en memoria
  }
  return secret;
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

function pythonExecutable() {
  if (process.env.EDGETAPE_PYTHON) return process.env.EDGETAPE_PYTHON;
  if (IS_PACKAGED) return path.join(RESOURCES, "python", "python.exe");
  return process.platform === "win32" ? "python" : "python3";
}

async function waitForHealth(port) {
  const deadline = Date.now() + HEALTH_TIMEOUT_MS;
  while (Date.now() < deadline) {
    if (backendProcess && backendProcess.exitCode !== null) return false;
    try {
      const resp = await fetch(`http://127.0.0.1:${port}/api/health`);
      if (resp.ok) return true;
    } catch {
      // todavía no levanta
    }
    await new Promise((resolve) => setTimeout(resolve, 400));
  }
  return false;
}

async function startBackend() {
  const port = await freePort();
  const storage = ensureDir(path.join(userDataDir(), "storage"));
  const dbPath = path.join(userDataDir(), "edgetape.db").replace(/\\/g, "/");
  const env = {
    ...process.env,
    PYTHONUTF8: "1",
    PYTHONIOENCODING: "utf-8",
    EDGETAPE_STORAGE: storage,
    EDGETAPE_DATABASE_URL: `sqlite:///${dbPath}`,
    EDGETAPE_JWT_SECRET: await loadOrCreateSecret(),
    // Sin Redis en escritorio: los jobs corren en un hilo del propio proceso.
    EDGETAPE_ASYNC_BACKEND: "inproc",
  };
  const args = [
    "-m",
    "uvicorn",
    "app.main:app",
    "--host",
    "127.0.0.1",
    "--port",
    String(port),
  ];
  backendProcess = spawn(pythonExecutable(), args, {
    cwd: BACKEND_DIR,
    env,
    windowsHide: true,
  });
  backendProcess.stdout?.on("data", (data) => process.stdout.write(`[motor] ${data}`));
  backendProcess.stderr?.on("data", (data) => process.stderr.write(`[motor] ${data}`));
  backendProcess.on("exit", (code) => {
    console.log(`[motor] terminado (code=${code})`);
  });
  const healthy = await waitForHealth(port);
  if (!healthy) {
    throw new Error("El motor local no respondió a tiempo (revisá que Python y ffmpeg estén instalados).");
  }
  return port;
}

function stopBackend() {
  if (!backendProcess) return;
  backendProcess.kill();
  backendProcess = null;
}

async function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1440,
    height: 900,
    minWidth: 1024,
    minHeight: 700,
    backgroundColor: "#0B0E14",
    show: false,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });

  mainWindow.once("ready-to-show", () => mainWindow.show());

  // Los enlaces con target="_blank" (publicaciones, docs) van al navegador.
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (url.startsWith("http://") || url.startsWith("https://")) shell.openExternal(url);
    return { action: "deny" };
  });

  try {
    backendPort = await startBackend();
    backendOrigin = `http://127.0.0.1:${backendPort}`;
  } catch (err) {
    dialog.showErrorBox("Edgetape no pudo arrancar", String(err?.message ?? err));
    app.quit();
    return;
  }

  // La UI se sirve desde el propio motor: mismo origen, `/api` relativa,
  // media con token y callbacks de OAuth sin cambios en el frontend.
  await mainWindow.loadURL(`${backendOrigin}/`);
}

ipcMain.handle("edgetape:open-external", async (_event, url) => {
  if (typeof url !== "string" || !/^https?:\/\//i.test(url)) return false;
  await shell.openExternal(url);
  return true;
});

ipcMain.handle("edgetape:reveal-storage", async () => {
  const dir = path.join(userDataDir(), "storage");
  ensureDir(dir);
  const err = await shell.openPath(dir);
  return err ? null : dir;
});

ipcMain.handle("edgetape:info", async () => ({
  version: app.getVersion(),
  origin: backendOrigin,
  storage: path.join(userDataDir(), "storage"),
  packaged: IS_PACKAGED,
}));

app.whenReady().then(() => {
  createWindow();
  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
  });
});

app.on("window-all-closed", () => {
  if (process.platform !== "darwin") app.quit();
});

app.on("before-quit", stopBackend);
app.on("will-quit", stopBackend);
process.on("exit", stopBackend);
