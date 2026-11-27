"use client";

import React, { useEffect, useState } from "react";
import { CheckCircle2, ShieldAlert } from "lucide-react";
import { Readiness, blogApi } from "@/lib/blogApi";
import { useIdentity } from "@/components/blog/IdentityBar";

/** Tells the user BEFORE they wait for a draft whether the writer can actually run: key, constitution, approved knowledge. */
export function useReadiness(): { readiness: Readiness | null; error: string | null } {
  const identity = useIdentity();
  const [readiness, setReadiness] = useState<Readiness | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!identity.userId) return;
    let cancelled = false;
    blogApi.readiness().then((r) => { if (!cancelled) { setReadiness(r); setError(null); } })
      .catch((e: Error) => { if (!cancelled) { setReadiness(null); setError(e.message); } });
    return () => { cancelled = true; };
  }, [identity.userId, identity.roles.join(",")]); // eslint-disable-line react-hooks/exhaustive-deps
  return { readiness, error };
}

export function ReadinessBanner({ readiness, error }: { readiness: Readiness | null; error: string | null }) {
  if (error) return <div role="status" className="rounded-lg border border-slate-200 bg-white p-3 text-xs text-slate-600">Setup status unavailable: {error}</div>;
  if (!readiness) return null;
  const ok = readiness.can_generate;
  const m = readiness.text_model; const i = readiness.image_model;
  return (
    <div role="status" className={`rounded-lg border p-3 text-sm ${ok ? "border-emerald-200 bg-emerald-50 text-emerald-900" : "border-amber-300 bg-amber-50 text-amber-900"}`}>
      <div className="flex items-start gap-2">
        {ok ? <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" /> : <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0" />}
        <div className="space-y-1">
          <p className="font-semibold">{ok ? "Ready to write" : "Not ready to write yet"}</p>
          {readiness.blockers.map((b) => <p key={b.code}>{b.message}</p>)}
          <p className="text-xs opacity-90">
            Approved Brand Constitution: {readiness.constitution.approved ? `yes (v${readiness.constitution.version})` : "no"} &middot;
            Approved knowledge: {readiness.evidence.approved_documents} documents, {readiness.evidence.approved_chunks} passages &middot;
            Writer: {m.provider ? `${m.provider}${m.model ? ` / ${m.model}` : ""}` : "none"} ({m.configured ? "configured" : "not configured"}) &middot;
            Images: {i.provider ? `${i.provider}${i.model ? ` / ${i.model}` : ""}` : "none"} ({i.configured ? "configured" : "not configured"})
          </p>
        </div>
      </div>
    </div>
  );
}
