import React from "react";

/** Provisional wordmark: the official Evolutyz logo is not in the repository yet, so none is invented here. */
export function Wordmark({ compact = false }: { compact?: boolean }) {
  return (
    <div className="flex items-center gap-2.5">
      <div aria-hidden className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-ink text-[15px] font-semibold leading-none text-white">E</div>
      {!compact && (
        <div className="min-w-0 leading-tight">
          <div className="truncate text-[15px] font-semibold tracking-tight text-ink">Evolutyz</div>
          <div className="truncate text-[11px] font-medium text-ink-3">AI Studio</div>
        </div>
      )}
    </div>
  );
}
