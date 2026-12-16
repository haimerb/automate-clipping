import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const DESKTOP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

function manifest() {
  return fs.readFileSync(path.join(DESKTOP, "electron-builder.yml"), "utf8");
}

/** Ficheros que electron-builder empaqueta dentro del asar. */
function archivosDelAsar() {
  const bloque = manifest().split("files:")[1]?.split("extraResources:")[0] ?? "";
  return [...bloque.matchAll(/^\s*-\s*(\S+)\s*$/gm)].map((m) => m[1]);
}

test("el manifiesto incluye los ficheros que el proceso principal necesita", () => {
  const archivos = archivosDelAsar();
  for (const necesario of ["main.js", "preload.js", "engine.js", "package.json"]) {
    assert.ok(
      archivos.includes(necesario),
      `electron-builder.yml no empaqueta ${necesario} (archivos: ${archivos.join(", ")})`,
    );
  }
});

test("el runtime del motor viaja como extraResources", () => {
  const texto = manifest();
  for (const recurso of ["build/runtime/python", "build/runtime/ffmpeg", "../backend", "../web/dist"]) {
    assert.ok(texto.includes(recurso), `falta el recurso ${recurso}`);
  }
});

test("el motor no empaqueta los secretos del repo", () => {
  const texto = manifest();
  assert.ok(texto.includes("!**/.env"), "el .env del repo no puede viajar en el paquete");
  assert.ok(texto.includes("!**/storage/**"), "el storage del repo no puede viajar en el paquete");
});
