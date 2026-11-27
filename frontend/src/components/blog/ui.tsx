import React from "react";
import Link from "next/link";
import { AlertTriangle, CheckCircle2, Loader2, XCircle } from "lucide-react";
import { ApiError, DraftStatus } from "@/lib/blogApi";

export function StatusBadge({ status }: { status: DraftStatus }) {
  const cls = status === "APPROVED" ? "bg-emerald-100 text-emerald-800" : status === "REJECTED" ? "bg-rose-100 text-rose-800" : "bg-amber-100 text-amber-800";
  const label = status === "DRAFT" ? "Awaiting review" : status === "APPROVED" ? "Approved (not published)" : "Rejected";
  return <span className={`inline-flex rounded-full px-2.5 py-0.5 text-xs font-semibold ${cls}`}>{label}</span>;
}

export function Spinner({ label }: { label: string }) {
  return <div role="status" className="flex items-center gap-2 text-sm text-slate-600"><Loader2 className="w-4 h-4 animate-spin" />{label}</div>;
}

/** Spinner with an elapsed-time counter, for the 20-90 second generation calls. */
export function Elapsed({ label }: { label: string }) {
  const [seconds, setSeconds] = React.useState(0);
  React.useEffect(() => { const t = setInterval(() => setSeconds((x) => x + 1), 1000); return () => clearInterval(t); }, []);
  return <Spinner label={`${label} (${seconds}s)`} />;
}

export function ErrorBox({ error }: { error: unknown }) {
  if (!error) return null;
  const e = error as ApiError;
  const violations = (e.details as { violations?: { type: string; phrase?: string; claim?: string }[] } | undefined)?.violations;
  return (
    <div role="alert" className="rounded-lg border border-rose-200 bg-rose-50 p-3 text-sm text-rose-900">
      <div className="flex items-start gap-2"><XCircle className="w-4 h-4 mt-0.5 shrink-0" /><div>
        <p>{e.message || "Something went wrong."}{typeof e.retryAfter === "number" ? ` Try again in about ${e.retryAfter} seconds.` : ""}</p>
        {e.existingDraftId && <p className="mt-1"><Link className="font-semibold underline" href={`/blog/${e.existingDraftId}`}>Open that draft</Link></p>}
        {violations && <ul className="mt-1 list-disc pl-5 text-xs">{violations.map((v, i) => <li key={i}>{v.type}{v.phrase ? `: "${v.phrase}"` : v.claim ? `: "${v.claim}"` : ""}</li>)}</ul>}
      </div></div>
    </div>
  );
}

export function Notice({ tone, children }: { tone: "ok" | "warn"; children: React.ReactNode }) {
  const cls = tone === "ok" ? "border-emerald-200 bg-emerald-50 text-emerald-900" : "border-amber-200 bg-amber-50 text-amber-900";
  const Icon = tone === "ok" ? CheckCircle2 : AlertTriangle;
  return <div className={`flex items-start gap-2 rounded-lg border p-3 text-sm ${cls}`}><Icon className="w-4 h-4 mt-0.5 shrink-0" /><div>{children}</div></div>;
}

export const btn = "inline-flex items-center gap-2 rounded-lg px-4 py-2 text-sm font-semibold transition-colors disabled:opacity-50 disabled:cursor-not-allowed";
export const btnPrimary = `${btn} bg-indigo-600 text-white hover:bg-indigo-700`;
export const btnSecondary = `${btn} border border-slate-300 bg-white text-slate-700 hover:bg-slate-50`;
export const input = "w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 focus:border-indigo-500 focus:outline-none focus:ring-1 focus:ring-indigo-500";
