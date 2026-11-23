"use client";

import React, { useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ArrowLeft, Sparkles } from "lucide-react";
import { blogApi } from "@/lib/blogApi";
import { IdentityBar, can, useIdentity } from "@/components/blog/IdentityBar";
import { ErrorBox, Notice, Spinner, btnPrimary, input } from "@/components/blog/ui";

export default function NewBlogDraftPage() {
  const router = useRouter();
  const identity = useIdentity();
  const [topic, setTopic] = useState(""); const [audience, setAudience] = useState(""); const [brief, setBrief] = useState("");
  const [busy, setBusy] = useState(false); const [error, setError] = useState<unknown>(null);
  const valid = topic.trim().length >= 3 && audience.trim().length >= 3 && brief.trim().length >= 10;

  async function submit(e: React.FormEvent) {
    e.preventDefault(); if (!valid || busy) return;
    setBusy(true); setError(null);
    try { const d = await blogApi.create({ topic: topic.trim(), audience: audience.trim(), brief: brief.trim() }); router.push(`/blog/${d.id}`); }
    catch (err) { setError(err); setBusy(false); }
  }

  return (
    <div className="max-w-3xl mx-auto space-y-5">
      <IdentityBar />
      <Link href="/blog" className="inline-flex items-center gap-1.5 text-xs font-semibold text-slate-500 hover:text-slate-900"><ArrowLeft className="w-3.5 h-3.5" /> All drafts</Link>
      <form onSubmit={submit} className="space-y-5 rounded-xl border border-slate-200 bg-white p-6 shadow-sm">
        <div>
          <h1 className="text-2xl font-bold text-slate-900">New blog draft</h1>
          <p className="mt-1 text-sm text-slate-600">The agent writes only from approved, externally usable company evidence and follows the approved Brand Constitution. A person reviews every draft.</p>
        </div>
        {identity.userId && !can(identity, "content_editor") && <Notice tone="warn">Your current identity does not have the editor role, so the server will refuse this request.</Notice>}
        <label className="block text-sm font-medium text-slate-800">Topic
          <input className={`${input} mt-1`} value={topic} maxLength={300} onChange={(e) => setTopic(e.target.value)} placeholder="e.g. How AI-powered test automation shortens release cycles" />
        </label>
        <label className="block text-sm font-medium text-slate-800">Target audience
          <input className={`${input} mt-1`} value={audience} maxLength={300} onChange={(e) => setAudience(e.target.value)} placeholder="e.g. VP Engineering at enterprise retail and QSR companies" />
        </label>
        <label className="block text-sm font-medium text-slate-800">Content brief
          <textarea className={`${input} mt-1 min-h-[140px]`} value={brief} maxLength={4000} onChange={(e) => setBrief(e.target.value)}
            placeholder="What should the post argue or explain? Key points, angle, call to action, things to avoid." />
          <span className="text-xs text-slate-500">{brief.length}/4000 (at least 10 characters)</span>
        </label>
        <ErrorBox error={error} />
        {busy && <Spinner label="Retrieving evidence and writing the draft. This can take up to a minute..." />}
        <button type="submit" className={btnPrimary} disabled={!valid || busy}><Sparkles className="w-4 h-4" /> Generate draft</button>
      </form>
    </div>
  );
}
