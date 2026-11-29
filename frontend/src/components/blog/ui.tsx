"use client";

import React from "react";
import Link from "next/link";
import { AlertTriangle, CheckCircle2, Info, Loader2, X, XCircle } from "lucide-react";
import { ApiError, DraftStatus } from "@/lib/blogApi";
import { cn } from "@/lib/utils";

/* ---------- class recipes (kept as strings so they compose with <Link> too) ---------- */
export const btn =
  "inline-flex items-center justify-center gap-2 whitespace-nowrap rounded-lg px-3.5 py-2 text-sm font-medium transition-colors duration-150 disabled:opacity-45 disabled:cursor-not-allowed select-none";
export const btnPrimary = `${btn} bg-accent text-white hover:bg-accent-hover shadow-card`;
export const btnSecondary = `${btn} border border-line-strong bg-surface text-ink hover:bg-subtle`;
export const btnGhost = `${btn} text-ink-2 hover:bg-subtle hover:text-ink`;
export const btnDanger = `${btn} bg-danger text-white hover:opacity-90`;
export const btnSm = "!px-2.5 !py-1.5 !text-xs";
export const input =
  "w-full rounded-lg border border-line-strong bg-surface px-3 py-2 text-sm text-ink placeholder:text-ink-3 transition-colors focus:border-accent focus:outline-none focus:ring-2 focus:ring-accent/20 disabled:bg-subtle disabled:text-ink-3";
export const card = "rounded-xl border border-line bg-surface shadow-card";
export const eyebrow = "text-[11px] font-semibold uppercase tracking-[0.08em] text-ink-3";

/* ---------- status ---------- */
export const STATUS_META: Record<DraftStatus, { label: string; cls: string; dot: string }> = {
  DRAFT: { label: "Awaiting review", cls: "bg-warn-soft text-warn", dot: "bg-warn" },
  APPROVED: { label: "Approved", cls: "bg-ok-soft text-ok", dot: "bg-ok" },
  REJECTED: { label: "Rejected", cls: "bg-danger-soft text-danger", dot: "bg-danger" },
};

export function StatusBadge({ status, long = false }: { status: DraftStatus; long?: boolean }) {
  const m = STATUS_META[status];
  return (
    <span className={cn("inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-medium", m.cls)}>
      <span className={cn("h-1.5 w-1.5 rounded-full", m.dot)} aria-hidden />
      {m.label}{long && status === "APPROVED" ? " · not published" : ""}
    </span>
  );
}

export function Pill({ children, tone = "neutral", className }: { children: React.ReactNode; tone?: "neutral" | "accent" | "ok" | "warn" | "danger"; className?: string }) {
  const t = { neutral: "bg-subtle text-ink-2", accent: "bg-accent-soft text-accent-ink", ok: "bg-ok-soft text-ok", warn: "bg-warn-soft text-warn", danger: "bg-danger-soft text-danger" }[tone];
  return <span className={cn("inline-flex items-center gap-1 rounded-md px-2 py-0.5 text-[11px] font-medium", t, className)}>{children}</span>;
}

/* ---------- loading ---------- */
export function Spinner({ label }: { label: string }) {
  return <div role="status" className="flex items-center gap-2 text-sm text-ink-2"><Loader2 className="h-4 w-4 animate-spin" />{label}</div>;
}

export function Skeleton({ className }: { className?: string }) {
  return <div aria-hidden className={cn("relative overflow-hidden rounded-md bg-subtle", className)}>
    <div className="absolute inset-0 -translate-x-full animate-[shimmer_1.6s_infinite] bg-gradient-to-r from-transparent via-white/60 to-transparent" />
  </div>;
}

export function useElapsed(active = true): number {
  const [s, setS] = React.useState(0);
  React.useEffect(() => {
    if (!active) { setS(0); return; }
    const t = setInterval(() => setS((x) => x + 1), 1000);
    return () => clearInterval(t);
  }, [active]);
  return s;
}
export const fmtElapsed = (s: number) => (s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s`);

/** Spinner with an elapsed-time counter, for the 20-90 second model calls. */
export function Elapsed({ label }: { label: string }) {
  const s = useElapsed();
  return <Spinner label={`${label} (${fmtElapsed(s)})`} />;
}

/* ---------- feedback ---------- */
const ERROR_HINT: Record<string, string> = {
  QUOTA_EXCEEDED: "Limits keep the Early Access review within its budget. Nothing was started or charged.",
  TOO_MANY_ATTEMPTS: "Please wait a few minutes before trying again.",
  LLM_AUTH_FAILED: "The workspace owner needs to fix this.",
  LLM_NOT_CONFIGURED: "The workspace owner needs to fix this.",
  AUTHENTICATION_REQUIRED: "The workspace owner needs to fix this.",
  NO_APPROVED_CONSTITUTION: "A brand reviewer needs to approve the Brand Constitution.",
  INSUFFICIENT_EVIDENCE: "Approve relevant knowledge for external marketing use, or broaden the topic.",
  LLM_RATE_LIMITED: "This usually clears within a minute.",
  LLM_TIMEOUT: "Nothing was saved or charged for an incomplete draft.",
};

export function ErrorBox({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  if (!error) return null;
  const e = error as ApiError;
  if (e.code === "FORBIDDEN") return (          // not a failure: this account simply has no content role. Calm, neutral, actionable.
    <div role="status" className="animate-fade-in rounded-xl border border-line bg-subtle px-4 py-3 text-sm text-ink-2"><Info className="mr-2 inline h-4 w-4 align-text-bottom text-ink-3" />
      Your account does not include content access yet. Ask the workspace owner to add the <strong className="font-medium text-ink">Editor</strong> or <strong className="font-medium text-ink">Reviewer</strong> role.</div>);
  const violations = (e.details as { violations?: { type: string; phrase?: string; claim?: string }[] } | undefined)?.violations;
  const hint = e.code ? ERROR_HINT[e.code] : undefined;
  return (
    <div role="alert" className="animate-fade-in rounded-lg border border-danger/25 bg-danger-soft p-3 text-sm text-danger">
      <div className="flex items-start gap-2.5"><XCircle className="mt-0.5 h-4 w-4 shrink-0" /><div className="min-w-0 flex-1">
        <p className="font-medium">{e.message || "Something went wrong."}{typeof e.retryAfter === "number" && e.code !== "QUOTA_EXCEEDED" ? ` Try again in about ${e.retryAfter} seconds.` : ""}</p>
        {hint && <p className="mt-0.5 text-xs opacity-80">{hint}</p>}
        {e.existingDraftId && <p className="mt-1"><Link className="font-semibold underline" href={`/blog/${e.existingDraftId}`}>Open that draft</Link></p>}
        {violations && <ul className="mt-1 list-disc pl-5 text-xs">{violations.map((v, i) => <li key={i}>{v.type}{v.phrase ? `: "${v.phrase}"` : v.claim ? `: "${v.claim}"` : ""}</li>)}</ul>}
        {onRetry && <button onClick={onRetry} className="mt-2 text-xs font-semibold underline">Try again</button>}
      </div></div>
    </div>
  );
}

export function Notice({ tone, children, className }: { tone: "ok" | "warn" | "info"; children: React.ReactNode; className?: string }) {
  const cls = { ok: "border-ok/25 bg-ok-soft text-ok", warn: "border-warn/25 bg-warn-soft text-warn", info: "border-line bg-subtle text-ink-2" }[tone];
  const Icon = tone === "ok" ? CheckCircle2 : tone === "warn" ? AlertTriangle : Info;
  return <div className={cn("flex items-start gap-2.5 rounded-lg border p-3 text-sm", cls, className)}><Icon className="mt-0.5 h-4 w-4 shrink-0" /><div className="min-w-0 text-ink">{children}</div></div>;
}

export function EmptyState({ icon: Icon, title, children, action }: { icon: React.ComponentType<{ className?: string }>; title: string; children?: React.ReactNode; action?: React.ReactNode }) {
  return (
    <div className="flex flex-col items-center rounded-xl border border-dashed border-line-strong bg-surface/60 px-6 py-14 text-center">
      <div className="mb-4 flex h-11 w-11 items-center justify-center rounded-full bg-accent-soft text-accent"><Icon className="h-5 w-5" /></div>
      <h3 className="text-base font-semibold text-ink">{title}</h3>
      {children && <p className="mt-1.5 max-w-md text-sm text-ink-2">{children}</p>}
      {action && <div className="mt-5">{action}</div>}
    </div>
  );
}

/* ---------- tooltip (CSS only, keyboard accessible) ---------- */
export function Tip({ text, children, side = "bottom", block = false }: { text: string; children: React.ReactNode; side?: "top" | "bottom" | "right"; block?: boolean }) {
  const pos = side === "top" ? "bottom-full mb-1.5 left-1/2 -translate-x-1/2" : side === "right" ? "left-full ml-2 top-1/2 -translate-y-1/2" : "top-full mt-1.5 left-1/2 -translate-x-1/2";
  return (
    <span className={cn("group/tip relative", block ? "flex w-full" : "inline-flex")}>
      {children}
      <span role="tooltip" className={cn("pointer-events-none absolute z-50 whitespace-nowrap rounded-md bg-ink px-2 py-1 text-[11px] font-medium text-white opacity-0 shadow-pop transition-opacity duration-150 group-hover/tip:opacity-100 group-focus-within/tip:opacity-100", pos)}>{text}</span>
    </span>
  );
}

/* ---------- dialog ---------- */
export function Dialog({ open, onClose, title, children, wide = false }: { open: boolean; onClose: () => void; title: string; children: React.ReactNode; wide?: boolean }) {
  const ref = React.useRef<HTMLDivElement>(null);
  React.useEffect(() => {
    if (!open) return;
    const prev = document.activeElement as HTMLElement | null;
    ref.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
      if (e.key === "Tab" && ref.current) {   // keep focus inside the dialog
        const f = ref.current.querySelectorAll<HTMLElement>("button,[href],input,textarea,select,[tabindex]:not([tabindex='-1'])");
        if (!f.length) return;
        const first = f[0], last = f[f.length - 1];
        if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
        else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
      }
    };
    document.addEventListener("keydown", onKey);
    const overflow = document.body.style.overflow; document.body.style.overflow = "hidden";
    return () => { document.removeEventListener("keydown", onKey); document.body.style.overflow = overflow; prev?.focus(); };
  }, [open, onClose]);
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-[60] flex items-center justify-center p-4">
      <div className="absolute inset-0 animate-fade-in bg-ink/40 backdrop-blur-[2px]" onClick={onClose} aria-hidden />
      <div ref={ref} role="dialog" aria-modal="true" aria-label={title} tabIndex={-1}
        className={cn("relative z-10 max-h-[90vh] w-full animate-fade-in overflow-auto rounded-2xl border border-line bg-surface p-5 shadow-pop focus:outline-none", wide ? "max-w-4xl" : "max-w-md")}>
        <div className="mb-3 flex items-center justify-between gap-3">
          <h2 className="text-base font-semibold text-ink">{title}</h2>
          <button onClick={onClose} aria-label="Close" className="rounded-md p-1 text-ink-3 hover:bg-subtle hover:text-ink"><X className="h-4 w-4" /></button>
        </div>
        {children}
      </div>
    </div>
  );
}

/** Confirmation dialog used instead of window.confirm. */
export function ConfirmDialog({ open, title, message, confirmLabel, onConfirm, onCancel }: { open: boolean; title: string; message: string; confirmLabel: string; onConfirm: () => void; onCancel: () => void }) {
  return (
    <Dialog open={open} onClose={onCancel} title={title}>
      <p className="text-sm text-ink-2">{message}</p>
      <div className="mt-5 flex justify-end gap-2">
        <button className={btnSecondary} onClick={onCancel}>Keep editing</button>
        <button className={btnDanger} onClick={onConfirm}>{confirmLabel}</button>
      </div>
    </Dialog>
  );
}

/* ---------- tabs ---------- */
export function Tabs<T extends string>({ tabs, value, onChange, idPrefix = "tab", hideIcons = false }: { hideIcons?: boolean; tabs: { id: T; label: string; badge?: React.ReactNode; icon?: React.ComponentType<{ className?: string }> }[]; value: T; onChange: (t: T) => void; idPrefix?: string }) {
  const onKey = (e: React.KeyboardEvent) => {
    const i = tabs.findIndex((t) => t.id === value);
    if (e.key === "ArrowRight") { e.preventDefault(); onChange(tabs[(i + 1) % tabs.length].id); }
    if (e.key === "ArrowLeft") { e.preventDefault(); onChange(tabs[(i - 1 + tabs.length) % tabs.length].id); }
  };
  return (
    <div role="tablist" onKeyDown={onKey} className="flex gap-1 rounded-lg bg-subtle p-1">
      {tabs.map((t) => {
        const on = t.id === value; const Icon = t.icon;
        return (
          <button key={t.id} role="tab" id={`${idPrefix}-${t.id}`} aria-selected={on} aria-controls={`${idPrefix}-panel-${t.id}`} tabIndex={on ? 0 : -1} onClick={() => onChange(t.id)}
            className={cn("flex flex-1 items-center justify-center gap-1 rounded-md px-1.5 py-1.5 text-xs font-medium transition-colors", on ? "bg-surface text-ink shadow-card" : "text-ink-2 hover:text-ink")}>
            {Icon && !hideIcons && <Icon className="h-3.5 w-3.5" />}{t.label}{t.badge}
          </button>
        );
      })}
    </div>
  );
}
