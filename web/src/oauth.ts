export interface OAuthNotice {
  kind: "success" | "error";
  message: string;
}

export const OAUTH_RESULTS: Record<string, OAuthNotice> = {
  "youtube=connected": {
    kind: "success",
    message: "YouTube conectado. Ya puedes publicar clips desde Edgetape.",
  },
  "tiktok=connected": {
    kind: "success",
    message: "TikTok conectado. Edgetape ya puede subir tus clips.",
  },
  "meta=connected": {
    kind: "success",
    message: "Cuenta de Meta conectada (página e Instagram business detectados).",
  },
  "youtube=error": {
    kind: "error",
    message:
      "No se pudo conectar YouTube. Revisa las credenciales y el token en la terminal del servidor.",
  },
  "tiktok=error": {
    kind: "error",
    message:
      "No se pudo conectar TikTok. Revisa que el Client Key/Secret sean de la app correcta y que el redirect URI esté autorizado.",
  },
  "meta=error": {
    kind: "error",
    message: "No se pudo conectar Meta. Revisa el Client ID/Secret y los permisos de la app.",
  },
  "meta=empty": {
    kind: "error",
    message: "El login de Meta no devolvió ninguna página administrada.",
  },
  "meta=no_instagram": {
    kind: "error",
    message: "Ninguna de tus páginas tiene una cuenta de Instagram business vinculada.",
  },
};

/**
 * Detecta el resultado de un callback OAuth en las queries de la URL.
 *
 * El backend redirige a `/#/cuentas?youtube=connected`: con HashRouter la query
 * vive dentro del hash, pero también se acepta la query normal (`?youtube=…`)
 * por si el flujo vuelve a la raíz.
 */
export function detectOAuthResult(...searches: (string | undefined | null)[]): {
  key: string;
  notice: OAuthNotice;
} | null {
  const raw = searches.filter(Boolean).join("&");
  if (!raw) return null;
  const key = Object.keys(OAUTH_RESULTS).find((k) => raw.includes(k));
  if (!key) return null;
  return { key, notice: OAUTH_RESULTS[key] };
}
