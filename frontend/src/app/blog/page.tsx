"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { FilePlus2, RefreshCw } from "lucide-react";
import { DraftStatus, DraftSummary, blogApi } from "@/lib/blogApi";
import { IdentityBar, useIdentity } from "@/components/blog/IdentityBar";
import { ReadinessBanner, useReadiness } from "@/components/blog/ReadinessBanner";
import { ErrorBox, Spinner, StatusBadge, btnPrimary, btnSecondary, input } from "@/components/blog/ui";

export default function BlogDraftsPage() {
  const identity = useIdentity();
  const { readiness, error: readinessError } = useReadiness();
  const [drafts, setDrafts] = useState<DraftSummary[] | null>(null);
  const [filter, setFilter] = useState<DraftStatus | "">("");
  const [error, setError] = useState<unknown>(null);

  const load = useCallback(async () => {
    setError(null); setDrafts(null);
    try { setDrafts(await blogApi.list(filter || undefined)); } catch (e) { setError(e); setDrafts([]); }
  }, [filter]);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { if (identity.userId) void load(); }, [load, identity.userId, identity.roles.join(",")]);

  return (
    <div className="max-w-5xl mx-auto space-y-5">
      <IdentityBar />
      <ReadinessBanner readiness={readiness} error={readinessError} />
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold text-slate-900">Blog drafts</h1>
          <p className="text-sm text-slate-600">Drafts are written from approved company evidence and always wait for human review. Nothing is published automatically.</p>
        </div>
        <Link href="/blog/new" className={btnPrimary}><FilePlus2 className="w-4 h-4" /> New draft</Link>
      </div>
      <div className="flex items-center gap-3">
        <select aria-label="Filter by status" className={`${input} max-w-xs`} value={filter} onChange={(e) => setFilter(e.target.value as DraftStatus | "")}>
          <option value="">All statuses</option><option value="DRAFT">Awaiting review</option><option value="APPROVED">Approved</option><option value="REJECTED">Rejected</option>
        </select>
        <button className={btnSecondary} onClick={() => void load()}><RefreshCw className="w-4 h-4" /> Refresh</button>
      </div>
      <ErrorBox error={error} />
      {drafts === null ? <Spinner label="Loading drafts..." /> : drafts.length === 0 && !error ? (
        <div className="rounded-xl border border-dashed border-slate-300 bg-white p-10 text-center text-sm text-slate-600">
          No drafts yet. <Link href="/blog/new" className="font-semibold text-indigo-600 hover:underline">Create the first one.</Link>
        </div>
      ) : (
        <div className="overflow-x-auto rounded-xl border border-slate-200 bg-white">
          <table className="w-full min-w-[640px] text-sm">
            <thead className="bg-slate-50 text-left text-xs uppercase tracking-wide text-slate-500">
              <tr><th className="px-4 py-3">Title</th><th className="px-4 py-3">Topic</th><th className="px-4 py-3">Status</th><th className="px-4 py-3">Requested by</th><th className="px-4 py-3">Created</th></tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {drafts.map((d) => (
                <tr key={d.id} className="hover:bg-slate-50">
                  <td className="px-4 py-3 font-medium"><Link href={`/blog/${d.id}`} className="text-indigo-700 hover:underline">{d.title}</Link></td>
                  <td className="px-4 py-3 text-slate-600">{d.topic}</td>
                  <td className="px-4 py-3"><StatusBadge status={d.status} /></td>
                  <td className="px-4 py-3 text-slate-600">{d.created_by}</td>
                  <td className="px-4 py-3 text-slate-500">{new Date(d.created_at).toLocaleString()}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
