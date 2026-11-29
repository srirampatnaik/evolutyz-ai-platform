"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { BookOpen, Bot, Brain, LayoutGrid, MessageSquareText, PanelLeftClose, PanelLeftOpen, Plus, X } from "lucide-react";
import { FEEDBACK_ENABLED, useFeedback } from "@/components/shell/Feedback";
import { useAuth } from "@/components/auth/AuthProvider";
import { DraftSummary, blogApi } from "@/lib/blogApi";
import { relativeTime } from "@/lib/draftMeta";
import { useIdentity } from "@/components/blog/IdentityBar";
import { STATUS_META, Tip } from "@/components/blog/ui";
import { Wordmark } from "@/components/shell/Wordmark";
import { cn } from "@/lib/utils";

const NAV = [
  { name: "Home", href: "/", icon: LayoutGrid },
  { name: "AI agents", href: "/agents", icon: Bot },
  { name: "Company Brain", href: "/brain", icon: Brain },
  { name: "My content", href: "/library", icon: BookOpen },
];

function useRecent() {
  const identity = useIdentity();
  const pathname = usePathname();
  const [drafts, setDrafts] = useState<DraftSummary[] | null>(null);
  const load = useCallback(() => { blogApi.list(undefined, 5).then(setDrafts).catch(() => setDrafts([])); }, []);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { if (identity.userId) load(); }, [identity.userId, identity.roles.join(","), pathname, load]);
  useEffect(() => { window.addEventListener("evolutyz-drafts", load); return () => window.removeEventListener("evolutyz-drafts", load); }, [load]);
  return drafts;
}

export function Sidebar({ collapsed, onToggle, mobileOpen, onClose }: { collapsed: boolean; onToggle: () => void; mobileOpen: boolean; onClose: () => void }) {
  const pathname = usePathname();
  const identity = useIdentity();
  const { user: account } = useAuth();
  const shownName = account?.display_name || identity.userId;
  const recent = useRecent();
  const nav = NAV;                                  // administration lives in the account menu, not in the main navigation
  const openFeedback = useFeedback();
  const isActive = (href: string) => (href === "/" ? pathname === "/" : pathname === href || pathname.startsWith(`${href}/`));
  const slim = collapsed && !mobileOpen;
  const role = identity.roles.includes("admin") && !identity.roles.includes("content_editor") && !identity.roles.includes("content_reviewer") ? "Administrator" : identity.roles.includes("content_reviewer") && identity.roles.includes("content_editor") ? "Editor · Reviewer" : identity.roles.includes("content_reviewer") ? "Reviewer" : identity.roles.includes("content_editor") ? "Editor" : "No role";

  return (
    <>
      {mobileOpen && <div className="fixed inset-0 z-40 bg-ink/40 md:hidden" onClick={onClose} aria-hidden />}
      <aside aria-label="Primary" className={cn(
        "z-50 flex h-[calc(100vh-var(--banner-h,0px))] shrink-0 flex-col border-r border-line bg-surface transition-[width,transform] duration-200",
        "fixed bottom-0 left-0 top-[var(--banner-h,0px)] w-72 md:sticky md:top-[var(--banner-h,0px)] md:translate-x-0",
        mobileOpen ? "translate-x-0" : "-translate-x-full",
        slim ? "md:w-[68px]" : "md:w-64")}>
        <div className={cn("flex h-14 items-center", slim ? "justify-center px-0" : "justify-between px-4")}>
          <Link href="/" aria-label="Evolutyz AI Studio home" onClick={onClose}><Wordmark compact={slim} /></Link>
          {!slim && <button onClick={mobileOpen ? onClose : onToggle} aria-label={mobileOpen ? "Close navigation" : "Collapse sidebar"} className="rounded-lg p-1.5 text-ink-3 hover:bg-subtle hover:text-ink">{mobileOpen ? <X className="h-4 w-4" /> : <PanelLeftClose className="h-4 w-4" />}</button>}
        </div>

        <div className="px-3 pb-2 pt-1">
          <Tip text="Create new" side="right" block>
            <Link href="/blog" onClick={onClose} className={cn("flex w-full items-center rounded-lg bg-accent text-white shadow-card transition-colors hover:bg-accent-hover", slim ? "h-10 justify-center" : "gap-2 px-3 py-2 text-sm font-medium")}>
              <Plus className="h-4 w-4" />{!slim && "Create new"}
            </Link>
          </Tip>
        </div>

        <nav aria-label="Main" className="space-y-0.5 px-3 py-1">
          {nav.map((n) => {
            const on = isActive(n.href); const Icon = n.icon;
            const link = (
              <Link href={n.href} onClick={onClose} aria-current={on ? "page" : undefined} className={cn("flex items-center rounded-lg text-sm transition-colors", slim ? "h-10 w-full justify-center" : "gap-2.5 px-3 py-2", on ? "bg-accent-soft font-medium text-accent-ink" : "text-ink-2 hover:bg-subtle hover:text-ink")}>
                <Icon className={cn("h-4 w-4 shrink-0", on ? "text-accent" : "text-ink-3")} />{!slim && n.name}
              </Link>);
            return <div key={n.href}>{slim ? <Tip text={n.name} side="right" block>{link}</Tip> : link}</div>;
          })}
        </nav>

        {!slim && (
          <div className="mt-4 min-h-0 flex-1 overflow-y-auto scroll-thin px-3">
            <p className="px-3 pb-1.5 text-[11px] font-semibold uppercase tracking-[0.08em] text-ink-3">Recent work</p>
            {recent === null ? <div className="space-y-2 px-3">{[0, 1, 2].map((i) => <div key={i} className="h-8 animate-pulse rounded-md bg-subtle" />)}</div>
              : recent.length === 0 ? <p className="px-3 text-xs text-ink-3">Nothing yet. What you create appears here.</p>
              : <ul className="space-y-0.5">{recent.map((d) => {
                  const on = pathname === `/blog/${d.id}`;
                  return (
                    <li key={d.id}><Link href={`/blog/${d.id}`} onClick={onClose} className={cn("block rounded-lg px-3 py-1.5 transition-colors", on ? "bg-subtle" : "hover:bg-subtle")}>
                      <span className="flex items-center gap-2"><span className={cn("h-1.5 w-1.5 shrink-0 rounded-full", STATUS_META[d.status].dot)} aria-label={STATUS_META[d.status].label} />
                        <span className="truncate text-[13px] text-ink">{d.title}</span></span>
                      <span className="ml-3.5 block text-[11px] text-ink-3">{relativeTime(d.created_at)}</span>
                    </Link></li>);
                })}</ul>}
          </div>
        )}
        {slim && <div className="flex-1" />}

        {FEEDBACK_ENABLED && (slim
          ? <div className="px-3 pb-1"><Tip text="Share feedback" side="right" block><button onClick={() => openFeedback()} aria-label="Share feedback" className="flex h-10 w-full items-center justify-center rounded-lg text-ink-3 hover:bg-subtle hover:text-ink"><MessageSquareText className="h-4 w-4" /></button></Tip></div>
          : <div className="px-3 pb-2"><button onClick={() => openFeedback()} className="flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-sm text-ink-2 transition-colors hover:bg-subtle hover:text-ink"><MessageSquareText className="h-4 w-4 text-ink-3" />Feedback</button></div>)}
        <div className={cn("border-t border-line p-3", slim && "flex flex-col items-center gap-2")}>
          {slim && <Tip text="Expand sidebar" side="right" block><button onClick={onToggle} aria-label="Expand sidebar" className="flex h-10 w-10 items-center justify-center rounded-lg text-ink-3 hover:bg-subtle hover:text-ink"><PanelLeftOpen className="h-4 w-4" /></button></Tip>}
          <div className={cn("flex items-center gap-2.5", slim ? "justify-center" : "px-1")}>
            <div aria-hidden className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-subtle text-xs font-semibold uppercase text-ink-2">{shownName.slice(0, 1) || "?"}</div>
            {!slim && <div className="min-w-0 leading-tight"><div className="truncate text-[13px] font-medium text-ink">{shownName || "Signed out"}</div><div className="truncate text-[11px] text-ink-3">{role}</div></div>}
          </div>
        </div>
      </aside>
    </>
  );
}
