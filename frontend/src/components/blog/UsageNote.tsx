"use client";

import React, { useCallback, useEffect, useState } from "react";
import { Gauge } from "lucide-react";
import { Usage, UsageRow, blogApi } from "@/lib/blogApi";
import { useIdentity } from "@/components/blog/IdentityBar";

const left = (r: UsageRow) => (r.remaining === null ? "unlimited" : `${r.remaining} of ${r.limit} left`);
const resets = (iso: string) => new Date(iso).toLocaleString(undefined, { weekday: "short", hour: "numeric", minute: "2-digit" });

/** Shows the signed-in reviewer's remaining generations today. Hidden when usage limits are switched off (local development). */
export function UsageNote({ refreshKey = 0, bare = false }: { refreshKey?: number; bare?: boolean }) {
  const identity = useIdentity();
  const [u, setU] = useState<Usage | null>(null);
  const load = useCallback(() => { blogApi.usage().then(setU).catch(() => setU(null)); }, []);
  useEffect(() => { if (identity.userId) load(); }, [identity.userId, refreshKey, load]);
  useEffect(() => { window.addEventListener("evolutyz-drafts", load); return () => window.removeEventListener("evolutyz-drafts", load); }, [load]);
  if (!u || !u.enabled) return null;
  const jobs = u.user_daily.jobs;
  const out = jobs.remaining === 0;
  if (bare && !out) return <p role="status" className="inline-flex flex-wrap items-center justify-center gap-x-2 text-xs text-ink-3"><Gauge className="h-3.5 w-3.5" aria-hidden /><span className="font-medium text-ink-2">{left(jobs)} article{jobs.limit === 1 ? "" : "s"} today</span><span>· up to {u.max_images_per_article} images each</span></p>;
  return (
    <div role="status" className={`flex flex-wrap items-center gap-x-3 gap-y-1 rounded-lg border px-3 py-2 text-xs ${out ? "border-warn/30 bg-warn-soft text-ink" : "border-line bg-surface text-ink-2"}`}>
      <Gauge className="h-3.5 w-3.5 text-ink-3" aria-hidden />
      <span className="font-medium text-ink">Today: {left(jobs)} article{jobs.limit === 1 ? "" : "s"}</span>
      <span className="text-ink-3">{left(u.user_daily.rewrites)} rewrites · {left(u.user_daily.image_retries)} extra images · up to {u.max_images_per_article} images per article · resets {resets(jobs.resets_at)}</span>
      {u.global_monthly.jobs.remaining === 0 && <span className="font-medium text-warn">The shared monthly budget is used up.</span>}
    </div>
  );
}
