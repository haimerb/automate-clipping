import assert from "node:assert/strict";
import test from "node:test";

import { fetchGitHub } from "./build-runtime.mjs";

const URL_FALLA = "https://api.github.com/repos/astral-sh/python-build-standalone/releases/latest";

function conRespuestas(statuses, cuerpo = "{}") {
  const llamadas = [];
  const original = globalThis.fetch;
  globalThis.fetch = async (url, options) => {
    llamadas.push({ url, options });
    const status = statuses[Math.min(llamadas.length - 1, statuses.length - 1)];
    return {
      ok: status >= 200 && status < 300,
      status,
      json: async () => JSON.parse(cuerpo),
    };
  };
  return { llamadas, restaurar: () => { globalThis.fetch = original; } };
}

test("reintenta cuando GitHub responde 403", async () => {
  const { llamadas, restaurar } = conRespuestas([403, 403, 200]);
  try {
    const resp = await fetchGitHub(URL_FALLA, { attempts: 4 });
    assert.equal(resp.status, 200);
    assert.equal(llamadas.length, 3, "debería reintentar hasta que responda bien");
  } finally {
    restaurar();
  }
});

test("reintenta ante 429 y 500", async () => {
  const { llamadas, restaurar } = conRespuestas([429, 500, 200]);
  try {
    await fetchGitHub(URL_FALLA, { attempts: 4 });
    assert.equal(llamadas.length, 3);
  } finally {
    restaurar();
  }
});

test("no reintenta ante un 404", async () => {
  const { llamadas, restaurar } = conRespuestas([404]);
  try {
    await assert.rejects(() => fetchGitHub(URL_FALLA, { attempts: 4 }));
    assert.equal(llamadas.length, 1, "un 404 no se reintenta");
  } finally {
    restaurar();
  }
});

test("manda el token cuando está disponible", async () => {
  const { llamadas, restaurar } = conRespuestas([200]);
  const tokenOriginal = process.env.GITHUB_TOKEN;
  process.env.GITHUB_TOKEN = "token-de-prueba";
  try {
    await fetchGitHub(URL_FALLA, { attempts: 1 });
    assert.equal(llamadas[0].options.headers.authorization, "Bearer token-de-prueba");
  } finally {
    if (tokenOriginal === undefined) delete process.env.GITHUB_TOKEN;
    else process.env.GITHUB_TOKEN = tokenOriginal;
    restaurar();
  }
});

test("sin token no manda cabecera de autorización", async () => {
  const { llamadas, restaurar } = conRespuestas([200]);
  const tokenOriginal = process.env.GITHUB_TOKEN;
  delete process.env.GITHUB_TOKEN;
  try {
    await fetchGitHub(URL_FALLA, { attempts: 1 });
    assert.equal(llamadas[0].options.headers.authorization, undefined);
  } finally {
    if (tokenOriginal !== undefined) process.env.GITHUB_TOKEN = tokenOriginal;
    restaurar();
  }
});
