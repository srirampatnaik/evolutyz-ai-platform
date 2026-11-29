"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Draft, ImageSuggestion, SlotState, blogApi, slotState } from "@/lib/blogApi";
import { loadThumb } from "@/lib/draftMeta";

/** Paid generation is only ever started from here, by an explicit call. A per-slot lock makes double clicks free. */
export function useSlotActions(draftId: string, onChange: (d: Draft) => void) {
  const [busy, setBusy] = useState<Record<string, boolean>>({});
  const [errors, setErrors] = useState<Record<string, unknown>>({});
  const lock = useRef<Set<string>>(new Set());
  const run = useCallback(async (key: string, fn: () => Promise<Draft>, paid: boolean) => {
    if (lock.current.has(key)) return;
    lock.current.add(key); setBusy((b) => ({ ...b, [key]: true })); setErrors((e) => ({ ...e, [key]: null }));
    try { onChange(await fn()); } catch (e) {
      setErrors((x) => ({ ...x, [key]: e }));
      if (paid) { try { onChange(await blogApi.get(draftId)); } catch { /* keep the error */ } }   // the server recorded the failed / uncertain state
    } finally { lock.current.delete(key); setBusy((b) => ({ ...b, [key]: false })); }
  }, [draftId, onChange]);
  return {
    busy, errors,
    generate: (slot: ImageSuggestion, index: number, prompt?: string) => run(slot.id ?? String(index), () => blogApi.generateImage(draftId, index, prompt), true),
    patch: (slot: ImageSuggestion, index: number, b: Parameters<typeof blogApi.patchImage>[2]) => run(`p${slot.id ?? index}`, () => blogApi.patchImage(draftId, index, b), false),
    remove: (slot: ImageSuggestion, index: number, mode: "asset" | "slot") => run(`r${slot.id ?? index}`, () => blogApi.removeImage(draftId, index, mode), false),
    add: (b: Parameters<typeof blogApi.addImage>[1]) => run("add", () => blogApi.addImage(draftId, b), false),
  };
}
export type SlotActions = ReturnType<typeof useSlotActions>;

/** Authenticated blob URL of a generated image (a read of stored bytes, never a generation). */
export function useImageUrl(draftId: string, index: number, slot: ImageSuggestion): { url: string | null; failed: boolean } {
  const stamp = slot.asset?.generated_at;
  const [url, setUrl] = useState<string | null>(null); const [failed, setFailed] = useState(false);
  useEffect(() => {
    let off = false; setFailed(false);
    if (stamp) loadThumb(draftId, index, stamp).then((u) => !off && setUrl(u)).catch(() => !off && setFailed(true)); else setUrl(null);
    return () => { off = true; };
  }, [draftId, index, stamp]);
  return { url, failed };
}

/** What to show for a slot while a job (or a manual click) is producing it. */
export function isProducing(slot: ImageSuggestion, jobIsActive: boolean, busyNow: boolean): boolean {
  const st: SlotState = slotState(slot);
  return busyNow || st === "generating" || st === "queued" || (jobIsActive && st === "none" && !slot.asset);
}
