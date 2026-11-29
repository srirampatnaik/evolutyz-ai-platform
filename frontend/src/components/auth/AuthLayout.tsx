import React from "react";
import { Wordmark } from "@/components/shell/Wordmark";
import { AuthError } from "@/lib/session";
import { XCircle } from "lucide-react";

/** Centered card used by the sign-in, invitation and password-reset screens. */
export function AuthLayout({ title, subtitle, children, footer }: { title: string; subtitle?: React.ReactNode; children: React.ReactNode; footer?: React.ReactNode }) {
  return (
    <div className="flex min-h-[calc(100vh-var(--banner-h,0px))] items-center justify-center px-4 py-10">
      <div className="w-full max-w-[420px]">
        <div className="mb-7 flex justify-center"><Wordmark /></div>
        <div className="rounded-2xl border border-line bg-surface p-7 shadow-pop">
          <h1 className="text-xl font-semibold tracking-tight text-ink">{title}</h1>
          {subtitle && <p className="mt-1.5 text-sm text-ink-2">{subtitle}</p>}
          <div className="mt-6">{children}</div>
        </div>
        {footer && <div className="mt-5 text-center text-xs text-ink-3">{footer}</div>}
      </div>
    </div>
  );
}

export function FormError({ error }: { error: unknown }) {
  if (!error) return null;
  const e = error as AuthError;
  const retry = e.details?.retry_after_seconds;
  return (
    <div role="alert" className="mb-4 flex items-start gap-2.5 rounded-lg border border-danger/25 bg-danger-soft p-3 text-sm text-danger">
      <XCircle className="mt-0.5 h-4 w-4 shrink-0" />
      <p className="min-w-0 font-medium">{e.message || "Something went wrong."}{e.status === 429 && typeof retry === "number" ? ` Try again in about ${Math.max(1, Math.ceil(retry / 60))} minute(s).` : ""}</p>
    </div>
  );
}

export function Field({ label, hint, children, htmlFor }: { label: string; hint?: string; children: React.ReactNode; htmlFor: string }) {
  return (
    <div className="mb-4">
      <label htmlFor={htmlFor} className="mb-1.5 block text-xs font-medium text-ink-2">{label}</label>
      {children}
      {hint && <p className="mt-1 text-[11px] text-ink-3">{hint}</p>}
    </div>
  );
}
