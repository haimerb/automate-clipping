import { useEffect, useState } from "react";
import {
  Alert,
  Box,
  Button,
  Chip,
  MenuItem,
  Paper,
  Stack,
  TextField,
  Typography,
} from "@mui/material";
import { getContext, updateBrand } from "../api";
import type { Brand } from "../api";
import { MONO } from "../theme";

interface Props {
  /** Canal seleccionado: su marca es la que se edita. */
  channelId: string | null;
}

const STYLES = [
  { value: "viral", label: "Viral (explosivo)" },
  { value: "clean", label: "Limpio (sin efectos)" },
  { value: "bold", label: "Contundido" },
];

const DEFAULT_KIT = {
  primary: "#1E3A8A",
  accent: "#FFC647",
  text: "#FFFFFF",
  style: "viral",
  tagline: "",
};

function asString(value: unknown, fallback: string): string {
  return typeof value === "string" && value.trim() ? value.trim() : fallback;
}

/**
 * Editor del brand kit: los colores y el estilo con los que se renderizan las
 * miniaturas. Sin esto las miniaturas salían siempre con la paleta azul/dorada
 * (y el balón de fútbol) del fútbol.
 */
export default function BrandKitEditor({ channelId }: Props) {
  const [brand, setBrand] = useState<Brand | null>(null);
  const [primary, setPrimary] = useState(DEFAULT_KIT.primary);
  const [accent, setAccent] = useState(DEFAULT_KIT.accent);
  const [style, setStyle] = useState(DEFAULT_KIT.style);
  const [tagline, setTagline] = useState("");
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    setSaved(false);
    if (!channelId) {
      setBrand(null);
      return;
    }
    getContext()
      .then((ctx) => {
        if (!alive) return;
        const channel = ctx.channels.find((c) => c.id === channelId);
        const found = channel?.brand_id
          ? ctx.brands.find((b) => b.id === channel.brand_id) ?? null
          : null;
        setBrand(found);
        const kit = (found?.brand_kit ?? {}) as Record<string, unknown>;
        setPrimary(asString(kit.primary, DEFAULT_KIT.primary));
        setAccent(asString(kit.accent, DEFAULT_KIT.accent));
        setStyle(asString(kit.style, DEFAULT_KIT.style));
        setTagline(asString(kit.tagline, ""));
      })
      .catch(() => {
        if (alive) setBrand(null);
      });
    return () => {
      alive = false;
    };
  }, [channelId]);

  async function save() {
    if (!brand) return;
    setBusy(true);
    setErrorMsg(null);
    setSaved(false);
    try {
      const updated = await updateBrand(brand.id, {
        name: brand.name,
        brand_kit: { ...(brand.brand_kit as Record<string, unknown>), primary, accent, style, tagline },
      });
      setBrand(updated);
      setSaved(true);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "No se pudo guardar el brand kit");
    } finally {
      setBusy(false);
    }
  }

  if (!brand) {
    return (
      <Paper sx={{ mt: 3, p: 3 }}>
        <Typography variant="overline">Brand kit</Typography>
        <Typography variant="body2" color="text.secondary" sx={{ mt: 0.5 }}>
          Elegí un canal con marca para definir los colores y el estilo de sus miniaturas.
        </Typography>
      </Paper>
    );
  }

  return (
    <Paper sx={{ mt: 3, p: 3 }}>
      <Stack direction="row" spacing={1} sx={{ alignItems: "center", mb: 1 }}>
        <Typography variant="overline">Brand kit · {brand.name}</Typography>
        {saved && <Chip size="small" color="secondary" label="guardado" />}
      </Stack>
      <Typography variant="body2" color="text.secondary" sx={{ mb: 2, maxWidth: "62ch" }}>
        Estos colores y el estilo se aplican a las miniaturas de los jobs creados en este canal.
      </Typography>

      <Stack direction={{ xs: "column", sm: "row" }} spacing={2}>
        <TextField
          size="small"
          label="Color principal"
          value={primary}
          onChange={(e) => setPrimary(e.target.value)}
          slotProps={{ htmlInput: { maxLength: 7, style: { fontFamily: MONO } } }}
          sx={{ flex: 1 }}
        />
        <TextField
          size="small"
          label="Color de acento"
          value={accent}
          onChange={(e) => setAccent(e.target.value)}
          slotProps={{ htmlInput: { maxLength: 7, style: { fontFamily: MONO } } }}
          sx={{ flex: 1 }}
        />
        <TextField
          size="small"
          select
          label="Estilo"
          value={style}
          onChange={(e) => setStyle(e.target.value)}
          sx={{ flex: 1 }}
        >
          {STYLES.map((option) => (
            <MenuItem key={option.value} value={option.value}>
              {option.label}
            </MenuItem>
          ))}
        </TextField>
        <TextField
          size="small"
          label="Lema (letra de la insignia)"
          value={tagline}
          onChange={(e) => setTagline(e.target.value)}
          slotProps={{ htmlInput: { maxLength: 120 } }}
          sx={{ flex: 1 }}
        />
      </Stack>

      {errorMsg && (
        <Alert severity="error" sx={{ mt: 2 }}>
          {errorMsg}
        </Alert>
      )}

      <Stack direction="row" spacing={1.5} sx={{ mt: 2, alignItems: "center" }}>
        <Box
          sx={{
            width: 56,
            height: 32,
            borderRadius: 1,
            border: "1px solid",
            borderColor: "divider",
            background: `linear-gradient(135deg, ${primary} 0 50%, ${accent} 50% 100%)`,
          }}
        />
        <Button variant="contained" onClick={() => void save()} disabled={busy}>
          {busy ? "Guardando…" : "Guardar brand kit"}
        </Button>
      </Stack>
    </Paper>
  );
}
