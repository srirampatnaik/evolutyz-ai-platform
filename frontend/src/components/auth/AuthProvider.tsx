"use client";

import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { usePathname, useRouter } from "next/navigation";
import { AuthError, SessionUser, authApi, setSessionUser } from "@/lib/session";

export const PUBLIC_PATHS = ["/login", "/invite", "/reset", "/access"];
type Status = "loading" | "authed" | "anon";
interface Ctx { status: Status; user: SessionUser | null; signedIn: (u: SessionUser) => void; signOut: () => Promise<void>; refresh: () => Promise<void> }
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
  const refresh = useCallback(async () => {
    if (process.env.NEXT_PUBLIC_AUTH_MODE !== "session") return;
    try { apply(await authApi.me()); }
    catch (e) { if (e instanceof AuthError && e.status === 401) apply(null); else if (e instanceof AuthError && e.status === 0) setStatus((s) => (s === "loading" ? "anon" : s)); else apply(null); }
  }, [apply]);

  useEffect(() => { void refresh(); }, [refresh]);
  useEffect(() => {
    if (process.env.NEXT_PUBLIC_AUTH_MODE !== "session") return;
    const ended = () => apply(null);
    window.addEventListener("evolutyz-session-expired", ended);
    return () => window.removeEventListener("evolutyz-session-expired", ended);
  }, [apply]);
  useEffect(() => {
    if (process.env.NEXT_PUBLIC_AUTH_MODE !== "session" || status === "loading") return;
    const isPublic = PUBLIC_PATHS.includes(pathname);
    if (status === "anon" && !isPublic) router.replace("/login");
    if (status === "authed" && pathname === "/login") router.replace("/");
  }, [status, pathname, router]);

  const signOut = useCallback(async () => { try { await authApi.logout(); } catch { /* the cookie is cleared server-side when possible */ } apply(null); router.replace("/login"); }, [apply, router]);
  const value = useMemo<Ctx>(() => ({ status, user, signedIn: apply, signOut, refresh }), [status, user, apply, signOut, refresh]);
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}
