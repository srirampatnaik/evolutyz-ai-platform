"use client";

import React, { useEffect, useState } from "react";
import { Brain, ShieldAlert } from "lucide-react";
import { Readiness, blogApi } from "@/lib/blogApi";
import { useIdentity } from "@/components/blog/IdentityBar";
import { Skeleton } from "@/components/blog/ui";
import { cn } from "@/lib/utils";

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

/** One-line Evolutyz Brain status; expands into actionable blockers when something is missing. */
export function BrainStatus({ readiness, error, compact = false }: { readiness: Readiness | null; error: string | null; compact?: boolean }) {
  if (error) return <div role="status" className="rounded-lg border border-line bg-surface px-3 py-2 text-xs text-ink-2">Brain status unavailable: {error}</div>;
  if (!readiness) return <Skeleton className="h-9 w-full max-w-md" />;
  const ok = readiness.can_generate;
  const ev = !!readiness.evaluation;      // Early Access: proposed constitution + sample knowledge, never described as approved
  const n = readiness.evidence.approved_documents;
  const parts = ev ? [
    readiness.constitution.version ? `Proposed Brand Constitution v${readiness.constitution.version} (not approved)` : "No proposed Brand Constitution yet",
    `${n} sample document${n === 1 ? "" : "s"} authorized for evaluation`,
  ] : [
    readiness.constitution.approved ? `Brand Constitution v${readiness.constitution.version}` : "No approved Brand Constitution",
    `${n} approved document${n === 1 ? "" : "s"}`,
  ];
  if (compact && ok) return (       // one quiet line: nothing to act on, so nothing to draw attention to
    <p role="status" className="inline-flex flex-wrap items-center justify-center gap-x-2 text-xs text-ink-3"><span className="h-1.5 w-1.5 rounded-full bg-ok" aria-hidden /><span className="font-medium text-ink-2">{ev ? "Evaluation set ready" : "Evolutyz Brain ready"}</span><span>· {parts.join(" · ")}</span></p>);
  return (
    <div role="status" className={cn("rounded-lg border px-3 py-2 text-xs", ok ? "border-line bg-surface text-ink-2" : "border-warn/30 bg-warn-soft text-ink")}>
      <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
        {ok ? <span className="relative flex h-2 w-2"><span className="absolute inline-flex h-full w-full rounded-full bg-ok opacity-40 motion-safe:animate-ping" /><span className="relative inline-flex h-2 w-2 rounded-full bg-ok" /></span> : <ShieldAlert className="h-3.5 w-3.5 text-warn" />}
        <Brain className="h-3.5 w-3.5 text-ink-3" />
        <span className="font-medium text-ink">{ok ? (ev ? "Evaluation set is ready" : "Evolutyz Brain is ready") : (ev ? "Evaluation set needs attention" : "Evolutyz Brain needs attention")}</span>
        <span className="text-ink-3">{parts.join(" · ")}</span>
      </div>
      {!ok && readiness.blockers.length > 0 && <ul className="mt-1.5 space-y-0.5 pl-1">{readiness.blockers.map((b) => <li key={b.code}>{b.message}</li>)}</ul>}
    </div>
  );
}

/** Backwards-compatible name used by older pages. */
export const ReadinessBanner = BrainStatus;
