"use client";

import React, { useState } from "react";
import { Loader2 } from "lucide-react";
import { AuthLayout, Field, FormError } from "@/components/auth/AuthLayout";
import { useAuth } from "@/components/auth/AuthProvider";
import { btnPrimary, input } from "@/components/blog/ui";
import { authApi } from "@/lib/session";

export default function LoginPage() {
  const { signedIn } = useAuth();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true); setError(null);
    try { signedIn(await authApi.login(email.trim(), password)); }
    catch (err) { setError(err); setPassword(""); }
    finally { setBusy(false); }
  }

  if (process.env.NEXT_PUBLIC_AUTH_MODE !== "session") {
    return <AuthLayout title="Sign-in is not used in development" subtitle="This build uses the local development identity. Hosted builds use invitation-only accounts."><span /></AuthLayout>;
  }
  return (
    <AuthLayout title="Sign in" subtitle="Evolutyz AI Studio is available by private invitation."
      footer="Reviewing the Early Access? Open the private link you were sent. Lost it? Ask your Evolutyz contact for a new one.">
      <form onSubmit={submit} noValidate>
        <FormError error={error} />
        <Field label="Work e-mail" htmlFor="email"><input id="email" className={input} type="email" autoComplete="username" required autoFocus value={email} onChange={(e) => setEmail(e.target.value)} /></Field>
        <Field label="Password" htmlFor="password"><input id="password" className={input} type="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} /></Field>
        <button type="submit" disabled={busy || !email || !password} className={`${btnPrimary} mt-2 w-full`}>{busy && <Loader2 className="h-4 w-4 animate-spin" />}Sign in</button>
      </form>
    </AuthLayout>
  );
}
