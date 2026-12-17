import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { describe, expect, it, vi, beforeEach } from "vitest";

const getLlmSettings = vi.fn();
const putLlmSettings = vi.fn();
const deleteLlmSettings = vi.fn();
const testLlmSettings = vi.fn();

vi.mock("../api", async () => {
  const actual = await vi.importActual<typeof import("../api")>("../api");
  return {
    ...actual,
    getLlmSettings: (...args: unknown[]) => getLlmSettings(...args),
    putLlmSettings: (...args: unknown[]) => putLlmSettings(...args),
    deleteLlmSettings: (...args: unknown[]) => deleteLlmSettings(...args),
    testLlmSettings: (...args: unknown[]) => testLlmSettings(...args),
  };
});

import LlmSettingsCard from "./LlmSettingsCard";
import { ToastProvider } from "./ToastContext";

const base = {
  provider: "groq",
  base_url: "https://api.groq.com/openai/v1",
  model: "openai/gpt-oss-20b",
  ollama_url: "",
  configured: true,
  has_api_key: true,
  providers: ["groq", "nvidia", "ollama", "openai"],
  defaults: {
    groq: "openai/gpt-oss-20b",
    nvidia: "openai/gpt-oss-120b",
    ollama: "qwen2.5-coder:7b",
    openai: "gpt-4o-mini",
  },
  default_base_urls: {
    groq: "https://api.groq.com/openai/v1",
    nvidia: "https://integrate.api.nvidia.com/v1",
    ollama: "http://localhost:11434",
    openai: "https://api.openai.com/v1",
  },
  source: "app" as const,
};

function renderCard() {
  return render(
    <ToastProvider>
      <LlmSettingsCard />
    </ToastProvider>,
  );
}

describe("LlmSettingsCard", () => {
  beforeEach(() => {
    getLlmSettings.mockReset();
    putLlmSettings.mockReset();
    deleteLlmSettings.mockReset();
    testLlmSettings.mockReset();
    getLlmSettings.mockResolvedValue(base);
    putLlmSettings.mockResolvedValue(base);
    deleteLlmSettings.mockResolvedValue({ ...base, source: "env", configured: false });
    testLlmSettings.mockResolvedValue({ ok: true, message: "mi-modelo respondió" });
  });

  it("avisa cuando no hay modelo configurado", async () => {
    getLlmSettings.mockResolvedValue({ ...base, configured: false, has_api_key: false, provider: "" });
    renderCard();
    expect(await screen.findByText("sin configurar")).toBeInTheDocument();
  });

  it("muestra el estado configurado", async () => {
    renderCard();
    expect(await screen.findByText("configurado")).toBeInTheDocument();
  });

  it("guarda el proveedor y el modelo sin mandar la clave vacía", async () => {
    renderCard();
    await screen.findByText("configurado");
    fireEvent.change(screen.getByLabelText("Modelo"), {
      target: { value: "mi-modelo" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Guardar" }));
    await waitFor(() => expect(putLlmSettings).toHaveBeenCalled());
    const payload = putLlmSettings.mock.calls[0][0];
    expect(payload.provider).toBe("groq");
    expect(payload.model).toBe("mi-modelo");
    expect("api_key" in payload).toBe(false);
  });

  it("manda la clave nueva cuando se escribe", async () => {
    renderCard();
    await screen.findByText("configurado");
    fireEvent.change(screen.getByLabelText("API key"), {
      target: { value: "gsk-nueva" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Guardar" }));
    await waitFor(() => expect(putLlmSettings).toHaveBeenCalled());
    expect(putLlmSettings.mock.calls[0][0].api_key).toBe("gsk-nueva");
  });

  it("prueba el modelo configurado y muestra el resultado", async () => {
    renderCard();
    await screen.findByText("configurado");
    fireEvent.click(screen.getByRole("button", { name: "Probar" }));
    // aparece en el aviso y en el toast
    expect(await screen.findAllByText("mi-modelo respondió")).not.toHaveLength(0);
    expect(testLlmSettings).toHaveBeenCalled();
  });

  it("muestra el error real del proveedor al probar", async () => {
    testLlmSettings.mockRejectedValue(new Error("HTTP 404: 404 page not found"));
    renderCard();
    await screen.findByText("configurado");
    fireEvent.click(screen.getByRole("button", { name: "Probar" }));
    expect(await screen.findAllByText("HTTP 404: 404 page not found")).not.toHaveLength(0);
  });
});
