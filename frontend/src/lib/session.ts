// Session (cookie) authentication client for the hosted Early Access build.
//
// AUTH_MODE is a BUILD-TIME constant (NEXT_PUBLIC_AUTH_MODE). In "session" mode the browser never sends the development
// identity headers, never shows developer controls, and talks to the API on the same origin with an HttpOnly cookie.
// In "dev" mode (local development only) nothing here is used.

export const AUTH_MODE: "session" | "dev" = process.env.NEXT_PUBLIC_AUTH_MODE === "session" ? "session" : "dev";
export const BANNER_TEXT = "Early access. Generated content and proposed company knowledge are for evaluation and need review before publication.";
export const BANNER_SHORT = "Early access";

export type AppRole = "admin" | "content_editor" | "content_reviewer" | "knowledge_editor" | "knowledge_reviewer" | "brand_editor" | "brand_reviewer";
export interface SessionUser {
  user_id: string; email: string; display_name: string; roles: AppRole[]; csrf_token: string; early_access: boolean; evaluation_only: boolean;
  visitor?: boolean;   // public demo: an anonymous visitor who never signed in
}

let current: SessionUser | null = null;
export const getSessionUser = (): SessionUser | null => current;
export function setSessionUser(u: SessionUser | null): void {
  current = u;
  try { window.dispatchEvent(new Event("evolutyz-identity")); } catch { /* SSR */ }
}
export const csrfToken = (): string => current?.csrf_token ?? "";

/** The one place that knows the API base for browser calls: same origin (empty string) in session mode. */
export const API_ORIGIN = process.env.NEXT_PUBLIC_AUTH_MODE === "session" ? (process.env.NEXT_PUBLIC_API_URL || "") : (process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000");

export class AuthError extends Error {
  constructor(public status: number, public code: string, message: string, public details?: { retry_after_seconds?: number } & Record<string, unknown>) { super(message); }
}

async function call<T>(method: string, path: string, body?: unknown, opts: { csrf?: boolean } = {}): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (opts.csrf !== false && method !== "GET") headers["X-CSRF-Token"] = csrfToken();
  let res: Response;
  try { res = await fetch(`${API_ORIGIN}/api/v1${path}`, { method, headers, credentials: "same-origin", cache: "no-store", body: body === undefined ? undefined : JSON.stringify(body) }); }
  catch { throw new AuthError(0, "NETWORK", "Cannot reach the server. Check your connection and try again."); }
  if (res.status === 204) return undefined as T;
  let data: { error?: string; code?: string; details?: Record<string, unknown>; detail?: unknown } = {};
  try { data = await res.json(); } catch { /* empty */ }
  if (!res.ok) {
    let message = data.error || `Request failed (HTTP ${res.status}).`;
    if (Array.isArray(data.detail)) message = (data.detail as { msg?: string }[]).map((d) => d.msg).join("; ");
    throw new AuthError(res.status, data.code || `HTTP_${res.status}`, message, data.details as never);
  }
  return data as T;
}

export interface AdminUser { id: string; email: string; display_name: string; roles: AppRole[]; is_active: boolean; last_login_at: string | null; created_at: string }
export interface Invite { id: string; purpose: string; email: string; display_name: string | null; roles: AppRole[] | null; created_by: string; created_at: string; expires_at: string }
export interface LinkIssued { invite: Invite; link: string; expires_at: string }
export interface FeedbackNote { id: string; user_id: string; context: string | null; page: string | null; message: string; created_at: string }
export interface RoleInfo { role: AppRole; description: string }
export interface EvalCandidates {
  scope: string;
  documents: { id: string; title: string; status: string; approval_status: string; provenance_class: string; access: string; source_url: string | null; authorization_id: string | null }[];
  constitutions: { id: string; version: number; status: string; title: string | null; authorization_id: string | null }[];
}

export const authApi = {
  me: () => call<SessionUser>("GET", "/auth/me"),
  login: (email: string, password: string) => call<SessionUser>("POST", "/auth/login", { email, password }, { csrf: false }),
  logout: () => call<void>("POST", "/auth/logout"),
  previewLink: (token: string, purpose?: "INVITE" | "RESET" | "LINK_INVITE" | "ACCESS") => call<{ email: string; display_name: string | null; purpose: string; expires_at: string }>("POST", "/auth/links/preview", { token, purpose: purpose ?? null }, { csrf: false }),
  /** Spend a private access link (explicit click only: merely opening the page never consumes it). */
  redeemAccess: (token: string) => call<SessionUser>("POST", "/auth/access/redeem", { token }, { csrf: false }),
  feedback: (message: string, context?: string, page?: string) => call<{ id: string }>("POST", "/auth/feedback", { message, context: context || null, page: page || null }),
  acceptInvite: (token: string, password: string, display_name?: string) => call<SessionUser>("POST", "/auth/invites/accept", { token, password, display_name: display_name || null }, { csrf: false }),
  resetPassword: (token: string, password: string) => call<void>("POST", "/auth/password/reset", { token, password }, { csrf: false }),
  changePassword: (current_password: string, new_password: string) => call<void>("POST", "/auth/password/change", { current_password, new_password }),
  admin: {
    roles: () => call<{ roles: RoleInfo[] }>("GET", "/admin/roles"),
    users: () => call<AdminUser[]>("GET", "/admin/users"),
    patchUser: (id: string, b: { roles?: AppRole[]; is_active?: boolean; display_name?: string }) => call<AdminUser>("PATCH", `/admin/users/${id}`, b),
    revokeSessions: (id: string) => call<void>("POST", `/admin/users/${id}/revoke-sessions`),
    resetLink: (id: string) => call<LinkIssued>("POST", `/admin/users/${id}/reset-link`),
    invites: () => call<Invite[]>("GET", "/admin/invites"),
    createInvite: (b: { email: string; display_name?: string; roles: AppRole[]; method?: "link" | "password" }) => call<LinkIssued>("POST", "/admin/invites", b),
    accessLink: (id: string) => call<LinkIssued>("POST", `/admin/users/${id}/access-link`),
    feedback: () => call<FeedbackNote[]>("GET", "/admin/feedback"),
    revokeInvite: (id: string) => call<void>("DELETE", `/admin/invites/${id}`),
    evalCandidates: () => call<EvalCandidates>("GET", "/evaluation/candidates"),
    evalAuthorize: (subject_type: "DOCUMENT" | "CONSTITUTION", subject_id: string, note: string) => call<{ id: string }>("POST", "/evaluation/authorizations", { subject_type, subject_id, note }),
    evalRevoke: (authorization_id: string) => call<void>("DELETE", `/evaluation/authorizations/${authorization_id}`),
  },
};

/** Read the one-time token from the URL fragment (#t=...). A fragment is never sent to any server or written to access logs. */
export function tokenFromHash(): string {
  if (typeof window === "undefined") return "";
  const m = /(?:^|[#&])t=([^&]+)/.exec(window.location.hash);
  return m ? decodeURIComponent(m[1]) : "";
}
export function scrubHash(): void {
  try { window.history.replaceState(null, "", window.location.pathname + window.location.search); } catch { /* ignore */ }
}

/** The two access concepts shown to people. Underneath, the full role system is unchanged. */
export const isOwner = (u: { roles: string[] } | null | undefined): boolean => !!u && u.roles.includes("admin");
export const accessLabel = (u: { roles: string[]; visitor?: boolean } | null | undefined): string => (isOwner(u) ? "Workspace owner" : u?.visitor ? "Public demo" : "Guest collaborator");
/** How a draft's author is shown. Demo visitors have random internal ids that mean nothing to people. */
export const personName = (id: string): string => (id.startsWith("anon:") ? (id === current?.user_id ? "you" : "a demo visitor") : id);
/** What a guest gets: write, refine, review (someone else's draft) and export. They can never manage access. */
export const GUEST_ROLES: AppRole[] = ["content_editor", "content_reviewer"];
