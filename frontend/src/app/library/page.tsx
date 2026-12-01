"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { FilePlus2, FileText, Search } from "lucide-react";
import { Draft, DraftStatus, DraftSummary, blogApi } from "@/lib/blogApi";
import { useIdentity } from "@/components/blog/IdentityBar";
import { personName } from "@/lib/session";
import { EmptyState, ErrorBox, Skeleton, StatusBadge, btnPrimary, btnSecondary, input } from "@/components/blog/ui";
import { excerptOf, heroIndex, loadDetail, loadThumb, readingMinutes, relativeTime, wordCount } from "@/lib/draftMeta";
import { cn } from "@/lib/utils";

const PAGE = 24;
const FILTERS: { id: DraftStatus | ""; label: string }[] = [{ id: "", label: "All" }, { id: "DRAFT", label: "Awaiting review" }, { id: "APPROVED", label: "Approved" }, { id: "REJECTED", label: "Rejected" }];

export default function ContentLibraryPage() {
  const identity = useIdentity();
  const [items, setItems] = useState<DraftSummary[] | null>(null);
  const [filter, setFilter] = useState<DraftStatus | "">("");
  const [query, setQuery] = useState("");
  const [hasMore, setHasMore] = useState(false); const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const load = useCallback(async () => {
    setError(null); setItems(null);
    try { const r = await blogApi.list(filter || undefined, PAGE, 0); setItems(r); setHasMore(r.length === PAGE); } catch (e) { setError(e); setItems([]); setHasMore(false); }
  }, [filter]);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { if (identity.userId) void load(); }, [load, identity.userId, identity.roles.join(",")]);
  async function more() {
    if (!items) return;
    setLoadingMore(true);
    try { const r = await blogApi.list(filter || undefined, PAGE, items.length); setItems([...items, ...r]); setHasMore(r.length === PAGE); } catch (e) { setError(e); } finally { setLoadingMore(false); }
  }

  const q = query.trim().toLowerCase();
  const shown = (items || []).filter((d) => !q || d.title.toLowerCase().includes(q) || d.topic.toLowerCase().includes(q));

  return (
    <div className="mx-auto w-full max-w-6xl px-4 pb-16 pt-8 sm:px-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-ink">My content</h1>
          <p className="mt-1 max-w-xl text-sm text-ink-2">Every article written with the Evolutyz Brain. Drafts wait for human review, and nothing is published automatically.</p>
        </div>
        <Link href="/blog" className={btnPrimary}><FilePlus2 className="h-4 w-4" />New content</Link>
      </div>

      <div className="mt-6 flex flex-wrap items-center gap-3">
        <div role="tablist" aria-label="Filter by status" className="flex gap-1 rounded-lg bg-subtle p-1">
          {FILTERS.map((f) => <button key={f.id} role="tab" aria-selected={filter === f.id} onClick={() => setFilter(f.id)} className={cn("rounded-md px-3 py-1.5 text-xs font-medium transition-colors", filter === f.id ? "bg-surface text-ink shadow-card" : "text-ink-2 hover:text-ink")}>{f.label}</button>)}
        </div>
        <div className="relative min-w-[200px] flex-1 sm:max-w-xs">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-3" />
          <input aria-label="Search loaded drafts" className={`${input} pl-9`} value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search titles and topics" />
        </div>
      </div>
      {q && hasMore && <p className="mt-2 text-xs text-ink-3">Searching the {items?.length} drafts loaded so far. Load more to include older drafts.</p>}

      <div className="mt-6"><ErrorBox error={error} onRetry={() => void load()} /></div>

      {items === null ? (
        <div className="grid gap-5 sm:grid-cols-2 lg:grid-cols-3">{[0, 1, 2].map((i) => <Skeleton key={i} className="h-72" />)}</div>
      ) : items.length === 0 && !error ? (
        <EmptyState icon={FileText} title={filter ? "No drafts match this filter" : "Your library is empty"} action={<Link href="/blog" className={btnPrimary}><FilePlus2 className="h-4 w-4" />Create the first article</Link>}>
          {filter ? "Try another status, or create new content." : "Articles you generate with the Blog Writer are saved here for review, editing and export."}
        </EmptyState>
      ) : shown.length === 0 ? (
        <EmptyState icon={Search} title="No drafts match your search" action={<button className={btnSecondary} onClick={() => setQuery("")}>Clear search</button>}>Check the spelling, or search by a word from the topic.</EmptyState>
      ) : (
        <>
          <ul className="grid gap-5 sm:grid-cols-2 lg:grid-cols-3">{shown.map((d) => <li key={d.id}><DraftCard d={d} /></li>)}</ul>
          {hasMore && <div className="mt-8 flex justify-center"><button className={btnSecondary} onClick={() => void more()} disabled={loadingMore}>{loadingMore ? "Loading..." : "Load more"}</button></div>}
        </>
      )}
    </div>
  );
}

function DraftCard({ d }: { d: DraftSummary }) {
  const ref = useRef<HTMLAnchorElement>(null);
  const [detail, setDetail] = useState<Draft | null>(null);
  const [thumb, setThumb] = useState<string | null>(null);
  useEffect(() => {   // fetch details (excerpt, hero) only for cards that scroll into view
    const el = ref.current; if (!el) return;
    let cancelled = false;
    const io = new IntersectionObserver((entries) => {
      if (!entries[0].isIntersecting) return;
      io.disconnect();
      loadDetail(d.id).then((x) => {
        if (cancelled) return; setDetail(x);
        const hi = heroIndex(x); const stamp = x.image_suggestions[hi]?.asset?.generated_at;
        if (stamp) loadThumb(d.id, hi, stamp).then((u) => !cancelled && setThumb(u)).catch(() => {});
      }).catch(() => {});
    }, { rootMargin: "200px" });
    io.observe(el);
    return () => { cancelled = true; io.disconnect(); };
  }, [d.id]);
  const words = detail ? wordCount(detail.body_markdown) : 0;
  return (
    <Link ref={ref} href={`/blog/${d.id}`} className="group flex h-full flex-col overflow-hidden rounded-xl border border-line bg-surface shadow-card transition-all duration-150 hover:-translate-y-0.5 hover:border-line-strong hover:shadow-pop">
      <div className="relative aspect-[16/9] overflow-hidden bg-subtle">
        {thumb ? (
          // eslint-disable-next-line @next/next/no-img-element
          <img src={thumb} alt="" className="h-full w-full object-cover transition-transform duration-300 group-hover:scale-[1.02]" />
        ) : <div className="flex h-full items-center justify-center bg-gradient-to-br from-subtle to-line/60 text-ink-3"><FileText className="h-7 w-7" aria-hidden /></div>}
        <div className="absolute left-3 top-3"><StatusBadge status={d.status} /></div>
      </div>
      <div className="flex flex-1 flex-col p-4">
        <h2 className="line-clamp-2 text-[15px] font-semibold leading-snug text-ink group-hover:text-accent-ink">{d.title}</h2>
        {detail ? <p className="mt-1.5 line-clamp-3 text-[13px] leading-relaxed text-ink-2">{excerptOf(detail.body_markdown, 190)}</p>
          : <div className="mt-2 space-y-1.5"><Skeleton className="h-3 w-full" /><Skeleton className="h-3 w-5/6" /></div>}
        <div className="mt-auto pt-4 text-xs text-ink-3">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
            <span>{relativeTime(d.created_at)}</span>{detail && <><span aria-hidden>·</span><span>{readingMinutes(words)} min read</span></>}<span aria-hidden>·</span><span>{personName(d.created_by)}</span>
          </div>
          {detail && detail.status !== "DRAFT" && detail.reviewer_id && <p className="mt-1">{detail.status === "APPROVED" ? "Approved" : "Rejected"} by {personName(detail.reviewer_id)}</p>}
        </div>
      </div>
    </Link>
  );
}
