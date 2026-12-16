import assert from "node:assert/strict";
import net from "node:net";
import test from "node:test";

import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { stablePort, DEFAULT_PORT } = require("../engine.js");

test("el motor usa un puerto fijo (el OAuth necesita un redirect estable)", async () => {
  const { port, fixed } = await stablePort(DEFAULT_PORT);
  assert.equal(fixed, true);
  assert.equal(port, DEFAULT_PORT);
});

test("si el puerto fijo está ocupado cae a uno libre", async () => {
  const server = net.createServer();
  await new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(DEFAULT_PORT, "127.0.0.1", resolve);
  });
  try {
    const { port, fixed } = await stablePort(DEFAULT_PORT);
    assert.equal(fixed, false, "debería avisar de que el puerto fijo no está libre");
    assert.notEqual(port, DEFAULT_PORT);
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
});

test("el puerto por defecto es el documentado", () => {
  assert.equal(DEFAULT_PORT, 8765);
});
