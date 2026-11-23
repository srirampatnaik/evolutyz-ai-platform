// Blog Writing Agent API client. Dev-only identity: the backend currently authenticates with X-Dev-* headers
// (enabled only in development/testing). A production identity provider replaces getIdentity() later.

const API_BASE_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
const BLOG = `${API_BASE_URL}/api/v1/blog`;

export type Role = "content_editor" | "content_reviewer";
export interface Identity { userId: string; roles: Role[] }

const IDENTITY_KEY = "evolutyz.devIdentity";
const DEFAULT_IDENTITY: Identity = { userId: "wanda", roles: ["content_editor"] };

export function getIdentity(): Identity {
  try {
    const raw = window.localStorage.getItem(IDENTITY_KEY);
    if (raw) {
      const parsed = JSON.parse(raw) as Identity;
      if (parsed.userId && Array.isArray(parsed.roles)) return parsed;
    }
  } catch { /* storage unavailable */ }
  return DEFAULT_IDENTITY;
}

export function setIdentity(identity: Identity): void {
  try { window.localStorage.setItem(IDENTITY_KEY, JSON.stringify(identity)); } catch { /* ignore */ }
  window.dispatchEvent(new Event("evolutyz-identity"));
}

export interface Citation {
  label: string; chunk_id: string; document_id: string; title: string; display_title?: string; excerpt?: string;
  source_url?: string | null; heading_path?: string[]; provenance_class?: string;
}
export interface Claim { text: string; evidence: string[] }
export interface ImageSuggestion {
  placement: string; alt_text: string; prompt: string;
  asset?: { key: string; content_type: string; model: string; prompt_used: string; generated_at: string; generated_by: string };
}
export interface Warning { type: string; [key: string]: unknown }
export interface DraftSummary { id: string; scope_key: string; topic: string; title: string; status: DraftStatus; created_by: string; created_at: string }
export type DraftStatus = "DRAFT" | "APPROVED" | "REJECTED";
export interface Draft extends DraftSummary {
  audience: string; brief: string; outline: { heading: string; points: string[] }[]; body_markdown: string;
  claims: Claim[]; citations: Citation[]; image_suggestions: ImageSuggestion[]; warnings: Warning[];
  constitution_id: string; constitution_version: number; generation_meta: Record<string, unknown>;
  reviewer_id: string | null; review_comment: string | null; reviewed_at: string | null;
}

export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string, public details?: unknown) { super(message); }
}

const FRIENDLY: Record<string, string> = {
  NO_APPROVED_CONSTITUTION: "No approved Brand Constitution exists for this scope yet. A brand reviewer must approve one before drafts can be written.",
  INSUFFICIENT_EVIDENCE: "No approved, externally usable company evidence matched this request. A knowledge reviewer must approve relevant documents and allow external marketing use first.",
  DRAFT_VIOLATES_BRAND_RULES: "The text breaks a blocking brand rule, so it was not saved.",
  LLM_UNAVAILABLE: "The writing model is not available right now (not configured or it failed). Nothing was changed.",
  IMAGE_GENERATION_UNAVAILABLE: "Image generation is not available (not configured or the provider failed).",
  SEPARATION_OF_DUTIES: "You cannot review a draft you requested. Ask a different reviewer.",
  FORBIDDEN: "Your current role does not allow this action.",
  AUTHENTICATION_REQUIRED: "Sign-in is required. The backend only accepts the development identity in development mode.",
  CONFLICT: "This draft is no longer open for that action.",
};

async function parse(res: Response): Promise<ApiError> {
  let body: { error?: string; code?: string; details?: unknown; detail?: unknown } = {};
  try { body = await res.json(); } catch { /* not JSON */ }
  const code = body.code || (res.status === 422 ? "VALIDATION_FAILED" : `HTTP_${res.status}`);
  return new ApiError(res.status, code, FRIENDLY[code] || body.error || `Request failed (HTTP ${res.status}).`, body.details ?? body.detail);
}

function headers(json = false): HeadersInit {
  const id = getIdentity();
  const h: Record<string, string> = { Accept: "application/json", "X-Dev-User-Id": id.userId, "X-Dev-Roles": id.roles.join(",") };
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

export const blogApi = {
  list: (status?: DraftStatus) => request<DraftSummary[]>(`/drafts${status ? `?status=${status}` : ""}`),
  get: (id: string) => request<Draft>(`/drafts/${id}`),
  create: (b: { topic: string; audience: string; brief: string; scope?: string }) =>
    request<Draft>("/drafts", { method: "POST", body: JSON.stringify(b) }, true),
  edit: (id: string, b: { title?: string; body_markdown?: string }) =>
    request<Draft>(`/drafts/${id}`, { method: "PUT", body: JSON.stringify(b) }, true),
  regenerate: (id: string, feedback: string) =>
    request<Draft>(`/drafts/${id}/regenerate`, { method: "POST", body: JSON.stringify({ feedback }) }, true),
  review: (id: string, decision: "APPROVE" | "REJECT", comment: string) =>
    request<Draft>(`/drafts/${id}/review`, { method: "POST", body: JSON.stringify({ decision, comment }) }, true),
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
