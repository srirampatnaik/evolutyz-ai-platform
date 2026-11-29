"use client";

import React, { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import { MessageSquareText, X } from "lucide-react";
import { Spinner, btnGhost, btnPrimary, input } from "@/components/blog/ui";
import { useToast } from "@/components/shell/Toast";
import { AuthError, authApi } from "@/lib/session";

export interface FeedbackTarget { context?: string; prompt?: string }
const FeedbackCtx = createContext<(t?: FeedbackTarget) => void>(() => {});
export const useFeedback = () => useContext(FeedbackCtx);
/** Hosted (session) builds only: the development build has no feedback inbox. */
export const FEEDBACK_ENABLED = process.env.NEXT_PUBLIC_AUTH_MODE === "session";

/** The whole feedback system: one small dialog that stores a short note (with the page and section it was about) for the administrators. */
export function FeedbackProvider({ children }: { children: React.ReactNode }) {
  const [target, setTarget] = useState<FeedbackTarget | null>(null);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const toast = useToast();
  const area = useRef<HTMLTextAreaElement>(null);
  const open = useCallback((t?: FeedbackTarget) => { setTarget(t || {}); setText(""); setError(null); }, []);
  useEffect(() => {
    if (!target) return;
    area.current?.focus();
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") setTarget(null); };
    document.addEventListener("keydown", esc); return () => document.removeEventListener("keydown", esc);
  }, [target]);

  async function send(e: React.FormEvent) {
    e.preventDefault();
    if (text.trim().length < 3) return;
    setBusy(true); setError(null);
    try { await authApi.feedback(text.trim(), target?.context, window.location.pathname); setTarget(null); toast("Thank you. The team will read this.", "ok"); }
    catch (err) { setError((err as AuthError).message); }
    finally { setBusy(false); }
  }
  return (
    <FeedbackCtx.Provider value={open}>
      {children}
      {target && (
        <div className="fixed inset-0 z-[90] flex items-end justify-center bg-ink/30 p-4 animate-fade-in sm:items-center" onMouseDown={(e) => { if (e.target === e.currentTarget) setTarget(null); }}>
          <form onSubmit={send} role="dialog" aria-modal="true" aria-labelledby="fb-h" className="w-full max-w-md rounded-2xl border border-line bg-surface p-5 shadow-pop">
            <div className="flex items-start justify-between gap-3">
              <div><h2 id="fb-h" className="flex items-center gap-2 text-base font-semibold text-ink"><MessageSquareText className="h-4 w-4 text-accent" />Share feedback</h2>
                {target.context && <p className="mt-0.5 text-xs text-ink-3">About: {target.context}</p>}</div>
              <button type="button" onClick={() => setTarget(null)} aria-label="Close" className="rounded p-1 text-ink-3 hover:bg-subtle"><X className="h-4 w-4" /></button>
            </div>
            <label htmlFor="fb-text" className="sr-only">Your feedback</label>
            <textarea id="fb-text" ref={area} rows={4} maxLength={2000} value={text} onChange={(e) => setText(e.target.value)} className={`${input} mt-3`}
              placeholder={target.prompt || "What is missing, incorrect or confusing? Even a few words helps."} />
            {error && <p role="alert" className="mt-2 text-xs text-danger">{error}</p>}
            <div className="mt-4 flex justify-end gap-2">
              <button type="button" onClick={() => setTarget(null)} className={btnGhost}>Cancel</button>
              <button disabled={busy || text.trim().length < 3} className={btnPrimary}>{busy ? <Spinner label="Sending" /> : "Send"}</button>
            </div>
          </form>
        </div>)}
    </FeedbackCtx.Provider>
  );
}
