"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { ArrowLeft, Check, Clock, Eye, EyeOff, FileText, Images, ListTree, Loader2, Pencil, Save, ScrollText, ShieldCheck, Wand2, X } from "lucide-react";
import { Draft, Job, blogApi, jobActive, notifyDraftsChanged, slotRole, slotState } from "@/lib/blogApi";
import { can, useIdentity } from "@/components/blog/IdentityBar";
import { personName } from "@/lib/session";
import { Markdown, stripTitle } from "@/components/blog/Markdown";
import { useReadiness } from "@/components/blog/ReadinessBanner";
import { ConfirmDialog, ErrorBox, Notice, Pill, Skeleton, StatusBadge, Tabs, btnGhost, btnPrimary, btnSecondary, btnSm, useElapsed, fmtElapsed } from "@/components/blog/ui";
import { ExportMenu } from "@/components/studio/ExportMenu";
import { EvidencePanel } from "@/components/studio/EvidencePanel";
import { ImageFigure } from "@/components/studio/ImageFigure";
import { ImagesPanel } from "@/components/studio/ImagesPanel";
import { useSlotActions } from "@/components/studio/useSlots";
import { useToast } from "@/components/shell/Toast";
import { RefinePanel } from "@/components/studio/RefinePanel";
import { ReviewPanel } from "@/components/studio/ReviewPanel";
import { warningInfo } from "@/components/studio/labels";
import { useCrumbTitle, useFocusMode } from "@/components/shell/ShellContext";
import { invalidateDetail, readingMinutes, wordCount } from "@/lib/draftMeta";
import { articleHeadings, effectiveHeading, normHeading } from "@/lib/headings";
import { cn } from "@/lib/utils";

type Tab = "refine" | "evidence" | "images" | "review";
type History = { at: string; by: string; feedback: string; previous_title?: string; previous_body_markdown?: string };

export default function WritingStudioPage() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const identity = useIdentity();
  const { readiness } = useReadiness();
  const [draft, setDraftRaw] = useState<Draft | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [tab, setTab] = useState<Tab>("refine");
  const [activeLabel, setActiveLabel] = useState<string | null>(null);
  const [regenBusy, setRegenBusy] = useState(false);
  const [viewing, setViewing] = useState<number | null>(null);
  const [job, setJob] = useState<Job | null>(null);
  const [preview, setPreview] = useState(false); const [sheet, setSheet] = useState(false); const [focusIndex, setFocusIndex] = useState<number | null>(null);
  const toast = useToast();
  const prevStates = useRef<Record<string, string>>({});

  // editing buffers
  const [editing, setEditing] = useState(false);
  const [title, setTitle] = useState(""); const [body, setBody] = useState("");
  const [saving, setSaving] = useState(false); const [saveError, setSaveError] = useState<unknown>(null); const [savedAt, setSavedAt] = useState<number | null>(null);
  const [confirmDiscard, setConfirmDiscard] = useState(false); const [leaveTo, setLeaveTo] = useState<string | null>(null);

  const setDraft = useCallback((d: Draft) => { invalidateDetail(d.id); setDraftRaw(d); notifyDraftsChanged(); }, []);
  const actions = useSlotActions(id, setDraft);
  const load = useCallback(async () => {
    setError(null);
    try { setDraftRaw(await blogApi.get(id)); } catch (e) { setError(e); }
  }, [id]);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { if (identity.userId) void load(); }, [load, identity.userId, identity.roles.join(",")]);
  useCrumbTitle(draft?.title);
  useFocusMode(preview);
  useEffect(() => { if (!preview) return; const k = (e: KeyboardEvent) => { if (e.key === "Escape") setPreview(false); }; window.addEventListener("keydown", k); return () => window.removeEventListener("keydown", k); }, [preview]);

  // ---- real job / image state. Reading is free; nothing here can start a paid call.
  const jobId = (draft?.generation_meta as { job_id?: string } | undefined)?.job_id;
  const anyGenerating = !!draft?.image_suggestions.some((x) => slotState(x) === "generating" || slotState(x) === "queued");
  const live = jobActive(job) || anyGenerating;
  useEffect(() => { if (!jobId) return; let off = false; blogApi.getJob(jobId).then((j) => !off && setJob(j)).catch(() => {}); return () => { off = true; }; }, [jobId]);
  useEffect(() => {
    if (!live || !draft) return;
    const t = setInterval(() => {
      if (jobId) blogApi.getJob(jobId).then(setJob).catch(() => {});
      blogApi.get(draft.id).then((d) => setDraftRaw(d)).catch(() => {});
    }, 2000);
    return () => clearInterval(t);
  }, [live, jobId, draft?.id]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {   // quiet notifications when an image finishes or fails
    if (!draft) return;
    const prev = prevStates.current; const next: Record<string, string> = {};
    draft.image_suggestions.forEach((x, i) => {
      const id = x.id ?? String(i); const st = slotState(x); next[id] = st;
      if (prev[id] && prev[id] !== st) {
        const name = slotRole(x, i) === "hero" ? "Header image" : "Illustration";
        if (st === "ready") toast(`${name} is ready.`, "ok"); else if (st === "failed") toast(`${name} could not be created. Your article is safe.`, "warn"); else if (st === "uncertain") toast(`${name}: the outcome is unknown. Nothing was retried.`, "warn");
      }
    });
    prevStates.current = next;
  }, [draft, toast]);

  const hadTitle = !!draft && /^\s*#\s+/.test(draft.body_markdown);
  const baseBody = useMemo(() => (draft ? (hadTitle ? stripTitle(draft.body_markdown).replace(/^\n+/, "") : draft.body_markdown) : ""), [draft, hadTitle]);
  useEffect(() => { if (draft && !editing) { setTitle(draft.title); setBody(baseBody); } }, [draft, editing, baseBody]);
  const dirty = editing && !!draft && (title !== draft.title || body !== baseBody);

  // never lose unsaved edits: tab close/reload ...
  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);
  // ... and in-app links (sidebar, breadcrumbs, recent drafts)
  useEffect(() => {
    if (!dirty) return;
    const onClick = (e: MouseEvent) => {
      const a = (e.target as HTMLElement).closest("a[href]") as HTMLAnchorElement | null;
      if (!a || a.target === "_blank" || e.metaKey || e.ctrlKey) return;
      const url = new URL(a.href, window.location.href);
      if (url.origin !== window.location.origin || url.pathname === window.location.pathname) return;
      e.preventDefault(); e.stopPropagation(); setLeaveTo(url.pathname + url.search);
    };
    document.addEventListener("click", onClick, true);
    return () => document.removeEventListener("click", onClick, true);
  }, [dirty]);

  const save = useCallback(async () => {
    if (!draft || saving || !dirty) return;
    setSaving(true); setSaveError(null);
    const full = hadTitle ? `# ${title}\n\n${body.replace(/^\n+/, "")}` : body;
    try { setDraft(await blogApi.edit(draft.id, { title, body_markdown: full })); setEditing(false); setSavedAt(Date.now()); }
    catch (e) { setSaveError(e); } finally { setSaving(false); }
  }, [draft, saving, dirty, hadTitle, title, body, setDraft]);
  useEffect(() => {
    if (!editing) return;
    const onKey = (e: KeyboardEvent) => { if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "s") { e.preventDefault(); void save(); } };
    window.addEventListener("keydown", onKey); return () => window.removeEventListener("keydown", onKey);
  }, [editing, save]);

  if (!draft) return (
    <div className="mx-auto max-w-3xl px-4 py-10 sm:px-6">
      <Link href="/library" className="mb-6 inline-flex items-center gap-1.5 text-xs font-medium text-ink-3 hover:text-ink"><ArrowLeft className="h-3.5 w-3.5" /> Content library</Link>
      {error ? <ErrorBox error={error} onRetry={() => void load()} /> : (
        <div className="space-y-4" aria-busy><Skeleton className="aspect-[16/8] w-full" /><Skeleton className="h-10 w-3/4" /><Skeleton className="h-4 w-1/2" /><Skeleton className="h-4 w-full" /><Skeleton className="h-4 w-full" /><Skeleton className="h-4 w-2/3" /></div>
      )}
    </div>
  );

  const open = draft.status === "DRAFT";
  const isEditor = can(identity, "content_editor"); const isReviewer = can(identity, "content_reviewer");
  const history = ((draft.generation_meta as { history?: History[] }).history || []);
  const old = viewing !== null ? history[viewing] : null;
  const shownTitle = old ? old.previous_title || draft.title : draft.title;
  const shownBody = old ? old.previous_body_markdown || "" : draft.body_markdown;
  const words = wordCount(shownBody);
  const seriousCount = draft.warnings.filter((w) => warningInfo(w).severity === "high").length;
  const imagesUnavailable = readiness !== null && !readiness.can_generate_images;
  const canEditImages = open && isEditor && !editing;
  const headings = articleHeadings(draft.body_markdown);
  const slotsView = draft.image_suggestions.map((sl, i) => ({ sl, i, role: slotRole(sl, i) }));
  const heroSlot = slotsView.find((x) => x.role === "hero" && x.sl.placement_status !== "stale");
  const sectionSlots = (h: string) => slotsView.filter((x) => x.role === "section" && x.sl.placement_status !== "stale" && normHeading(effectiveHeading(x.sl, headings)) === normHeading(h));
  const manage = (i: number) => { setTab("images"); setFocusIndex(i); setSheet(true); };
  const figure = (x: { sl: Draft["image_suggestions"][number]; i: number; role: "hero" | "section" }) => (
    <ImageFigure key={x.sl.id ?? x.i} draft={draft} index={x.i} slot={x.sl} role={x.role} actions={actions} jobActive={jobActive(job)}
      canEdit={canEditImages && !imagesUnavailable} readOnly={preview} onManage={manage} />);
  const needsAttention = draft.image_suggestions.filter((x) => x.placement_status === "stale" || ["failed", "uncertain"].includes(slotState(x))).length;
  const imagesDone = draft.image_suggestions.filter((x) => x.asset).length;
  const jobImageSteps = (job?.steps || []).filter((x) => x.key.startsWith("image_") && x.status !== "skipped");
  const refineBlocked = editing && dirty ? "Save or discard your edits first: a rewrite replaces the article text." : old ? "Return to the current version before rewriting." : (open && readiness && !readiness.can_generate) ? "The writer is not ready (see the Evolutyz Brain status on the Blog Writer page)." : null;
  const reading = !editing && viewing === null;

  const tabs: { id: Tab; label: string; icon: React.ComponentType<{ className?: string }>; badge?: React.ReactNode }[] = [
    { id: "refine", label: "Refine", icon: Wand2 },
    { id: "evidence", label: "Evidence", icon: ScrollText, badge: draft.warnings.length > 0 ? <span className={cn("ml-0.5 rounded-full px-1.5 text-[10px] font-semibold", seriousCount ? "bg-danger text-white" : "bg-warn text-white")} aria-label={`${draft.warnings.length} warnings`}>{draft.warnings.length}</span> : <span className="ml-0.5 text-[10px] text-ink-3">{draft.citations.length}</span> },
    { id: "images", label: "Images", icon: Images, badge: needsAttention > 0 ? <span className="ml-0.5 rounded-full bg-warn px-1.5 text-[10px] font-semibold text-white" aria-label={`${needsAttention} need attention`}>{needsAttention}</span> : <span className="ml-0.5 text-[10px] text-ink-3">{imagesDone}</span> },
    { id: "review", label: "Review", icon: ShieldCheck },
  ];

  return (
    <div className={cn("mx-auto w-full max-w-[1360px] pb-20 lg:pb-0", preview && "pb-0")}>
      {preview && <button onClick={() => setPreview(false)} className="fixed right-4 top-4 z-50 inline-flex items-center gap-1.5 rounded-full border border-line bg-surface/95 px-3 py-1.5 text-xs font-medium text-ink shadow-pop backdrop-blur hover:bg-subtle"><EyeOff className="h-3.5 w-3.5" />Exit preview <kbd className="rounded border border-line-strong bg-subtle px-1 font-sans text-[10px]">Esc</kbd></button>}
      {/* toolbar */}
      <div className={cn("sticky top-[calc(3.5rem+var(--banner-h,0px))] z-20 flex flex-wrap items-center justify-between gap-2 border-b border-line bg-canvas/90 px-4 py-2 backdrop-blur md:px-6", preview && "hidden")}>
        <div className="flex min-w-0 items-center gap-3">
          <Link href="/library" aria-label="Back to content library" className="rounded-lg p-1.5 text-ink-3 hover:bg-subtle hover:text-ink"><ArrowLeft className="h-4 w-4" /></Link>
          <StatusBadge status={draft.status} long />
          {draft.is_evaluation && <Pill tone="warn">Evaluation draft · not approved content</Pill>}
          <span aria-live="polite" className="text-xs text-ink-3">
            {saving ? "Saving…" : dirty ? <span className="font-medium text-warn">Unsaved changes</span> : editing ? "Editing" : savedAt ? <span className="inline-flex items-center gap-1"><Check className="h-3 w-3 text-ok" />Saved</span> : ""}
          </span>
        </div>
        <div className="flex items-center gap-2">
          {open && isEditor && viewing === null && (editing ? (<>
            <button className={`${btnGhost} ${btnSm}`} disabled={saving} onClick={() => (dirty ? setConfirmDiscard(true) : (setEditing(false), setSaveError(null)))}><X className="h-3.5 w-3.5" />Cancel</button>
            <button className={`${btnPrimary} ${btnSm}`} disabled={saving || !dirty || title.trim().length < 3 || body.trim().length < 20} onClick={() => void save()}><Save className="h-3.5 w-3.5" />{saving ? "Saving..." : "Save changes"}</button>
          </>) : <button className={`${btnSecondary} ${btnSm}`} onClick={() => { setEditing(true); setTab("refine"); }} disabled={regenBusy}><Pencil className="h-3.5 w-3.5" />Edit</button>)}
          <button className={`${btnGhost} ${btnSm}`} onClick={() => { setPreview(true); setSheet(false); }} disabled={editing} title="Distraction-free reading"><Eye className="h-3.5 w-3.5" /><span className="hidden sm:inline">Preview</span></button>
          <ExportMenu draft={draft} disabled={editing} />
        </div>
      </div>

      <div className={cn("grid gap-8 px-4 py-6 md:px-6 xl:gap-12", preview ? "py-10" : "lg:grid-cols-[minmax(0,1fr)_380px]")}>
        {/* article canvas */}
        <div className="min-w-0">
          <div className="mx-auto max-w-[720px]" aria-busy={regenBusy}>
            {regenBusy && <RewritingBanner />}
            {jobActive(job) && jobImageSteps.length > 0 && !preview && <ImageProgress steps={jobImageSteps} onCancel={() => { if (job) void blogApi.cancelJob(job.id).then(setJob).catch(() => {}); }} cancelling={!!job?.cancel_requested} />}
            {!open && <Notice tone={draft.status === "APPROVED" ? "ok" : "warn"} className="mb-6">This draft is <strong className="font-medium">{draft.status.toLowerCase()}</strong>{draft.reviewer_id ? ` by ${personName(draft.reviewer_id)}` : ""}{draft.review_comment ? `: “${draft.review_comment}”` : ""}. It has <strong className="font-medium">not</strong> been published anywhere; this system never publishes.</Notice>}
            {old && (
              <div className="mb-6 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-line bg-subtle px-3 py-2 text-xs text-ink-2">
                <span className="inline-flex items-center gap-1.5"><Clock className="h-3.5 w-3.5" />Viewing earlier version {viewing! + 1} (read-only), replaced when “{old.feedback.slice(0, 60)}{old.feedback.length > 60 ? "…" : ""}” was applied.</span>
                <button className="font-medium text-accent hover:underline" onClick={() => setViewing(null)}>Back to current version</button>
              </div>
            )}

            {heroSlot && viewing === null && figure(heroSlot)}

            <div className={cn("transition-opacity", regenBusy && "opacity-50")}>
              {editing ? (
                <>
                  <label htmlFor="title" className="sr-only">Article title</label>
                  <input id="title" value={title} onChange={(e) => setTitle(e.target.value)} className="w-full border-0 border-b border-dashed border-line-strong bg-transparent pb-2 text-[2rem] font-semibold leading-tight tracking-tight text-ink focus:border-accent focus:outline-none" />
                </>
              ) : <h1 className="text-balance text-[2rem] font-semibold leading-tight tracking-tight text-ink sm:text-[2.35rem]">{shownTitle}</h1>}

              <div className="mt-4 flex flex-wrap items-center gap-x-4 gap-y-1.5 border-b border-line pb-5 text-xs text-ink-3">
                <span className="inline-flex items-center gap-1"><FileText className="h-3.5 w-3.5" />{(editing ? wordCount(body) : words).toLocaleString()} words</span>
                <span className="inline-flex items-center gap-1"><Clock className="h-3.5 w-3.5" />{readingMinutes(editing ? wordCount(body) : words)} min read</span>
                <span>For {draft.audience}</span>
                <span>Requested by {personName(draft.created_by)} · {new Date(draft.created_at).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" })}</span>
                <Pill tone="accent">Constitution v{draft.constitution_version}</Pill>
              </div>

              <div className="mt-7">
                {editing ? (
                  <div>
                    <label htmlFor="body" className="sr-only">Article text in Markdown</label>
                    <textarea id="body" value={body} onChange={(e) => setBody(e.target.value)} spellCheck
                      className="block min-h-[65vh] w-full resize-y rounded-xl border border-line-strong bg-surface p-4 font-serif text-[1.05rem] leading-[1.75] text-ink focus:border-accent focus:outline-none focus:ring-2 focus:ring-accent/20" />
                    <p className="mt-2 text-xs text-ink-3">Markdown is supported: <code>## Heading</code>, <code>**bold**</code>, <code>- list</code>, <code>&gt; quote</code>, <code>[link](https://…)</code>. Brand rules are checked again when you save, and edited text is flagged for the reviewer because citations describe the generated version. <kbd className="rounded border border-line-strong bg-subtle px-1 font-sans">⌘S</kbd> saves.</p>
                    <div className="mt-3"><ErrorBox error={saveError} /></div>
                  </div>
                ) : <article aria-label="Article"><Markdown source={stripTitle(shownBody)} afterHeading={viewing === null ? (h) => { const xs = sectionSlots(h); return xs.length ? <>{xs.map(figure)}</> : null; } : undefined} /></article>}
              </div>
            </div>

            {reading && draft.outline?.length > 0 && (
              <details className="group mt-10 rounded-xl border border-line bg-surface">
                <summary className="flex cursor-pointer list-none items-center gap-2 px-4 py-3 text-sm font-medium text-ink-2 hover:text-ink"><ListTree className="h-4 w-4 text-ink-3" />How this article was planned <span className="text-xs font-normal text-ink-3">· {draft.outline.length} sections</span></summary>
                <ol className="space-y-3 border-t border-line px-4 py-4 text-sm">
                  {draft.outline.map((o, i) => (
                    <li key={i}><span className="font-medium text-ink">{i + 1}. {o.heading}</span>
                      {o.points?.length > 0 && <ul className="mt-1 list-disc space-y-0.5 pl-5 text-xs text-ink-2">{o.points.map((p, j) => <li key={j}>{p}</li>)}</ul>}</li>
                  ))}
                </ol>
              </details>
            )}

          </div>
        </div>

        {/* side panel: sticky column on desktop, bottom sheet on small screens */}
        {sheet && <div className="fixed inset-0 z-40 bg-ink/40 lg:hidden" onClick={() => setSheet(false)} aria-hidden />}
        <aside aria-label="Studio panel" className={cn("min-w-0 lg:sticky lg:top-[7.25rem] lg:block lg:h-[calc(100vh-8.5rem)] lg:self-start", sheet ? "fixed inset-x-0 bottom-0 z-50 block animate-fade-in lg:static" : "hidden", preview && "!hidden")}>
          <div className={cn("flex h-full flex-col border border-line bg-surface shadow-card lg:rounded-2xl", sheet ? "max-h-[85vh] rounded-t-2xl" : "rounded-2xl")}>
            <div className="flex items-center gap-2 border-b border-line p-2.5"><div className="min-w-0 flex-1"><Tabs tabs={tabs} value={tab} onChange={setTab} idPrefix="studio" hideIcons /></div>
              <button onClick={() => setSheet(false)} aria-label="Close panel" className="rounded-lg p-1.5 text-ink-3 hover:bg-subtle lg:hidden"><X className="h-4 w-4" /></button></div>
            <div role="tabpanel" id={`studio-panel-${tab}`} aria-labelledby={`studio-${tab}`} className="scroll-thin min-h-0 flex-1 overflow-y-auto p-4">
              {tab === "refine" && <RefinePanel draft={draft} canUse={isEditor || isReviewer} blockedReason={refineBlocked} onChange={(d) => { setDraft(d); setViewing(null); }} onBusy={setRegenBusy} onViewVersion={setViewing} viewing={viewing} />}
              {tab === "evidence" && <EvidencePanel draft={draft} activeLabel={activeLabel} onActive={setActiveLabel} />}
              {tab === "images" && <ImagesPanel draft={draft} actions={actions} headings={headings} canEdit={canEditImages} readiness={readiness} jobActive={jobActive(job)} focusIndex={focusIndex}
                jobNote={job?.status === "PARTIAL" && job.error_code === "INTERRUPTED" ? "The server restarted while images were being made. Your article is kept; unfinished images were not retried automatically." : job?.status === "CANCELLED" ? "Generation was cancelled. Images that were not started were skipped." : null} />}
              {tab === "review" && <ReviewPanel draft={draft} canReview={isReviewer} userId={identity.userId} dirty={dirty} onChange={setDraft} />}
            </div>
          </div>
        </aside>
      </div>

      {/* small screens: tab bar that opens the panel as a sheet */}
      {!preview && !sheet && (
        <nav aria-label="Studio tools" className="fixed inset-x-0 bottom-0 z-30 grid grid-cols-4 border-t border-line bg-surface/95 backdrop-blur lg:hidden">
          {tabs.map((t) => { const Icon = t.icon; return (
            <button key={t.id} onClick={() => { setTab(t.id); setSheet(true); }} className="flex flex-col items-center gap-0.5 py-2 text-[11px] font-medium text-ink-2 active:bg-subtle"><Icon className="h-4 w-4" />{t.label}</button>); })}
        </nav>
      )}

      <ConfirmDialog open={confirmDiscard} title="Discard unsaved changes?" message="Your edits to this article have not been saved and will be lost." confirmLabel="Discard changes"
        onCancel={() => setConfirmDiscard(false)} onConfirm={() => { setConfirmDiscard(false); setEditing(false); setSaveError(null); }} />
      <ConfirmDialog open={leaveTo !== null} title="Leave without saving?" message="You have unsaved changes to this article. If you leave now they will be lost." confirmLabel="Leave and discard"
        onCancel={() => setLeaveTo(null)} onConfirm={() => { const to = leaveTo!; setLeaveTo(null); setEditing(false); router.push(to); }} />
    </div>
  );
}

function ImageProgress({ steps, onCancel, cancelling }: { steps: { key: string; status: string }[]; onCancel: () => void; cancelling: boolean }) {
  const done = steps.filter((x) => x.status === "done").length;
  return (
    <div role="status" className="mb-5 flex items-center gap-3 rounded-xl border border-line bg-surface px-3.5 py-2.5 text-xs text-ink-2 shadow-card">
      <Loader2 className="h-4 w-4 shrink-0 animate-spin text-accent" />
      <span className="min-w-0 flex-1"><strong className="font-medium text-ink">Creating images</strong> · {done} of {steps.length} ready. They appear in the article as they finish; the text is already yours to read.</span>
      <button onClick={onCancel} disabled={cancelling} className="shrink-0 font-medium text-accent hover:underline disabled:opacity-50">{cancelling ? "Cancelling…" : "Stop"}</button>
    </div>
  );
}

function RewritingBanner() {
  const s = useElapsed();
  return (
    <div role="status" className="sticky top-[6.5rem] z-10 mb-5 overflow-hidden rounded-lg border border-line bg-surface shadow-card">
      <div className="relative h-0.5 bg-subtle"><div className="absolute inset-y-0 w-1/3 bg-accent motion-safe:animate-indeterminate" /></div>
      <p className="px-3 py-2 text-xs text-ink-2"><span className="font-medium text-ink">Rewriting the article</span> · {fmtElapsed(s)} · the current text stays visible until the new version is ready. Stage progress is not available for this request.</p>
    </div>
  );
}
