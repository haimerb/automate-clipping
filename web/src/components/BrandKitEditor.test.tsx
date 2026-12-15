import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { describe, expect, it, vi, beforeEach } from "vitest";

const getContext = vi.fn();
const updateBrand = vi.fn();

vi.mock("../api", async () => {
  const actual = await vi.importActual<typeof import("../api")>("../api");
  return {
    ...actual,
    getContext: (...args: unknown[]) => getContext(...args),
    updateBrand: (...args: unknown[]) => updateBrand(...args),
  };
});

import BrandKitEditor from "./BrandKitEditor";

const context = {
  workspace: { id: "ws1", name: "Personal", role: "owner", created_at: "2026-01-01" },
  workspaces: [],
  brands: [
    {
      id: "b1",
      workspace_id: "ws1",
      name: "Marca Verde",
      slug: "marca-verde",
      brand_kit: { primary: "#00AA00", accent: "#FFAA00", style: "clean" },
      created_at: "2026-01-01",
    },
  ],
  channels: [
    {
      id: "ch1",
      workspace_id: "ws1",
      brand_id: "b1",
      name: "Canal Verde",
      slug: "canal-verde",
      profile: {},
      created_at: "2026-01-01",
    },
  ],
  accounts: [],
};

describe("BrandKitEditor", () => {
  beforeEach(() => {
    getContext.mockReset();
    updateBrand.mockReset();
    getContext.mockResolvedValue(context);
    updateBrand.mockResolvedValue({ ...context.brands[0] });
  });

  it("no muestra nada editable sin canal", async () => {
    render(<BrandKitEditor channelId={null} />);
    expect(screen.getByText(/Elegí un canal con marca/i)).toBeInTheDocument();
    expect(getContext).not.toHaveBeenCalled();
  });

  it("carga los colores de la marca del canal", async () => {
    render(<BrandKitEditor channelId="ch1" />);
    await waitFor(() => expect(screen.getByDisplayValue("#00AA00")).toBeInTheDocument());
    expect(screen.getByDisplayValue("#FFAA00")).toBeInTheDocument();
    expect(screen.getByText(/Marca Verde/)).toBeInTheDocument();
  });

  it("guarda los cambios del brand kit", async () => {
    render(<BrandKitEditor channelId="ch1" />);
    await waitFor(() => expect(screen.getByDisplayValue("#00AA00")).toBeInTheDocument());

    fireEvent.change(screen.getByLabelText("Color principal"), {
      target: { value: "#123456" },
    });
    fireEvent.click(screen.getByText("Guardar brand kit"));

    await waitFor(() =>
      expect(updateBrand).toHaveBeenCalledWith(
        "b1",
        expect.objectContaining({
          brand_kit: expect.objectContaining({ primary: "#123456" }),
        }),
      ),
    );
    expect(await screen.findByText("guardado")).toBeInTheDocument();
  });
});
