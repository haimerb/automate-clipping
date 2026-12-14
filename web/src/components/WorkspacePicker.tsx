import { useState } from "react";
import {
  Box,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  FormControl,
  IconButton,
  InputLabel,
  MenuItem,
  Select,
  TextField,
  Tooltip,
} from "@mui/material";
import AddRoundedIcon from "@mui/icons-material/AddRounded";
import type { Channel, Workspace } from "../api";

interface Props {
  workspaces: Workspace[];
  channels: Channel[];
  workspaceId: string | null;
  channelId: string | null;
  onWorkspaceChange: (id: string) => void;
  onChannelChange: (id: string | null) => void;
  onCreateWorkspace: (name: string) => Promise<void>;
  onCreateChannel: (name: string) => Promise<void>;
}

const ALL_CHANNELS = "__all__";

/** Selector global workspace → canal (Fase 0 multi-tenant). */
export default function WorkspacePicker({
  workspaces,
  channels,
  workspaceId,
  channelId,
  onWorkspaceChange,
  onChannelChange,
  onCreateWorkspace,
  onCreateChannel,
}: Props) {
  const [dialog, setDialog] = useState<"workspace" | "channel" | null>(null);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);

  const close = () => {
    setDialog(null);
    setName("");
  };

  const submit = async () => {
    const value = name.trim();
    if (!value || !dialog) return;
    setBusy(true);
    try {
      if (dialog === "workspace") await onCreateWorkspace(value);
      else await onCreateChannel(value);
      close();
    } finally {
      setBusy(false);
    }
  };

  return (
    <Box sx={{ display: "flex", alignItems: "center", gap: 1, minWidth: 0 }}>
      <FormControl size="small" sx={{ minWidth: 130 }}>
        <InputLabel id="workspace-select-label">Workspace</InputLabel>
        <Select
          labelId="workspace-select-label"
          id="workspace-select"
          value={workspaceId ?? ""}
          label="Workspace"
          onChange={(e) => onWorkspaceChange(String(e.target.value))}
        >
          {workspaces.map((w) => (
            <MenuItem key={w.id} value={w.id}>
              {w.name}
            </MenuItem>
          ))}
        </Select>
      </FormControl>

      <Tooltip title="Nuevo workspace">
        <IconButton size="small" onClick={() => setDialog("workspace")} aria-label="nuevo workspace">
          <AddRoundedIcon fontSize="small" />
        </IconButton>
      </Tooltip>

      <FormControl size="small" sx={{ minWidth: 120 }}>
        <InputLabel id="channel-select-label">Canal</InputLabel>
        <Select
          labelId="channel-select-label"
          id="channel-select"
          value={channelId ?? ALL_CHANNELS}
          label="Canal"
          onChange={(e) => {
            const value = String(e.target.value);
            onChannelChange(value === ALL_CHANNELS ? null : value);
          }}
        >
          <MenuItem value={ALL_CHANNELS}>Todos los canales</MenuItem>
          {channels.map((c) => (
            <MenuItem key={c.id} value={c.id}>
              {c.name}
            </MenuItem>
          ))}
        </Select>
      </FormControl>

      <Tooltip title="Nuevo canal">
        <IconButton size="small" onClick={() => setDialog("channel")} aria-label="nuevo canal">
          <AddRoundedIcon fontSize="small" />
        </IconButton>
      </Tooltip>

      <Dialog open={dialog !== null} onClose={close} fullWidth maxWidth="xs">
        <DialogTitle>{dialog === "workspace" ? "Nuevo workspace" : "Nuevo canal"}</DialogTitle>
        <DialogContent>
          <TextField
            autoFocus
            fullWidth
            margin="dense"
            label="Nombre"
            value={name}
            onChange={(e) => setName(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") void submit();
            }}
          />
        </DialogContent>
        <DialogActions>
          <Button onClick={close} disabled={busy}>
            cancelar
          </Button>
          <Button variant="contained" onClick={() => void submit()} disabled={busy || !name.trim()}>
            crear
          </Button>
        </DialogActions>
      </Dialog>
    </Box>
  );
}
