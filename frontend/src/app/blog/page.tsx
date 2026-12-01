"use client";

import React, { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ArrowRight, ArrowUp, ChevronDown, ImageIcon, ImageOff, Images, Sparkles } from "lucide-react";
import { ApiError, DraftSummary, VisualMode, blogApi, notifyDraftsChanged } from "@/lib/blogApi";
import { can, useIdentity } from "@/components/blog/IdentityBar";
import { BrainStatus, useReadiness } from "@/components/blog/ReadinessBanner";
import { UsageNote } from "@/components/blog/UsageNote";
import { personName } from "@/lib/session";
import { ErrorBox, Notice, Skeleton, StatusBadge, input } from "@/components/blog/ui";
import { relativeTime } from "@/lib/draftMeta";
import { STARTERS, Starter } from "@/lib/starters";
import { cn } from "@/lib/utils";

const LIMITS = { topic: [3, 300], audience: [3, 300], brief: [10, 4000] } as const;

const AUDIENCES = ["CTOs and VPs of Engineering", "Enterprise platform teams", "Data and AI leaders", "Digital transformation leaders"];

function hint(value: string, [min, max]: readonly [number, number]): string | null {
  const n = value.trim().length;
  if (n === 0) return null;
  if (n < min) return `At least ${min} characters (${min - n} more).`;
  if (n > max) return `Too long (${n}/${max}).`;
  return null;
}

export default function BlogWriterPage() {
  const router = useRouter();
  const identity = useIdentity();
  const { readiness, error: readinessError } = useReadiness();
  const [topic, setTopic] = useState(""); const [audience, setAudience] = useState(""); const [brief, setBrief] = useState(""); const [extra, setExtra] = useState("");
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [visual, setVisual] = useState<VisualMode>("FULL"); const [visualTouched, setVisualTouched] = useState(false);
  const idemKey = useRef<string>("");
  const [busy, setBusy] = useState(false); const [error, setError] = useState<unknown>(null);
  const [recent, setRecent] = useState<DraftSummary[] | null>(null);
  const lock = useRef(false);   // synchronous guard: a second click in the same tick can never start a second request
  const topicRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => { if (identity.userId) blogApi.list(undefined, 4).then(setRecent).catch(() => setRecent([])); }, [identity.userId, identity.roles.join(",")]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {   // never walk away from a running (paid) generation by accident
    if (!busy) return;
    const warn = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = ""; };
    window.addEventListener("beforeunload", warn); return () => window.removeEventListener("beforeunload", warn);
  }, [busy]);
  useEffect(() => { const el = topicRef.current; if (el) { el.style.height = "auto"; el.style.height = `${Math.min(el.scrollHeight, 180)}px`; } }, [topic]);

  const modes = readiness?.visual?.modes;
  const imagesOff = !!modes && modes.some((m) => m.mode === "FULL" && !m.available);
  useEffect(() => { if (imagesOff && !visualTouched) setVisual("TEXT_ONLY"); }, [imagesOff, visualTouched]);
  useEffect(() => {   // "Start again" from a failed job restores the last request (nothing is sent until Generate)
    try {
      if (new URLSearchParams(window.location.search).get("restore")) {
        const r = JSON.parse(window.sessionStorage.getItem("evolutyz.lastRequest") || "null");
        if (r) { setTopic(r.topic || ""); setAudience(r.audience || ""); setBrief(r.brief || ""); if (r.visual) { setVisual(r.visual); setVisualTouched(true); } }
      }
    } catch { /* ignore */ }
  }, []);
  useEffect(() => {   // /blog?starter=<n> (from Home / Agents): pre-fill the form, send nothing
    try {
      const n = Number(new URLSearchParams(window.location.search).get("starter"));
      if (Number.isInteger(n) && STARTERS[n]) { const s = STARTERS[n]; setTopic(s.topic); setAudience(s.audience); setBrief(s.brief); }
    } catch { /* ignore */ }
  }, []);
  useEffect(() => { idemKey.current = ""; }, [topic, audience, brief, extra, visual]);   // a changed request is a NEW request

  const fullBrief = extra.trim() ? `${brief.trim()}\n\nAdditional instructions: ${extra.trim()}` : brief.trim();
  const hints = { topic: hint(topic, LIMITS.topic), audience: hint(audience, LIMITS.audience), brief: hint(brief, LIMITS.brief), full: fullBrief.length > LIMITS.brief[1] ? `Brief and instructions together are too long (${fullBrief.length}/${LIMITS.brief[1]}).` : null };
  const valid = topic.trim().length >= 3 && audience.trim().length >= 3 && brief.trim().length >= 10 && !hints.topic && !hints.audience && !hints.brief && !hints.full;
  const blocked = readiness !== null && !readiness.can_generate;
  const notEditor = identity.userId !== "" && !can(identity, "content_editor");
  const missing = !topic.trim() ? "Add a topic" : !audience.trim() ? "Choose an audience" : !brief.trim() ? "Add a short brief" : null;

  async function submit(e?: React.FormEvent) {
    e?.preventDefault();
    if (!valid || busy || lock.current || blocked) return;
    lock.current = true; setBusy(true); setError(null);
    try {
      if (!idemKey.current) idemKey.current = (typeof crypto !== "undefined" && "randomUUID" in crypto) ? crypto.randomUUID() : `k-${Date.now()}-${Math.random().toString(16).slice(2)}`;
      try { window.sessionStorage.setItem("evolutyz.lastRequest", JSON.stringify({ topic: topic.trim(), audience: audience.trim(), brief: brief.trim(), visual })); } catch { /* ignore */ }
      const job = await blogApi.createJob({ topic: topic.trim(), audience: audience.trim(), brief: fullBrief, visual_mode: visual }, idemKey.current);
      notifyDraftsChanged(); router.push(`/blog/job/${job.id}`);
    } catch (err) {
      const apiErr = err as ApiError;
      if (apiErr.code === "DUPLICATE_REQUEST" && apiErr.existingDraftId) { router.push(`/blog/${apiErr.existingDraftId}`); return; }
      setError(err); setBusy(false); lock.current = false;
    }
  }
  const applyStarter = (s: Starter) => { setTopic(s.topic); setAudience(s.audience); setBrief(s.brief); setError(null); topicRef.current?.focus(); };

  return (
    <div className="mx-auto w-full max-w-3xl px-4 pb-16 pt-8 sm:px-6 sm:pt-14">
      <div className="text-center">
        <div className="mx-auto mb-4 flex h-11 w-11 items-center justify-center rounded-full bg-accent-soft text-accent"><Sparkles className="h-5 w-5" /></div>
        <h1 className="text-3xl font-semibold tracking-tight text-ink sm:text-[2.1rem]">What will we create today?</h1>
        <p className="mx-auto mt-2.5 max-w-xl text-[15px] leading-relaxed text-ink-2">Blog articles written from the Evolutyz Brain: approved company knowledge, the Brand Constitution and source citations. A person reviews every draft.</p>
      </div>

      <div className="mt-5 flex flex-col items-center gap-1.5"><BrainStatus readiness={readiness} error={readinessError} compact /><UsageNote bare /></div>

      <div className="mt-6">
        {(
          <form onSubmit={submit} aria-busy={busy} className="rounded-2xl border border-line bg-surface shadow-card transition-shadow focus-within:shadow-pop">
            <div className="p-4 sm:p-5">
              <label htmlFor="topic" className="text-xs font-medium text-ink-3">Topic</label>
              <textarea id="topic" ref={topicRef} rows={1} value={topic} maxLength={300} onChange={(e) => setTopic(e.target.value)} aria-invalid={!!hints.topic}
                onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey && !(e.metaKey || e.ctrlKey)) { e.preventDefault(); document.getElementById("brief")?.focus(); } }}
                placeholder="e.g. How AI-powered test automation shortens release cycles"
                className="mt-1 block w-full resize-none bg-transparent text-xl font-medium leading-snug text-ink placeholder:text-ink-3/70 focus:outline-none" />
              {hints.topic && <p className="mt-1 text-xs text-danger">{hints.topic}</p>}

              <label htmlFor="brief" className="mt-5 block text-xs font-medium text-ink-3">Brief</label>
              <textarea id="brief" value={brief} maxLength={4000} onChange={(e) => setBrief(e.target.value)} aria-invalid={!!hints.brief} rows={5}
                onKeyDown={(e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); void submit(); } }}
                placeholder="What should the article argue or explain? Key points, angle, call to action, things to avoid."
                className="mt-1 block min-h-[120px] w-full resize-y bg-transparent text-[15px] leading-relaxed text-ink placeholder:text-ink-3/70 focus:outline-none" />
              {hints.brief && <p className="text-xs text-danger">{hints.brief}</p>}

              <div className="mt-4">
                <label htmlFor="audience" className="text-xs font-medium text-ink-3">Target audience</label>
                <input id="audience" className={`${input} mt-1`} value={audience} maxLength={300} onChange={(e) => setAudience(e.target.value)} aria-invalid={!!hints.audience} placeholder="Who is this for? e.g. VP Engineering at enterprise retail companies" />
                {hints.audience && <p className="mt-1 text-xs text-danger">{hints.audience}</p>}
                <div className="mt-2 flex flex-wrap gap-1.5" role="group" aria-label="Audience suggestions">
                  {AUDIENCES.map((a) => <button type="button" key={a} onClick={() => setAudience(a)} className={cn("rounded-full border px-2.5 py-1 text-xs transition-colors", audience === a ? "border-accent bg-accent-soft text-accent-ink" : "border-line text-ink-2 hover:border-line-strong hover:bg-subtle")}>{a}</button>)}
                </div>
              </div>

              <button type="button" onClick={() => setShowAdvanced((s) => !s)} aria-expanded={showAdvanced} className="mt-4 inline-flex items-center gap-1 text-xs font-medium text-ink-2 hover:text-ink">
                <ChevronDown className={cn("h-3.5 w-3.5 transition-transform", showAdvanced && "rotate-180")} /> Advanced
              </button>
              {showAdvanced && (
                <div className="mt-2 animate-fade-in">
                  <label htmlFor="extra" className="text-xs font-medium text-ink-3">Additional instructions (optional)</label>
                  <textarea id="extra" className={`${input} mt-1 min-h-[72px]`} value={extra} onChange={(e) => setExtra(e.target.value)} placeholder="Anything else the writer should respect: structure, length, emphasis, topics to avoid." />
                  <p className="mt-1 text-[11px] text-ink-3">Sent together with your brief. Evidence rules and the Brand Constitution always apply.</p>
                  {hints.full && <p className="mt-1 text-xs text-danger">{hints.full}</p>}
                </div>
              )}

              <VisualPicker value={visual} onChange={(m) => { setVisual(m); setVisualTouched(true); }} info={readiness?.visual} />
            </div>

            <div className="flex flex-wrap items-center justify-between gap-3 border-t border-line px-4 py-3 sm:px-5">
              <p className="text-xs text-ink-3">{blocked ? "Resolve the Brain status above to enable writing." : notEditor ? "Your identity lacks the editor role." : missing ?? <><kbd className="rounded border border-line-strong bg-subtle px-1 font-sans">⌘</kbd> <kbd className="rounded border border-line-strong bg-subtle px-1 font-sans">Enter</kbd> to generate</>}</p>
              <button type="submit" disabled={!valid || busy || blocked}
                className="inline-flex items-center gap-2 rounded-lg bg-accent px-4 py-2 text-sm font-medium text-white shadow-card transition-colors hover:bg-accent-hover disabled:cursor-not-allowed disabled:opacity-45">
                <ArrowUp className="h-4 w-4" /> {busy ? "Starting..." : visual === "TEXT_ONLY" ? "Generate article" : "Generate blog"}
              </button>
            </div>
          </form>
        )}
        <div className="mt-3 space-y-3">
          {notEditor && <Notice tone="warn">Your current identity does not have the editor role, so the server will refuse this request.</Notice>}
          <ErrorBox error={error} />
        </div>
      </div>

      {!busy && (
        <section className="mt-10" aria-label="Prompt starters">
          <h2 className="mb-3 text-xs font-semibold uppercase tracking-[0.08em] text-ink-3">Start from an Evolutyz capability</h2>
          <div className="grid gap-2 sm:grid-cols-2">
            {STARTERS.map((s) => (
              <button key={s.title} type="button" onClick={() => applyStarter(s)} className="group rounded-xl border border-line bg-surface p-3.5 text-left transition-all hover:-translate-y-px hover:border-line-strong hover:shadow-card">
                <span className="flex items-center justify-between text-sm font-medium text-ink">{s.title}<ArrowRight className="h-3.5 w-3.5 text-ink-3 transition-transform group-hover:translate-x-0.5" /></span>
                <span className="mt-1 line-clamp-2 block text-xs leading-relaxed text-ink-2">{s.topic}</span>
              </button>
            ))}
          </div>
          <p className="mt-2 text-[11px] text-ink-3">A starter only fills the form. Nothing is generated until you press Generate.</p>
        </section>
      )}

      {!busy && (
        <section className="mt-10" aria-label="Recent drafts">
          <div className="mb-3 flex items-center justify-between">
            <h2 className="text-xs font-semibold uppercase tracking-[0.08em] text-ink-3">Recent drafts</h2>
            <Link href="/library" className="text-xs font-medium text-accent hover:underline">View library</Link>
          </div>
          {recent === null ? <div className="space-y-2">{[0, 1].map((i) => <Skeleton key={i} className="h-14" />)}</div>
            : recent.length === 0 ? <p className="rounded-xl border border-dashed border-line-strong px-4 py-6 text-center text-sm text-ink-3">Your drafts will appear here after your first article.</p>
            : <ul className="divide-y divide-line overflow-hidden rounded-xl border border-line bg-surface">{recent.map((d) => (
                <li key={d.id}><Link href={`/blog/${d.id}`} className="flex items-center justify-between gap-3 px-4 py-3 transition-colors hover:bg-subtle">
                  <span className="min-w-0"><span className="block truncate text-sm font-medium text-ink">{d.title}</span><span className="text-xs text-ink-3">{relativeTime(d.created_at)} · {personName(d.created_by)}</span></span>
                  <StatusBadge status={d.status} />
                </Link></li>))}</ul>}
        </section>
      )}
    </div>
  );
}

const MODE_ICON = { TEXT_ONLY: ImageOff, HERO_ONLY: ImageIcon, FULL: Images } as const;
const MODE_HINT: Record<VisualMode, string> = {
  TEXT_ONLY: "Just the article. You can add images later.",
  HERO_ONLY: "The article plus one header image.",
  FULL: "The article, a header image and up to two illustrations placed in the article.",
};

function VisualPicker({ value, onChange, info }: { value: VisualMode; onChange: (m: VisualMode) => void; info?: import("@/lib/blogApi").VisualInfo }) {
  const modes = info?.modes ?? [
    { mode: "TEXT_ONLY" as const, label: "Text only", max_images: 0, text_calls: 2, max_estimated_usd: null, available: true },
    { mode: "HERO_ONLY" as const, label: "Hero image only", max_images: 1, text_calls: 2, max_estimated_usd: null, available: true },
    { mode: "FULL" as const, label: "Complete blog with visuals", max_images: 3, text_calls: 2, max_estimated_usd: null, available: true },
  ];
  const cur = modes.find((m) => m.mode === value) ?? modes[0];
  return (
    <fieldset className="mt-5">
      <legend className="text-xs font-medium text-ink-3">Visuals</legend>
      <div className="mt-1.5 grid gap-2 sm:grid-cols-3" role="radiogroup" aria-label="Visual mode">
        {modes.map((m) => {
          const Icon = MODE_ICON[m.mode]; const on = m.mode === value;
          return (
            <button key={m.mode} type="button" role="radio" aria-checked={on} disabled={!m.available} onClick={() => onChange(m.mode)}
              className={cn("rounded-xl border p-3 text-left transition-all disabled:cursor-not-allowed disabled:opacity-50", on ? "border-accent bg-accent-soft/60 ring-2 ring-accent/15" : "border-line hover:border-line-strong hover:bg-subtle")}>
              <span className="flex items-center gap-2 text-sm font-medium text-ink"><Icon className={cn("h-4 w-4", on ? "text-accent" : "text-ink-3")} />{m.label}{m.mode === "FULL" && <span className="rounded bg-subtle px-1.5 py-0.5 text-[10px] font-medium text-ink-3">Default</span>}</span>
              <span className="mt-1 block text-xs leading-relaxed text-ink-2">{m.available ? MODE_HINT[m.mode] : "Image generation is not configured."}</span>
            </button>);
        })}
      </div>
      <p className="mt-2.5 px-1 text-xs leading-relaxed text-ink-3" aria-live="polite">
        Writes one article{cur.max_images > 0 ? <> with <strong className="font-medium text-ink-2">up to {cur.max_images} image{cur.max_images > 1 ? "s" : ""}</strong> (only where they help)</> : " without images"}.
        {cur.max_estimated_usd != null ? <> Estimated cost at most <strong className="font-medium text-ink-2">${cur.max_estimated_usd.toFixed(2)}</strong>.</> : <> It counts toward your daily allowance.</>}
      </p>
    </fieldset>
  );
}
