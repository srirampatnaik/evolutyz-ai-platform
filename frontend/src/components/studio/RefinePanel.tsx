"use client";

import React, { useRef, useState } from "react";
import { History, RefreshCw, Wand2 } from "lucide-react";
import { Draft, blogApi } from "@/lib/blogApi";
import { Elapsed, ErrorBox, Notice, btnPrimary, eyebrow, input } from "@/components/blog/ui";
import { REFINEMENTS } from "@/components/studio/labels";
import { personName } from "@/lib/session";

interface Props { draft: Draft; canUse: boolean; blockedReason: string | null; onChange: (d: Draft) => void; onBusy: (b: boolean) => void; onViewVersion: (i: number | null) => void; viewing: number | null }

export function RefinePanel({ draft, canUse, blockedReason, onChange, onBusy, onViewVersion, viewing }: Props) {
  const [feedback, setFeedback] = useState(""); const [busy, setBusy] = useState(false); const [error, setError] = useState<unknown>(null);
  const lock = useRef(false);
  const open = draft.status === "DRAFT";
  async function go() {
    if (lock.current || !open) return;
    lock.current = true; setBusy(true); onBusy(true); setError(null);
    try { onChange(await blogApi.regenerate(draft.id, feedback.trim())); setFeedback(""); } catch (e) { setError(e); } finally { setBusy(false); onBusy(false); lock.current = false; }
  }
  const disabled = !canUse || !open || busy || !!blockedReason || feedback.trim().length < 5;
  const meta = draft.generation_meta as { history?: { at: string; by: string; feedback: string; previous_title?: string }[]; edits?: { at: string; by: string }[]; model?: string; provider?: string; usage?: { calls: number; input_tokens: number; output_tokens: number } };
  const activity = [
    { at: draft.created_at, text: `Generated for ${personName(draft.created_by)}` },
    ...(meta.history || []).map((h) => ({ at: h.at, text: `Rewritten by ${personName(h.by)}: “${h.feedback}”` })),
    ...(meta.edits || []).map((e) => ({ at: e.at, text: `Edited by ${personName(e.by)}` })),
  ].sort((a, b) => a.at.localeCompare(b.at));

  return (
    <div className="space-y-6">
      <section aria-label="Refine the article">
        <div className="mb-2 flex items-center gap-1.5"><Wand2 className="h-3.5 w-3.5 text-accent" /><h3 className="text-sm font-semibold text-ink">Refine this article</h3></div>
        <p className="mb-3 text-xs leading-relaxed text-ink-2">Choose a suggestion to fill the box, adjust it if you like, then press Rewrite. Nothing is sent until you do.</p>
        <div className="mb-3 flex flex-wrap gap-1.5" role="group" aria-label="Suggested refinements">
          {REFINEMENTS.map((r) => (
            <button key={r.label} type="button" disabled={!canUse || !open || busy} onClick={() => { setFeedback(r.text); setError(null); }}
              className="rounded-full border border-line bg-surface px-2.5 py-1 text-xs text-ink-2 transition-colors hover:border-accent/50 hover:bg-accent-soft hover:text-accent-ink disabled:opacity-45">{r.label}</button>
          ))}
        </div>
        <label htmlFor="refine" className="sr-only">Refinement instruction</label>
        <textarea id="refine" className={`${input} min-h-[110px]`} value={feedback} onChange={(e) => setFeedback(e.target.value)} disabled={!canUse || !open || busy}
          onKeyDown={(e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey) && !disabled) { e.preventDefault(); void go(); } }}
          placeholder="Tell the writer what to change. e.g. Shorter intro, focus on release speed, remove the second section." />
        <div className="mt-3 space-y-2">
          {blockedReason && <Notice tone="warn">{blockedReason}</Notice>}
          <ErrorBox error={error} />
          {busy && <Elapsed label="Rewriting the article" />}
          <button className={`${btnPrimary} w-full`} onClick={() => void go()} disabled={disabled}><RefreshCw className="h-4 w-4" />{busy ? "Rewriting..." : "Rewrite article"}</button>
          {!canUse && <p className="text-xs text-ink-3">Requires the editor or reviewer role.</p>}
          {!open && <p className="text-xs text-ink-3">This draft has been {draft.status.toLowerCase()}, so it can no longer be rewritten.</p>}
          <p className="text-[11px] leading-relaxed text-ink-3">Each rewrite is an independent request to the writer, checked against the same approval rules. It does not remember earlier instructions, and the previous version is kept in the history below.</p>
        </div>
      </section>

      <section aria-label="Version history" className="border-t border-line pt-5">
        <div className="mb-2 flex items-center gap-1.5"><History className="h-3.5 w-3.5 text-ink-3" /><h3 className="text-sm font-semibold text-ink">History</h3></div>
        <ul className="space-y-2 border-l border-line pl-3.5 text-xs text-ink-2">
          {activity.map((r, i) => <li key={i} className="relative"><span className="absolute -left-[19px] top-1.5 h-1.5 w-1.5 rounded-full bg-line-strong" aria-hidden />{r.text}<span className="block text-[11px] text-ink-3">{new Date(r.at).toLocaleString()}</span></li>)}
        </ul>
        {(meta.history || []).length > 0 && (
          <div className="mt-4">
            <p className={`${eyebrow} mb-1.5`}>Earlier versions</p>
            <ul className="space-y-1">
              {(meta.history || []).map((h, i) => (
                <li key={i}><button className="w-full rounded-lg border border-line px-2.5 py-1.5 text-left text-xs text-ink-2 hover:bg-subtle" aria-pressed={viewing === i} onClick={() => onViewVersion(viewing === i ? null : i)}>
                  <span className="font-medium text-ink">Version {i + 1}</span> · {h.previous_title || "untitled"}<span className="block truncate text-[11px] text-ink-3">before “{h.feedback}”</span>
                </button></li>
              ))}
            </ul>
            <p className="mt-1.5 text-[11px] text-ink-3">Selecting a version shows it in the article view (read-only).</p>
          </div>
        )}
        {meta.model && <p className="mt-4 text-[11px] text-ink-3">Written with {meta.provider ? `${meta.provider} / ` : ""}{meta.model}{meta.usage ? ` · ${meta.usage.calls} model calls so far` : ""}</p>}
      </section>
    </div>
  );
}
