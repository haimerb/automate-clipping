import { render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import StoryboardPanel from "./StoryboardPanel";
import type { Storyboard } from "../api";

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return {
    ...actual,
    getStoryboard: vi.fn(),
  };
});

const { getStoryboard } = await import("../api");

function makeBoard(overrides: Partial<Storyboard> = {}): Storyboard {
  return {
    title: "Mi historia",
    platform: "tiktok",
    duration: 20,
    source: "ai",
    scenes: [
      {
        index: 1,
        start: 0,
        end: 10,
        duration: 10,
        narration: "La frase que engancha",
        plane: "primer_plano",
        framing: "zoom_in",
        query: "city skyline",
        asset: null,
        title: "",
      },
      {
        index: 2,
        start: 10,
        end: 20,
        duration: 10,
        narration: "La segunda idea",
        plane: "detalle",
        framing: "estatico",
        query: "",
        asset: null,
        title: "",
      },
    ],
    ...overrides,
  };
}

describe("StoryboardPanel", () => {
  it("muestra una escena por idea con su plano y su encuadre", async () => {
    vi.mocked(getStoryboard).mockResolvedValue(makeBoard());
    render(<StoryboardPanel jobId="job1" />);

    await waitFor(() => {
      expect(screen.getByText("La frase que engancha")).toBeTruthy();
    });
    expect(screen.getByText("Primer plano")).toBeTruthy();
    expect(screen.getByText("Zoom in")).toBeTruthy();
    expect(screen.getByText("Detalle")).toBeTruthy();
    expect(screen.getByText("city skyline")).toBeTruthy();
    expect(screen.getByText(/2 escenas/)).toBeTruthy();
  });

  it("no muestra nada si el job no tiene storyboard", async () => {
    vi.mocked(getStoryboard).mockRejectedValue(new Error("404"));
    const { container } = render(<StoryboardPanel jobId="job1" />);

    await waitFor(() => {
      expect(container.textContent).toBe("");
    });
  });
});
