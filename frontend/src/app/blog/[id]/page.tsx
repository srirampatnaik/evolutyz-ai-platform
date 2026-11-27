"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { AlertTriangle, ArrowLeft, Check, Download, ImageIcon, Info, Pencil, RefreshCw, Save, ShieldAlert, X } from "lucide-react";
import { Draft, ImageSuggestion, Readiness, WARNING_LABELS, blogApi, downloadBlob } from "@/lib/blogApi";
import { IdentityBar, can, useIdentity } from "@/components/blog/IdentityBar";
import { Markdown } from "@/components/blog/Markdown";
import { ReadinessBanner, useReadiness } from "@/components/blog/ReadinessBanner";
import { Elapsed, ErrorBox, Notice, Spinner, StatusBadge, btnPrimary, btnSecondary, input } from "@/components/blog/ui";

export default function BlogDraftDetailPage() {
  const { id } = useParams<{ id: string }>();
  const identity = useIdentity();
  const { readiness, error: readinessError } = useReadiness();
  const [draft, setDraft] = useState<Draft | null>(null);
  const [error, setError] = useState<unknown>(null);

  const load = useCallback(async () => {
    setError(null);
    try { setDraft(await blogApi.get(id)); } catch (e) { setError(e); }
  }, [id]);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { if (identity.userId) void load(); }, [load, identity.userId, identity.roles.join(",")]);

  if (!draft) return (
    <div className="max-w-5xl mx-auto space-y-4"><IdentityBar /><Link href="/blog" className="text-xs font-semibold text-slate-500">&larr; All drafts</Link>
      {error ? <ErrorBox error={error} /> : <Spinner label="Loading draft..." />}</div>
  );

  const open = draft.status === "DRAFT";
  const isEditor = can(identity, "content_editor");
  const isReviewer = can(identity, "content_reviewer");

  return (
    <div className="max-w-6xl mx-auto space-y-5">
      <IdentityBar />
      <Link href="/blog" className="inline-flex items-center gap-1.5 text-xs font-semibold text-slate-500 hover:text-slate-900"><ArrowLeft className="w-3.5 h-3.5" /> All drafts</Link>
      {open && readiness && !readiness.can_generate && <ReadinessBanner readiness={readiness} error={readinessError} />}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-3"><h1 className="break-words text-2xl font-bold text-slate-900">{draft.title}</h1><StatusBadge status={draft.status} /></div>
          <p className="mt-1 text-sm text-slate-600">Topic: {draft.topic} &middot; Audience: {draft.audience} &middot; Requested by {draft.created_by} &middot; Constitution v{draft.constitution_version}</p>
        </div>
        <ExportButtons draft={draft} />
      </div>
      {!open && <Notice tone={draft.status === "APPROVED" ? "ok" : "warn"}>This draft is <strong>{draft.status.toLowerCase()}</strong>{draft.reviewer_id ? ` by ${draft.reviewer_id}` : ""}{draft.review_comment ? `: "${draft.review_comment}"` : ""}. It has <strong>not</strong> been published anywhere; this system never publishes.</Notice>}

      <div className="grid gap-5 lg:grid-cols-[1fr_340px]">
        <div className="space-y-5">
          <OutlinePanel draft={draft} />
          <ArticlePanel draft={draft} canEdit={open && isEditor} onChange={setDraft} />
          <SourcesPanel draft={draft} />
          <ImagesPanel draft={draft} canEdit={open && isEditor} onChange={setDraft} readiness={readiness} />
        </div>
        <div className="space-y-5">
          <WarningsPanel draft={draft} />
          {open && <RegeneratePanel draft={draft} canUse={isEditor || isReviewer} onChange={setDraft} />}
          {open && <ReviewPanel draft={draft} canReview={isReviewer} userId={identity.userId} onChange={setDraft} />}
          <HistoryPanel draft={draft} />
        </div>
      </div>
    </div>
  );
}

const card = "rounded-xl border border-slate-200 bg-white p-5 shadow-sm";
const h2 = "text-sm font-bold uppercase tracking-wide text-slate-500 mb-3";

function ExportButtons({ draft }: { draft: Draft }) {
  const [error, setError] = useState<unknown>(null);
  const go = async (format: "markdown" | "html") => {
    setError(null);
    try { downloadBlob(await blogApi.fetchBlob(`/drafts/${draft.id}/export?format=${format}`), `blog-draft-${draft.id.slice(0, 8)}.${format === "html" ? "html" : "md"}`); }
    catch (e) { setError(e); }
  };
  return (
    <div className="space-y-2">
      <div className="flex gap-2">
        <button className={btnSecondary} onClick={() => void go("markdown")}><Download className="w-4 h-4" /> Markdown</button>
        <button className={btnSecondary} onClick={() => void go("html")}><Download className="w-4 h-4" /> HTML</button>
      </div>
      <ErrorBox error={error} />
    </div>
  );
}

function OutlinePanel({ draft }: { draft: Draft }) {
  if (!draft.outline || draft.outline.length === 0) return null;
  return (
    <details className={card} aria-label="Outline">
      <summary className="cursor-pointer text-sm font-bold uppercase tracking-wide text-slate-500">Outline ({draft.outline.length} sections)</summary>
      <ol className="mt-3 list-decimal space-y-2 pl-5 text-sm text-slate-800">
        {draft.outline.map((o, i) => (
          <li key={i}><span className="font-semibold">{o.heading}</span>
            {o.points && o.points.length > 0 && <ul className="mt-0.5 list-disc pl-5 text-slate-600">{o.points.map((p, j) => <li key={j}>{p}</li>)}</ul>}</li>
        ))}
      </ol>
    </details>
  );
}

function ArticlePanel({ draft, canEdit, onChange }: { draft: Draft; canEdit: boolean; onChange: (d: Draft) => void }) {
  const [editing, setEditing] = useState(false);
  const [title, setTitle] = useState(draft.title); const [body, setBody] = useState(draft.body_markdown);
  const [busy, setBusy] = useState(false); const [error, setError] = useState<unknown>(null);
  useEffect(() => { if (!editing) { setTitle(draft.title); setBody(draft.body_markdown); } }, [draft, editing]);
  const dirty = editing && (title !== draft.title || body !== draft.body_markdown);
  useEffect(() => {   // never lose unsaved edits to an accidental tab close or reload
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);
  async function save() {
    setBusy(true); setError(null);
    // keep the article's own "# heading" in step with the title field when the person only changed the title
    const synced = title !== draft.title && body.startsWith(`# ${draft.title}`) ? `# ${title}${body.slice(draft.title.length + 2)}` : body;
    try { onChange(await blogApi.edit(draft.id, { title, body_markdown: synced })); setEditing(false); } catch (e) { setError(e); } finally { setBusy(false); }
  }
  return (
    <section className={card} aria-label="Article">
      <div className="mb-3 flex items-center justify-between">
        <h2 className={`${h2} mb-0`}>Article</h2>
        {canEdit && !editing && <button className={btnSecondary} onClick={() => setEditing(true)}><Pencil className="w-4 h-4" /> Edit</button>}
      </div>
      {editing ? (
        <div className="space-y-3">
          <label className="block text-sm font-medium">Title<input className={`${input} mt-1`} value={title} onChange={(e) => setTitle(e.target.value)} /></label>
          <label className="block text-sm font-medium">Text (markdown)<textarea className={`${input} mt-1 min-h-[420px] font-mono`} value={body} onChange={(e) => setBody(e.target.value)} /></label>
          <p className="text-xs text-slate-500">Brand rules are checked again when you save. Edited text is flagged for the reviewer because the citations describe the generated version.</p>
          <ErrorBox error={error} />
          <div className="flex gap-2">
            <button className={btnPrimary} onClick={() => void save()} disabled={busy || title.trim().length < 3 || body.trim().length < 20}><Save className="w-4 h-4" /> {busy ? "Saving..." : "Save changes"}</button>
            <button className={btnSecondary} onClick={() => { if (dirty && !window.confirm("Discard your unsaved changes?")) return; setEditing(false); setError(null); }} disabled={busy}>Cancel</button>
            {dirty && <span className="self-center text-xs text-amber-700">Unsaved changes</span>}
          </div>
        </div>
      ) : <article><Markdown source={draft.body_markdown} /></article>}
    </section>
  );
}

function SourcesPanel({ draft }: { draft: Draft }) {
  const idToLabel = new Map(draft.citations.map((c) => [c.chunk_id, c.label]));
  return (
    <section className={card} aria-label="Sources and claims">
      <h2 className={h2}>Sources and grounded claims</h2>
      {draft.citations.length === 0 ? <p className="text-sm text-slate-500">No citations.</p> : (
        <ol className="space-y-3">
          {draft.citations.map((c) => (
            <li key={c.chunk_id} id={`src-${c.label}`} className="rounded-lg border border-slate-200 p-3 text-sm">
              <div className="flex items-center justify-between gap-2">
                <span className="font-semibold text-slate-900">[{c.label}] {c.display_title || c.title}</span>
                {c.provenance_class && <span className="rounded bg-slate-100 px-2 py-0.5 text-[11px] text-slate-600">{c.provenance_class}</span>}
              </div>
              {c.excerpt && <p className="mt-1 text-slate-600">&ldquo;{c.excerpt}&rdquo;</p>}
              {c.source_url && <a className="mt-1 block break-all text-xs text-indigo-600 hover:underline" href={c.source_url} target="_blank" rel="noopener noreferrer">{c.source_url}</a>}
            </li>
          ))}
        </ol>
      )}
      {draft.claims.length > 0 && (<>
        <h3 className="mt-5 mb-2 text-xs font-bold uppercase tracking-wide text-slate-500">Claims the writer tied to evidence</h3>
        <ul className="space-y-2 text-sm">{draft.claims.map((c, i) => (
          <li key={i} className="flex flex-wrap items-center gap-2"><span className="text-slate-800">{c.text}</span>
            {c.evidence.map((e) => { const l = idToLabel.get(e); return l ? <a key={e} href={`#src-${l}`} className="rounded bg-emerald-100 px-1.5 py-0.5 text-[11px] font-semibold text-emerald-800">{l}</a> : null; })}
          </li>))}</ul>
      </>)}
    </section>
  );
}

function WarningsPanel({ draft }: { draft: Draft }) {
  return (
    <section className={card} aria-label="Content warnings">
      <h2 className={h2}>Content checks</h2>
      {draft.warnings.length === 0 ? (
        <p className="flex items-center gap-2 text-sm text-emerald-700"><Check className="w-4 h-4" /> No warnings. Every listed claim is tied to approved evidence.</p>
      ) : (
        <ul className="space-y-2">{draft.warnings.map((w, i) => {
          const meta = WARNING_LABELS[w.type] || { label: w.type, severity: "medium" as const };
          const tone = meta.severity === "high" ? "border-rose-200 bg-rose-50 text-rose-900" : meta.severity === "medium" ? "border-amber-200 bg-amber-50 text-amber-900" : "border-sky-200 bg-sky-50 text-sky-900";
          const Icon = meta.severity === "high" ? ShieldAlert : meta.severity === "medium" ? AlertTriangle : Info;
          const detail = (w.claim || w.phrase || w.note) as string | undefined;
          return <li key={i} className={`flex items-start gap-2 rounded-lg border p-2.5 text-sm ${tone}`}><Icon className="mt-0.5 h-4 w-4 shrink-0" /><div><div className="font-semibold">{meta.label}</div>{detail && <div className="text-xs opacity-90">{detail}</div>}</div></li>;
        })}</ul>
      )}
    </section>
  );
}

function RegeneratePanel({ draft, canUse, onChange }: { draft: Draft; canUse: boolean; onChange: (d: Draft) => void }) {
  const [feedback, setFeedback] = useState(""); const [busy, setBusy] = useState(false); const [error, setError] = useState<unknown>(null);
  const lock = useRef(false);
  async function go() {
    if (lock.current) return;
    lock.current = true; setBusy(true); setError(null);
    try { onChange(await blogApi.regenerate(draft.id, feedback.trim())); setFeedback(""); } catch (e) { setError(e); } finally { setBusy(false); lock.current = false; }
  }
  return (
    <section className={card} aria-label="Regenerate">
      <h2 className={h2}>Regenerate with feedback</h2>
      <textarea className={`${input} min-h-[90px]`} value={feedback} onChange={(e) => setFeedback(e.target.value)} placeholder="e.g. Shorter intro, focus on release speed, remove the second section." disabled={!canUse || busy} />
      <ErrorBox error={error} />
      {busy && <div className="mt-2"><Elapsed label="Rewriting the draft" /></div>}
      <button className={`${btnSecondary} mt-3`} onClick={() => void go()} disabled={!canUse || busy || feedback.trim().length < 5}><RefreshCw className="w-4 h-4" /> Regenerate</button>
      {!canUse && <p className="mt-2 text-xs text-slate-500">Requires the editor or reviewer role.</p>}
      <p className="mt-2 text-xs text-slate-500">Evidence is re-checked under the same approval rules. The previous version is kept in the history.</p>
    </section>
  );
}

function ReviewPanel({ draft, canReview, userId, onChange }: { draft: Draft; canReview: boolean; userId: string; onChange: (d: Draft) => void }) {
  const [comment, setComment] = useState(""); const [busy, setBusy] = useState(false); const [error, setError] = useState<unknown>(null);
  const [ack, setAck] = useState(false);
  const lock = useRef(false);
  const own = draft.created_by === userId;
  const serious = draft.warnings.filter((w) => (WARNING_LABELS[w.type]?.severity ?? "medium") === "high");
  async function decide(decision: "APPROVE" | "REJECT") {
    if (lock.current) return;
    lock.current = true; setBusy(true); setError(null);
    try { onChange(await blogApi.review(draft.id, decision, comment.trim())); } catch (e) { setError(e); } finally { setBusy(false); lock.current = false; }
  }
  const approveBlocked = serious.length > 0 && !ack;
  const disabled = !canReview || own || busy || comment.trim().length < 3;
  return (
    <section className={card} aria-label="Review">
      <h2 className={h2}>Review decision</h2>
      {!canReview && <p className="mb-2 text-xs text-slate-500">Only a reviewer can decide.</p>}
      {canReview && own && <Notice tone="warn">You requested this draft, so you cannot review it.</Notice>}
      <textarea className={`${input} mt-2 min-h-[80px]`} value={comment} onChange={(e) => setComment(e.target.value)} placeholder="A comment is required (at least 3 characters)." disabled={!canReview || own || busy} />
      {serious.length > 0 && canReview && !own && (
        <label className="mt-3 flex items-start gap-2 rounded-lg border border-rose-200 bg-rose-50 p-2 text-xs text-rose-900">
          <input type="checkbox" className="mt-0.5" checked={ack} onChange={(e) => setAck(e.target.checked)} />
          <span>I have read the {serious.length} serious content check{serious.length > 1 ? "s" : ""} above (unsupported or restricted claims) and still approve this text. Rejecting does not need this.</span>
        </label>
      )}
      <ErrorBox error={error} />
      <div className="mt-3 flex gap-2">
        <button className={`${btn2} bg-emerald-600 text-white hover:bg-emerald-700`} disabled={disabled || approveBlocked} onClick={() => void decide("APPROVE")}><Check className="w-4 h-4" /> Approve</button>
        <button className={`${btn2} bg-rose-600 text-white hover:bg-rose-700`} disabled={disabled} onClick={() => void decide("REJECT")}><X className="w-4 h-4" /> Reject</button>
      </div>
      <p className="mt-2 text-xs text-slate-500">Approving records that the text is acceptable. It does not publish anything.</p>
    </section>
  );
}
const btn2 = "inline-flex items-center gap-2 rounded-lg px-4 py-2 text-sm font-semibold transition-colors disabled:opacity-50 disabled:cursor-not-allowed";

function HistoryPanel({ draft }: { draft: Draft }) {
  const [showing, setShowing] = useState<number | null>(null);
  const meta = draft.generation_meta as { history?: { at: string; by: string; feedback: string; previous_title?: string; previous_body_markdown?: string }[]; edits?: { at: string; by: string }[]; model?: string; provider?: string; usage?: { calls: number; input_tokens: number; output_tokens: number } };
  const rows = [
    ...(meta.history || []).map((h) => ({ at: h.at, text: `Regenerated by ${h.by}: "${h.feedback}"` })),
    ...(meta.edits || []).map((e) => ({ at: e.at, text: `Edited by ${e.by}` })),
  ].sort((a, b) => a.at.localeCompare(b.at));
  return (
    <section className={card} aria-label="History">
      <h2 className={h2}>History</h2>
      <ul className="space-y-1.5 text-xs text-slate-600">
        <li>Generated {new Date(draft.created_at).toLocaleString()} by {draft.created_by}{meta.model ? ` (${meta.provider ? `${meta.provider} / ` : ""}${meta.model})` : ""}</li>
        {rows.map((r, i) => <li key={i}>{new Date(r.at).toLocaleString()}: {r.text}</li>)}
        {meta.usage && <li>Model use so far: {meta.usage.calls} calls, {meta.usage.input_tokens.toLocaleString()} input and {meta.usage.output_tokens.toLocaleString()} output tokens</li>}
      </ul>
      {(meta.history || []).length > 0 && (
        <div className="mt-3 border-t border-slate-100 pt-3">
          <p className="mb-1 text-xs font-semibold text-slate-500">Earlier versions (replaced by regeneration)</p>
          <ul className="space-y-1 text-xs">
            {(meta.history || []).map((h, i) => (
              <li key={i}>
                <button className="text-left text-indigo-700 hover:underline" onClick={() => setShowing(showing === i ? null : i)} aria-expanded={showing === i}>
                  Version {i + 1}: {h.previous_title || "untitled"} (before &ldquo;{h.feedback.slice(0, 40)}{h.feedback.length > 40 ? "..." : ""}&rdquo;)
                </button>
                {showing === i && <pre className="mt-1 max-h-72 overflow-auto whitespace-pre-wrap rounded bg-slate-50 p-2 text-[11px] text-slate-700">{h.previous_body_markdown}</pre>}
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}

function ImagesPanel({ draft, canEdit, onChange, readiness }: { draft: Draft; canEdit: boolean; onChange: (d: Draft) => void; readiness: Readiness | null }) {
  const imagesOff = readiness !== null && !readiness.can_generate_images;
  return (
    <section className={card} aria-label="Images">
      <h2 className={h2}>Images</h2>
      {imagesOff && <div className="mb-3"><Notice tone="warn">Image generation is not configured (no image API key or model). You can still edit the prompts; generation stays disabled until it is set up.</Notice></div>}
      {readiness?.can_generate_images && readiness.image_model.model && <p className="mb-3 text-xs text-slate-500">Images are generated by {readiness.image_model.provider} / {readiness.image_model.model}. AI-generated images need a human check before use.</p>}
      {draft.image_suggestions.length === 0 ? <p className="text-sm text-slate-500">The writer made no image suggestions.</p> : (
        <div className="grid gap-4 sm:grid-cols-2">{draft.image_suggestions.map((s, i) => <ImageCard key={i} draft={draft} index={i} s={s} canEdit={canEdit && !imagesOff} onChange={onChange} />)}</div>
      )}
    </section>
  );
}

function ImageCard({ draft, index, s, canEdit, onChange }: { draft: Draft; index: number; s: ImageSuggestion; canEdit: boolean; onChange: (d: Draft) => void }) {
  const [prompt, setPrompt] = useState(s.prompt); const [busy, setBusy] = useState(false); const [error, setError] = useState<unknown>(null);
  const [src, setSrc] = useState<string | null>(null);
  const stamp = s.asset?.generated_at;
  useEffect(() => {
    let url: string | null = null; let cancelled = false;
    if (stamp) blogApi.fetchBlob(`/drafts/${draft.id}/images/${index}`).then((b) => { if (!cancelled) { url = URL.createObjectURL(b); setSrc(url); } }).catch((e) => !cancelled && setError(e));
    else setSrc(null);
    return () => { cancelled = true; if (url) URL.revokeObjectURL(url); };
  }, [draft.id, index, stamp]);
  const lock = useRef(false);
  async function generate() {
    if (lock.current) return;
    lock.current = true; setBusy(true); setError(null);
    try { onChange(await blogApi.generateImage(draft.id, index, prompt.trim() !== s.prompt ? prompt.trim() : undefined)); } catch (e) { setError(e); } finally { setBusy(false); lock.current = false; }
  }
  // blob: URLs from an authenticated fetch cannot go through next/image
  // eslint-disable-next-line @next/next/no-img-element
  const preview = src ? <img src={src} alt={s.alt_text || "Generated illustration"} className="h-full w-full object-cover" /> : <ImageIcon className="h-8 w-8" />;
  return (
    <div className="rounded-lg border border-slate-200 p-3 text-sm">
      <div className="mb-2 flex aspect-video items-center justify-center overflow-hidden rounded-md bg-slate-100 text-slate-400">{preview}</div>
      <p className="text-xs font-semibold uppercase text-slate-500">{s.placement || "Suggested image"}</p>
      <p className="mb-2 text-xs text-slate-600">Alt text: {s.alt_text || "(none)"}</p>
      <textarea className={`${input} min-h-[64px] text-xs`} value={prompt} onChange={(e) => setPrompt(e.target.value)} disabled={!canEdit || busy} aria-label="Image prompt" />
      <ErrorBox error={error} />
      {busy && <div className="mt-2"><Elapsed label="Generating image" /></div>}
      <button className={`${btnSecondary} mt-2`} onClick={() => void generate()} disabled={!canEdit || busy || prompt.trim().length < 5}><ImageIcon className="h-4 w-4" /> {s.asset ? "Regenerate image" : "Generate image"}</button>
      {s.asset && <p className="mt-1 text-[11px] text-slate-500">Generated by {s.asset.generated_by} with {s.asset.provider ? `${s.asset.provider} / ` : ""}{s.asset.model}. AI-generated: review before use.</p>}
    </div>
  );
}
