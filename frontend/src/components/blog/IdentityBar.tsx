"use client";

import React, { useEffect, useState } from "react";
import { UserCog } from "lucide-react";
import { Identity, Role, getIdentity, setIdentity } from "@/lib/blogApi";

const PRESETS: { label: string; identity: Identity }[] = [
  { label: "Editor: wanda", identity: { userId: "wanda", roles: ["content_editor"] } },
  { label: "Reviewer: jules", identity: { userId: "jules", roles: ["content_reviewer"] } },
];

export function useIdentity(): Identity {
  const [identity, setState] = useState<Identity>({ userId: "", roles: [] });
  useEffect(() => {
    const sync = () => setState(getIdentity());
    sync();
    window.addEventListener("evolutyz-identity", sync);
    return () => window.removeEventListener("evolutyz-identity", sync);
  }, []);
  return identity;
}

export function can(identity: Identity, role: Role): boolean { return identity.roles.includes(role); }

export function IdentityBar() {
  const identity = useIdentity();
  const toggle = (role: Role) => {
    const roles = identity.roles.includes(role) ? identity.roles.filter((r) => r !== role) : [...identity.roles, role];
    setIdentity({ ...identity, roles });
  };
  return (
    <div className="flex flex-wrap items-center gap-3 rounded-lg border border-amber-200 bg-amber-50 px-4 py-2 text-xs text-amber-900">
      <UserCog className="w-4 h-4" />
      <span className="font-semibold">Development identity</span>
      <span className="text-amber-800/80">(temporary until real sign-in exists)</span>
      <select aria-label="Identity preset" className="rounded border border-amber-300 bg-white px-2 py-1"
        value="" onChange={(e) => { const p = PRESETS.find((x) => x.label === e.target.value); if (p) setIdentity(p.identity); }}>
        <option value="">Switch preset...</option>
        {PRESETS.map((p) => <option key={p.label}>{p.label}</option>)}
      </select>
      <label className="flex items-center gap-1">User
        <input aria-label="Dev user id" className="w-24 rounded border border-amber-300 bg-white px-2 py-1" value={identity.userId}
          onChange={(e) => setIdentity({ ...identity, userId: e.target.value.trim() })} />
      </label>
      {(["content_editor", "content_reviewer"] as Role[]).map((r) => (
        <label key={r} className="flex items-center gap-1">
          <input type="checkbox" checked={identity.roles.includes(r)} onChange={() => toggle(r)} /> {r.replace("content_", "")}
        </label>
      ))}
    </div>
  );
}
