#!/usr/bin/env node
/**
 * Prueba E2E del runtime de escritorio.
 *
 * Levanta el motor local con el runtime empaquetado (el mismo que viaja en el
 * instalador) y recorre el camino completo de un usuario:
 *
 *   1. el motor responde en /api/health;
 *   2. la UI se sirve desde el mismo origen;
 *   3. se registra un usuario;
 *   4. se sube un video de prueba (generado con el ffmpeg incluido);
 *   5. el job termina y devuelve clips;
 *   6. se exporta un clip y el archivo existe.
 *
 * Si el runtime no está construido, usa el Python del sistema (modo
 * desarrollo) y avisa.
 *
 *   node desktop/scripts/smoke.mjs
 *   node desktop/scripts/smoke.mjs --keep     # no borra el perfil temporal
 */

import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

import engine from "../engine.js";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const DESKTOP = path.resolve(HERE, "..");
const REPO = path.resolve(DESKTOP, "..");

function parseArgs(argv) {
  const args = { keep: false };
  for (const arg of argv) {
    if (arg === "--keep") args.keep = true;
    else if (arg === "--help" || arg === "-h") {
      console.log("uso: node desktop/scripts/smoke.mjs [--keep]");
      process.exit(0);
    } else throw new Error(`flag desconocido: ${arg}`);
  }
  return args;
}

function log(...parts) {
  console.log("[smoke]", ...parts);
}

function fail(message) {
  throw new Error(message);
}

/** Crea un enlace o copia una ruta dentro del perfil de recursos. */
function linkOrCopy(from, to) {
  fs.mkdirSync(path.dirname(to), { recursive: true });
  if (fs.existsSync(to)) return;
  try {
    fs.symlinkSync(from, to, process.platform === "win32" ? "junction" : "dir");
  } catch {
    fs.cpSync(from, to, { recursive: true });
  }
}

/**
 * Copia el backend sin su `.env`: la prueba tiene que correr sin las claves
 * reales del repo (ni con llamadas a la red) y sin filtrar secretos.
 */
function copyBackend(from, to) {
  fs.mkdirSync(to, { recursive: true });
  fs.cpSync(from, to, {
    recursive: true,
    filter: (src) => {
      const base = path.basename(src);
      if (base === "__pycache__" || base === ".env" || base.endsWith(".pyc")) return false;
      return true;
    },
  });
}

function prepareResources(runtimeDir, workDir) {
  const resources = path.join(workDir, "resources");
  fs.mkdirSync(resources, { recursive: true });
  copyBackend(path.join(REPO, "backend", "app"), path.join(resources, "backend", "app"));
  const dist = path.join(REPO, "web", "dist");
  if (fs.existsSync(dist)) {
    linkOrCopy(path.join(REPO, "web"), path.join(resources, "web"));
  }
  const packaged = engine.runtimeIsComplete(runtimeDir);
  if (packaged) {
    linkOrCopy(path.join(runtimeDir, "python"), path.join(resources, "python"));
    linkOrCopy(path.join(runtimeDir, "ffmpeg"), path.join(resources, "ffmpeg"));
    log("runtime empaquetado:", runtimeDir);
  } else {
    log("runtime empaquetado no encontrado; se usa el Python del sistema");
  }
  return { resources, packaged };
}

function ffmpegBinary(resources, packaged) {
  const name = process.platform === "win32" ? "ffmpeg.exe" : "ffmpeg";
  if (packaged) {
    const local = path.join(resources, "ffmpeg", name);
    if (fs.existsSync(local)) return local;
  }
  return name;
}

function makeTestVideo(ffmpeg, outPath) {
  execFileSync(
    ffmpeg,
    [
      "-y", "-hide_banner", "-loglevel", "error",
      "-f", "lavfi", "-i", "testsrc2=duration=60:size=640x360:rate=25",
      "-f", "lavfi", "-i", "sine=frequency=330:duration=60",
      "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
      "-c:a", "aac", "-shortest", outPath,
    ],
    { stdio: "inherit" },
  );
}

async function api(base, route, options = {}) {
  const resp = await fetch(`${base}${route}`, options);
  const text = await resp.text();
  let body = null;
  try {
    body = text ? JSON.parse(text) : null;
  } catch {
    body = text;
  }
  return { status: resp.status, body };
}

async function waitForJob(base, jobId, token, timeoutMs = 240_000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const { status, body } = await api(base, `/api/jobs/${jobId}`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    if (status !== 200) fail(`el job no se pudo leer (${status}): ${JSON.stringify(body)}`);
    if (body.status === "done" || body.status === "failed") return body;
    await new Promise((resolve) => setTimeout(resolve, 1000));
  }
  fail("el job no terminó dentro del tiempo esperado");
}

/** Sube el video de prueba y espera a que el job termine. */
async function runJob(base, token, ffmpeg, workDir, attempt) {
  const video = path.join(workDir, `prueba-${attempt}.mp4`);
  makeTestVideo(ffmpeg, video);
  const bytes = fs.statSync(video).size;
  if (bytes < 1000) fail("el video de prueba no se generó");
  log(`video de prueba generado con ${ffmpeg} (${Math.round(bytes / 1024)} KB)`);

  const form = new FormData();
  form.append("file", new Blob([fs.readFileSync(video)], { type: "video/mp4" }), `prueba-${attempt}.mp4`);
  const created = await api(base, "/api/jobs", {
    method: "POST",
    headers: { Authorization: `Bearer ${token}` },
    body: form,
  });
  if (created.status !== 202) {
    fail(`la subida falló (${created.status}): ${JSON.stringify(created.body)}`);
  }
  const jobId = created.body.id;
  log("job creado:", jobId);

  const job = await waitForJob(base, jobId, token);
  if (job.status !== "done") {
    fail(`el job terminó en ${job.status}: ${job.error || "sin detalle"}`);
  }
  log("job listo:", job.status, "| clips:", job.clip_count);

  const clips = await api(base, `/api/jobs/${jobId}/clips`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (clips.status !== 200 || !Array.isArray(clips.body)) {
    fail(`no se pudieron leer los clips (${clips.status}): ${JSON.stringify(clips.body)}`);
  }
  return { jobId, clips: clips.body };
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  const runtimeDir = path.join(DESKTOP, "build", "runtime");
  const workDir = fs.mkdtempSync(path.join(os.tmpdir(), "edgetape-smoke-"));
  const { resources, packaged } = prepareResources(runtimeDir, workDir);
  const userData = path.join(workDir, "profile");
  fs.mkdirSync(userData, { recursive: true });

  let engineHandle = null;
  try {
    engineHandle = await engine.startEngine({
      resourcesDir: resources,
      userDataDir: userData,
      env: {
        EDGETAPE_MOCK_TRANSCRIBE: "1",
        EDGETAPE_ASYNC_BACKEND: "inproc",
        EDGETAPE_RATE_LIMIT: "0",
        EDGETAPE_TRENDS: "0",
        EDGETAPE_TOPIC_PLAN: "0",
        EDGETAPE_TOPIC_QA: "0",
        // Sin IA externa: la prueba no puede depender de la red ni de claves.
        EDGETAPE_LLM_MODEL: "",
        EDGETAPE_LLM_API_KEY: "",
        EDGETAPE_LLM_BASE_URL: "",
        EDGETAPE_LLM_PROVIDERS: "",
        EDGETAPE_NIM_API_KEY: "",
        EDGETAPE_GROQ_API_KEY: "",
        NVIDIA_API_KEY: "",
        EDGETAPE_OLLAMA_PROBE: "0",
      },
    });
    const base = engineHandle.origin;
    log("motor arriba en", base);

    const health = await api(base, "/api/health");
    if (health.status !== 200) fail(`/api/health respondió ${health.status}`);
    log("health ok:", JSON.stringify(health.body));

    const home = await api(base, "/");
    if (home.status !== 200) fail(`la raíz respondió ${home.status}`);
    const homeText = typeof home.body === "string" ? home.body : JSON.stringify(home.body);
    const uiServed = homeText.toLowerCase().includes("<!doctype html");
    log(uiServed ? "UI servida (web/dist)" : "sin web/dist: el motor responde el aviso de build");

    const email = `smoke-${Date.now()}@edgetape.local`;
    const register = await api(base, "/api/auth/register", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ email, password: "smoke-pass-123", name: "Smoke" }),
    });
    if (register.status !== 201) {
      fail(`el registro falló (${register.status}): ${JSON.stringify(register.body)}`);
    }
    const token = register.body.access_token;
    log("usuario registrado:", email);

    const ffmpeg = ffmpegBinary(resources, packaged);
    // La transcripción mock es determinista según la ruta del archivo: cada
    // intento usa otro nombre y, por lo tanto, otro guion. Se reintenta
    // porque el score heurístico a veces no encuentra un clip publicable.
    let jobId = null;
    let clips = [];
    for (let attempt = 1; attempt <= 4 && clips.length === 0; attempt += 1) {
      const result = await runJob(base, token, ffmpeg, workDir, attempt);
      jobId = result.jobId;
      clips = result.clips;
      if (clips.length === 0) {
        log(`intento ${attempt}: el heurístico no encontró clips; se reintenta`);
      }
    }
    if (clips.length === 0) {
      fail("ningún intento produjo clips");
    }
    log("clips:", clips.length);

    const clipId = clips[0].id;
    const exported = await api(base, `/api/jobs/${jobId}/clips/${clipId}/export`, {
      method: "POST",
      headers: { Authorization: `Bearer ${token}` },
    });
    if (exported.status !== 200) {
      fail(`el export falló (${exported.status}): ${JSON.stringify(exported.body)}`);
    }
    if (!exported.body?.exported) fail("el clip no quedó marcado como exportado");

    const exportsDir = path.join(userData, "storage", jobId, "exports");
    const files = fs.existsSync(exportsDir) ? fs.readdirSync(exportsDir) : [];
    if (files.length === 0) fail("no se generó ningún archivo de export");
    const total = files.reduce((acc, f) => acc + fs.statSync(path.join(exportsDir, f)).size, 0);
    if (total < 1000) fail("el archivo de export está vacío");
    log(`export ok: ${files.join(", ")} (${Math.round(total / 1024)} KB)`);

    log("SMOKE OK");
  } finally {
    if (engineHandle) engineHandle.stop();
    if (!args.keep) {
      // El motor recién detenido puede dejar la base de datos bloqueada un
      // instante: la limpieza no debe tapar el resultado de la prueba.
      await new Promise((resolve) => setTimeout(resolve, 800));
      try {
        fs.rmSync(workDir, { recursive: true, force: true, maxRetries: 3 });
      } catch {
        log("perfil temporal sin borrar:", workDir);
      }
    } else {
      log("perfil conservado en", workDir);
    }
  }
}

main().catch((err) => {
  console.error("[smoke] FALLO:", err?.message ?? err);
  process.exit(1);
});
