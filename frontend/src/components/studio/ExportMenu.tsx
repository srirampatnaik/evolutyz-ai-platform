"use client";

import React, { useEffect, useRef, useState } from "react";
import { ChevronDown, Download, FileArchive, FileCode2, FileText } from "lucide-react";
import { Draft, blogApi, downloadBlob } from "@/lib/blogApi";
import { ErrorBox, btnSecondary, btnSm } from "@/components/blog/ui";

export function ExportMenu({ draft, disabled }: { draft: Draft; disabled?: boolean }) {
  const [open, setOpen] = useState(false); const [error, setError] = useState<unknown>(null); const [busy, setBusy] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const away = (e: MouseEvent) => { if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false); };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", away); document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("mousedown", away); document.removeEventListener("keydown", esc); };
  }, [open]);
  const go = async (format: "markdown" | "html" | "zip") => {
    setError(null); setBusy(true); setOpen(false);
    try { downloadBlob(await blogApi.fetchBlob(`/drafts/${draft.id}/export?format=${format}`), `blog-draft-${draft.id.slice(0, 8)}.${format === "html" ? "html" : format === "zip" ? "zip" : "md"}`); }
    catch (e) { setError(e); } finally { setBusy(false); }
  };
  return (
    <div className="relative" ref={ref}>
      <button className={`${btnSecondary} ${btnSm}`} onClick={() => setOpen((o) => !o)} aria-haspopup="menu" aria-expanded={open} disabled={disabled || busy}><Download className="h-3.5 w-3.5" />Export<ChevronDown className="h-3 w-3" /></button>
      {open && (
        <div role="menu" className="absolute right-0 z-40 mt-1.5 w-72 animate-fade-in rounded-xl border border-line bg-surface p-1 shadow-pop">
          <button role="menuitem" className="flex w-full items-start gap-2.5 rounded-lg px-2.5 py-2 text-left hover:bg-subtle" onClick={() => void go("zip")}><FileArchive className="mt-0.5 h-4 w-4 text-ink-3" /><span><span className="block text-sm text-ink">Markdown + images (.zip)</span><span className="block text-[11px] text-ink-3">article.md, article.html and an images/ folder. Works anywhere.</span></span></button>
          <button role="menuitem" className="flex w-full items-start gap-2.5 rounded-lg px-2.5 py-2 text-left hover:bg-subtle" onClick={() => void go("html")}><FileCode2 className="mt-0.5 h-4 w-4 text-ink-3" /><span><span className="block text-sm text-ink">HTML, self-contained</span><span className="block text-[11px] text-ink-3">One file with images embedded.</span></span></button>
          <button role="menuitem" className="flex w-full items-start gap-2.5 rounded-lg px-2.5 py-2 text-left hover:bg-subtle" onClick={() => void go("markdown")}><FileText className="mt-0.5 h-4 w-4 text-ink-3" /><span><span className="block text-sm text-ink">Markdown only (.md)</span><span className="block text-[11px] text-ink-3">References images/ files; use the .zip to get them.</span></span></button>
        </div>
      )}
      {!!error && <div className="absolute right-0 top-full z-40 mt-2 w-72"><ErrorBox error={error} /></div>}
    </div>
  );
}
