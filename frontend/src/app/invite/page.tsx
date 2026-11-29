"use client";

import React, { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { Loader2 } from "lucide-react";
import { AuthLayout, Field, FormError } from "@/components/auth/AuthLayout";
import { useAuth } from "@/components/auth/AuthProvider";
import { btnPrimary, input } from "@/components/blog/ui";
import { AuthError, authApi, scrubHash, tokenFromHash } from "@/lib/session";

/** One-time invitation link: /invite#t=<token>. The token lives in the URL fragment (never sent to a server or logged),
 *  is moved into memory, and the fragment is removed from the address bar. Roles are fixed by the administrator. */
export default function InvitePage() {
  const router = useRouter();
  const { signedIn } = useAuth();
  const [token, setToken] = useState("");
  const [info, setInfo] = useState<{ email: string; display_name: string | null } | null>(null);
  const [state, setState] = useState<"checking" | "ready" | "invalid">("checking");
  const [name, setName] = useState("");
  const [pw, setPw] = useState("");
  const [pw2, setPw2] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  useEffect(() => {
    const t = tokenFromHash();
    if (!t) { setState("invalid"); return; }
    setToken(t); scrubHash();
    authApi.previewLink(t, "INVITE").then((p) => { setInfo(p); setName(p.display_name || ""); setState("ready"); }).catch((e) => { setError(e); setState("invalid"); });
  }, []);

  const mismatch = pw2.length > 0 && pw !== pw2;
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (pw !== pw2) return;
    setBusy(true); setError(null);
    try { signedIn(await authApi.acceptInvite(token, pw, name.trim() || undefined)); router.replace("/"); }
    catch (err) { setError(err); }
    finally { setBusy(false); }
  }

  if (state === "checking") return <AuthLayout title="Checking your invitation…"><div className="flex justify-center py-4"><Loader2 className="h-5 w-5 animate-spin text-ink-3" /></div></AuthLayout>;
  if (state === "invalid") {
    const e = error as AuthError | null;
    return <AuthLayout title="This invitation can’t be used" subtitle={e && e.status === 429 ? e.message : "The link is invalid, has expired or was already used. Ask your administrator to send a new one."}
      ><a href="/login" className="text-sm font-medium text-accent hover:underline">Go to sign in</a></AuthLayout>;
  }
  return (
    <AuthLayout title="Create your account" subtitle={<>You’ve been invited as <strong className="font-semibold text-ink">{info?.email}</strong>. Choose a password to finish.</>}
      footer="Your access level was set by the administrator who invited you.">
      <form onSubmit={submit} noValidate>
        <FormError error={error} />
        <Field label="Your name" htmlFor="name"><input id="name" className={input} autoComplete="name" value={name} onChange={(e) => setName(e.target.value)} /></Field>
        <Field label="Password" htmlFor="pw" hint="At least 12 characters. A short phrase of several words works well."><input id="pw" className={input} type="password" autoComplete="new-password" required value={pw} onChange={(e) => setPw(e.target.value)} /></Field>
        <Field label="Confirm password" htmlFor="pw2"><input id="pw2" className={input} type="password" autoComplete="new-password" required value={pw2} onChange={(e) => setPw2(e.target.value)} aria-invalid={mismatch} />
          {mismatch && <p role="alert" className="mt-1 text-[11px] text-danger">The passwords do not match.</p>}</Field>
        <button type="submit" disabled={busy || pw.length < 12 || pw !== pw2} className={`${btnPrimary} mt-2 w-full`}>{busy && <Loader2 className="h-4 w-4 animate-spin" />}Create account and sign in</button>
      </form>
    </AuthLayout>
  );
}
