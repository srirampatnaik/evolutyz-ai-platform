"use client";

import React, { useEffect, useState } from "react";
import { Loader2 } from "lucide-react";
import { AuthLayout, Field, FormError } from "@/components/auth/AuthLayout";
import { btnPrimary, input } from "@/components/blog/ui";
import { AuthError, authApi, scrubHash, tokenFromHash } from "@/lib/session";

/** Administrator-issued password-reset link: /reset#t=<token>. Signs the user out everywhere on success. */
export default function ResetPage() {
  const [token, setToken] = useState("");
  const [email, setEmail] = useState("");
  const [state, setState] = useState<"checking" | "ready" | "invalid" | "done">("checking");
  const [pw, setPw] = useState("");
  const [pw2, setPw2] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  useEffect(() => {
    const t = tokenFromHash();
    if (!t) { setState("invalid"); return; }
    setToken(t); scrubHash();
    authApi.previewLink(t, "RESET").then((p) => { setEmail(p.email); setState("ready"); }).catch((e) => { setError(e); setState("invalid"); });
  }, []);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (pw !== pw2) return;
    setBusy(true); setError(null);
    try { await authApi.resetPassword(token, pw); setState("done"); }
    catch (err) { setError(err); }
    finally { setBusy(false); }
  }

  if (state === "checking") return <AuthLayout title="Checking your link…"><div className="flex justify-center py-4"><Loader2 className="h-5 w-5 animate-spin text-ink-3" /></div></AuthLayout>;
  if (state === "invalid") {
    const e = error as AuthError | null;
    return <AuthLayout title="This link can’t be used" subtitle={e && e.status === 429 ? e.message : "The link is invalid, has expired or was already used. Ask your administrator for a new one."}
      ><a href="/login" className="text-sm font-medium text-accent hover:underline">Go to sign in</a></AuthLayout>;
  }
  if (state === "done") return <AuthLayout title="Password updated" subtitle="You were signed out on all devices. Sign in with your new password."><a href="/login" className={`${btnPrimary} w-full`}>Go to sign in</a></AuthLayout>;
  return (
    <AuthLayout title="Choose a new password" subtitle={<>For <strong className="font-semibold text-ink">{email}</strong>.</>}>
      <form onSubmit={submit} noValidate>
        <FormError error={error} />
        <Field label="New password" htmlFor="pw" hint="At least 12 characters."><input id="pw" className={input} type="password" autoComplete="new-password" required value={pw} onChange={(e) => setPw(e.target.value)} /></Field>
        <Field label="Confirm new password" htmlFor="pw2"><input id="pw2" className={input} type="password" autoComplete="new-password" required value={pw2} onChange={(e) => setPw2(e.target.value)} />
          {pw2.length > 0 && pw !== pw2 && <p role="alert" className="mt-1 text-[11px] text-danger">The passwords do not match.</p>}</Field>
        <button type="submit" disabled={busy || pw.length < 12 || pw !== pw2} className={`${btnPrimary} mt-2 w-full`}>{busy && <Loader2 className="h-4 w-4 animate-spin" />}Update password</button>
      </form>
    </AuthLayout>
  );
}
