"use client";

import React, { useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { AlertTriangle, BookMarked, Check, ChevronDown, ExternalLink, Info, Quote, ScrollText, ShieldAlert } from "lucide-react";
import { Draft } from "@/lib/blogApi";
import { ConstitutionDetail, brainApi } from "@/lib/brainApi";
import { Pill, Skeleton, eyebrow } from "@/components/blog/ui";
import { provenanceLabel, warningInfo } from "@/components/studio/labels";
import { cn } from "@/lib/utils";

interface Props { draft: Draft; activeLabel: string | null; onActive: (label: string | null) => void }

export function EvidencePanel({ draft, activeLabel, onActive }: Props) {
  const idToLabel = useMemo(() => new Map(draft.citations.map((c) => [c.chunk_id, c.label])), [draft.citations]);
  const usage = useMemo(() => {
    const m = new Map<string, number>();
    draft.claims.forEach((c) => c.evidence.forEach((e) => { const l = idToLabel.get(e); if (l) m.set(l, (m.get(l) || 0) + 1); }));
    return m;
  }, [draft.claims, idToLabel]);
  const refs = useRef<Record<string, HTMLLIElement | null>>({});
  useEffect(() => { if (activeLabel) refs.current[activeLabel]?.scrollIntoView({ block: "nearest", behavior: "smooth" }); }, [activeLabel]);

  const serious = draft.warnings.filter((w) => warningInfo(w).severity === "high").length;
  return (
    <div className="space-y-6">
      <section aria-label="Content checks">
        <h3 className="mb-2 text-sm font-semibold text-ink">Content checks</h3>
        {draft.warnings.length === 0 ? (
          <div className="flex items-start gap-2 rounded-lg bg-ok-soft p-3 text-xs text-ink"><Check className="mt-0.5 h-4 w-4 shrink-0 text-ok" /><span><strong className="font-medium">No warnings.</strong> Every claim the writer listed is tied to approved evidence, and no blocking brand rule was triggered.</span></div>
        ) : (
          <ul className="space-y-2">{draft.warnings.map((w, i) => {
            const m = warningInfo(w);
            const tone = m.severity === "high" ? "border-danger/25 bg-danger-soft" : m.severity === "medium" ? "border-warn/25 bg-warn-soft" : "border-line bg-subtle";
            const Icon = m.severity === "high" ? ShieldAlert : m.severity === "medium" ? AlertTriangle : Info;
            const color = m.severity === "high" ? "text-danger" : m.severity === "medium" ? "text-warn" : "text-ink-3";
            return <li key={i} className={cn("flex gap-2.5 rounded-lg border p-3 text-xs text-ink", tone)}><Icon className={cn("mt-0.5 h-4 w-4 shrink-0", color)} />
              <div><div className="font-medium">{m.title}</div>{m.detail && <div className="mt-0.5 italic text-ink-2">“{m.detail}”</div>}{m.help && <div className="mt-1 text-ink-2">{m.help}</div>}</div></li>;
          })}</ul>
        )}
        {serious > 0 && <p className="mt-2 text-[11px] text-ink-3">Serious checks must be acknowledged by the reviewer before approval.</p>}
      </section>

      <section aria-label="Grounded claims">
        <div className="mb-1 flex items-center gap-1.5"><Quote className="h-3.5 w-3.5 text-accent" /><h3 className="text-sm font-semibold text-ink">Grounded claims</h3></div>
        <p className="mb-2.5 text-xs text-ink-2">Statements the writer tied to company evidence. Select a source tag to see the passage behind it.</p>
        {draft.claims.length === 0 ? <p className="text-xs text-ink-3">The writer did not list any claims for this draft.</p> : (
          <ul className="space-y-2">{draft.claims.map((c, i) => {
            const labels = c.evidence.map((e) => idToLabel.get(e)).filter((l): l is string => !!l);
            return (
              <li key={i} className="rounded-lg border border-line bg-surface p-2.5 text-[13px] leading-snug text-ink">
                {c.text}
                <div className="mt-1.5 flex flex-wrap items-center gap-1">
                  {labels.length === 0 && <span className="text-[11px] text-ink-3">No source attached</span>}
                  {labels.map((l) => (
                    <button key={l} onClick={() => onActive(activeLabel === l ? null : l)} aria-pressed={activeLabel === l}
                      className={cn("rounded-md px-1.5 py-0.5 text-[11px] font-semibold transition-colors", activeLabel === l ? "bg-accent text-white" : "bg-accent-soft text-accent-ink hover:bg-accent/20")}>{l}</button>
                  ))}
                </div>
              </li>);
          })}</ul>
        )}
      </section>

      <section aria-label="Sources">
        <div className="mb-2 flex items-center gap-1.5"><BookMarked className="h-3.5 w-3.5 text-accent" /><h3 className="text-sm font-semibold text-ink">Sources from the Evolutyz Brain</h3></div>
        {draft.citations.length === 0 ? <p className="text-xs text-ink-3">No citations were attached.</p> : (
          <ol className="space-y-2">{draft.citations.map((c) => {
            const on = activeLabel === c.label; const n = usage.get(c.label) || 0;
            return (
              <li key={c.chunk_id} ref={(el) => { refs.current[c.label] = el; }} className={cn("rounded-lg border bg-surface text-xs transition-all", on ? "border-accent shadow-card ring-2 ring-accent/15" : "border-line")}>
                <button className="flex w-full items-start gap-2.5 p-2.5 text-left" aria-expanded={on} onClick={() => onActive(on ? null : c.label)}>
                  <span className="mt-px rounded-md bg-accent-soft px-1.5 py-0.5 text-[11px] font-semibold text-accent-ink">{c.label}</span>
                  <span className="min-w-0 flex-1">
                    <span className="block font-medium text-ink">{c.title}</span>
                    {c.display_title && c.display_title !== c.title && <span className="block text-ink-3">{c.display_title}</span>}
                    <span className="mt-1 flex flex-wrap gap-1">
                      {c.provenance_class && <Pill>{provenanceLabel(c.provenance_class)}</Pill>}
                      {n > 0 && <Pill tone="accent">Supports {n} claim{n > 1 ? "s" : ""}</Pill>}
                    </span>
                  </span>
                  <ChevronDown className={cn("mt-1 h-3.5 w-3.5 shrink-0 text-ink-3 transition-transform", on && "rotate-180")} />
                </button>
                {on && (
                  <div className="animate-fade-in border-t border-line px-3 pb-3 pt-2.5">
                    {c.excerpt && <blockquote className="border-l-2 border-accent/40 pl-3 font-serif text-[13px] italic leading-relaxed text-ink-2">{c.excerpt}</blockquote>}
                    {c.heading_path && c.heading_path.length > 0 && <p className="mt-2 text-[11px] text-ink-3">{c.heading_path.join(" › ")}</p>}
                    {c.source_url && <a className="mt-1.5 inline-flex max-w-full items-center gap-1 break-all text-[11px] font-medium text-accent hover:underline" href={c.source_url} target="_blank" rel="noopener noreferrer"><ExternalLink className="h-3 w-3 shrink-0" />{c.source_url}</a>}
                  </div>
                )}
              </li>);
          })}</ol>
        )}
      </section>

      <ConstitutionSection draft={draft} />
    </div>
  );
}

function ConstitutionSection({ draft }: { draft: Draft }) {
  const [c, setC] = useState<ConstitutionDetail | null | undefined>(undefined);
  useEffect(() => { let off = false; brainApi.activeConstitution(draft.scope_key).then((x) => !off && setC(x)).catch(() => !off && setC(null)); return () => { off = true; }; }, [draft.scope_key]);
  const r = c?.rules;
  return (
    <section aria-label="Brand Constitution" className="border-t border-line pt-5">
      <div className="mb-2 flex items-center gap-1.5"><ScrollText className="h-3.5 w-3.5 text-accent" /><h3 className="text-sm font-semibold text-ink">Brand Constitution applied</h3></div>
      <p className="text-xs text-ink-2">This article was written and checked against <strong className="font-medium text-ink">Brand Constitution v{draft.constitution_version}</strong>.</p>
      {c === undefined ? <Skeleton className="mt-2 h-16" /> : r ? (
        <dl className="mt-2.5 grid grid-cols-2 gap-2 text-xs">
          {r.writing_style?.spelling_variant && <Stat k="Spelling" v={r.writing_style.spelling_variant} />}
          {r.writing_style?.point_of_view && <Stat k="Point of view" v={r.writing_style.point_of_view.split(".")[0]} wide />}
          <Stat k="Voice attributes" v={String(r.voice_and_tone?.voice_attributes?.length ?? 0)} />
          <Stat k="Discouraged phrases" v={String(r.banned_phrases?.length ?? 0)} />
          <Stat k="Restricted claims" v={String(r.restricted_claims?.length ?? 0)} />
          <Stat k="Preferred terms" v={String(r.preferred_terminology?.length ?? 0)} />
        </dl>
      ) : <p className="mt-2 text-[11px] text-ink-3">Rule details are not available to your current access.</p>}
      <Link href="/brain" className="mt-3 inline-block text-xs font-medium text-accent hover:underline">Open the Company Brain</Link>
      <p className={`${eyebrow} mt-4`}>About these checks</p>
      <p className="mt-1 text-[11px] leading-relaxed text-ink-3">Checks are rule-based (evidence links, banned and restricted wording). They are not quality or SEO scores, and they do not replace human review.</p>
    </section>
  );
}
const Stat = ({ k, v, wide }: { k: string; v: string; wide?: boolean }) => (
  <div className={cn("rounded-lg bg-subtle px-2.5 py-2", wide && "col-span-2")}><dt className="text-[11px] text-ink-3">{k}</dt><dd className="mt-0.5 font-medium text-ink">{v}</dd></div>
);
