#!/usr/bin/env node
/**
 * Construye el runtime que viaja dentro del instalador de escritorio:
 *
 *   build/runtime/python/  → Python standalone (relocatable) + dependencias
 *                             del backend instaladas
 *   build/runtime/ffmpeg/  → ffmpeg y ffprobe (el render los necesita en el PATH)
 *
 * El objetivo es que el instalador funcione en una máquina **sin Python ni
 * ffmpeg instalados**: por eso el runtime se baja, no se copia del sistema.
 *
 *   node desktop/scripts/build-runtime.mjs
 *   node desktop/scripts/build-runtime.mjs --platform linux
 *   node desktop/scripts/build-runtime.mjs --skip-ffmpeg
 *
 * Flags:
 *   --platform win32|linux|darwin   plataforma destino (por defecto, la actual)
 *   --python-version 3.12           versión de Python del runtime
 *   --out <dir>                     destino (por defecto desktop/build/runtime)
 *   --skip-python / --skip-ffmpeg  no construir esa parte
 */

import { execFileSync, spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import zlib from "node:zlib";
import { Readable } from "node:stream";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const DESKTOP = path.resolve(HERE, "..");
const REPO = path.resolve(DESKTOP, "..");

const PYTHON_RELEASES_API =
  "https://api.github.com/repos/astral-sh/python-build-standalone/releases/latest";
const FFMPEG_GYAN_URL = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip";
const FFMPEG_LINUX_URL =
  "https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-amd64-static.tar.xz";

const PLATFORM_TAGS = {
  win32: "x86_64-pc-windows-msvc",
  linux: "x86_64-unknown-linux-gnu",
  darwin: "x86_64-apple-darwin",
};

function parseArgs(argv) {
  const args = {
    platform: process.platform,
    pythonVersion: "3.12",
    out: path.join(DESKTOP, "build", "runtime"),
    skipPython: false,
    skipFfmpeg: false,
  };
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === "--platform") args.platform = argv[++i];
    else if (arg === "--python-version") args.pythonVersion = argv[++i];
    else if (arg === "--out") args.out = path.resolve(argv[++i]);
    else if (arg === "--skip-python") args.skipPython = true;
    else if (arg === "--skip-ffmpeg") args.skipFfmpeg = true;
    else if (arg === "--help" || arg === "-h") {
      console.log(
        "uso: node desktop/scripts/build-runtime.mjs [--platform win32|linux|darwin] " +
          "[--python-version 3.12] [--out dir] [--skip-python] [--skip-ffmpeg]",
      );
      process.exit(0);
    } else {
      throw new Error(`flag desconocido: ${arg}`);
    }
  }
  if (!PLATFORM_TAGS[args.platform]) {
    throw new Error(`plataforma no soportada: ${args.platform}`);
  }
  return args;
}

function log(...parts) {
  console.log("[runtime]", ...parts);
}

async function download(url, dest, { attempts = 3 } = {}) {
  // La red falla de vez en cuando ("fetch failed"): se reintenta con espera.
  let resp;
  let lastError = null;
  for (let attempt = 1; attempt <= attempts; attempt += 1) {
    try {
      log(`descargando ${url}`);
      resp = await fetch(url, {
        headers: { "user-agent": "edgetape-desktop-build" },
        redirect: "follow",
      });
      if (resp.ok) break;
      const retryable = resp.status === 403 || resp.status === 429 || resp.status >= 500;
      if (!retryable || attempt === attempts) {
        throw new Error(`descarga fallida (${resp.status}): ${url}`);
      }
      lastError = new Error(`descarga fallida (${resp.status}): ${url}`);
    } catch (err) {
      lastError = err;
      if (attempt === attempts) throw err;
    }
    const wait = 2000 * attempt;
    log(`fallo de red (${lastError?.message || err}); reintento ${attempt}/${attempts - 1} en ${wait} ms`);
    await new Promise((resolve) => setTimeout(resolve, wait));
  }
  if (!resp || !resp.ok) throw lastError || new Error(`descarga fallida: ${url}`);
  const total = Number(resp.headers.get("content-length") || 0);
  let received = 0;
  let lastLog = 0;
  const out = fs.createWriteStream(dest);
  const source = Readable.fromWeb(resp.body);
  source.on("data", (chunk) => {
    received += chunk.length;
    const pct = total ? Math.floor((received / total) * 100) : 0;
    if (pct >= lastLog + 20) {
      lastLog = pct;
      log(`  ${pct}%`);
    }
  });
  await new Promise((resolve, reject) => {
    source.on("error", reject);
    out.on("error", reject);
    out.on("finish", resolve);
    source.pipe(out);
  });
  return dest;
}

/** Extrae un ZIP usando solo Node (zlib) para no depender de unzip/PowerShell. */
function extractZip(zipPath, destDir) {
  const buf = fs.readFileSync(zipPath);
  // El directorio central está al final: se busca la firma "PK\x05\x06".
  let eocd = -1;
  for (let i = buf.length - 22; i >= 0; i -= 1) {
    if (buf.readUInt32LE(i) === 0x06054b50) {
      eocd = i;
      break;
    }
  }
  if (eocd < 0) throw new Error(`zip inválido: ${zipPath}`);
  const entries = buf.readUInt16LE(eocd + 10);
  let offset = buf.readUInt32LE(eocd + 16);

  for (let i = 0; i < entries; i += 1) {
    if (buf.readUInt32LE(offset) !== 0x02014b50) break;
    const method = buf.readUInt16LE(offset + 10);
    const compressedSize = buf.readUInt32LE(offset + 20);
    const nameLen = buf.readUInt16LE(offset + 28);
    const extraLen = buf.readUInt16LE(offset + 30);
    const commentLen = buf.readUInt16LE(offset + 32);
    const localOffset = buf.readUInt32LE(offset + 42);
    const name = buf.toString("utf8", offset + 46, offset + 46 + nameLen);
    offset += 46 + nameLen + extraLen + commentLen;

    const target = path.join(destDir, name);
    if (name.endsWith("/")) {
      fs.mkdirSync(target, { recursive: true });
      continue;
    }
    fs.mkdirSync(path.dirname(target), { recursive: true });
    const localNameLen = buf.readUInt16LE(localOffset + 26);
    const localExtraLen = buf.readUInt16LE(localOffset + 28);
    const dataStart = localOffset + 30 + localNameLen + localExtraLen;
    const data = buf.subarray(dataStart, dataStart + compressedSize);
    const content = method === 0 ? data : zlib.inflateRawSync(data);
    fs.writeFileSync(target, content);
  }
}

/** Busca un archivo por nombre dentro de un árbol (los builds lo anidan en `bin/`). */
function findFile(dir, name, depth = 0) {
  if (depth > 4) return null;
  let entries;
  try {
    entries = fs.readdirSync(dir, { withFileTypes: true });
  } catch {
    return null;
  }
  for (const entry of entries) {
    const full = path.join(dir, entry.name);
    if (entry.isFile() && entry.name === name) return full;
    if (entry.isDirectory()) {
      const found = findFile(full, name, depth + 1);
      if (found) return found;
    }
  }
  return null;
}

/** Extrae un tar (gz/xz) con el `tar` del sistema. */
function extractTar(archive, destDir, flags) {
  fs.mkdirSync(destDir, { recursive: true });
  // El `-f` debe ir pegado al archivo: si no, tar toma el argumento siguiente
  // ("-C") como un segundo archivo y aborta con "Multiple archive files".
  const res = spawnSync("tar", [...flags, "-f", archive, "-C", destDir, "--force-local"], {
    stdio: "inherit",
  });
  if (res.status !== 0) {
    throw new Error(`no se pudo extraer ${archive} (tar ${flags.join(" ")})`);
  }
}

/**
 * Extrae un `.tar.gz` en Node puro.
 *
 * El `tar` de Windows (GNU) rechaza el tarball de python-build-standalone
 * ("Multiple archive files require '-M' option"), así que el gunzip y el
 * parser de tar van dentro del script: sin depender de herramientas del
 * sistema y con el mismo resultado en Windows, Linux y macOS.
 */
function extractTarGz(archive, destDir) {
  const tar = zlib.gunzipSync(fs.readFileSync(archive));
  fs.mkdirSync(destDir, { recursive: true });
  let offset = 0;
  let longName = null;
  while (offset + 512 <= tar.length) {
    const header = tar.subarray(offset, offset + 512);
    let empty = true;
    for (const byte of header) {
      if (byte !== 0) {
        empty = false;
        break;
      }
    }
    if (empty) break;
    const name = header.toString("utf8", 0, 100).replace(/\0.*$/, "");
    const prefix = header.toString("utf8", 345, 500).replace(/\0.*$/, "");
    const size = parseInt(header.toString("utf8", 124, 136).replace(/\0.*$/, "").trim(), 8) || 0;
    const mode = parseInt(header.toString("utf8", 100, 108).replace(/\0.*$/, "").trim(), 8) || 0;
    const type = String.fromCharCode(header[156]);
    offset += 512;
    const data = tar.subarray(offset, offset + size);
    offset += Math.ceil(size / 512) * 512;

    let fullName = prefix ? `${prefix}/${name}` : name;
    if (longName) {
      fullName = longName;
      longName = null;
    }
    if (type === "L") {
      longName = data.toString("utf8").replace(/\0.*$/, "");
      continue;
    }
    if (type === "5") {
      fs.mkdirSync(path.join(destDir, fullName), { recursive: true });
      continue;
    }
    if (type === "2") {
      // Enlace simbólico: en Linux `bin/python3` apunta a `bin/python3.12`.
      const link = path.join(destDir, fullName);
      fs.mkdirSync(path.dirname(link), { recursive: true });
      try {
        fs.symlinkSync(data.toString("utf8").replace(/\0.*$/, ""), link);
      } catch {
        // Sin permisos de symlink (Windows): el fallback busca el binario real.
      }
      continue;
    }
    if (type === "0" || type === "\0" || type === "7") {
      const target = path.join(destDir, fullName);
      fs.mkdirSync(path.dirname(target), { recursive: true });
      fs.writeFileSync(target, data);
      // El bit de ejecución importa en Linux: sin él el binario no arranca.
      if (mode) {
        try {
          fs.chmodSync(target, mode & 0o777);
        } catch {
          // En Windows el modo no aplica.
        }
      }
    }
  }
}

function pythonBinary(pythonDir, platform) {
  if (platform === "win32") {
    const exe = path.join(pythonDir, "python.exe");
    return fs.existsSync(exe) ? exe : findFile(pythonDir, "python.exe") || exe;
  }
  const preferred = path.join(pythonDir, "bin", "python3");
  if (fs.existsSync(preferred)) return preferred;
  // Sin symlinks (o con symlinks rotos) se busca el interprete real.
  return findFile(pythonDir, "python3.12") || findFile(pythonDir, "python3") || preferred;
}

/**
 * Consulta la API de GitHub con reintentos.
 *
 * Sin token la API limitita a 60 peticiones/hora por IP y los runners de CI
 * comparten IP → 403 aleatorios. Con `GITHUB_TOKEN` el límite es mucho mayor;
 * los reintentos con backoff cubren el resto.
 */
async function fetchGitHub(url, { attempts = 4 } = {}) {
  const headers = { "user-agent": "edgetape-desktop-build" };
  const token = process.env.GITHUB_TOKEN || process.env.GH_TOKEN;
  if (token) headers.authorization = `Bearer ${token}`;
  let lastStatus = 0;
  for (let attempt = 1; attempt <= attempts; attempt += 1) {
    const resp = await fetch(url, { headers });
    if (resp.ok) return resp;
    lastStatus = resp.status;
    const retryable = resp.status === 403 || resp.status === 429 || resp.status >= 500;
    if (!retryable || attempt === attempts) break;
    const wait = 1500 * attempt;
    log(`GitHub respondió ${resp.status}; reintento ${attempt}/${attempts - 1} en ${wait} ms`);
    await new Promise((resolve) => setTimeout(resolve, wait));
  }
  throw new Error(`no se pudo consultar python-build-standalone (${lastStatus})`);
}

async function buildPython(platform, version, outDir) {
  const target = path.join(outDir, "python");
  fs.rmSync(target, { recursive: true, force: true });
  fs.mkdirSync(target, { recursive: true });

  log("buscando el build de Python", version, "para", platform);
  const resp = await fetchGitHub(PYTHON_RELEASES_API);
  const release = await resp.json();
  const tag = PLATFORM_TAGS[platform];
  const pattern = new RegExp(
    `^cpython-${version.replace(/\./g, "\\.")}\\.\\d+\\+[0-9]+-${tag}-install_only\\.tar\\.gz$`,
  );
  const asset = (release.assets || []).find((a) => pattern.test(a.name));
  if (!asset) {
    const disponibles = (release.assets || [])
      .map((a) => a.name)
      .filter((n) => n.includes(tag) && n.includes("install_only"))
      .slice(0, 5);
    throw new Error(
      `no hay build de Python ${version} para ${tag} en ${release.tag_name}. Disponibles: ${disponibles.join(", ")}`,
    );
  }

  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "edgetape-python-"));
  const archive = path.join(tmp, asset.name);
  await download(asset.browser_download_url, archive);
  extractTarGz(archive, tmp);

  // El tarball trae `python/` en la raíz (o `install/` en otras variantes).
  const extracted = fs.existsSync(path.join(tmp, "python", "bin")) ||
    fs.existsSync(path.join(tmp, "python", "python.exe"))
    ? path.join(tmp, "python")
    : fs.existsSync(path.join(tmp, "install"))
      ? path.join(tmp, "install")
      : tmp;
  fs.cpSync(extracted, target, { recursive: true });
  fs.rmSync(tmp, { recursive: true, force: true });

  const python = pythonBinary(target, platform);
  if (!fs.existsSync(python)) {
    throw new Error(`el runtime de Python no quedó en ${python}`);
  }

  log("instalando las dependencias del backend");
  const requirements = path.join(REPO, "backend", "requirements.txt");
  execFileSync(python, ["-m", "ensurepip", "--upgrade"], { stdio: "inherit" });
  execFileSync(
    python,
    ["-m", "pip", "install", "--no-cache-dir", "--disable-pip-version-check", "-r", requirements],
    { stdio: "inherit" },
  );
  trimPython(target, platform);
  log("python listo en", target);
  return target;
}

/**
 * Quita del runtime lo que la app no usa (pip, venv, tests, tkinter).
 *
 * El motor solo necesita los imports del backend: dejar pip y venv ahorra
 * decenas de MB en el instalador sin tocar el comportamiento.
 */
function trimPython(pythonDir, platform) {
  const libRoot =
    platform === "win32"
      ? path.join(pythonDir, "Lib")
      : path.join(pythonDir, "lib", "python3.12");
  const targets = [
    path.join(libRoot, "pip"),
    path.join(libRoot, "site-packages", "pip"),
    path.join(libRoot, "venv"),
    path.join(libRoot, "test"),
    path.join(libRoot, "lib2to3"),
    path.join(libRoot, "tkinter"),
    path.join(libRoot, "idlelib"),
    path.join(libRoot, "ensurepip"),
  ];
  for (const target of targets) fs.rmSync(target, { recursive: true, force: true });
  fs.rmSync(path.join(pythonDir, "Scripts"), { recursive: true, force: true });
  log("runtime de Python adelgazado");
}

async function buildFfmpeg(platform, outDir) {
  const target = path.join(outDir, "ffmpeg");
  fs.rmSync(target, { recursive: true, force: true });
  fs.mkdirSync(target, { recursive: true });
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "edgetape-ffmpeg-"));

  if (platform === "win32") {
    const archive = path.join(tmp, "ffmpeg.zip");
    await download(FFMPEG_GYAN_URL, archive);
    extractZip(archive, tmp);
  } else if (platform === "linux") {
    const archive = path.join(tmp, "ffmpeg.tar.xz");
    await download(FFMPEG_LINUX_URL, archive);
    extractTar(archive, tmp, ["-xJ"]);
  } else {
    throw new Error(
      "macOS no tiene build estático portable de ffmpeg en este script: instalá ffmpeg con brew y usá el ffmpeg del sistema",
    );
  }

  const wanted = platform === "win32" ? ["ffmpeg.exe", "ffprobe.exe"] : ["ffmpeg", "ffprobe"];
  for (const name of wanted) {
    const from = findFile(tmp, name);
    if (!from) {
      throw new Error(`el build de ffmpeg no incluye ${name}`);
    }
    fs.copyFileSync(from, path.join(target, name));
    if (platform !== "win32") fs.chmodSync(path.join(target, name), 0o755);
  }
  fs.rmSync(tmp, { recursive: true, force: true });
  log("ffmpeg listo en", target);
  return target;
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  fs.mkdirSync(args.out, { recursive: true });
  log("destino:", args.out, "| plataforma:", args.platform);

  if (!args.skipPython) {
    await buildPython(args.platform, args.pythonVersion, args.out);
  } else {
    log("python: omitido");
  }
  if (!args.skipFfmpeg) {
    await buildFfmpeg(args.platform, args.out);
  } else {
    log("ffmpeg: omitido");
  }
  log("runtime listo");
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main().catch((err) => {
    console.error("[runtime] error:", err?.message ?? err);
    process.exit(1);
  });
}

export {
  download,
  extractTar,
  extractTarGz,
  extractZip,
  fetchGitHub,
  findFile,
  pythonBinary,
  trimPython,
};

