"use client";

import React, { useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ArrowLeft, Sparkles } from "lucide-react";
import { ApiError, blogApi } from "@/lib/blogApi";
import { IdentityBar, can, useIdentity } from "@/components/blog/IdentityBar";
import { ReadinessBanner, useReadiness } from "@/components/blog/ReadinessBanner";
import { Elapsed, ErrorBox, Notice, btnPrimary, input } from "@/components/blog/ui";

const LIMITS = { topic: [3, 300], audience: [3, 300], brief: [10, 4000] } as const;

function hint(value: string, [min, max]: readonly [number, number]): string | null {
  const n = value.trim().length;
  if (n === 0) return null;
  if (n < min) return `Needs at least ${min} characters (${min - n} more).`;
  if (n > max) return `Too long (${n}/${max}).`;
  return null;
}

export default function NewBlogDraftPage() {
  const router = useRouter();
  const identity = useIdentity();
  const { readiness, error: readinessError } = useReadiness();
  const [topic, setTopic] = useState(""); const [audience, setAudience] = useState(""); const [brief, setBrief] = useState("");
  const [busy, setBusy] = useState(false); const [error, setError] = useState<unknown>(null);
  const lock = useRef(false);   // synchronous guard: a second click in the same tick can never start a second request
  const hints = { topic: hint(topic, LIMITS.topic), audience: hint(audience, LIMITS.audience), brief: hint(brief, LIMITS.brief) };
  const valid = topic.trim().length >= 3 && audience.trim().length >= 3 && brief.trim().length >= 10 && !hints.topic && !hints.audience && !hints.brief;
  const blocked = readiness !== null && !readiness.can_generate;

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!valid || busy || lock.current || blocked) return;
    lock.current = true; setBusy(true); setError(null);
    try {
      const d = await blogApi.create({ topic: topic.trim(), audience: audience.trim(), brief: brief.trim() });
      router.push(`/blog/${d.id}`);
    } catch (err) {
      const apiErr = err as ApiError;
      if (apiErr.code === "DUPLICATE_REQUEST" && apiErr.existingDraftId) { router.push(`/blog/${apiErr.existingDraftId}`); return; }
      setError(err); setBusy(false); lock.current = false;
    }
  }

  return (
    <div className="mx-auto max-w-3xl space-y-5">
      <IdentityBar />
      <Link href="/blog" className="inline-flex items-center gap-1.5 text-xs font-semibold text-slate-500 hover:text-slate-900"><ArrowLeft className="h-3.5 w-3.5" /> All drafts</Link>
      <ReadinessBanner readiness={readiness} error={readinessError} />
      <form onSubmit={submit} className="space-y-5 rounded-xl border border-slate-200 bg-white p-4 shadow-sm sm:p-6" aria-busy={busy}>
        <div>
          <h1 className="text-2xl font-bold text-slate-900">New blog draft</h1>
          <p className="mt-1 text-sm text-slate-600">The agent writes only from approved, externally usable company evidence and follows the approved Brand Constitution. A person reviews every draft.</p>
        </div>
        {identity.userId && !can(identity, "content_editor") && <Notice tone="warn">Your current identity does not have the editor role, so the server will refuse this request.</Notice>}
        <label className="block text-sm font-medium text-slate-800">Topic
          <input className={`${input} mt-1`} value={topic} maxLength={300} disabled={busy} onChange={(e) => setTopic(e.target.value)} placeholder="e.g. How AI-powered test automation shortens release cycles" aria-invalid={!!hints.topic} />
          {hints.topic && <span className="text-xs text-rose-700">{hints.topic}</span>}
        </label>
        <label className="block text-sm font-medium text-slate-800">Target audience
          <input className={`${input} mt-1`} value={audience} maxLength={300} disabled={busy} onChange={(e) => setAudience(e.target.value)} placeholder="e.g. VP Engineering at enterprise retail and QSR companies" aria-invalid={!!hints.audience} />
          {hints.audience && <span className="text-xs text-rose-700">{hints.audience}</span>}
        </label>
        <label className="block text-sm font-medium text-slate-800">Content brief
          <textarea className={`${input} mt-1 min-h-[140px]`} value={brief} maxLength={4000} disabled={busy} onChange={(e) => setBrief(e.target.value)}
            placeholder="What should the post argue or explain? Key points, angle, call to action, things to avoid." aria-invalid={!!hints.brief} />
          <span className={`text-xs ${hints.brief ? "text-rose-700" : "text-slate-500"}`}>{hints.brief || `${brief.length}/4000 (at least 10 characters)`}</span>
        </label>
        <ErrorBox error={error} />
        {busy && <Elapsed label="Retrieving approved evidence and writing the draft. This can take up to a minute" />}
        <button type="submit" className={btnPrimary} disabled={!valid || busy || blocked}><Sparkles className="h-4 w-4" /> {busy ? "Generating..." : "Generate draft"}</button>
        {blocked && <p className="text-xs text-amber-800">Generation is disabled until the items above are resolved.</p>}
      </form>
    </div>
  );
}
