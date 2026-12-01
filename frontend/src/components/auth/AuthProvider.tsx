"use client";

import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { usePathname, useRouter } from "next/navigation";
import { AuthError, SessionUser, authApi, setSessionUser } from "@/lib/session";

export const PUBLIC_PATHS = ["/login", "/invite", "/reset", "/access"];
type Status = "loading" | "authed" | "anon";
interface Ctx { status: Status; user: SessionUser | null; signedIn: (u: SessionUser) => void; signOut: () => Promise<void>; refresh: () => Promise<unknown> }
const AuthContext = createContext<Ctx>({ status: "authed", user: null, signedIn: () => {}, signOut: async () => {}, refresh: async () => {} });
export const useAuth = () => useContext(AuthContext);

/** Session mode: loads /auth/me once, redirects anonymous visitors to /login, reacts to a session that ends mid-use.
 *  Dev mode (local development): a no-op that reports "authed" so the development identity workflow is unchanged. */
export function AuthProvider({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const pathname = usePathname();
  const [status, setStatus] = useState<Status>(process.env.NEXT_PUBLIC_AUTH_MODE === "session" ? "loading" : "authed");
  const [user, setUser] = useState<SessionUser | null>(null);

  const apply = useCallback((u: SessionUser | null) => { setSessionUser(u); setUser(u); setStatus(u ? "authed" : "anon"); }, []);
  const refresh = useCallback(async (): Promise<SessionUser | null> => {
    if (process.env.NEXT_PUBLIC_AUTH_MODE !== "session") return null;
    for (let attempt = 0; ; attempt++) {
      try { const u = await authApi.me(); apply(u); return u; }
      catch (e) {
        // A waking or restarting server (network error / 5xx) is retried, so a visitor is not bounced to the sign-in screen.
        const status = e instanceof AuthError ? e.status : -1;
        if ((status === 0 || status >= 500) && attempt < 8) { await new Promise((r) => setTimeout(r, 2500)); continue; }
        if (status === 0) setStatus((s) => (s === "loading" ? "anon" : s)); else apply(null);
        return null;
      }
    }
  }, [apply]);

  useEffect(() => { void refresh(); }, [refresh]);
  useEffect(() => {
    if (process.env.NEXT_PUBLIC_AUTH_MODE !== "session") return;
    const ended = () => void refresh();      // signed out => the sign-in screen; in the public demo => carry on as a visitor
    window.addEventListener("evolutyz-session-expired", ended);
    return () => window.removeEventListener("evolutyz-session-expired", ended);
  }, [refresh]);
  useEffect(() => {
    if (process.env.NEXT_PUBLIC_AUTH_MODE !== "session" || status === "loading") return;
    const isPublic = PUBLIC_PATHS.includes(pathname);
    if (status === "anon" && !isPublic) router.replace("/login");
    if (status === "authed" && !user?.visitor && pathname === "/login") router.replace("/");   // a demo visitor may open the owner sign-in
  }, [status, user, pathname, router]);

  const signOut = useCallback(async () => { try { await authApi.logout(); } catch { /* the cookie is cleared server-side when possible */ } apply(null); router.replace((await refresh())?.visitor ? "/" : "/login"); }, [apply, refresh, router]);
  const value = useMemo<Ctx>(() => ({ status, user, signedIn: apply, signOut, refresh }), [status, user, apply, signOut, refresh]);
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}
