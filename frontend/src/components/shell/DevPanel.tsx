"use client";

import React, { useEffect, useRef, useState } from "react";
import { Wrench } from "lucide-react";
import { Identity, Role, setIdentity } from "@/lib/blogApi";
import { useIdentity } from "@/components/blog/IdentityBar";
import { Tip, input } from "@/components/blog/ui";

const PRESETS: { label: string; identity: Identity }[] = [
  { label: "Editor (wanda)", identity: { userId: "wanda", roles: ["content_editor"], brainRead: true } },
  { label: "Reviewer (jules)", identity: { userId: "jules", roles: ["content_reviewer"], brainRead: true } },
];

/** Compact, clearly separate developer controls. The development identity is temporary until real sign-in exists. */
export function DevPanel() {
  const identity = useIdentity();
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const away = (e: MouseEvent) => { if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false); };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", away); document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("mousedown", away); document.removeEventListener("keydown", esc); };
  }, [open]);
  const toggle = (role: Role) => setIdentity({ ...identity, roles: identity.roles.includes(role) ? identity.roles.filter((r) => r !== role) : [...identity.roles, role] });
  const preset = PRESETS.find((p) => p.identity.userId === identity.userId && p.identity.roles.join() === identity.roles.join());
  return (
    <div className="relative" ref={ref}>
      <Tip text="Developer controls (demo only)">
        <button onClick={() => setOpen((o) => !o)} aria-expanded={open} aria-haspopup="dialog" aria-label="Developer controls"
          className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-dashed border-line-strong px-2 text-xs font-medium text-ink-3 hover:border-ink-3 hover:text-ink">
          <Wrench className="h-3.5 w-3.5" /><span className="hidden sm:inline">Dev</span>
        </button>
      </Tip>
      {open && (
        <div role="dialog" aria-label="Developer controls" className="absolute right-0 top-full z-50 mt-2 w-72 animate-fade-in rounded-xl border border-line bg-surface p-4 shadow-pop">
          <p className="text-xs font-semibold text-ink">Developer controls</p>
          <p className="mb-3 mt-0.5 text-[11px] text-ink-3">Temporary development identity, accepted only by the isolated demo API. Replaced by real sign-in later.</p>
          <label className="mb-3 block text-xs font-medium text-ink-2">Preset
            <select className={`${input} mt-1 !py-1.5 text-xs`} value={preset?.label ?? ""} onChange={(e) => { const p = PRESETS.find((x) => x.label === e.target.value); if (p) setIdentity(p.identity); }}>
              <option value="">Custom</option>{PRESETS.map((p) => <option key={p.label}>{p.label}</option>)}
            </select>
          </label>
          <label className="mb-3 block text-xs font-medium text-ink-2">User id
            <input aria-label="Dev user id" className={`${input} mt-1 !py-1.5 text-xs`} value={identity.userId} onChange={(e) => setIdentity({ ...identity, userId: e.target.value.trim() })} />
          </label>
          <fieldset className="space-y-1.5 text-xs text-ink-2">
            <legend className="mb-1 font-medium">Roles</legend>
            {(["content_editor", "content_reviewer"] as Role[]).map((r) => (
              <label key={r} className="flex items-center gap-2"><input type="checkbox" className="accent-[rgb(var(--accent))]" checked={identity.roles.includes(r)} onChange={() => toggle(r)} />{r.replace("content_", "")}</label>
            ))}
            <label className="flex items-start gap-2 pt-1"><input type="checkbox" className="mt-0.5 accent-[rgb(var(--accent))]" checked={identity.brainRead !== false} onChange={(e) => setIdentity({ ...identity, brainRead: e.target.checked })} />
              <span>Brain read access<span className="block text-[11px] text-ink-3">Lets the Company Brain page read knowledge and brand data. Read-only.</span></span></label>
          </fieldset>
        </div>
      )}
    </div>
  );
}
