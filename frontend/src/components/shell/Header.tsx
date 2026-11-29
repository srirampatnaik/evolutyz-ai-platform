"use client";

import React, { useContext } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { ChevronRight, Menu, PanelLeftClose, PanelLeftOpen } from "lucide-react";
import { DevPanel } from "@/components/shell/DevPanel";
import { UserMenu } from "@/components/shell/UserMenu";
import { ShareDialog } from "@/components/shell/ShareDialog";
import { useAuth } from "@/components/auth/AuthProvider";
import { isOwner } from "@/lib/session";
import { Share2 } from "lucide-react";
import { createPortal } from "react-dom";
import { cn } from "@/lib/utils";
import { ShellContext } from "@/components/shell/ShellContext";

const LABELS: Record<string, string> = { blog: "Blog Writer", library: "My content", brain: "Company Brain", admin: "Workspace settings", agents: "AI agents" };

export function Header({ onMenu, collapsed, onToggle }: { onMenu: () => void; collapsed: boolean; onToggle: () => void }) {
  const pathname = usePathname();
  const { crumbTitle } = useContext(ShellContext);
  const { user } = useAuth();
  const [sharing, setSharing] = React.useState(false);
  const parts = pathname.split("/").filter(Boolean);
  const crumbs: { label: string; href?: string }[] = [];
  if (parts.length === 0) crumbs.push({ label: "Home" });
  else if (parts[0] === "blog" && parts[1] === "job") { crumbs.push({ label: "Blog Writer", href: "/blog" }, { label: "Generating" }); }
  else if (parts[0] === "blog" && parts.length > 1) { crumbs.push({ label: "Blog Writer", href: "/blog" }, { label: crumbTitle || "Writing studio" }); }
  else crumbs.push({ label: LABELS[parts[0]] || parts[0].replace(/-/g, " ") });
  return (
    <header className="sticky top-[var(--banner-h,0px)] z-30 flex h-14 items-center justify-between gap-3 border-b border-line bg-canvas/85 px-3 backdrop-blur md:px-6">
      <div className="flex min-w-0 items-center gap-2">
        <button onClick={onMenu} aria-label="Open navigation" className="rounded-lg p-2 text-ink-2 hover:bg-subtle md:hidden"><Menu className="h-5 w-5" /></button>
        <button onClick={onToggle} aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"} className="hidden rounded-lg p-2 text-ink-2 hover:bg-subtle md:block">{collapsed ? <PanelLeftOpen className="h-5 w-5" /> : <PanelLeftClose className="h-5 w-5" />}</button>
        <nav aria-label="Breadcrumb" className="min-w-0">
          <ol className="flex min-w-0 items-center gap-1.5 text-sm">
            {crumbs.map((c, i) => (
              <li key={i} className={cn("min-w-0 items-center gap-1.5", i < crumbs.length - 1 ? "hidden sm:flex" : "flex")}>
                {i > 0 && <ChevronRight className="hidden h-3.5 w-3.5 shrink-0 text-ink-3 sm:block" aria-hidden />}
                {c.href ? <Link href={c.href} className="shrink-0 text-ink-3 hover:text-ink">{c.label}</Link>
                  : <span aria-current="page" className="truncate font-medium text-ink">{c.label}</span>}
              </li>
            ))}
          </ol>
        </nav>
      </div>
      <div className="flex shrink-0 items-center gap-1.5">
        {process.env.NEXT_PUBLIC_AUTH_MODE === "session" && isOwner(user) && <button onClick={() => setSharing(true)} className="inline-flex h-9 items-center gap-1.5 rounded-lg border border-line-strong bg-surface px-3 text-sm font-medium text-ink transition-colors hover:bg-subtle"><Share2 className="h-3.5 w-3.5" />Share</button>}
        {process.env.NEXT_PUBLIC_AUTH_MODE === "session" ? <UserMenu /> : <DevPanel />}
      </div>
      {sharing && createPortal(<ShareDialog onClose={() => setSharing(false)} />, document.body)}   {/* portal: the header's backdrop blur would otherwise trap a fixed overlay inside the header bar */}
    </header>
  );
}
