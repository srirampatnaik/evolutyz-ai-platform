"use client";

import React, { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { ChevronDown, LogOut, MessageSquareText, Settings2 } from "lucide-react";
import { useFeedback } from "@/components/shell/Feedback";
import { useAuth } from "@/components/auth/AuthProvider";

const LABEL: Record<string, string> = { admin: "Administrator", content_editor: "Editor", content_reviewer: "Reviewer", knowledge_editor: "Knowledge editor", knowledge_reviewer: "Knowledge reviewer", brand_editor: "Brand editor", brand_reviewer: "Brand reviewer" };

export function UserMenu() {
  const { user, signOut } = useAuth();
  const openFeedback = useFeedback();
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const away = (e: MouseEvent) => { if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false); };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", away); document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("mousedown", away); document.removeEventListener("keydown", esc); };
  }, [open]);
  if (!user) return null;
  const initials = (user.display_name || user.email).split(/\s+/).map((p) => p[0]).slice(0, 2).join("").toUpperCase();
  return (
    <div className="relative" ref={ref}>
      <button onClick={() => setOpen((o) => !o)} aria-expanded={open} aria-haspopup="menu" aria-label="Account menu"
        className="inline-flex h-9 items-center gap-2 rounded-lg px-1.5 text-sm text-ink-2 hover:bg-subtle">
        <span aria-hidden className="flex h-7 w-7 items-center justify-center rounded-full bg-accent-soft text-[11px] font-semibold text-accent-ink">{initials}</span>
        <span className="hidden max-w-[10rem] truncate font-medium text-ink sm:inline">{user.display_name}</span>
        <ChevronDown className="h-3.5 w-3.5 text-ink-3" aria-hidden />
      </button>
      {open && (
        <div role="menu" className="absolute right-0 top-full z-50 mt-2 w-64 animate-fade-in rounded-xl border border-line bg-surface p-2 shadow-pop">
          <div className="px-3 py-2">
            <p className="truncate text-sm font-semibold text-ink">{user.display_name}</p>
            <p className="truncate text-xs text-ink-3">{user.email}</p>
            <p className="mt-1.5 text-[11px] text-ink-3">{user.roles.map((r) => LABEL[r] || r).join(" · ") || "No role"}</p>
          </div>
          {user.roles.includes("admin") && <Link role="menuitem" href="/admin" onClick={() => setOpen(false)} className="flex w-full items-center gap-2 rounded-lg px-3 py-2 text-sm text-ink-2 hover:bg-subtle hover:text-ink"><Settings2 className="h-4 w-4" />Manage access</Link>}
          <button role="menuitem" onClick={() => { setOpen(false); openFeedback(); }} className="flex w-full items-center gap-2 rounded-lg px-3 py-2 text-sm text-ink-2 hover:bg-subtle hover:text-ink"><MessageSquareText className="h-4 w-4" />Share feedback</button>
          <button role="menuitem" onClick={() => { setOpen(false); void signOut(); }} className="flex w-full items-center gap-2 rounded-lg px-3 py-2 text-sm text-ink-2 hover:bg-subtle hover:text-ink"><LogOut className="h-4 w-4" />Sign out</button>
        </div>
      )}
    </div>
  );
}
