"use client";

import { useEffect, useState } from "react";
import { Identity, Role, getIdentity } from "@/lib/blogApi";

export function useIdentity(): Identity {
  const [identity, setState] = useState<Identity>({ userId: "", roles: [] });
  useEffect(() => {
    const sync = () => setState(getIdentity());
    sync();
    window.addEventListener("evolutyz-identity", sync);
    return () => window.removeEventListener("evolutyz-identity", sync);
  }, []);
  return identity;
}

export function can(identity: Identity, role: Role): boolean { return identity.roles.includes(role); }
