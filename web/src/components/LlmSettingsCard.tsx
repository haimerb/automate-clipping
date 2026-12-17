import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import {
  Alert,
  Box,
  Button,
  Chip,
  FormControl,
  InputLabel,
  MenuItem,
  Paper,
  Select,
  Stack,
  TextField,
  Typography,
} from "@mui/material";
import { deleteLlmSettings, getLlmSettings, putLlmSettings, testLlmSettings } from "../api";
import type { LlmSettings } from "../api";
import { EDGE, MONO, SURFACE } from "../theme";
import { useToast } from "./ToastContext";

const PROVIDER_LABELS: Record<string, string> = {
  groq: "Groq — gratis y muy rápido",
  nvidia: "NVIDIA NIM — gratis con créditos",
  ollama: "Ollama — local, sin clave",
  openai: "OpenAI o compatible",
};

const PROVIDER_HELP: Record<string, string> = {
  groq: "La clave se crea gratis en console.groq.com/keys.",
  nvidia: "La clave se crea gratis en build.nvidia.com (NVIDIA API Catalog).",
  ollama: "Ollama corre en tu máquina: instalalo y bajá un modelo (ollama pull qwen2.5-coder:7b).",
  openai: "Sirve para api.openai.com o para cualquier endpoint compatible con OpenAI.",
};

/** El endpoint es la base: la app le agrega `/chat/completions`. */
const ENDPOINT_HINT: Record<string, string> = {
  groq: "https://api.groq.com/openai/v1",
  nvidia: "https://integrate.api.nvidia.com/v1",
  openai: "https://api.openai.com/v1",
  ollama: "http://localhost:11434",
};

/** El id del modelo es el completo del proveedor (NVIDIA lleva prefijo). */
const MODEL_HINT: Record<string, string> = {
  groq: "openai/gpt-oss-20b",
  nvidia: "moonshotai/kimi-k3.1-pro",
  ollama: "qwen2.5-coder:7b",
  openai: "gpt-4o-mini",
};

interface Props {
  /** Versión corta para dejar espacio (aviso dentro del formulario). */
  compact?: boolean;
  /** Se llama cuando los ajustes quedan guardados (para refrescar avisos). */
  onSaved?: (settings: LlmSettings) => void;
}

export default function LlmSettingsCard({ compact = false, onSaved }: Props) {
  const toast = useToast();
  const [settings, setSettings] = useState<LlmSettings | null>(null);
  const [provider, setProvider] = useState("");
  const [model, setModel] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [ollamaUrl, setOllamaUrl] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [probe, setProbe] = useState<{ ok: boolean; message: string } | null>(null);

  function apply(next: LlmSettings) {
    setSettings(next);
    setProvider(next.provider);
    setModel(next.model);
    setBaseUrl(next.base_url);
    setOllamaUrl(next.ollama_url);
    setApiKey("");
    setProbe(null);
  }

  useEffect(() => {
    let alive = true;
    getLlmSettings()
      .then((s) => {
        if (alive) apply(s);
      })
      .catch((err) => {
        if (alive) setError(err instanceof Error ? err.message : "No se pudo leer la configuración");
      });
    return () => {
      alive = false;
    };
  }, []);

  function changeProvider(value: string) {
    setProvider(value);
    // Cada proveedor tiene su endpoint y su modelo por defecto: al cambiar, se
    // propone el suyo (si el usuario escribe otra cosa, se respeta).
    if (settings) {
      setModel(settings.defaults[value] ?? "");
      setBaseUrl(settings.default_base_urls[value] ?? "");
    }
  }

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const saved = await putLlmSettings({
        provider,
        model: model.trim(),
        base_url: baseUrl.trim(),
        ollama_url: ollamaUrl.trim(),
        // Vacío = conserva la clave ya guardada (nunca se manda en blanco).
        ...(apiKey.trim() ? { api_key: apiKey.trim() } : {}),
      });
      apply(saved);
      onSaved?.(saved);
      toast.success("Configuración del modelo guardada");
    } catch (err) {
      const message = err instanceof Error ? err.message : "No se pudo guardar";
      setError(message);
      toast.error(message);
    } finally {
      setBusy(false);
    }
  }

  async function onReset() {
    setBusy(true);
    setError(null);
    try {
      const saved = await deleteLlmSettings();
      apply(saved);
      onSaved?.(saved);
      toast.success("Configuración borrada");
    } catch (err) {
      const message = err instanceof Error ? err.message : "No se pudo borrar";
      setError(message);
      toast.error(message);
    } finally {
      setBusy(false);
    }
  }

  async function onTest() {
    setBusy(true);
    setError(null);
    setProbe(null);
    try {
      const result = await testLlmSettings();
      setProbe(result);
      toast.success(result.message);
    } catch (err) {
      const message = err instanceof Error ? err.message : "No se pudo probar el modelo";
      setProbe({ ok: false, message });
      toast.error(message);
    } finally {
      setBusy(false);
    }
  }

  const configured = settings?.configured ?? false;
  const isOllama = provider === "ollama";

  return (
    <Paper
      variant={compact ? "outlined" : "elevation"}
      sx={{ p: compact ? 2 : 3, bgcolor: compact ? SURFACE : undefined }}
    >
      <Stack
        direction={{ xs: "column", sm: "row" }}
        spacing={1}
        sx={{ justifyContent: "space-between", alignItems: { sm: "center" } }}
      >
        <Box>
          <Typography variant="overline" sx={{ display: "block", color: EDGE }}>
            Modelo de lenguaje
          </Typography>
          <Typography variant="body2" color="text.secondary" sx={{ mt: 0.5 }}>
            Sin esto no hay guion: la app de escritorio no lleva un `.env`, así que el
            proveedor y la clave se guardan acá.
          </Typography>
        </Box>
        <Chip
          size="small"
          label={configured ? "configurado" : "sin configurar"}
          variant={configured ? "filled" : "outlined"}
          sx={{ alignSelf: { sm: "center" }, fontSize: "0.65rem" }}
        />
      </Stack>

      {error && (
        <Alert severity="error" sx={{ mt: 2 }}>
          {error}
        </Alert>
      )}
      {probe && (
        <Alert severity={probe.ok ? "success" : "error"} sx={{ mt: 2 }}>
          {probe.message}
        </Alert>
      )}

      <Box component="form" onSubmit={onSubmit} sx={{ mt: 2 }}>
        <Box
          sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", sm: "1fr 1fr" }, gap: 2 }}
        >
          <FormControl size="small" fullWidth>
            <InputLabel>Proveedor</InputLabel>
            <Select
              label="Proveedor"
              value={provider}
              onChange={(e) => changeProvider(e.target.value)}
              disabled={busy}
            >
              {(settings?.providers ?? ["groq", "nvidia", "ollama", "openai"]).map((p) => (
                <MenuItem key={p} value={p}>
                  {PROVIDER_LABELS[p] ?? p}
                </MenuItem>
              ))}
            </Select>
          </FormControl>
          <TextField
            size="small"
            label="Modelo"
            placeholder={MODEL_HINT[provider] ?? "openai/gpt-oss-20b"}
            value={model}
            onChange={(e) => setModel(e.target.value)}
            disabled={busy}
            slotProps={{ htmlInput: { spellCheck: false } }}
            helperText="El id exacto del modelo. En NVIDIA lleva prefijo (moonshotai/kimi-k3.1-pro)."
          />
          {isOllama ? (
            <TextField
              size="small"
              label="URL de Ollama"
              placeholder="http://localhost:11434"
              value={ollamaUrl || baseUrl}
              onChange={(e) => {
                setOllamaUrl(e.target.value);
                setBaseUrl(e.target.value);
              }}
              disabled={busy}
              slotProps={{ htmlInput: { spellCheck: false } }}
            />
          ) : (
            <TextField
              size="small"
              label="Endpoint"
              placeholder={ENDPOINT_HINT[provider] ?? "https://api.openai.com/v1"}
              value={baseUrl}
              onChange={(e) => setBaseUrl(e.target.value)}
              disabled={busy}
              slotProps={{ htmlInput: { spellCheck: false } }}
              helperText="La base, sin /chat/completions: la app la agrega sola."
            />
          )}
          {!isOllama && (
            <TextField
              size="small"
              label="API key"
              type="password"
              placeholder={settings?.has_api_key ? "••••••  (guardada)" : "gsk_…"}
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
              disabled={busy}
              slotProps={{
                htmlInput: { spellCheck: false, autoComplete: "new-password" },
              }}
              helperText={
                settings?.has_api_key
                  ? "Dejalo vacío para conservar la clave guardada."
                  : PROVIDER_HELP[provider]
              }
            />
          )}
        </Box>

        {isOllama && (
          <Typography variant="caption" color="text.secondary" sx={{ display: "block", mt: 1 }}>
            {PROVIDER_HELP.ollama}
          </Typography>
        )}

        <Stack direction="row" spacing={1.5} sx={{ mt: 2, alignItems: "center" }}>
          <Button variant="contained" type="submit" disabled={busy || !provider}>
            Guardar
          </Button>
          <Button
            size="small"
            onClick={() => void onTest()}
            disabled={busy || !configured}
            title={
              configured
                ? "Manda una request mínima al modelo configurado"
                : "Primero guardá la configuración"
            }
          >
            Probar
          </Button>
          {settings?.source === "app" && (
            <Button size="small" onClick={() => void onReset()} disabled={busy}>
              Borrar y volver al del servidor
            </Button>
          )}
          <Typography variant="caption" color="text.secondary" sx={{ fontFamily: MONO }}>
            {settings?.source === "app" ? "guardado en la app" : "tomado del servidor"}
          </Typography>
        </Stack>
      </Box>
    </Paper>
  );
}
