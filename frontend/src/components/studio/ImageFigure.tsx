"use client";

import React, { useState } from "react";
import { AlertTriangle, ImageIcon, Maximize2, RefreshCw, SlidersHorizontal } from "lucide-react";
import { Draft, ImageSuggestion, friendly, slotState } from "@/lib/blogApi";
import { Dialog, Elapsed, ErrorBox, Pill, btnGhost, btnPrimary, btnSm } from "@/components/blog/ui";
import { SlotActions, isProducing, useImageUrl } from "@/components/studio/useSlots";
import { cn } from "@/lib/utils";

interface Props {
  draft: Draft; index: number; slot: ImageSuggestion; role: "hero" | "section"; actions: SlotActions;
  jobActive: boolean; canEdit: boolean; readOnly: boolean; onManage: (index: number) => void;
}

/**
 * An image INSIDE the article, at its intended position. Never generates by itself:
 * the only paid action is the explicit "Retry" / "Generate" button of a failed or empty slot.
 */
export function ImageFigure({ draft, index, slot, role, actions, jobActive, canEdit, readOnly, onManage }: Props) {
  const key = slot.id ?? String(index);
  const busy = !!actions.busy[key];
  const { url, failed: loadFailed } = useImageUrl(draft.id, index, slot);
  const [loaded, setLoaded] = useState(false); const [full, setFull] = useState(false);
  const st = slotState(slot); const hero = role === "hero";
  const producing = isProducing(slot, jobActive, busy);
  const ratio = hero ? "aspect-[16/8]" : "aspect-video";
  const err = actions.errors[key];

  // nothing to show yet and nothing is being made: the Images panel is the place for it
  if (!slot.asset && !producing && st !== "failed" && st !== "uncertain") return null;

  return (
    <figure className={cn("group my-7", hero && "mt-0")} data-slot={slot.id}>
      {slot.asset && url && !loadFailed ? (
        <div className={cn("relative overflow-hidden rounded-xl bg-subtle", ratio)}>
          {/* blob: URLs from an authenticated fetch cannot go through next/image */}
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src={url} alt={slot.alt_text || "Illustration"} onLoad={() => setLoaded(true)}
            className={cn("h-full w-full object-cover transition-all duration-500 motion-reduce:transition-none", loaded ? "scale-100 opacity-100 blur-0" : "scale-[1.02] opacity-0 blur-sm")} />
          {!readOnly && (
            <div className="absolute right-2 top-2 flex gap-1 opacity-0 transition-opacity focus-within:opacity-100 group-hover:opacity-100">
              <button onClick={() => setFull(true)} aria-label="View full size" className="rounded-lg bg-ink/70 p-1.5 text-white backdrop-blur hover:bg-ink/85"><Maximize2 className="h-4 w-4" /></button>
              {canEdit && <button onClick={() => onManage(index)} aria-label="Manage this image" className="rounded-lg bg-ink/70 p-1.5 text-white backdrop-blur hover:bg-ink/85"><SlidersHorizontal className="h-4 w-4" /></button>}
            </div>
          )}
          {readOnly && <button onClick={() => setFull(true)} aria-label="View full size" className="absolute inset-0 cursor-zoom-in" />}
          {producing && <div className="absolute inset-0 flex items-center justify-center bg-surface/70 backdrop-blur-[1px]"><Elapsed label="Creating a new version" /></div>}
        </div>
      ) : producing ? (
        <div className={cn("relative flex items-center justify-center overflow-hidden rounded-xl bg-subtle", ratio)} aria-busy aria-label="Image is being created">
          <div className="absolute inset-0 -translate-x-full animate-[shimmer_1.8s_infinite] bg-gradient-to-r from-transparent via-white/60 to-transparent motion-reduce:animate-none" />
          <div className="relative flex flex-col items-center gap-1.5 text-ink-2"><ImageIcon className="h-6 w-6 text-ink-3" /><Elapsed label={hero ? "Creating the header image" : "Creating an illustration"} /></div>
        </div>
      ) : slot.asset ? (
        <div className={cn("flex items-center justify-center rounded-xl border border-dashed border-line-strong bg-subtle text-sm text-ink-2", ratio)}>The saved image could not be loaded.</div>
      ) : (
        <div role="alert" className="flex flex-wrap items-center gap-3 rounded-xl border border-line bg-surface px-4 py-3 text-sm">
          <AlertTriangle className={cn("h-4 w-4 shrink-0", st === "uncertain" ? "text-warn" : "text-danger")} />
          <div className="min-w-0 flex-1">
            <p className="font-medium text-ink">{hero ? "The header image" : "An illustration"} {st === "uncertain" ? "may not have finished" : "could not be created"}</p>
            <p className="text-xs text-ink-2">{friendly(st === "uncertain" && slot.error_code === "IMAGE_TIMEOUT" ? "IMAGE_TIMEOUT_UNCERTAIN" : slot.error_code) || "The article and your other images are safe."}</p>
          </div>
          {canEdit && !readOnly && <button className={`${btnPrimary} ${btnSm}`} onClick={() => void actions.generate(slot, index)} disabled={busy}><RefreshCw className="h-3.5 w-3.5" />Retry this image</button>}
        </div>
      )}
      {(slot.caption || (slot.asset && !readOnly)) && (
        <figcaption className="mt-2 flex flex-wrap items-center gap-x-2 text-xs text-ink-3">
          {slot.caption && <span className="font-sans text-ink-2">{slot.caption}</span>}
          {slot.asset && !readOnly && <Pill>AI-generated · review before use</Pill>}
          {slot.asset && slot.carried_over && !readOnly && <Pill tone="neutral">Kept from an earlier version</Pill>}
        </figcaption>
      )}
      {!!err && <div className="mt-2"><ErrorBox error={err} /></div>}
      {!!err && canEdit && !readOnly && <button className={`${btnGhost} ${btnSm} mt-1`} onClick={() => onManage(index)}>Edit prompt</button>}
      <Dialog open={full} onClose={() => setFull(false)} title={slot.placement || (hero ? "Header image" : "Illustration")} wide>
        {/* eslint-disable-next-line @next/next/no-img-element */}
        {url && <img src={url} alt={slot.alt_text || "Illustration"} className="max-h-[75vh] w-full rounded-lg object-contain" />}
        {slot.asset && <p className="mt-3 text-xs text-ink-3">Prompt used: {slot.asset.prompt_used}</p>}
      </Dialog>
    </figure>
  );
}
