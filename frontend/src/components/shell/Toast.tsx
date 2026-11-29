"use client";

import React, { createContext, useCallback, useContext, useRef, useState } from "react";
import { AlertTriangle, CheckCircle2, Info, X } from "lucide-react";
import { cn } from "@/lib/utils";

type Tone = "ok" | "warn" | "info";
interface Toast { id: number; tone: Tone; text: string }
const ToastCtx = createContext<(text: string, tone?: Tone) => void>(() => {});
export const useToast = () => useContext(ToastCtx);

/** Small, polite notifications (aria-live). Auto-dismiss; never used for anything the user must act on. */
export function ToastProvider({ children }: { children: React.ReactNode }) {
  const [items, setItems] = useState<Toast[]>([]);
  const n = useRef(0);
  const dismiss = useCallback((id: number) => setItems((l) => l.filter((t) => t.id !== id)), []);
  const push = useCallback((text: string, tone: Tone = "info") => {
    const id = ++n.current;
    setItems((l) => [...l.slice(-3), { id, tone, text }]);
    setTimeout(() => dismiss(id), 5000);
  }, [dismiss]);
  return (
    <ToastCtx.Provider value={push}>
      {children}
      <div aria-live="polite" className="pointer-events-none fixed bottom-20 right-4 z-[70] flex w-[min(22rem,calc(100vw-2rem))] flex-col gap-2 lg:bottom-6">
        {items.map((t) => {
          const Icon = t.tone === "ok" ? CheckCircle2 : t.tone === "warn" ? AlertTriangle : Info;
          return (
            <div key={t.id} className="pointer-events-auto flex animate-fade-in items-start gap-2.5 rounded-xl border border-line bg-surface p-3 text-sm text-ink shadow-pop">
              <Icon className={cn("mt-0.5 h-4 w-4 shrink-0", t.tone === "ok" ? "text-ok" : t.tone === "warn" ? "text-warn" : "text-ink-3")} />
              <span className="min-w-0 flex-1">{t.text}</span>
              <button onClick={() => dismiss(t.id)} aria-label="Dismiss" className="rounded p-0.5 text-ink-3 hover:bg-subtle"><X className="h-3.5 w-3.5" /></button>
            </div>);
        })}
      </div>
    </ToastCtx.Provider>
  );
}
