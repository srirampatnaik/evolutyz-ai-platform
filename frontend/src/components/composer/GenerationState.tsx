"use client";

import React from "react";
import { Brain } from "lucide-react";
import { fmtElapsed, useElapsed } from "@/components/blog/ui";

/**
 * Honest generation state. The backend answers one blocking request, so there is NO stage-level progress to show:
 * nothing here is ticked off. The list describes the work the system does, in order, and the bar is indeterminate.
 */
export function GenerationState({ title, steps, note }: { title: string; steps: string[]; note: string }) {
  const s = useElapsed();
  return (
    <div role="status" aria-live="polite" className="animate-fade-in overflow-hidden rounded-2xl border border-line bg-surface shadow-card">
      <div className="relative h-1 overflow-hidden bg-subtle"><div className="absolute inset-y-0 w-1/3 rounded-full bg-accent motion-safe:animate-indeterminate" /></div>
      <div className="p-6 sm:p-8">
        <div className="flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-full bg-accent-soft text-accent"><Brain className="h-5 w-5 motion-safe:animate-pulse" /></div>
          <div><h2 className="text-lg font-semibold text-ink">{title}</h2><p className="text-sm text-ink-2">Elapsed {fmtElapsed(s)} · usually 20–90 seconds</p></div>
        </div>
        <p className="mt-5 text-xs font-medium uppercase tracking-[0.08em] text-ink-3">What the Evolutyz Brain is doing</p>
        <ol className="mt-3 space-y-2.5">
          {steps.map((t, i) => (
            <li key={i} className="flex items-center gap-3 text-sm text-ink-2"><span className="flex h-5 w-5 items-center justify-center rounded-full border border-line-strong text-[11px] text-ink-3">{i + 1}</span>{t}</li>
          ))}
        </ol>
        <p className="mt-5 rounded-lg bg-subtle px-3 py-2 text-xs text-ink-3">{note}</p>
      </div>
    </div>
  );
}
