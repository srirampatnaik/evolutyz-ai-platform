// Blog Writing Agent API client. Dev-only identity: the backend currently authenticates with X-Dev-* headers
// (enabled only in development/testing). A production identity provider replaces getIdentity() later.

import { API_ORIGIN, csrfToken, getSessionUser } from "@/lib/session";

export const API_BASE_URL = API_ORIGIN;
const BLOG = `${API_BASE_URL}/api/v1/blog`;

export type Role = "content_editor" | "content_reviewer" | "admin" | "knowledge_editor" | "knowledge_reviewer" | "brand_editor" | "brand_reviewer";
// brainRead (dev only): lets the Company Brain page call the READ-ONLY knowledge/brand endpoints. It adds reviewer-level dev roles
// to GET requests made by brainApi; it never changes what the Blog Writer sends.
export interface Identity { userId: string; roles: Role[]; brainRead?: boolean }

const IDENTITY_KEY = "evolutyz.devIdentity";
const DEFAULT_IDENTITY: Identity = { userId: "wanda", roles: ["content_editor"], brainRead: true };

export function getIdentity(): Identity {
  if (process.env.NEXT_PUBLIC_AUTH_MODE === "session") {              // hosted build: the identity is the signed-in user; nothing is read from local storage
    const u = getSessionUser();
    return u ? { userId: u.user_id, roles: u.roles as Role[], brainRead: false } : { userId: "", roles: [] };
  }
  try {
    const raw = window.localStorage.getItem(IDENTITY_KEY);
    if (raw) {
      const parsed = JSON.parse(raw) as Identity;
      if (parsed.userId && Array.isArray(parsed.roles)) return { ...parsed, brainRead: parsed.brainRead !== false };
    }
  } catch { /* storage unavailable */ }
  return DEFAULT_IDENTITY;
}

/** Tell the sidebar / overview that the draft list changed (created, reviewed). */
export const notifyDraftsChanged = () => { try { window.dispatchEvent(new Event("evolutyz-drafts")); } catch { /* ignore */ } };

export function setIdentity(identity: Identity): void {
  if (process.env.NEXT_PUBLIC_AUTH_MODE === "session") return;      // developer identity switching does not exist in the hosted build
  try { window.localStorage.setItem(IDENTITY_KEY, JSON.stringify(identity)); } catch { /* ignore */ }
  window.dispatchEvent(new Event("evolutyz-identity"));
}

export interface Citation {
  label: string; chunk_id: string; document_id: string; title: string; display_title?: string; excerpt?: string;
  source_url?: string | null; heading_path?: string[]; provenance_class?: string;
}
export interface Claim { text: string; evidence: string[] }
export type SlotState = "none" | "queued" | "generating" | "ready" | "failed" | "uncertain";
export interface ImageSuggestion {
  placement: string; alt_text: string; prompt: string;
  // slot fields (absent on drafts created before automatic visuals)
  id?: string; role?: "hero" | "section"; after_heading?: string; caption?: string; state?: SlotState; error_code?: string | null; uncertain?: boolean;
  attempts?: number; placement_status?: "ok" | "unplaced" | "stale"; stale_reason?: string; carried_over?: boolean; suggested_prompt?: string;
  asset?: { key: string; content_type: string; model: string; provider?: string | null; prompt_used: string; generated_at: string; generated_by: string };
}
/** Effective state of a slot, including legacy slots that have no `state` yet. */
export const slotState = (s: ImageSuggestion): SlotState => s.state ?? (s.asset ? "ready" : "none");
export const slotRole = (s: ImageSuggestion, index: number): "hero" | "section" => s.role ?? (index === 0 ? "hero" : "section");
export const MAX_IMAGES = 3;
export interface Warning { type: string; [key: string]: unknown }
export interface DraftSummary { id: string; scope_key: string; topic: string; title: string; status: DraftStatus; created_by: string; created_at: string; is_evaluation?: boolean }
export type DraftStatus = "DRAFT" | "APPROVED" | "REJECTED";
export interface Draft extends DraftSummary {
  audience: string; brief: string; outline: { heading: string; points: string[] }[]; body_markdown: string;
  claims: Claim[]; citations: Citation[]; image_suggestions: ImageSuggestion[]; warnings: Warning[];
  constitution_id: string; constitution_version: number; generation_meta: Record<string, unknown>;
  reviewer_id: string | null; review_comment: string | null; reviewed_at: string | null;
  is_evaluation?: boolean; evaluation_notice?: string | null;
}

export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string, public details?: unknown) { super(message); }
  get retryAfter(): number | null {
    const v = (this.details as { retry_after_seconds?: number | null } | undefined)?.retry_after_seconds;
    return typeof v === "number" ? v : null;
  }
  get existingDraftId(): string | null {
    const v = (this.details as { existing_draft_id?: string } | undefined)?.existing_draft_id;
    return typeof v === "string" ? v : null;
  }
}

const FRIENDLY: Record<string, string> = {
  LLM_NOT_CONFIGURED: "The writing model is not configured yet (the API key is missing). Ask the workspace owner to add it, then try again.",
  LLM_AUTH_FAILED: "The AI provider rejected the API key, or the account may not use this model. Nothing was written. Ask the workspace owner to check the key.",
  LLM_RATE_LIMITED: "The AI provider is limiting requests right now. Wait a moment and try again.",
  LLM_TIMEOUT: "The AI provider took too long to answer. Nothing was saved. Try again.",
  LLM_PROVIDER_ERROR: "The AI provider could not complete the request (it may be overloaded, or the model name is wrong). Nothing was saved. Try again shortly.",
  LLM_BAD_RESPONSE: "The AI answered in a form we could not use (incomplete or malformed). Nothing was saved. Try again.",
  LLM_REFUSED: "The AI declined to write this. Rephrase the brief or choose a different topic.",
  IMAGE_TIMEOUT_UNCERTAIN: "The image provider did not answer in time. It may still have been billed, so nothing was retried automatically.",
  INTERRUPTED: "The server restarted while this was running. The article is kept; the unfinished image was not retried automatically.",
  INTERRUPTED_BEFORE_ARTICLE: "The server restarted while the article was being written. Nothing was saved, and some writing calls may have been billed. Start it again if you want.",
  JOB_BUDGET_EXCEEDED: "This job reached its writing budget and was stopped before it could cost more. Try a shorter brief.",
  IMAGE_ALREADY_GENERATING: "This image is already being generated. It will appear when it is ready.",
  IMAGE_LIMIT_REACHED: "A blog can hold at most 3 generated images. Remove one first.",
  IMAGE_STORE_FAILED: "The image was created but could not be stored. Try again.",
  IMAGE_UNKNOWN_ERROR: "The image step ended in an unknown state and may have been billed. Check, then retry only if you want to.",
  IMAGE_AUTH_FAILED: "The image provider rejected the API key, or this account may not use the image model.",
  IMAGE_RATE_LIMITED: "The image provider is limiting requests right now. Wait a moment and try again.",
  IMAGE_TIMEOUT: "The image provider took too long. Try again.",
  IMAGE_PROVIDER_ERROR: "The image provider could not create the image. Try again, or change the prompt.",
  IMAGE_BAD_RESPONSE: "The image provider returned something that is not a usable image. Try again.",
  IMAGE_REJECTED: "The image provider's safety system declined this prompt. Edit the prompt and try again.",
  DUPLICATE_REQUEST: "You just generated a draft from exactly this request.",
  GENERATION_IN_PROGRESS: "This exact request is already being generated. Wait for it to finish.",
  NO_APPROVED_CONSTITUTION: "No approved Brand Constitution exists for this scope yet. A brand reviewer must approve one before drafts can be written.",
  INSUFFICIENT_EVIDENCE: "No approved, externally usable company evidence matched this request. A knowledge reviewer must approve relevant documents and allow external marketing use first.",
  DRAFT_VIOLATES_BRAND_RULES: "The text breaks a blocking brand rule, so it was not saved.",
  LLM_UNAVAILABLE: "The writing model is not available right now (not configured or it failed). Nothing was changed.",
  IMAGE_GENERATION_UNAVAILABLE: "Image generation is not available (not configured or the provider failed).",
  SEPARATION_OF_DUTIES: "You cannot review a draft you requested. Ask a different reviewer.",
  FORBIDDEN: "Your current role does not allow this action.",
  AUTHENTICATION_REQUIRED: process.env.NEXT_PUBLIC_AUTH_MODE === "session" ? "Your session has ended. Please sign in again." : "Sign-in is required. The backend only accepts the development identity in development mode.",
  QUOTA_EXCEEDED: "A usage limit for this review has been reached.",
  TOO_MANY_ATTEMPTS: "Too many attempts. Please wait a few minutes and try again.",
  CSRF_FAILED: "Your session security token is out of date. Reload the page and try again.",
  BAD_ORIGIN: "This request was blocked because it did not come from this site.",
  EVALUATION_DRAFT_NOT_APPROVABLE: "Evaluation drafts cannot be approved for publication. Give feedback or reject, then rewrite.",
  NO_EVALUATION_CONSTITUTION: "No proposed Brand Constitution has been authorized for evaluation yet. The workspace owner must do that first.",
  SCOPE_NOT_ALLOWED: "This environment only works with the evaluation knowledge set.",
  CONFLICT: "This draft is no longer open for that action.",
  NETWORK: "Cannot reach the Evolutyz backend. Check that the demo API is running, then try again.",
};

export const friendly = (code?: string | null): string | undefined => (code ? FRIENDLY[code] : undefined);

export async function parse(res: Response): Promise<ApiError> {
  if (res.status === 401 && process.env.NEXT_PUBLIC_AUTH_MODE === "session") { try { window.dispatchEvent(new Event("evolutyz-session-expired")); } catch { /* SSR */ } }
  let body: { error?: string; code?: string; details?: unknown; detail?: unknown } = {};
  try { body = await res.json(); } catch { /* not JSON */ }
  const code = body.code || (res.status === 422 ? "VALIDATION_FAILED" : `HTTP_${res.status}`);
  let message = FRIENDLY[code] || body.error;
  if (!message && Array.isArray(body.detail)) {   // FastAPI request validation: [{loc: [...], msg: "..."}]
    message = (body.detail as { loc?: unknown[]; msg?: string }[]).map((d) => `${String((d.loc || []).slice(-1)[0] ?? "field")}: ${d.msg}`).join("; ");
  }
  return new ApiError(res.status, code, message || `Request failed (HTTP ${res.status}).`, body.details ?? body.detail);
}

export function headers(json = false, extraRoles: string[] = []): HeadersInit {
  const h: Record<string, string> = { Accept: "application/json" };
  if (process.env.NEXT_PUBLIC_AUTH_MODE === "session") { h["X-CSRF-Token"] = csrfToken(); }       // cookie session: no developer headers, ever
  else { const id = getIdentity(); h["X-Dev-User-Id"] = id.userId; h["X-Dev-Roles"] = [...id.roles, ...extraRoles].join(","); }
  if (json) h["Content-Type"] = "application/json";
  return h;
}

async function request<T>(path: string, init: RequestInit = {}, json = false): Promise<T> {
  let res: Response;
  try { res = await fetch(`${BLOG}${path}`, { cache: "no-store", ...init, headers: { ...headers(json), ...(init.headers || {}) } }); }
  catch { throw new ApiError(0, "NETWORK", "Cannot reach the backend. Check that it is running."); }
  if (!res.ok) throw await parse(res);
  return (await res.json()) as T;
}

export type VisualMode = "TEXT_ONLY" | "HERO_ONLY" | "FULL";
export interface VisualInfo {
  max_images: number; default_mode: VisualMode; estimates_configured: boolean; note: string;
  modes: { mode: VisualMode; label: string; max_images: number; text_calls: number; max_estimated_usd: number | null; available: boolean }[];
}
export type JobStatus = "QUEUED" | "RUNNING" | "SUCCEEDED" | "PARTIAL" | "FAILED" | "CANCELLED";
export interface JobStep { key: string; status: "pending" | "running" | "done" | "failed" | "skipped"; started_at?: string; finished_at?: string; error_code?: string }
export interface Job {
  id: string; status: JobStatus; visual_mode: VisualMode; steps: JobStep[]; draft_id: string | null; error_code: string | null; error_message: string | null;
  cancel_requested: boolean; created_at: string; started_at: string | null; finished_at: string | null; max_images: number; reused: boolean;
  usage: Record<string, number>; images: { index: number; id: string; role: string; state: SlotState; error_code: string | null; uncertain: boolean }[];
}
export const jobActive = (j: Pick<Job, "status"> | null) => !!j && (j.status === "QUEUED" || j.status === "RUNNING");

export interface Readiness {
  scope: string;
  text_model: { provider: string | null; model: string | null; configured: boolean };
  image_model: { provider: string | null; model: string | null; configured: boolean };
  evaluation?: boolean;
  constitution: { approved: boolean; version: number | null; status?: string | null; evaluation?: boolean };
  evidence: { approved_documents: number; approved_chunks: number };
  can_generate: boolean; can_generate_images: boolean; visual?: VisualInfo;
  blockers: { code: string; message: string }[];
}

export interface UsageRow { limit: number | null; used: number; remaining: number | null; resets_at: string }
export interface Usage {
  enabled: boolean;
  user_daily: { jobs: UsageRow; rewrites: UsageRow; image_retries: UsageRow };
  global_monthly: { jobs: UsageRow; rewrites: UsageRow; image_calls: UsageRow };
  max_images_per_article: number;
}

export const blogApi = {
  usage: () => request<Usage>("/usage"),
  readiness: () => request<Readiness>("/readiness"),
  list: (status?: DraftStatus, limit = 50, offset = 0) => request<DraftSummary[]>(`/drafts?limit=${limit}&offset=${offset}${status ? `&status=${status}` : ""}`),
  get: (id: string) => request<Draft>(`/drafts/${id}`),
  create: (b: { topic: string; audience: string; brief: string; scope?: string }) =>
    request<Draft>("/drafts", { method: "POST", body: JSON.stringify(b) }, true),
  edit: (id: string, b: { title?: string; body_markdown?: string }) =>
    request<Draft>(`/drafts/${id}`, { method: "PUT", body: JSON.stringify(b) }, true),
  regenerate: (id: string, feedback: string) =>
    request<Draft>(`/drafts/${id}/regenerate`, { method: "POST", body: JSON.stringify({ feedback }) }, true),
  review: (id: string, decision: "APPROVE" | "REJECT", comment: string) =>
    request<Draft>(`/drafts/${id}/review`, { method: "POST", body: JSON.stringify({ decision, comment }) }, true),
  createJob: (b: { topic: string; audience: string; brief: string; visual_mode: VisualMode; scope?: string }, idempotencyKey: string) =>
    request<Job>("/jobs", { method: "POST", body: JSON.stringify(b), headers: { "Idempotency-Key": idempotencyKey } }, true),
  getJob: (id: string) => request<Job>(`/jobs/${id}`),
  cancelJob: (id: string) => request<Job>(`/jobs/${id}/cancel`, { method: "POST" }),
  patchImage: (id: string, index: number, b: { role?: "hero" | "section"; after_heading?: string; prompt?: string; alt_text?: string; caption?: string }) =>
    request<Draft>(`/drafts/${id}/images/${index}`, { method: "PATCH", body: JSON.stringify(b) }, true),
  removeImage: (id: string, index: number, mode: "asset" | "slot") => request<Draft>(`/drafts/${id}/images/${index}?mode=${mode}`, { method: "DELETE" }),
  addImage: (id: string, b: { role: "hero" | "section"; after_heading?: string; prompt: string; alt_text?: string }) =>
    request<Draft>(`/drafts/${id}/images`, { method: "POST", body: JSON.stringify(b) }, true),
  generateImage: (id: string, index: number, prompt?: string) =>
    request<Draft>(`/drafts/${id}/images/${index}/generate`, { method: "POST", body: JSON.stringify(prompt ? { prompt } : {}) }, true),
  async fetchBlob(path: string): Promise<Blob> {
    let res: Response;
    try { res = await fetch(`${BLOG}${path}`, { cache: "no-store", headers: headers() }); }
    catch { throw new ApiError(0, "NETWORK", "Cannot reach the backend."); }
    if (!res.ok) throw await parse(res);
    return res.blob();
  },
};

export function downloadBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url; a.download = filename; document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export const WARNING_LABELS: Record<string, { label: string; severity: "high" | "medium" | "info" }> = {
  UNGROUNDED_CLAIM: { label: "Unsupported claim: no matching source evidence", severity: "high" },
  BANNED_PHRASE: { label: "Banned phrase (warn level)", severity: "medium" },
  RESTRICTED_CLAIM: { label: "Restricted claim: needs review", severity: "high" },
  EDITED_AFTER_GENERATION: { label: "Edited by a person: citations describe the generated version", severity: "info" },
};
