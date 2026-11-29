"use client";

import React, { useEffect, useRef, useState } from "react";
import { AlertTriangle, Eye, ImageIcon, Plus, RefreshCw, Sparkles, Trash2 } from "lucide-react";
import { Draft, ImageSuggestion, MAX_IMAGES, Readiness, friendly, slotRole, slotState } from "@/lib/blogApi";
import { Dialog, ErrorBox, Notice, Pill, btnGhost, btnPrimary, btnSecondary, btnSm, eyebrow, input } from "@/components/blog/ui";
import { SlotActions, isProducing, useImageUrl } from "@/components/studio/useSlots";
import { effectiveHeading } from "@/lib/headings";
import { cn } from "@/lib/utils";

interface Props { draft: Draft; actions: SlotActions; headings: string[]; canEdit: boolean; readiness: Readiness | null; jobActive: boolean; focusIndex: number | null; jobNote?: string | null }

/** Everything about the article's images in one place: view, edit prompt, reassign, regenerate (explicit, paid), remove, add. */
export function ImagesPanel({ draft, actions, headings, canEdit, readiness, jobActive, focusIndex, jobNote }: Props) {
  const slots = draft.image_suggestions;
  const used = slots.filter((s) => s.asset || slotState(s) === "generating").length;
  const off = readiness !== null && !readiness.can_generate_images;
  const [adding, setAdding] = useState(false);
  const refs = useRef<Record<number, HTMLLIElement | null>>({});
  useEffect(() => { if (focusIndex !== null) refs.current[focusIndex]?.scrollIntoView({ block: "nearest", behavior: "smooth" }); }, [focusIndex]);
  const needs = slots.filter((s) => s.placement_status === "stale" || slotState(s) === "failed" || slotState(s) === "uncertain").length;

  return (
    <div className="space-y-4">
      <div>
        <div className="flex items-center justify-between"><h3 className="text-sm font-semibold text-ink">Images</h3><Pill tone={used >= MAX_IMAGES ? "warn" : "neutral"}>{used} of {MAX_IMAGES} used</Pill></div>
        <p className="mt-1 text-xs leading-relaxed text-ink-2">At most {MAX_IMAGES} generated images per blog. Each Generate or Regenerate is one paid image call, started only by you. Opening or refreshing a draft never generates anything.</p>
      </div>
      {off && <Notice tone="warn">Image generation is not configured, so images cannot be created. You can still edit prompts and placement.</Notice>}
      {jobNote && <Notice tone="info">{jobNote}</Notice>}
      {needs > 0 && <Notice tone="warn">{needs} image{needs > 1 ? "s need" : " needs"} your attention.</Notice>}
      {slots.length === 0 ? <p className="rounded-lg border border-dashed border-line-strong px-3 py-6 text-center text-sm text-ink-3">This article has no images. Add a concept below to create one.</p> : (
        <ul className="space-y-3">{slots.map((s, i) => (
          <li key={s.id ?? i} ref={(el) => { refs.current[i] = el; }}>
            <SlotCard draft={draft} index={i} slot={s} actions={actions} headings={headings} canEdit={canEdit} off={off} jobActive={jobActive} highlighted={focusIndex === i} atCap={used >= MAX_IMAGES} />
          </li>))}</ul>
      )}
      {canEdit && (adding ? <AddConcept headings={headings} actions={actions} onDone={() => setAdding(false)} /> :
        <button className={`${btnSecondary} w-full`} onClick={() => setAdding(true)}><Plus className="h-4 w-4" />Add an image concept</button>)}
    </div>
  );
}

function SlotCard({ draft, index, slot, actions, headings, canEdit, off, jobActive, highlighted, atCap }: { draft: Draft; index: number; slot: ImageSuggestion; actions: SlotActions; headings: string[]; canEdit: boolean; off: boolean; jobActive: boolean; highlighted: boolean; atCap: boolean }) {
  const key = slot.id ?? String(index);
  const role = slotRole(slot, index); const st = slotState(slot);
  const busy = !!actions.busy[key]; const producing = isProducing(slot, jobActive, busy);
  const { url } = useImageUrl(draft.id, index, slot);
  const [editing, setEditing] = useState(false); const [full, setFull] = useState(false); const [confirmDelete, setConfirmDelete] = useState(false);
  const [prompt, setPrompt] = useState(slot.prompt); const [alt, setAlt] = useState(slot.alt_text); const [caption, setCaption] = useState(slot.caption ?? "");
  useEffect(() => { setPrompt(slot.prompt); setAlt(slot.alt_text); setCaption(slot.caption ?? ""); }, [slot.prompt, slot.alt_text, slot.caption]);
  const stale = slot.placement_status === "stale"; const place = role === "hero" ? "hero" : effectiveHeading(slot, headings);
  const generateBlocked = !canEdit || off || busy || producing || (!slot.asset && atCap) || prompt.trim().length < 5;
  const older = slot.asset && (draft.generation_meta as { history?: { at: string }[] }).history?.some((h) => h.at > slot.asset!.generated_at);
  const err = actions.errors[key] ?? actions.errors[`p${key}`] ?? actions.errors[`r${key}`];

  const badge = st === "ready" || slot.asset ? <Pill tone="ok">Ready</Pill> : producing ? <Pill tone="accent">Generating</Pill> : st === "failed" ? <Pill tone="danger">Failed</Pill> : st === "uncertain" ? <Pill tone="warn">Outcome unknown</Pill> : <Pill>Not generated</Pill>;
  return (
    <div className={cn("rounded-xl border bg-surface p-3 transition-shadow", highlighted ? "border-accent ring-2 ring-accent/15" : "border-line")}>
      <div className="flex gap-3">
        <button type="button" onClick={() => url && setFull(true)} aria-label="View full size" disabled={!url}
          className="relative flex h-16 w-24 shrink-0 items-center justify-center overflow-hidden rounded-lg bg-subtle text-ink-3 disabled:cursor-default">
          {/* eslint-disable-next-line @next/next/no-img-element */}
          {url ? <img src={url} alt="" className="h-full w-full object-cover" /> : <ImageIcon className="h-5 w-5" />}
          {producing && <span className="absolute inset-0 animate-pulse bg-surface/60" />}
        </button>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-1.5">{badge}<Pill>{role === "hero" ? "Header" : "Section"}</Pill></div>
          <p className="mt-1 truncate text-xs text-ink-2">{role === "hero" ? "Top of the article" : place ? `After “${place}”` : "Not placed in a section"}</p>
        </div>
      </div>
      {stale && <p className="mt-2 flex items-start gap-1.5 rounded-lg bg-warn-soft px-2.5 py-2 text-xs text-ink"><AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-warn" />{slot.stale_reason || "This image no longer matches a section of the article."} Reassign it, regenerate it, or remove it.</p>}
      {older && !stale && <p className="mt-2 text-[11px] text-ink-3">Made for an earlier version of the article. Check it still fits.</p>}
      {(st === "failed" || st === "uncertain") && <p className="mt-2 text-xs text-ink-2">{friendly(st === "uncertain" && slot.error_code === "IMAGE_TIMEOUT" ? "IMAGE_TIMEOUT_UNCERTAIN" : slot.error_code) || "Try again, or change the prompt."}{st === "uncertain" ? " Retrying may be billed again." : ""}</p>}

      {editing && (
        <div className="mt-3 animate-fade-in space-y-2">
          <label className="block text-xs font-medium text-ink-2">Prompt<textarea className={`${input} mt-1 min-h-[72px] text-xs`} value={prompt} onChange={(e) => setPrompt(e.target.value)} disabled={!canEdit || busy} /></label>
          {slot.suggested_prompt && <button className="text-[11px] font-medium text-accent hover:underline" onClick={() => setPrompt(slot.suggested_prompt!)}>Use the writer’s new suggestion for the revised article</button>}
          <label className="block text-xs font-medium text-ink-2">Alt text<input className={`${input} mt-1 text-xs`} value={alt} onChange={(e) => setAlt(e.target.value)} disabled={!canEdit} /></label>
          <label className="block text-xs font-medium text-ink-2">Caption (optional)<input className={`${input} mt-1 text-xs`} value={caption} onChange={(e) => setCaption(e.target.value)} disabled={!canEdit} /></label>
          <div className="flex gap-2"><button className={`${btnSecondary} ${btnSm}`} disabled={!canEdit || busy} onClick={() => { void actions.patch(slot, index, { prompt: prompt.trim(), alt_text: alt, caption }); setEditing(false); }}>Save details</button>
            <button className={`${btnGhost} ${btnSm}`} onClick={() => setEditing(false)}>Close</button></div>
        </div>
      )}

      {canEdit && (
        <div className="mt-3 space-y-2">
          <label className="block text-[11px] font-medium text-ink-3">Placement
            <select className={`${input} mt-1 !py-1.5 text-xs`} value={role === "hero" ? "__hero" : place} disabled={busy || producing}
              onChange={(e) => { const v = e.target.value; void actions.patch(slot, index, v === "__hero" ? { role: "hero" } : { role: "section", after_heading: v }); }}>
              <option value="__hero">Header image (top of article)</option>
              <option value="" disabled={role !== "section" || !!place}>Not placed</option>
              {headings.map((h) => <option key={h} value={h}>After “{h}”</option>)}
            </select>
          </label>
          <div className="flex flex-wrap gap-1.5">
            <button className={`${slot.asset ? btnSecondary : btnPrimary} ${btnSm}`} onClick={() => void actions.generate(slot, index, prompt.trim() !== slot.prompt ? prompt.trim() : undefined)} disabled={generateBlocked}
              title={atCap && !slot.asset ? `Already ${MAX_IMAGES} images. Remove one first.` : "Uses one paid image call"}>
              {slot.asset ? <RefreshCw className="h-3.5 w-3.5" /> : <Sparkles className="h-3.5 w-3.5" />}{busy ? "Generating…" : slot.asset ? "Regenerate" : st === "failed" || st === "uncertain" ? "Retry" : "Generate"}
            </button>
            <button className={`${btnGhost} ${btnSm}`} onClick={() => setEditing((v) => !v)} aria-expanded={editing}>{editing ? "Hide details" : "Edit prompt"}</button>
            {url && <button className={`${btnGhost} ${btnSm}`} onClick={() => setFull(true)}><Eye className="h-3.5 w-3.5" />View</button>}
            {slot.asset && <button className={`${btnGhost} ${btnSm}`} onClick={() => void actions.remove(slot, index, "asset")} disabled={busy}>Remove picture</button>}
            <button className={`${btnGhost} ${btnSm} text-danger`} onClick={() => setConfirmDelete(true)} disabled={busy} aria-label="Delete this concept"><Trash2 className="h-3.5 w-3.5" /></button>
          </div>
          <p className="text-[11px] text-ink-3">{slot.asset ? "Regenerate and Generate use one paid image call." : "Generate uses one paid image call."}</p>
        </div>
      )}
      {!!err && <div className="mt-2"><ErrorBox error={err} /></div>}
      <Dialog open={full} onClose={() => setFull(false)} title={slot.placement || "Image preview"} wide>
        {/* eslint-disable-next-line @next/next/no-img-element */}
        {url && <img src={url} alt={slot.alt_text || "Illustration"} className="max-h-[75vh] w-full rounded-lg object-contain" />}
        {slot.asset && <p className="mt-3 text-xs text-ink-3">Prompt used: {slot.asset.prompt_used}</p>}
      </Dialog>
      <Dialog open={confirmDelete} onClose={() => setConfirmDelete(false)} title="Delete this image concept?">
        <p className="text-sm text-ink-2">The concept{slot.asset ? " and its picture are" : " is"} removed from this draft. The stored file is kept for audit. Nothing is generated.</p>
        <div className="mt-5 flex justify-end gap-2"><button className={btnSecondary} onClick={() => setConfirmDelete(false)}>Keep it</button>
          <button className={`${btnPrimary} !bg-danger hover:!opacity-90`} onClick={() => { setConfirmDelete(false); void actions.remove(slot, index, "slot"); }}>Delete concept</button></div>
      </Dialog>
    </div>
  );
}

function AddConcept({ headings, actions, onDone }: { headings: string[]; actions: SlotActions; onDone: () => void }) {
  const [prompt, setPrompt] = useState(""); const [where, setWhere] = useState("__hero"); const [alt, setAlt] = useState("");
  const busy = !!actions.busy.add; const err = actions.errors.add;
  return (
    <div className="animate-fade-in space-y-2 rounded-xl border border-line p-3">
      <p className={eyebrow}>New image concept</p>
      <label className="block text-xs font-medium text-ink-2">Describe the image<textarea className={`${input} mt-1 min-h-[72px] text-xs`} value={prompt} onChange={(e) => setPrompt(e.target.value)} placeholder="e.g. A calm illustration of reports merging into one dashboard" /></label>
      <label className="block text-xs font-medium text-ink-2">Alt text<input className={`${input} mt-1 text-xs`} value={alt} onChange={(e) => setAlt(e.target.value)} /></label>
      <label className="block text-xs font-medium text-ink-2">Placement<select className={`${input} mt-1 !py-1.5 text-xs`} value={where} onChange={(e) => setWhere(e.target.value)}>
        <option value="__hero">Header image</option>{headings.map((h) => <option key={h} value={h}>After “{h}”</option>)}</select></label>
      <ErrorBox error={err} />
      <div className="flex gap-2">
        <button className={`${btnPrimary} ${btnSm}`} disabled={busy || prompt.trim().length < 5} onClick={async () => { await actions.add(where === "__hero" ? { role: "hero", prompt: prompt.trim(), alt_text: alt } : { role: "section", after_heading: where, prompt: prompt.trim(), alt_text: alt }); onDone(); }}>Add concept</button>
        <button className={`${btnGhost} ${btnSm}`} onClick={onDone}>Cancel</button>
      </div>
      <p className="text-[11px] text-ink-3">Adding a concept does not generate anything.</p>
    </div>
  );
}
