"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import { Check, Copy, Link2, Loader2, UserPlus, X } from "lucide-react";
import { Pill, btnGhost, btnPrimary, btnSecondary, btnSm, input } from "@/components/blog/ui";
import { AdminUser, AuthError, GUEST_ROLES, Invite, LinkIssued, authApi } from "@/lib/session";

const fmt = (iso: string | null) => (iso ? new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short" }) : "not yet");

/** Share the workspace: name + e-mail -> one private, single-use link for a Guest collaborator. The same secure access-link API as before;
 *  the person never sees roles, invitations or administration. The list below shows who has access and lets the owner renew or revoke it. */
export function ShareDialog({ onClose }: { onClose: () => void }) {
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [issued, setIssued] = useState<{ who: string; link: LinkIssued } | null>(null);
  const [copied, setCopied] = useState(false);
  const [guests, setGuests] = useState<AdminUser[] | null>(null);
  const [pending, setPending] = useState<Invite[]>([]);
  const first = useRef<HTMLInputElement>(null);

  const load = useCallback(async () => {
    try { const [u, i] = await Promise.all([authApi.admin.users(), authApi.admin.invites()]); setGuests(u.filter((x) => !x.roles.includes("admin"))); setPending(i.filter((x) => x.purpose !== "ACCESS")); }
    catch (e) { setError((e as AuthError).message); }
  }, []);
  useEffect(() => { void load(); first.current?.focus(); }, [load]);
  useEffect(() => { const esc = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); }; document.addEventListener("keydown", esc); return () => document.removeEventListener("keydown", esc); }, [onClose]);

  const run = async (key: string, fn: () => Promise<void>) => { setBusy(key); setError(null); try { await fn(); await load(); } catch (e) { setError((e as AuthError).message); } finally { setBusy(null); } };
  const show = (who: string, link: LinkIssued) => { setIssued({ who, link }); setCopied(false); };
  const copy = async () => { if (!issued) return; try { await navigator.clipboard.writeText(issued.link.link); setCopied(true); setTimeout(() => setCopied(false), 2000); } catch { /* the field is selectable */ } };

  return (
    <div className="fixed inset-0 z-[90] flex items-end justify-center bg-ink/30 p-4 animate-fade-in sm:items-center" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div role="dialog" aria-modal="true" aria-labelledby="share-h" className="flex max-h-[90vh] w-full max-w-lg flex-col overflow-hidden rounded-2xl border border-line bg-surface shadow-pop">
        <div className="flex items-start justify-between gap-3 border-b border-line px-5 py-4">
          <div><h2 id="share-h" className="flex items-center gap-2 text-base font-semibold text-ink"><UserPlus className="h-4 w-4 text-accent" />Share this workspace</h2>
            <p className="mt-0.5 text-xs text-ink-3">Guests can create, refine, review and export content and explore the Company Brain. They cannot manage access.</p></div>
          <button onClick={onClose} aria-label="Close" className="rounded p-1 text-ink-3 hover:bg-subtle"><X className="h-4 w-4" /></button>
        </div>
        <div className="space-y-5 overflow-y-auto px-5 py-4">
          <form onSubmit={(e) => { e.preventDefault(); void run("create", async () => { const l = await authApi.admin.createInvite({ email: email.trim(), display_name: name.trim() || undefined, roles: GUEST_ROLES, method: "link" }); show(name.trim() || email.trim(), l); setName(""); setEmail(""); }); }} className="space-y-3">
            <div className="grid gap-3 sm:grid-cols-2">
              <div><label htmlFor="sh-name" className="mb-1 block text-xs font-medium text-ink-2">Name</label><input id="sh-name" ref={first} className={input} value={name} onChange={(e) => setName(e.target.value)} autoComplete="off" /></div>
              <div><label htmlFor="sh-email" className="mb-1 block text-xs font-medium text-ink-2">Email address</label><input id="sh-email" type="email" required className={input} value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="off" /></div>
            </div>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="text-xs text-ink-2">Access: <Pill tone="neutral">Guest collaborator</Pill></p>
              <button className={btnPrimary} disabled={busy === "create" || !email.trim()}>{busy === "create" ? <Loader2 className="h-4 w-4 animate-spin" /> : <Link2 className="h-4 w-4" />}Create private link</button>
            </div>
          </form>

          {error && <div role="alert" className="rounded-lg border border-danger/25 bg-danger-soft p-3 text-sm font-medium text-danger">{error}</div>}
          {issued && (
            <div className="rounded-xl border border-accent/30 bg-accent-soft/40 p-3" role="status">
              <p className="text-sm font-medium text-ink">Private link for {issued.who}</p>
              <p className="mt-0.5 text-xs text-ink-2">Send it to them directly. It works once and expires {fmt(issued.link.expires_at)}; it is shown only now.</p>
              <div className="mt-2 flex gap-2"><input readOnly aria-label="Private link" className={`${input} font-mono text-xs`} value={issued.link.link} onFocus={(e) => e.currentTarget.select()} />
                <button onClick={copy} className={btnSecondary}>{copied ? <Check className="h-4 w-4" /> : <Copy className="h-4 w-4" />}{copied ? "Copied" : "Copy"}</button></div>
            </div>)}

          <div>
            <h3 className="mb-2 text-xs font-semibold uppercase tracking-[0.08em] text-ink-3">Who has access</h3>
            {!guests ? <p className="text-sm text-ink-3">Loading…</p> : guests.length === 0 && pending.length === 0 ? <p className="rounded-lg border border-dashed border-line-strong px-3 py-4 text-center text-sm text-ink-3">Nobody yet. Create a private link above.</p> : (
              <ul className="divide-y divide-line rounded-xl border border-line">
                {pending.map((p) => (
                  <li key={p.id} className="flex items-center justify-between gap-3 px-3 py-2.5"><div className="min-w-0"><p className="truncate text-sm font-medium text-ink">{p.display_name || p.email}</p><p className="truncate text-xs text-ink-3">{p.email} · link not opened yet · expires {fmt(p.expires_at)}</p></div>
                    <button className={`${btnGhost} ${btnSm}`} disabled={busy === p.id} onClick={() => void run(p.id, async () => { await authApi.admin.revokeInvite(p.id); })}>Revoke</button></li>))}
                {guests.map((g) => (
                  <li key={g.id} className="flex items-center justify-between gap-3 px-3 py-2.5">
                    <div className="min-w-0"><p className="flex items-center gap-2 truncate text-sm font-medium text-ink">{g.display_name}{!g.is_active && <Pill tone="danger">Access revoked</Pill>}</p><p className="truncate text-xs text-ink-3">{g.email} · last active {fmt(g.last_login_at)}</p></div>
                    <div className="flex shrink-0 gap-1.5">
                      {g.is_active && <button className={`${btnSecondary} ${btnSm}`} disabled={busy === `n${g.id}`} onClick={() => void run(`n${g.id}`, async () => show(g.display_name, await authApi.admin.accessLink(g.id)))}>Renew</button>}
                      {g.is_active
                        ? <button className={`${btnSecondary} ${btnSm} !text-danger hover:!bg-danger-soft`} disabled={busy === `r${g.id}`} onClick={() => void run(`r${g.id}`, async () => { await authApi.admin.patchUser(g.id, { is_active: false }); })}>Revoke</button>
                        : <button className={`${btnSecondary} ${btnSm}`} disabled={busy === `r${g.id}`} onClick={() => void run(`r${g.id}`, async () => { await authApi.admin.patchUser(g.id, { is_active: true }); })}>Restore</button>}
                    </div>
                  </li>))}
              </ul>)}
          </div>
        </div>
      </div>
    </div>
  );
}
