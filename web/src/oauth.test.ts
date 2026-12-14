import { describe, expect, it } from "vitest";
import { detectOAuthResult } from "./oauth";

describe("detectOAuthResult", () => {
  it("detecta un resultado exitoso en la query del hash", () => {
    const found = detectOAuthResult("?youtube=connected");
    expect(found?.notice.kind).toBe("success");
    expect(found?.notice.message).toContain("YouTube conectado");
  });

  it("detecta un error de Meta", () => {
    const found = detectOAuthResult("?meta=error");
    expect(found?.notice.kind).toBe("error");
    expect(found?.notice.message).toContain("Meta");
  });

  it("acepta la query normal además de la del hash", () => {
    const found = detectOAuthResult("", "?tiktok=connected");
    expect(found?.notice.kind).toBe("success");
  });

  it("no devuelve nada sin resultado de OAuth", () => {
    expect(detectOAuthResult("")).toBeNull();
    expect(detectOAuthResult(undefined, null)).toBeNull();
    expect(detectOAuthResult("?job=123")).toBeNull();
  });

  it("no confunde un resultado con otro similar", () => {
    const found = detectOAuthResult("?meta=no_instagram");
    expect(found?.key).toBe("meta=no_instagram");
    expect(found?.notice.kind).toBe("error");
  });
});
