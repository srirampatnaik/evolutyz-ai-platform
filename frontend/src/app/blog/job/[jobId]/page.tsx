"use client";

import React, { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { AlertTriangle, ArrowLeft, Brain, Check, Circle, Loader2, Minus, X } from "lucide-react";
import { ApiError, Job, blogApi, friendly, jobActive, notifyDraftsChanged } from "@/lib/blogApi";
import { Skeleton, btnPrimary, btnSecondary, fmtElapsed, ErrorBox } from "@/components/blog/ui";
import { cn } from "@/lib/utils";

const LABEL: Record<string, string> = {
  retrieve: "Retrieving approved company knowledge", outline: "Building the article outline", write: "Writing the article",
  validate: "Checking brand rules and sources", save: "Saving the draft",
};
const stepLabel = (k: string) => LABEL[k] ?? (k.startsWith("image_") ? `Generating image ${k.split("_")[1]}` : k);

/** Shows ONLY persisted job state. When the article exists, the studio takes over immediately (images fill in there). */
export default function JobProgressPage() {
  const { jobId } = useParams<{ jobId: string }>();
  const router = useRouter();
  const [job, setJob] = useState<Job | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [offline, setOffline] = useState(false);
  const [now, setNow] = useState(Date.now());
  const [cancelling, setCancelling] = useState(false);
  const done = useRef(false);

  useEffect(() => {
    let stop = false; let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      try {
        const j = await blogApi.getJob(jobId);
        if (stop) return;
        setJob(j); setOffline(false); setError(null);
        if (j.draft_id && !done.current) { done.current = true; notifyDraftsChanged(); router.replace(`/blog/${j.draft_id}`); return; }
        if (!jobActive(j)) return;
      } catch (e) {
        if (stop) return;
        const a = e as ApiError;
        if (a.status === 0) setOffline(true); else { setError(e); return; }
      }
      timer = setTimeout(tick, 1500);
    };
    void tick();
    return () => { stop = true; clearTimeout(timer); };
  }, [jobId, router]);
  useEffect(() => { const t = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(t); }, []);

  const active = jobActive(job);
  useEffect(() => {
    if (!active) return;
    const warn = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = ""; };
    window.addEventListener("beforeunload", warn); return () => window.removeEventListener("beforeunload", warn);
  }, [active]);

  const started = job ? new Date(job.started_at || job.created_at).getTime() : now;
  const elapsed = Math.max(0, Math.round(((job?.finished_at ? new Date(job.finished_at).getTime() : now) - started) / 1000));
  const failed = job?.status === "FAILED"; const cancelled = job?.status === "CANCELLED";

  async function cancel() {
    setCancelling(true);
    try { setJob(await blogApi.cancelJob(jobId)); } catch (e) { setError(e); } finally { setCancelling(false); }
  }

  return (
    <div className="mx-auto w-full max-w-2xl px-4 pb-16 pt-10 sm:px-6 sm:pt-16">
      <Link href="/blog" className="mb-6 inline-flex items-center gap-1.5 text-xs font-medium text-ink-3 hover:text-ink"><ArrowLeft className="h-3.5 w-3.5" /> Blog Writer</Link>
      {!job && !error ? <div className="space-y-3" aria-busy><Skeleton className="h-8 w-2/3" /><Skeleton className="h-56 w-full" /></div> : error && !job ? <ErrorBox error={error} /> : job && (
        <div className="animate-fade-in overflow-hidden rounded-2xl border border-line bg-surface shadow-card" role="status" aria-live="polite">
          {active && <div className="relative h-1 overflow-hidden bg-subtle"><div className="absolute inset-y-0 w-1/3 rounded-full bg-accent motion-safe:animate-indeterminate" /></div>}
          <div className="p-6 sm:p-8">
            <div className="flex items-center gap-3">
              <div className={cn("flex h-10 w-10 items-center justify-center rounded-full", failed ? "bg-danger-soft text-danger" : cancelled ? "bg-subtle text-ink-3" : "bg-accent-soft text-accent")}>
                {failed ? <AlertTriangle className="h-5 w-5" /> : cancelled ? <X className="h-5 w-5" /> : <Brain className={cn("h-5 w-5", active && "motion-safe:animate-pulse")} />}
              </div>
              <div>
                <h1 className="text-lg font-semibold text-ink">{failed ? "The article could not be written" : cancelled ? "Generation cancelled" : job.status === "QUEUED" ? "Waiting to start" : "Writing your article"}</h1>
                <p className="text-sm text-ink-2">{active ? `Elapsed ${fmtElapsed(elapsed)} · the draft opens as soon as the article is saved` : `Ran for ${fmtElapsed(elapsed)}`}</p>
              </div>
            </div>

            <ol className="mt-6 space-y-2.5" aria-label="Generation steps">
              {job.steps.map((st) => (
                <li key={st.key} className={cn("flex items-center gap-3 text-sm transition-colors", st.status === "pending" ? "text-ink-3" : "text-ink")}>
                  <span className="flex h-5 w-5 shrink-0 items-center justify-center">
                    {st.status === "done" ? <Check className="h-4 w-4 text-ok" /> : st.status === "running" ? <Loader2 className="h-4 w-4 animate-spin text-accent" />
                      : st.status === "failed" ? <X className="h-4 w-4 text-danger" /> : st.status === "skipped" ? <Minus className="h-4 w-4 text-ink-3" /> : <Circle className="h-3 w-3 text-line-strong" />}
                  </span>
                  <span className={cn(st.status === "skipped" && "line-through decoration-line-strong")}>{stepLabel(st.key)}</span>
                  {st.status === "failed" && st.error_code && <span className="text-xs text-danger">{st.error_code.replace(/_/g, " ").toLowerCase()}</span>}
                </li>
              ))}
            </ol>
            {job.max_images > 0 && <p className="mt-4 text-xs text-ink-3">Images start only after the article is saved. If an image fails, the article and the other images are kept.</p>}
            {offline && <p className="mt-4 rounded-lg bg-warn-soft px-3 py-2 text-xs text-ink">Connection lost. The job keeps running on the server; reconnecting…</p>}
            {(failed || cancelled) && (
              <div className="mt-5 space-y-3">
                {failed && <div role="alert" className="rounded-lg border border-danger/25 bg-danger-soft p-3 text-sm text-ink">{friendly(job.error_code) || job.error_message || "Something went wrong."}</div>}
                <div className="flex flex-wrap gap-2">
                  <Link href="/blog?restore=1" className={btnPrimary}>Start again with the same brief</Link>
                  <Link href="/library" className={btnSecondary}>Content library</Link>
                </div>
              </div>
            )}
            {active && <div className="mt-6 flex items-center justify-between border-t border-line pt-4"><p className="text-xs text-ink-3">You can safely leave this page: the draft will be waiting in My content when it is ready.</p>
              <button className={btnSecondary} onClick={() => void cancel()} disabled={cancelling || job.cancel_requested}>{job.cancel_requested ? "Cancelling…" : "Cancel"}</button></div>}
          </div>
        </div>
      )}
    </div>
  );
}
