export interface Job {
  id: string;
  filename: string;
  owner_id: string | null;
  source: "upload" | "youtube" | "url" | "generate";
  source_url: string | null;
  status: "queued" | "downloading" | "processing" | "done" | "failed";
  progress: number;
  error: string | null;
  warning: string | null;
  duration: number | null;
  transcriber: string | null;
  scorer: string | null;
  clip_count: number;
  post_count: number;
  auto_publish: boolean;
  auto_publish_platform: string;
  auto_publish_account: string | null;
  /** Plataforma para la que se creó el job: manda en el export (orientación
   *  y duración máxima). No confundir con auto_publish_platform. */
  platform: string;
  /** Snapshot del brand kit con el que se creó el job. */
  brand_kit: Record<string, unknown>;
  created_at: string;
}

export interface Clip {
  id: string;
  index: number;
  start: number;
  end: number;
  duration: number;
  title: string;
  line: string;
  script: string;
  score: number;
  description: string;
  tags: string[];
  thumbnail: string | null;
  thumbnails: string[];
  thumbnail_index: number;
  exported: boolean;
  export_name: string | null;
  /** Plataforma para la que se cortó `export_name`. Permite avisar si el
   *  destino elegido no coincide con el archivo ya exportado. */
  export_platform: string | null;
  publish: boolean;
  destinations: Destination[];
}

export interface Thumbnail {
  index: number;
  url: string;
  selected: boolean;
}

/** Una escena del guion visual: una idea narrada con su plano. */
export interface StoryboardScene {
  index: number;
  start: number;
  end: number;
  duration: number;
  narration: string;
  plane: string;
  framing: string;
  query: string;
  asset: string | null;
  title: string;
}

/** El guion visual de un job: una escena por idea. */
export interface Storyboard {
  title: string;
  platform: string;
  duration: number;
  /** "ai" (guion generado) o "clips" (derivado de los clips de un job). */
  source: string;
  scenes: StoryboardScene[];
}

export interface Destination {
  platform: string;
  /** ID de `linked_accounts` (ADR-005). Por compatibilidad puede venir el
   *  nombre de cuentas guardadas antes del cambio. */
  account: string;
  account_name?: string | null;
}

export interface PlatformPost {
  id: string;
  clip_id: string;
  platform: string;
  status: string;
  url: string | null;
  views: number;
  likes: number;
  comments: number;
  earnings: number;
  currency: string;
  /** ID de `linked_accounts` (ADR-005). */
  account: string | null;
  /** Nombre legible de la cuenta (los posts anteriores guardaban el nombre). */
  account_name: string | null;
  method: string;
  updated_at: string;
}

export type PostInput = Partial<
  Pick<
    PlatformPost,
    | "platform"
    | "status"
    | "url"
    | "views"
    | "likes"
    | "comments"
    | "earnings"
    | "currency"
    | "account"
    | "method"
  >
>;

export interface PlatformTotals {
  posts: number;
  views: number;
  likes: number;
  earnings: number;
}

export interface RecentPost {
  post_id: string;
  job_id: string;
  clip_id: string;
  title: string;
  platform: string;
  status: "no_publicado" | "listo" | "publicado";
  url: string | null;
  views: number;
  likes: number;
  earnings: number;
  currency: string;
}

export interface DashboardStats {
  jobs: number;
  clips: number;
  posts: number;
  publicados: number;
  total_views: number;
  total_likes: number;
  total_earnings: number;
  by_platform: Record<string, PlatformTotals>;
  recent_posts: RecentPost[];
  accounts: number;
}

export interface User {
  id: string;
  email: string;
  name: string;
}

export interface TokenResponse {
  access_token: string;
  token_type: string;
  user: User;
}

export interface LinkedAccount {
  id: string;
  platform: string;
  name: string;
  handle: string;
  token: string | null;
  client_id: string | null;
  has_client_secret: boolean;
  redirect_uri: string | null;
  workspace_id: string | null;
  brand_id: string | null;
  channel_id: string | null;
  created_at: string;
}

export interface AccountInput {
  platform: string;
  name: string;
  handle: string;
  token: string | null;
  client_id?: string | null;
  client_secret?: string | null;
  redirect_uri?: string | null;
  workspace_id?: string | null;
  brand_id?: string | null;
  channel_id?: string | null;
}

export interface Workspace {
  id: string;
  name: string;
  role: string;
  created_at: string;
}

export interface Brand {
  id: string;
  workspace_id: string;
  name: string;
  slug: string;
  brand_kit: Record<string, unknown>;
  created_at: string;
}

export interface Channel {
  id: string;
  workspace_id: string;
  brand_id: string | null;
  name: string;
  slug: string;
  profile: Record<string, unknown>;
  created_at: string;
}

export interface WorkContext {
  workspace: Workspace;
  workspaces: Workspace[];
  brands: Brand[];
  channels: Channel[];
  accounts: LinkedAccount[];
}

export interface BrandingInfo {
  channel_name: string;
  tagline: string;
  background_url: string | null;
  created_at: string | null;
  banner_exists: boolean;
  avatar_exists: boolean;
  banner_url: string | null;
  avatar_url: string | null;
}

export interface BrandingInput {
  channel_name: string;
  tagline: string;
  background_url?: string | null;
  /** Canal del work context: define el brand kit (colores) de la marca. */
  channel_id?: string | null;
}

const TOKEN_KEY = "edgetape_token";

type ImportMetaEnvLike = { env?: Record<string, string | undefined> };

function resolveApiBase(): string {
  // La app de escritorio sirve el frontend desde el propio backend (same-origin),
  // así que la base queda vacía. Se puede apuntar a otro motor con
  // `window.__EDGE_API_BASE__` (inyectado por el shell) o `VITE_API_BASE`.
  const injected = (globalThis as { __EDGE_API_BASE__?: string }).__EDGE_API_BASE__;
  const env = (import.meta as unknown as ImportMetaEnvLike).env;
  const raw = injected ?? env?.VITE_API_BASE ?? "";
  return raw.replace(/\/+$/, "");
}

export const API_BASE = resolveApiBase();

export function apiUrl(path: string): string {
  if (!path.startsWith("/")) return path;
  return `${API_BASE}${path}`;
}

export function getToken(): string | null {
  return localStorage.getItem(TOKEN_KEY);
}

export function setToken(token: string | null) {
  if (token) localStorage.setItem(TOKEN_KEY, token);
  else localStorage.removeItem(TOKEN_KEY);
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers);
  const token = getToken();
  if (token) headers.set("Authorization", `Bearer ${token}`);
  const resp = await fetch(apiUrl(path), { ...init, headers });
  if (!resp.ok) {
    let detail = resp.statusText;
    try {
      const body = await resp.json();
      if (body.detail) detail = body.detail;
    } catch {
      // ignorar cuerpos de error que no son JSON
    }
    if (resp.status === 401 && !path.startsWith("/api/auth")) {
      setToken(null);
      window.dispatchEvent(new CustomEvent("edgetape:unauthorized"));
    }
    throw new Error(detail);
  }
  if (resp.status === 204) return undefined as T;
  return resp.json() as Promise<T>;
}

// ── auth ───────────────────────────────────────────

export function register(email: string, password: string, name: string): Promise<TokenResponse> {
  return request<TokenResponse>("/api/auth/register", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, password, name }),
  }).then((resp) => {
    setToken(resp.access_token);
    return resp;
  });
}

export function login(email: string, password: string): Promise<TokenResponse> {
  return request<TokenResponse>("/api/auth/login", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, password }),
  }).then((resp) => {
    setToken(resp.access_token);
    return resp;
  });
}

export function getMe(): Promise<User> {
  return request<User>("/api/auth/me");
}

// ── cuentas vinculadas ─────────────────────────────

export function getAccounts(): Promise<LinkedAccount[]> {
  return request<LinkedAccount[]>("/api/accounts");
}

export function createAccount(input: AccountInput): Promise<LinkedAccount> {
  return request<LinkedAccount>("/api/accounts", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });
}

export function updateAccount(id: string, input: AccountInput): Promise<LinkedAccount> {
  return request<LinkedAccount>(`/api/accounts/${id}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });
}

export function deleteAccount(id: string): Promise<void> {
  return request<void>(`/api/accounts/${id}`, { method: "DELETE" });
}

// ── API v1: workspace, marcas, canales ────────────

export function getContext(): Promise<WorkContext> {
  return request<WorkContext>("/api/v1/context");
}

export function listWorkspaces(): Promise<Workspace[]> {
  return request<Workspace[]>("/api/v1/workspaces");
}

export function createWorkspace(name: string): Promise<Workspace> {
  return request<Workspace>("/api/v1/workspaces", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name }),
  });
}

export function listBrands(workspaceId: string): Promise<Brand[]> {
  return request<Brand[]>(`/api/v1/workspaces/${workspaceId}/brands`);
}

export function createBrand(workspaceId: string, name: string): Promise<Brand> {
  return request<Brand>(`/api/v1/workspaces/${workspaceId}/brands`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name }),
  });
}

export function updateBrand(
  brandId: string,
  input: { name: string; brand_kit?: Record<string, unknown> },
): Promise<Brand> {
  return request<Brand>(`/api/v1/brands/${brandId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });
}

export function listChannels(workspaceId: string): Promise<Channel[]> {
  return request<Channel[]>(`/api/v1/workspaces/${workspaceId}/channels`);
}

export function createChannel(
  workspaceId: string,
  name: string,
  brandId?: string | null,
): Promise<Channel> {
  return request<Channel>(`/api/v1/workspaces/${workspaceId}/channels`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name, brand_id: brandId ?? null }),
  });
}

export function updateAccountV1(id: string, input: AccountInput): Promise<LinkedAccount> {
  return request<LinkedAccount>(`/api/v1/accounts/${id}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });
}

// ── marca del canal (banner + avatar) ───────────────

export function generateBranding(input: BrandingInput): Promise<BrandingInfo> {
  return request<BrandingInfo>("/api/channel/branding", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });
}

/** Los `redirect_uri` de OAuth que usa el backend (derivados de la request). */
export function getOAuthRedirects(): Promise<Record<string, string>> {
  return request<Record<string, string>>("/api/oauth/redirects");
}

/** Estado del LLM: proveedor, modelo y endpoint. La clave nunca viene. */
export interface LlmSettings {
  provider: string;
  base_url: string;
  model: string;
  ollama_url: string;
  /** ¿Hay con qué generar guion, metadata y selección de clips? */
  configured: boolean;
  /** Hay una clave guardada (no se devuelve su valor). */
  has_api_key: boolean;
  providers: string[];
  defaults: Record<string, string>;
  default_base_urls: Record<string, string>;
  /** "app": guardado desde la UI; "env": viene de las variables de entorno. */
  source: "app" | "env";
}

export interface LlmSettingsInput {
  provider?: string | null;
  base_url?: string | null;
  model?: string | null;
  /** `undefined` conserva la clave guardada; `""` la borra. */
  api_key?: string | null;
  ollama_url?: string | null;
}

export function getLlmSettings(): Promise<LlmSettings> {
  return request<LlmSettings>("/api/settings/llm");
}

export function putLlmSettings(input: LlmSettingsInput): Promise<LlmSettings> {
  return request<LlmSettings>("/api/settings/llm", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });
}

export function deleteLlmSettings(): Promise<LlmSettings> {
  return request<LlmSettings>("/api/settings/llm", { method: "DELETE" });
}

/** Prueba mínima del modelo configurado: devuelve el error real del proveedor. */
export function testLlmSettings(): Promise<{ ok: boolean; message: string }> {
  return request<{ ok: boolean; message: string }>("/api/settings/llm/test", {
    method: "POST",
  });
}

export function getBranding(): Promise<BrandingInfo> {
  return request<BrandingInfo>("/api/channel/branding");
}

export function brandingBannerUrl(): string {
  return withToken("/api/channel/branding/banner");
}

export function brandingAvatarUrl(): string {
  return withToken("/api/channel/branding/avatar");
}

// ── jobs / clips ───────────────────────────────────

export function uploadFile(file: File, channelId?: string | null): Promise<Job> {
  const form = new FormData();
  form.append("file", file);
  if (channelId) form.append("channel_id", channelId);
  return request<Job>("/api/jobs", { method: "POST", body: form });
}

export function uploadFileWithProgress(
  file: File,
  onProgress: (uploaded: number, total: number) => void,
  channelId?: string | null,
): Promise<Job> {
  return new Promise<Job>((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", apiUrl("/api/jobs"));
    const token = getToken();
    if (token) xhr.setRequestHeader("Authorization", `Bearer ${token}`);

    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) onProgress(e.loaded, e.total);
    };

    xhr.onload = () => {
      try {
        if (xhr.status >= 200 && xhr.status < 300) {
          resolve(JSON.parse(xhr.responseText) as Job);
        } else {
          let detail = xhr.statusText;
          try {
            const body = JSON.parse(xhr.responseText);
            if (body.detail) detail = body.detail;
          } catch {
            // cuerpos de error no JSON
          }
          if (xhr.status === 401) {
            setToken(null);
            window.dispatchEvent(new CustomEvent("edgetape:unauthorized"));
          }
          reject(new Error(detail));
        }
      } catch (err) {
        reject(err instanceof Error ? err : new Error("Respuesta inválida del servidor"));
      }
    };

    xhr.onerror = () => reject(new Error("No se pudo conectar con el servidor"));

    const form = new FormData();
    form.append("file", file);
    if (channelId) form.append("channel_id", channelId);
    xhr.send(form);
  });
}

export function createYoutubeJob(url: string, channelId?: string | null): Promise<Job> {
  return request<Job>("/api/jobs/youtube", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ url, channel_id: channelId ?? null }),
  });
}

export function createUrlJob(url: string, channelId?: string | null): Promise<Job> {
  return request<Job>("/api/jobs/url", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ url, channel_id: channelId ?? null }),
  });
}

export interface GenerateInput {
  prompt: string;
  duration: number;
  style: string;
  platform: string;
  voice: string;
  music: string;
  auto_publish: boolean;
  account_id?: string;
  /** Canal del work context: define el brand kit del job (miniaturas). */
  channel_id?: string | null;
}

export function generateVideo(input: GenerateInput): Promise<{ job_id: string; status: string }> {
  return request<{ job_id: string; status: string }>("/api/generate", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });
}

export function getMusicTracks(): Promise<{ tracks: string[] }> {
  return request<{ tracks: string[] }>("/api/music");
}

export function getJob(id: string): Promise<Job> {
  return request<Job>(`/api/jobs/${id}`);
}

export function listJobs(): Promise<Job[]> {
  return request<Job[]>("/api/jobs");
}

export function getClips(jobId: string): Promise<Clip[]> {
  return request<Clip[]>(`/api/jobs/${jobId}/clips`);
}

export function getStoryboard(jobId: string): Promise<Storyboard> {
  return request<Storyboard>(`/api/jobs/${jobId}/storyboard`);
}

export function setClipPublish(jobId: string, clipId: string, publish: boolean): Promise<Clip> {
  return request<Clip>(`/api/jobs/${jobId}/clips/${clipId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ publish }),
  });
}

export function updateClip(
  jobId: string,
  clipId: string,
  updates: {
    publish?: boolean;
    thumbnail_index?: number;
    destinations?: Destination[];
    title?: string;
    description?: string;
    tags?: string[];
  },
): Promise<Clip> {
  return request<Clip>(`/api/jobs/${jobId}/clips/${clipId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(updates),
  });
}

export function getClipThumbs(
  jobId: string,
  clipId: string,
): Promise<{ thumbnails: Thumbnail[]; selected_index: number }> {
  return request(`/api/jobs/${jobId}/clips/${clipId}/thumbs`);
}

export function selectClipThumb(
  jobId: string,
  clipId: string,
  thumbnail_index: number,
): Promise<Clip> {
  return request<Clip>(`/api/jobs/${jobId}/clips/${clipId}/thumbnail`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ thumbnail_index }),
  });
}

export function updateClipMetadata(
  jobId: string,
  clipId: string,
  metadata: { title?: string; description?: string; tags?: string[] },
): Promise<Clip> {
  return request<Clip>(`/api/jobs/${jobId}/clips/${clipId}/metadata`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(metadata),
  });
}

export function patchJobSettings(
  jobId: string,
  autoPublish: boolean,
  platform?: string,
  account?: string | null,
): Promise<Job> {
  return request<Job>(`/api/jobs/${jobId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      auto_publish: autoPublish,
      auto_publish_platform: platform ?? "youtube_shorts",
      auto_publish_account: account ?? null,
    }),
  });
}

export interface PublishResult {
  clip_id: string;
  status: "ok" | "error" | "skipped";
  post: PlatformPost | null;
  error: string | null;
}

export function publishAll(
  jobId: string,
  platform: string,
  account: string | null,
): Promise<PublishResult[]> {
  return request<PublishResult[]>(`/api/jobs/${jobId}/publish-all`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ platform, account }),
  });
}

export function publishClip(
  jobId: string,
  clipId: string,
  platform: string,
  account: string | null,
): Promise<PlatformPost> {
  return request<PlatformPost>(`/api/jobs/${jobId}/clips/${clipId}/publish`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ platform, account }),
  });
}

export function exportClip(jobId: string, clipId: string): Promise<Clip> {
  return request<Clip>(`/api/jobs/${jobId}/clips/${clipId}/export`, { method: "POST" });
}

export function reprocessJob(jobId: string): Promise<Clip[]> {
  return request<Clip[]>(`/api/jobs/${jobId}/reprocess`, { method: "POST" });
}

export interface RegenerateBody {
  music?: string;
  style?: string;
  voice?: string;
  duration?: number;
}

export function regenerateJob(jobId: string, body: RegenerateBody = {}): Promise<{ job_id: string }> {
  return request<{ job_id: string }>(`/api/jobs/${jobId}/regenerate`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function deleteJobMedia(jobId: string): Promise<{ job_id: string; freed_bytes: number }> {
  return request<{ job_id: string; freed_bytes: number }>(`/api/jobs/${jobId}/media`, {
    method: "DELETE",
  });
}

export function withToken(url: string): string {
  const token = getToken();
  const full = apiUrl(url);
  return token ? `${full}${full.includes("?") ? "&" : "?"}token=${encodeURIComponent(token)}` : full;
}

export function downloadUrl(jobId: string, clipId: string): string {
  return withToken(`/api/jobs/${jobId}/clips/${clipId}/download`);
}

export function previewUrl(jobId: string, clipId: string): string {
  return withToken(`/api/jobs/${jobId}/clips/${clipId}/preview`);
}

export function thumbUrl(jobId: string, clipId: string): string {
  return withToken(`/api/jobs/${jobId}/clips/${clipId}/thumb`);
}

// ── publicaciones ──────────────────────────────────

export function getPosts(jobId: string): Promise<PlatformPost[]> {
  return request<PlatformPost[]>(`/api/jobs/${jobId}/platforms`);
}

export function createPost(jobId: string, clipId: string, input: PostInput): Promise<PlatformPost> {
  return request<PlatformPost>(`/api/jobs/${jobId}/clips/${clipId}/platforms`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });
}

export function updatePost(jobId: string, postId: string, input: PostInput): Promise<PlatformPost> {
  return request<PlatformPost>(`/api/jobs/${jobId}/platforms/${postId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });
}

export function deletePost(jobId: string, postId: string): Promise<void> {
  return request<void>(`/api/jobs/${jobId}/platforms/${postId}`, { method: "DELETE" });
}

export function getYoutubeAuthUrl(accountId: string): Promise<{ auth_url: string; redirect_uri: string }> {
  return request<{ auth_url: string; redirect_uri: string }>(
    `/api/accounts/${accountId}/youtube/auth`,
  );
}

export function getTiktokAuthUrl(accountId: string): Promise<{ auth_url: string; redirect_uri: string }> {
  return request<{ auth_url: string; redirect_uri: string }>(
    `/api/accounts/${accountId}/tiktok/auth`,
  );
}

export function getMetaAuthUrl(accountId: string): Promise<{ auth_url: string; redirect_uri: string }> {
  return request<{ auth_url: string; redirect_uri: string }>(
    `/api/accounts/${accountId}/meta/auth`,
  );
}

export function getDashboard(): Promise<DashboardStats> {
  return request<DashboardStats>("/api/dashboard");
}

export function pollJob(id: string, onUpdate: (job: Job) => void): Promise<Job> {
  return new Promise((resolve, reject) => {
    const timer = window.setInterval(async () => {
      try {
        const job = await getJob(id);
        onUpdate(job);
        if (job.status === "done" || job.status === "failed") {
          window.clearInterval(timer);
          if (job.status === "failed") reject(new Error(job.error ?? "El procesamiento falló"));
          else resolve(job);
        }
      } catch (err) {
        window.clearInterval(timer);
        reject(err instanceof Error ? err : new Error(String(err)));
      }
    }, 700);
  });
}

export const PLATFORM_LABELS: Record<string, string> = {
  youtube_shorts: "YouTube Shorts",
  youtube: "YouTube (video)",
  tiktok: "TikTok",
  facebook_reels: "Facebook Reels",
  instagram_reels: "Instagram Reels",
  otros: "Otra plataforma",
};

/** Espejo de `backend/app/scorer.py::FORMAT_LIMITS`. Solo el máximo importa en
 *  la UI: es lo que decide si el destino recorta el clip al publicar. */
export const PLATFORM_MAX_SECONDS: Record<string, number> = {
  youtube_shorts: 60,
  tiktok: 60,
  facebook_reels: 90,
  instagram_reels: 90,
  youtube: 900,
  otros: 120,
};

/** Plataformas horizontales: el export no debe aplicar `vertical_blur`. */
export const HORIZONTAL_PLATFORMS = new Set(["youtube", "otros"]);

export function maxSecondsFor(platform: string): number {
  return PLATFORM_MAX_SECONDS[platform] ?? 120;
}

// plataforma de publicación -> platform de la cuenta vinculada asociada
export const PLATFORM_ACCOUNT_PLATFORM: Record<string, string> = {
  youtube_shorts: "youtube",
  youtube: "youtube",
  tiktok: "tiktok",
  facebook_reels: "facebook",
  instagram_reels: "instagram",
  otros: "otros",
};

export function accountsForPlatform(
  accounts: LinkedAccount[],
  platform: string,
): LinkedAccount[] {
  const key = PLATFORM_ACCOUNT_PLATFORM[platform] ?? "otros";
  return accounts.filter((a) => a.platform === key);
}

export const POST_STATUS_LABELS: Record<string, string> = {
  no_publicado: "Sin publicar",
  listo: "Listo para subir",
  publicado: "Publicado",
};

export const POST_METHOD_LABELS: Record<string, string> = {
  manual: "subido a mano",
  youtube_api: "subido por la API",
  tiktok_api: "subido por la API",
  meta_api: "subido por la API",
};

export const ACCOUNT_PLATFORM_LABELS: Record<string, string> = {
  youtube: "YouTube",
  tiktok: "TikTok",
  facebook: "Facebook",
  instagram: "Instagram",
  otros: "Otra plataforma",
};

export function formatTimecode(seconds: number): string {
  const total = Math.max(0, Math.floor(seconds));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(h)}:${pad(m)}:${pad(s)}`;
}

export function formatDuration(seconds: number): string {
  const m = Math.floor(seconds / 60);
  const s = Math.round(seconds % 60);
  return `${m}:${String(s).padStart(2, "0")}`;
}

export function formatMoney(amount: number, currency: string): string {
  try {
    return new Intl.NumberFormat("es", {
      style: "currency",
      currency: currency || "USD",
      maximumFractionDigits: 2,
    }).format(amount);
  } catch {
    return `${amount.toFixed(2)} ${currency || "USD"}`;
  }
}
