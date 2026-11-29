"use client";

import { createContext, useContext, useEffect } from "react";

interface Shell { crumbTitle: string | null; setCrumbTitle: (t: string | null) => void; focus: boolean; setFocus: (f: boolean) => void }
export const ShellContext = createContext<Shell>({ crumbTitle: null, setCrumbTitle: () => {}, focus: false, setFocus: () => {} });

/** A page calls this to name its last breadcrumb (e.g. the draft title). */
export function useCrumbTitle(title: string | null | undefined) {
  const { setCrumbTitle } = useContext(ShellContext);
  useEffect(() => { setCrumbTitle(title ?? null); return () => setCrumbTitle(null); }, [title, setCrumbTitle]);
}

/** Distraction-free reading: the shell hides the sidebar and header while true. */
export function useFocusMode(active: boolean) {
  const { setFocus } = useContext(ShellContext);
  useEffect(() => { setFocus(active); return () => setFocus(false); }, [active, setFocus]);
}
