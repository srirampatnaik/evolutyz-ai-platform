"use client";

import React, { useEffect, useState } from "react";
import { usePathname } from "next/navigation";
import { Header } from "@/components/shell/Header";
import { Sidebar } from "@/components/shell/Sidebar";
import { ShellContext } from "@/components/shell/ShellContext";
import { ToastProvider } from "@/components/shell/Toast";
import { FeedbackProvider } from "@/components/shell/Feedback";
import { EarlyAccessBanner } from "@/components/shell/EarlyAccessBanner";
import { PUBLIC_PATHS, useAuth } from "@/components/auth/AuthProvider";
import { Spinner } from "@/components/blog/ui";

// Early Access notice: a build-time switch (hosted image sets it) so it is visible on the sign-in screens too.
const EARLY_ACCESS = process.env.NEXT_PUBLIC_EARLY_ACCESS === "1";

const KEY = "evolutyz.sidebarCollapsed";

export function AppShell({ children, demoLabel }: { children: React.ReactNode; demoLabel?: string }) {
  const pathname = usePathname();
  const { status } = useAuth();
  const [collapsed, setCollapsed] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [crumbTitle, setCrumbTitle] = useState<string | null>(null);
  const [focus, setFocus] = useState(false);
  useEffect(() => { try { setCollapsed(window.localStorage.getItem(KEY) === "1"); } catch { /* ignore */ } }, []);
  useEffect(() => { setMobileOpen(false); }, [pathname]);
  const toggle = () => { const next = !collapsed; setCollapsed(next); try { window.localStorage.setItem(KEY, next ? "1" : "0"); } catch { /* ignore */ } };
  const isPublic = PUBLIC_PATHS.includes(pathname);
  if (process.env.NEXT_PUBLIC_AUTH_MODE === "session" && (isPublic || status !== "authed")) {
    // Signed-out visitors only ever see the public screens; everything else waits for the session check.
    return (
      <ToastProvider>
        {EARLY_ACCESS && <EarlyAccessBanner />}
        <main id="main">{isPublic ? children : <div className="flex min-h-screen items-center justify-center"><Spinner label="Checking your session" /></div>}</main>
      </ToastProvider>
    );
  }
  return (
    <ShellContext.Provider value={{ crumbTitle, setCrumbTitle, focus, setFocus }}>
      <ToastProvider>
      <FeedbackProvider>
      <a href="#main" className="sr-only focus:not-sr-only focus:fixed focus:left-3 focus:top-3 focus:z-[80] focus:rounded-lg focus:bg-surface focus:px-3 focus:py-2 focus:text-sm focus:shadow-pop">Skip to content</a>
      {EARLY_ACCESS && <EarlyAccessBanner />}
      <div className="flex min-h-[calc(100vh-var(--banner-h,0px))]">
        <div className={focus ? "hidden" : "contents"}><Sidebar collapsed={collapsed} onToggle={toggle} mobileOpen={mobileOpen} onClose={() => setMobileOpen(false)} /></div>
        <div className="flex min-w-0 flex-1 flex-col overflow-x-clip">
          {demoLabel && <div role="status" className="bg-fuchsia-800 px-4 py-1.5 text-center text-xs font-semibold text-white">{demoLabel}</div>}
          {!focus && <Header onMenu={() => setMobileOpen(true)} collapsed={collapsed} onToggle={toggle} />}
          <main id="main" className="min-w-0 flex-1">{children}</main>
        </div>
      </div>
      </FeedbackProvider>
      </ToastProvider>
    </ShellContext.Provider>
  );
}
