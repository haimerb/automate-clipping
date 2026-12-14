import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import WorkspacePicker from "./WorkspacePicker";
import type { Channel, Workspace } from "../api";

const workspaces: Workspace[] = [
  { id: "ws1", name: "Personal", role: "owner", created_at: "2026-01-01T00:00:00" },
  { id: "ws2", name: "Agencia", role: "owner", created_at: "2026-01-02T00:00:00" },
];

const channels: Channel[] = [
  {
    id: "ch1",
    workspace_id: "ws1",
    brand_id: null,
    name: "Deportes",
    slug: "deportes",
    profile: {},
    created_at: "2026-01-01T00:00:00",
  },
];

function renderPicker(overrides: Partial<React.ComponentProps<typeof WorkspacePicker>> = {}) {
  const props = {
    workspaces,
    channels,
    workspaceId: "ws1",
    channelId: null,
    onWorkspaceChange: vi.fn(),
    onChannelChange: vi.fn(),
    onCreateWorkspace: vi.fn().mockResolvedValue(undefined),
    onCreateChannel: vi.fn().mockResolvedValue(undefined),
    ...overrides,
  };
  render(<WorkspacePicker {...props} />);
  return props;
}

describe("WorkspacePicker", () => {
  it("muestra el workspace y el canal actuales", () => {
    renderPicker();
    expect(screen.getByText("Personal")).toBeInTheDocument();
    expect(screen.getByText("Todos los canales")).toBeInTheDocument();
  });

  it("avisa el cambio de canal", async () => {
    const props = renderPicker();
    fireEvent.mouseDown(screen.getByLabelText("Canal"));
    const option = await screen.findByText("Deportes");
    fireEvent.click(option);
    await waitFor(() => expect(props.onChannelChange).toHaveBeenCalledWith("ch1"));
  });

  it("crea un canal con el nombre escrito", async () => {
    const props = renderPicker();
    fireEvent.click(screen.getByLabelText("nuevo canal"));
    fireEvent.change(screen.getByLabelText("Nombre"), { target: { value: "Tec" } });
    fireEvent.click(screen.getByText("crear"));
    await waitFor(() => expect(props.onCreateChannel).toHaveBeenCalledWith("Tec"));
  });
});
