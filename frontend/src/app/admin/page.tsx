"use client";

import React, { useCallback, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { Check, Copy, FlaskConical, KeyRound, Link2, Loader2, MailPlus, MessageSquareText, ShieldCheck, UserX, UserCheck, LogOut, X } from "lucide-react";
import { useAuth } from "@/components/auth/AuthProvider";
import { Field } from "@/components/auth/AuthLayout";
import { Notice, Pill, Spinner, btnGhost, btnPrimary, btnSecondary, btnSm, card, eyebrow, input } from "@/components/blog/ui";
import { AdminUser, AppRole, AuthError, EvalCandidates, FeedbackNote, Invite, LinkIssued, RoleInfo, authApi } from "@/lib/session";

const fmt = (iso: string | null) => (iso ? new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }) : "Never");
const roleLabel = (r: string) => r.replace(/_/g, " ");

function RolePicker({ roles, value, onChange, idp }: { roles: RoleInfo[]; value: AppRole[]; onChange: (v: AppRole[]) => void; idp: string }) {
  const toggle = (r: AppRole) => onChange(value.includes(r) ? value.filter((x) => x !== r) : [...value, r]);
  return (
    <fieldset className="space-y-1.5">
      <legend className="sr-only">Roles</legend>
      {roles.map((r) => (
        <label key={r.role} htmlFor={`${idp}-${r.role}`} className="flex cursor-pointer items-start gap-2.5 rounded-lg border border-line px-3 py-2 hover:bg-subtle">
          <input id={`${idp}-${r.role}`} type="checkbox" className="mt-0.5 accent-[rgb(var(--accent))]" checked={value.includes(r.role)} onChange={() => toggle(r.role)} />
          <span className="min-w-0"><span className="block text-sm font-medium capitalize text-ink">{roleLabel(r.role)}</span><span className="block text-xs text-ink-3">{r.description}</span></span>
        </label>
      ))}
    </fieldset>
  );
}

function IssuedLink({ issued, onClose, what }: { issued: LinkIssued; onClose: () => void; what: string }) {
  const [copied, setCopied] = useState(false);
  const copy = async () => { try { await navigator.clipboard.writeText(issued.link); setCopied(true); setTimeout(() => setCopied(false), 2000); } catch { /* the field is selectable */ } };
  return (
    <div className={`${card} border-accent/30 p-4`} role="status">
      <div className="flex items-start justify-between gap-3">
        <p className="text-sm font-semibold text-ink">{what} for {issued.invite.email}</p>
        <button onClick={onClose} aria-label="Dismiss" className="rounded p-1 text-ink-3 hover:bg-subtle"><X className="h-4 w-4" /></button>
      </div>
      <p className="mt-1 text-xs text-ink-2">Send this link privately (it works once and expires {fmt(issued.expires_at)}). <strong>It is shown only now</strong> and cannot be displayed again.</p>
      <div className="mt-3 flex gap-2">
        <input readOnly aria-label="One-time link" className={`${input} font-mono text-xs`} value={issued.link} onFocus={(e) => e.currentTarget.select()} />
        <button onClick={copy} className={btnSecondary}>{copied ? <Check className="h-4 w-4" /> : <Copy className="h-4 w-4" />}{copied ? "Copied" : "Copy"}</button>
      </div>
    </div>
  );
}

/** Administrator decision: which public sample documents and which PROPOSED constitution the Early Access review may use.
 *  An authorization never approves anything; it is recorded with the administrator's name and a reason, and can be revoked. */
function EvaluationSet({ onError }: { onError: (m: string) => void }) {
  const [data, setData] = useState<EvalCandidates | null>(null);
  const [notes, setNotes] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState<string | null>(null);
  const load = useCallback(async () => { try { setData(await authApi.admin.evalCandidates()); } catch (e) { onError((e as AuthError).message); } }, [onError]);
  useEffect(() => { void load(); }, [load]);
  const act = async (key: string, fn: () => Promise<unknown>) => { setBusy(key); try { await fn(); await load(); } catch (e) { onError((e as AuthError).message); } finally { setBusy(null); } };
  const row = (kind: "DOCUMENT" | "CONSTITUTION", id: string, title: string, meta: string, authId: string | null, eligible = true) => (
    <li key={id} className="flex flex-wrap items-center justify-between gap-3 py-3">
      <div className="min-w-0"><p className="truncate text-sm font-medium text-ink">{title}</p><p className="text-xs text-ink-3">{meta}</p></div>
      {authId ? (
        <div className="flex items-center gap-2"><Pill tone="ok">Authorized for evaluation</Pill><button className={`${btnGhost} ${btnSm}`} disabled={busy === id} onClick={() => void act(id, () => authApi.admin.evalRevoke(authId))}>Revoke</button></div>
      ) : (
        <div className="flex items-center gap-2">
          <input aria-label={`Reason for authorizing ${title}`} className={`${input} !w-56 !py-1.5 text-xs`} placeholder="Reason (recorded)" value={notes[id] || ""} onChange={(e) => setNotes({ ...notes, [id]: e.target.value })} />
          <button className={`${btnSecondary} ${btnSm}`} disabled={!eligible || busy === id || (notes[id] || "").trim().length < 3} onClick={() => void act(id, () => authApi.admin.evalAuthorize(kind, id, notes[id].trim()))}>Authorize</button>
        </div>)}
    </li>);
  return (
    <section className={`${card} p-5`} aria-labelledby="eval-h">
      <h2 id="eval-h" className="flex items-center gap-2 text-base font-semibold text-ink"><FlaskConical className="h-4 w-4 text-accent" />Evaluation set</h2>
      <p className="mt-1 text-xs text-ink-2">Choose what the Early Access review may use. This does <strong>not approve</strong> anything: documents stay “pending”, the Brand Constitution stays “proposed”, and drafts written from them can never be approved for publication. Only public sample information can be authorized.</p>
      {!data ? <div className="mt-3"><Spinner label="Loading…" /></div> : (<>
        <h3 className="mt-4 text-sm font-semibold text-ink">Proposed Brand Constitution</h3>
        {data.constitutions.length === 0 ? <p className="mt-1 text-xs text-ink-3">None loaded yet. Run the evaluation-set loader first.</p>
          : <ul className="divide-y divide-line">{data.constitutions.map((c) => row("CONSTITUTION", c.id, `${c.title || "Brand Constitution"} (v${c.version})`, `Status: ${c.status} · proposal, not approved`, c.authorization_id, c.status !== "REJECTED" && c.status !== "ARCHIVED"))}</ul>}
        <h3 className="mt-4 text-sm font-semibold text-ink">Public sample documents</h3>
        {data.documents.length === 0 ? <p className="mt-1 text-xs text-ink-3">None loaded yet. Run the evaluation-set loader first.</p>
          : <ul className="divide-y divide-line">{data.documents.map((d) => row("DOCUMENT", d.id, d.title, `${d.source_url || "no source URL"} · ${d.status} · approval: ${d.approval_status}`, d.authorization_id, d.status === "PROCESSED" && d.access === "PUBLIC" && d.provenance_class === "PUBLIC_CRAWLED" && d.approval_status !== "REJECTED"))}</ul>}
      </>)}
    </section>
  );
}

export default function AdminPage() {
  const router = useRouter();
  const { user, status } = useAuth();
  const [roles, setRoles] = useState<RoleInfo[]>([]);
  const [users, setUsers] = useState<AdminUser[] | null>(null);
  const [invites, setInvites] = useState<Invite[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [issued, setIssued] = useState<{ link: LinkIssued; what: string } | null>(null);
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [newRoles, setNewRoles] = useState<AppRole[]>(["content_editor"]);
  const [busy, setBusy] = useState<string | null>(null);
  const [usePassword, setUsePassword] = useState(false);
  const [notes, setNotes] = useState<FeedbackNote[] | null>(null);
  const [editing, setEditing] = useState<{ id: string; roles: AppRole[] } | null>(null);

  const isAdmin = !!user?.roles.includes("admin");
  const load = useCallback(async () => {
    try { const [r, u, i, f] = await Promise.all([authApi.admin.roles(), authApi.admin.users(), authApi.admin.invites(), authApi.admin.feedback()]); setRoles(r.roles); setUsers(u); setInvites(i); setNotes(f); }
    catch (e) { setError((e as AuthError).message); }
  }, []);
  useEffect(() => { if (status === "authed" && isAdmin) void load(); }, [status, isAdmin, load]);
  useEffect(() => { if (process.env.NEXT_PUBLIC_AUTH_MODE !== "session") router.replace("/"); }, [router]);

  const run = async (key: string, fn: () => Promise<void>) => { setBusy(key); setError(null); try { await fn(); } catch (e) { setError((e as AuthError).message); } finally { setBusy(null); } };

  if (status === "loading") return <div className="p-8"><Spinner label="Loading…" /></div>;
  if (!isAdmin) return <div className="mx-auto max-w-xl p-8"><Notice tone="warn">Only administrators can manage users.</Notice></div>;

  return (
    <div className="mx-auto max-w-5xl space-y-8 px-4 py-8 md:px-8">
      <div>
        <p className={eyebrow}>Administration</p>
        <h1 className="mt-1 text-2xl font-semibold tracking-tight text-ink">People &amp; access</h1>
        <p className="mt-1 text-sm text-ink-2">Access is by invitation only. You choose each person’s roles; people cannot change their own. Administrators can manage accounts but cannot review content unless they are also given a reviewer role.</p>
      </div>
      {error && <div role="alert" className="rounded-lg border border-danger/25 bg-danger-soft p-3 text-sm font-medium text-danger">{error}</div>}
      {issued && <IssuedLink issued={issued.link} what={issued.what} onClose={() => setIssued(null)} />}

      <section className={`${card} p-5`} aria-labelledby="invite-h">
        <h2 id="invite-h" className="flex items-center gap-2 text-base font-semibold text-ink"><MailPlus className="h-4 w-4 text-accent" />Invite someone</h2>
        <p className="mt-1 text-xs text-ink-2">They get a private one-time link: no password to create. Share it directly with them.</p>
        <form className="mt-4 grid gap-5 md:grid-cols-2" onSubmit={(e) => { e.preventDefault(); void run("invite", async () => { const l = await authApi.admin.createInvite({ email: email.trim(), display_name: name.trim() || undefined, roles: newRoles, method: usePassword ? "password" : "link" }); setIssued({ link: l, what: usePassword ? "Invitation link created" : "Private access link created" }); setEmail(""); setName(""); await load(); }); }}>
          <div>
            <Field label="E-mail address" htmlFor="inv-email"><input id="inv-email" className={input} type="email" required value={email} onChange={(e) => setEmail(e.target.value)} /></Field>
            <Field label="Name (optional)" htmlFor="inv-name"><input id="inv-name" className={input} value={name} onChange={(e) => setName(e.target.value)} /></Field>
            <label className="mb-3 flex items-center gap-2 text-xs text-ink-2"><input type="checkbox" className="accent-[rgb(var(--accent))]" checked={usePassword} onChange={(e) => setUsePassword(e.target.checked)} />Let them choose a password instead</label>
            <button className={btnPrimary} disabled={busy === "invite" || !email || newRoles.length === 0}>{busy === "invite" && <Loader2 className="h-4 w-4 animate-spin" />}Create private link</button>
          </div>
          <div><p className="mb-1.5 text-xs font-medium text-ink-2">Roles</p><RolePicker roles={roles} value={newRoles} onChange={setNewRoles} idp="new" /></div>
        </form>
      </section>

      <section aria-labelledby="open-h">
        <h2 id="open-h" className="mb-3 text-base font-semibold text-ink">Open invitations</h2>
        {!invites ? <Spinner label="Loading…" /> : invites.length === 0 ? <p className="text-sm text-ink-3">No open invitations.</p> : (
          <ul className={`${card} divide-y divide-line`}>
            {invites.map((i) => (
              <li key={i.id} className="flex flex-wrap items-center justify-between gap-3 px-4 py-3">
                <div className="min-w-0"><p className="truncate text-sm font-medium text-ink">{i.email}</p><p className="text-xs text-ink-3">{i.purpose === "ACCESS" ? "Access link" : i.purpose === "LINK_INVITE" ? "Private link" : "Password invitation"} · {(i.roles || []).map(roleLabel).join(", ")} · expires {fmt(i.expires_at)} · by {i.created_by}</p></div>
                <button className={`${btnGhost} ${btnSm}`} disabled={busy === i.id} onClick={() => void run(i.id, async () => { await authApi.admin.revokeInvite(i.id); await load(); })}>Revoke</button>
              </li>))}
          </ul>)}
      </section>

      <EvaluationSet onError={setError} />

      <section aria-labelledby="fb-h" className={`${card} p-5`}>
        <h2 id="fb-h" className="flex items-center gap-2 text-base font-semibold text-ink"><MessageSquareText className="h-4 w-4 text-accent" />Feedback from reviewers</h2>
        {!notes ? <div className="mt-3"><Spinner label="Loading…" /></div> : notes.length === 0 ? <p className="mt-2 text-sm text-ink-3">Nothing yet.</p> : (
          <ul className="mt-3 divide-y divide-line">{notes.map((n) => (
            <li key={n.id} className="py-3"><p className="text-sm text-ink">{n.message}</p><p className="mt-0.5 text-xs text-ink-3">{n.user_id}{n.context ? ` · ${n.context}` : ""}{n.page ? ` · ${n.page}` : ""} · {fmt(n.created_at)}</p></li>))}</ul>)}
      </section>

      <section aria-labelledby="users-h">
        <h2 id="users-h" className="mb-3 flex items-center gap-2 text-base font-semibold text-ink"><ShieldCheck className="h-4 w-4 text-accent" />Accounts</h2>
        {!users ? <Spinner label="Loading…" /> : (
          <ul className={`${card} divide-y divide-line`}>
            {users.map((u) => {
              const me = u.email === user?.email;
              return (
                <li key={u.id} className="px-4 py-3">
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div className="min-w-0">
                      <p className="flex items-center gap-2 truncate text-sm font-medium text-ink">{u.display_name}{me && <Pill tone="accent">You</Pill>}{!u.is_active && <Pill tone="danger">Disabled</Pill>}</p>
                      <p className="truncate text-xs text-ink-3">{u.email} · last sign-in {fmt(u.last_login_at)}</p>
                      <p className="mt-1 flex flex-wrap gap-1">{u.roles.map((r) => <Pill key={r} className="capitalize">{roleLabel(r)}</Pill>)}</p>
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      <button className={`${btnSecondary} ${btnSm}`} onClick={() => setEditing(editing?.id === u.id ? null : { id: u.id, roles: u.roles })}>Roles</button>
                      <button className={`${btnSecondary} ${btnSm}`} disabled={busy === `a${u.id}` || !u.is_active} onClick={() => void run(`a${u.id}`, async () => { setIssued({ link: await authApi.admin.accessLink(u.id), what: "New private access link created" }); await load(); })}><Link2 className="h-3.5 w-3.5" />Access link</button>
                      <button className={`${btnSecondary} ${btnSm}`} disabled={busy === `r${u.id}`} onClick={() => void run(`r${u.id}`, async () => { setIssued({ link: await authApi.admin.resetLink(u.id), what: "Password reset link created" }); })}><KeyRound className="h-3.5 w-3.5" />Reset link</button>
                      <button className={`${btnSecondary} ${btnSm}`} disabled={busy === `s${u.id}`} onClick={() => void run(`s${u.id}`, async () => { await authApi.admin.revokeSessions(u.id); })}><LogOut className="h-3.5 w-3.5" />Sign out everywhere</button>
                      {u.is_active
                        ? <button className={`${btnSecondary} ${btnSm} !text-danger hover:!bg-danger-soft`} disabled={busy === `d${u.id}`} onClick={() => void run(`d${u.id}`, async () => { await authApi.admin.patchUser(u.id, { is_active: false }); await load(); })}><UserX className="h-3.5 w-3.5" />Revoke access</button>
                        : <button className={`${btnSecondary} ${btnSm}`} disabled={busy === `d${u.id}`} onClick={() => void run(`d${u.id}`, async () => { await authApi.admin.patchUser(u.id, { is_active: true }); await load(); })}><UserCheck className="h-3.5 w-3.5" />Restore access</button>}
                    </div>
                  </div>
                  {editing?.id === u.id && (
                    <div className="mt-3 rounded-lg bg-subtle p-3">
                      <RolePicker roles={roles} value={editing.roles} onChange={(v) => setEditing({ id: u.id, roles: v })} idp={`u${u.id}`} />
                      <p className="mt-2 text-xs text-ink-3">Changing roles signs the person out so the new access applies at their next sign-in.</p>
                      <div className="mt-2 flex gap-2">
                        <button className={`${btnPrimary} ${btnSm}`} disabled={editing.roles.length === 0 || busy === `p${u.id}`} onClick={() => void run(`p${u.id}`, async () => { await authApi.admin.patchUser(u.id, { roles: editing.roles }); setEditing(null); await load(); })}>Save roles</button>
                        <button className={`${btnGhost} ${btnSm}`} onClick={() => setEditing(null)}>Cancel</button>
                      </div>
                    </div>)}
                </li>);
            })}
          </ul>)}
      </section>
    </div>
  );
}
