"use client";

import React, { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { ArrowRight, Loader2 } from "lucide-react";
import { AuthLayout, FormError } from "@/components/auth/AuthLayout";
import { useAuth } from "@/components/auth/AuthProvider";
import { btnPrimary } from "@/components/blog/ui";
import { AuthError, authApi, scrubHash, tokenFromHash } from "@/lib/session";

/** Private access link: /access#t=<token>. The token stays in the URL fragment (never sent to a server or logged) and is only
 *  spent when the person presses Continue, so e-mail scanners and link previews that merely open the page cannot use it up. */
export default function AccessPage() {
  const router = useRouter();
  const { signedIn } = useAuth();
  const [token, setToken] = useState("");
  const [who, setWho] = useState<{ name: string; email: string; returning: boolean } | null>(null);
  const [state, setState] = useState<"checking" | "ready" | "invalid">("checking");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  useEffect(() => {
    const t = tokenFromHash();
    if (!t) { setState("invalid"); return; }
    setToken(t); scrubHash();
    authApi.previewLink(t).then((p) => {
      if (p.purpose !== "LINK_INVITE" && p.purpose !== "ACCESS") { setState("invalid"); return; }
      setWho({ name: p.display_name || p.email.split("@")[0], email: p.email, returning: p.purpose === "ACCESS" }); setState("ready");
    }).catch((e) => { setError(e); setState("invalid"); });
  }, []);

  async function enter() {
    setBusy(true); setError(null);
    try { signedIn(await authApi.redeemAccess(token)); router.replace("/"); }
    catch (e) { setError(e); setState("invalid"); setBusy(false); }
  }

  if (state === "checking") return <AuthLayout title="One moment…"><div className="flex justify-center py-2"><Loader2 className="h-5 w-5 animate-spin text-ink-3" /></div></AuthLayout>;
  if (state === "invalid") {
    const e = error as AuthError | null;
    return <AuthLayout title="This link has already been used or has expired" subtitle={e && e.status === 429 ? e.message : "Private links work once. Ask your Evolutyz contact for a fresh one and you’ll be in within seconds."}>
      <a href="/login" className="text-sm font-medium text-accent hover:underline">Administrator sign-in</a></AuthLayout>;
  }
  return (
    <AuthLayout title={`${who?.returning ? "Welcome back" : "Welcome"}, ${who?.name}`}
      subtitle="Evolutyz AI Studio writes marketing content from the Evolutyz Brain. You’ve been invited to try it."
      footer={<>Signing in as {who?.email}. Your access is personal to you.</>}>
      <FormError error={error} />
      <button onClick={enter} disabled={busy} className={`${btnPrimary} w-full !py-2.5`}>
        {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <>Continue to the workspace<ArrowRight className="h-4 w-4" /></>}
      </button>
    </AuthLayout>
  );
}
