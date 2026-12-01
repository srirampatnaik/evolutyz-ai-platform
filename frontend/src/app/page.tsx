"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import { ArrowRight, Brain, FileText, MessageSquareText, Sparkles } from "lucide-react";
import { DraftSummary, blogApi } from "@/lib/blogApi";
import { useIdentity } from "@/components/blog/IdentityBar";
import { useReadiness } from "@/components/blog/ReadinessBanner";
import { UsageNote } from "@/components/blog/UsageNote";
import { Pill, Skeleton, StatusBadge, btnPrimary, card } from "@/components/blog/ui";
import { FEEDBACK_ENABLED, useFeedback } from "@/components/shell/Feedback";
import { useAuth } from "@/components/auth/AuthProvider";
import { personName } from "@/lib/session";
import { relativeTime } from "@/lib/draftMeta";
import { STARTERS } from "@/lib/starters";

const PLANNED = ["LinkedIn Writer", "Email Writer", "Newsletter Writer", "Case Study Writer"];
const greeting = () => { const h = new Date().getHours(); return h < 12 ? "Good morning" : h < 18 ? "Good afternoon" : "Good evening"; };

export default function HomePage() {
  const identity = useIdentity();
  const { user } = useAuth();
  const { readiness } = useReadiness();
  const openFeedback = useFeedback();
  const [recent, setRecent] = useState<DraftSummary[] | null>(null);
  const [hello, setHello] = useState("Welcome");
  useEffect(() => { setHello(greeting()); }, []);
  useEffect(() => { if (identity.userId) blogApi.list(undefined, 5).then(setRecent).catch(() => setRecent([])); }, [identity.userId, identity.roles.join(",")]); // eslint-disable-line react-hooks/exhaustive-deps
  const first = user?.visitor ? "" : (user?.display_name || "").split(/\s+/)[0];
  const canWrite = identity.roles.includes("content_editor");
  const evaluation = !!readiness?.evaluation;
  const sources = readiness?.evidence.approved_documents ?? 0;

  return (
    <div className="mx-auto w-full max-w-5xl px-4 pb-20 pt-8 sm:px-6 sm:pt-14">
      <section>
        {first && <p className="text-sm font-medium text-ink-3">{hello}, {first}</p>}
        <h1 className="mt-1 max-w-2xl text-3xl font-semibold leading-tight tracking-tight text-ink sm:text-[2.4rem]">Create content grounded in what Evolutyz knows.</h1>
        <p className="mt-3 max-w-xl text-[15px] leading-relaxed text-ink-2">Every draft is written from the Company Brain, with sources you can check, and waits for a person to review it.</p>
        <div className="mt-6 flex flex-wrap items-center gap-3">
          <Link href="/blog" className={`${btnPrimary} !px-5 !py-2.5`}><Sparkles className="h-4 w-4" />Create a blog article</Link>
          <UsageNote />
        </div>
        {!canWrite && identity.userId && <p className="mt-3 text-sm text-ink-3">Your access lets you review content but not write new drafts.</p>}
      </section>

      <section className="mt-10" aria-label="Ways to start">
        <h2 className="mb-3 text-xs font-semibold uppercase tracking-[0.08em] text-ink-3">Start from an idea</h2>
        <div className="grid gap-3 sm:grid-cols-2">
          {STARTERS.slice(0, 4).map((s, i) => (
            <Link key={s.title} href={`/blog?starter=${i}`} className="group rounded-xl border border-line bg-surface px-4 py-3.5 transition-all hover:-translate-y-0.5 hover:border-line-strong hover:shadow-card">
              <span className="block text-sm font-medium text-ink">{s.title}</span>
              <span className="mt-0.5 line-clamp-2 text-[13px] leading-snug text-ink-3">{s.topic}</span>
            </Link>))}
        </div>
      </section>

      <section className="mt-10" aria-label="Recent work">
        <div className="mb-3 flex items-center justify-between"><h2 className="text-xs font-semibold uppercase tracking-[0.08em] text-ink-3">Recent work</h2><Link href="/library" className="text-xs font-medium text-accent hover:underline">See all</Link></div>
        {recent === null ? <div className="space-y-2">{[0, 1].map((i) => <Skeleton key={i} className="h-14" />)}</div>
          : recent.length === 0 ? <p className="rounded-xl border border-dashed border-line-strong px-4 py-8 text-center text-sm text-ink-3">Nothing here yet. <Link href="/blog" className="font-medium text-accent hover:underline">Create your first article</Link> and it will appear here.</p>
          : <ul className="divide-y divide-line overflow-hidden rounded-xl border border-line bg-surface">{recent.map((d) => (
              <li key={d.id}><Link href={`/blog/${d.id}`} className="flex items-center justify-between gap-3 px-4 py-3 transition-colors hover:bg-subtle">
                <span className="min-w-0"><span className="block truncate text-sm font-medium text-ink">{d.title}</span><span className="text-xs text-ink-3">{relativeTime(d.created_at)}{d.created_by !== identity.userId ? ` · ${personName(d.created_by).split("@")[0]}` : ""}</span></span>
                <span className="flex shrink-0 items-center gap-1.5">{d.is_evaluation && <Pill tone="neutral" className="hidden sm:inline-flex">Evaluation</Pill>}<StatusBadge status={d.status} /></span></Link></li>))}</ul>}
      </section>

      <section className="mt-10 grid gap-4 md:grid-cols-5" aria-label="Agents and the Evolutyz Brain">
        <div className={`${card} p-5 md:col-span-3`}>
          <div className="flex items-center justify-between"><div className="flex items-center gap-2.5"><span className="flex h-9 w-9 items-center justify-center rounded-lg bg-accent-soft text-accent"><FileText className="h-[18px] w-[18px]" /></span><h3 className="text-[15px] font-semibold text-ink">Blog Writer</h3></div><Pill tone="ok">Available</Pill></div>
          <p className="mt-3 text-sm leading-relaxed text-ink-2">Turns an idea into a researched, cited article with images, ready to refine, review and export.</p>
          <Link href="/blog" className="mt-3 inline-flex items-center gap-1 text-sm font-medium text-accent hover:underline">Open Blog Writer<ArrowRight className="h-3.5 w-3.5" /></Link>
          <p className="mt-4 border-t border-line pt-3 text-xs text-ink-3">Planned: {PLANNED.join(" · ")}. <Link href="/agents" className="font-medium text-accent hover:underline">About agents</Link></p>
        </div>
        <div className={`${card} p-5 md:col-span-2`}>
          <div className="flex items-center gap-2.5"><span className="flex h-9 w-9 items-center justify-center rounded-lg bg-subtle text-ink-2"><Brain className="h-[18px] w-[18px]" /></span><h3 className="text-[15px] font-semibold text-ink">Evolutyz Brain</h3></div>
          <p className="mt-3 text-sm leading-relaxed text-ink-2">The shared knowledge behind every agent{evaluation ? ": for this review, a proposal built from the public website" : ""}.{readiness ? ` ${sources} source${sources === 1 ? "" : "s"} connected.` : ""}</p>
          <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-1">
            <Link href="/brain" className="text-sm font-medium text-accent hover:underline">Explore the Brain</Link>
            {FEEDBACK_ENABLED && <button onClick={() => openFeedback({ context: "Home: Evolutyz Brain" })} className="inline-flex items-center gap-1 text-sm text-ink-2 hover:text-ink"><MessageSquareText className="h-3.5 w-3.5" />Something missing?</button>}
          </div>
        </div>
      </section>
    </div>
  );
}
