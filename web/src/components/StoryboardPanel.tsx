import { useEffect, useState } from "react";
import {
  Box,
  Chip,
  CircularProgress,
  Paper,
  Stack,
  Typography,
} from "@mui/material";
import { getStoryboard } from "../api";
import type { Storyboard as StoryboardData } from "../api";
import { MARK, MONO } from "../theme";

interface Props {
  jobId: string;
}

const PLANE_LABELS: Record<string, string> = {
  primer_plano: "Primer plano",
  plano_medio: "Plano medio",
  plano_general: "Plano general",
  detalle: "Detalle",
  b_roll: "B-roll",
};

const FRAMING_LABELS: Record<string, string> = {
  estatico: "Estático",
  pan: "Paneo",
  zoom_in: "Zoom in",
  zoom_out: "Zoom out",
  tilt: "Tilt",
  aereo: "Aéreo",
};

function planeLabel(plane: string): string {
  return PLANE_LABELS[plane] ?? plane;
}

function framingLabel(framing: string): string {
  return FRAMING_LABELS[framing] ?? framing;
}

/**
 * El guion visual del job: una escena por idea narrada, con su plano y su
 * encuadre. Sirve para revisar el ritmo antes de publicar (y para entender
 * por qué una escena quedó con fondo de marca y no con material de stock).
 */
export default function StoryboardPanel({ jobId }: Props) {
  const [board, setBoard] = useState<StoryboardData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    getStoryboard(jobId)
      .then((data) => {
        if (alive) {
          setBoard(data);
          setError(null);
        }
      })
      .catch((err: unknown) => {
        if (alive) {
          setError(err instanceof Error ? err.message : "No se pudo leer el storyboard");
        }
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [jobId]);

  if (loading) {
    return (
      <Stack direction="row" spacing={1.5} sx={{ alignItems: "center", mt: 2 }}>
        <CircularProgress size={16} />
        <Typography variant="body2" color="text.secondary">
          Cargando el guion visual…
        </Typography>
      </Stack>
    );
  }

  if (error || !board || board.scenes.length === 0) {
    return null;
  }

  return (
    <Box sx={{ mt: 2 }}>
      <Stack direction="row" spacing={1} sx={{ alignItems: "center", mb: 1.5 }}>
        <Typography variant="overline" sx={{ display: "block" }}>
          Guion visual · {board.scenes.length} {board.scenes.length === 1 ? "escena" : "escenas"}
        </Typography>
        {board.source === "clips" && (
          <Chip
            size="small"
            variant="outlined"
            label="derivado de los clips"
            sx={{ fontFamily: MONO, fontSize: "0.6rem" }}
          />
        )}
      </Stack>

      <Stack spacing={1.5}>
        {board.scenes.map((scene) => (
          <Paper
            key={scene.index}
            variant="outlined"
            sx={{
              p: 2,
              display: "grid",
              gridTemplateColumns: { xs: "1fr", sm: "64px 1fr" },
              gap: 2,
              alignItems: "start",
            }}
          >
            <Box
              sx={{
                fontFamily: MONO,
                fontSize: "0.68rem",
                color: "text.secondary",
                borderLeft: `2px solid ${MARK}`,
                pl: 1,
                lineHeight: 1.5,
              }}
            >
              {String(scene.index).padStart(2, "0")}
              <br />
              {scene.duration.toFixed(1)}s
            </Box>
            <Box>
              <Stack direction="row" spacing={1} sx={{ flexWrap: "wrap", gap: 0.75, mb: 0.75 }}>
                <Chip size="small" label={planeLabel(scene.plane)} sx={{ fontSize: "0.68rem" }} />
                <Chip
                  size="small"
                  variant="outlined"
                  label={framingLabel(scene.framing)}
                  sx={{ fontSize: "0.68rem" }}
                />
                {scene.query && (
                  <Chip
                    size="small"
                    variant="outlined"
                    label={scene.query}
                    sx={{ fontFamily: MONO, fontSize: "0.62rem" }}
                  />
                )}
              </Stack>
              <Typography variant="body2">{scene.narration || scene.title}</Typography>
            </Box>
          </Paper>
        ))}
      </Stack>
    </Box>
  );
}
