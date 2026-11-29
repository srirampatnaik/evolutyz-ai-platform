"use client";

import React, { useEffect, useRef } from "react";
import { BANNER_TEXT } from "@/lib/session";

/** A quiet, always-visible notice: one slim line in neutral tones (the full sentence on wide screens, the short label on phones).
 *  It publishes its height as --banner-h so the sticky header and sidebar sit directly below it. */
export function EarlyAccessBanner() {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = ref.current; if (!el) return;
    const set = () => document.documentElement.style.setProperty("--banner-h", `${el.offsetHeight}px`);
    set();
    const ro = new ResizeObserver(set); ro.observe(el);
    return () => { ro.disconnect(); document.documentElement.style.removeProperty("--banner-h"); };
  }, []);
  const [lead, rest] = BANNER_TEXT.split(". ");
  return (
    <div ref={ref} role="status" aria-label="Early Access notice" title={BANNER_TEXT}
      className="sticky top-0 z-[60] flex items-center justify-center gap-2 border-b border-line bg-subtle px-4 py-1 text-center text-[11.5px] leading-snug text-ink-2">
      <span aria-hidden className="h-1.5 w-1.5 shrink-0 rounded-full bg-accent" />
      <p className="truncate"><strong className="font-semibold text-ink">{lead}</strong><span className="hidden sm:inline"> · {rest}</span></p>
    </div>
  );
}
