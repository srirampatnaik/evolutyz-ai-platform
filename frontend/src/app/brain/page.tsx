"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import { ArrowRight, BookOpen, Brain, Building2, FileCheck2, Globe, Lock, Palette, ScrollText, Users, Wrench } from "lucide-react";
import { ApiError, Readiness, blogApi } from "@/lib/blogApi";
import { ConstitutionDetail, KnowledgeDocument, KnowledgeSource, brainApi } from "@/lib/brainApi";
import { useIdentity } from "@/components/blog/IdentityBar";
import { Pill, Skeleton, btnPrimary, btnSecondary, card, eyebrow } from "@/components/blog/ui";
import { humanize, provenanceLabel } from "@/components/studio/labels";
import { EvaluationBrain } from "@/components/brain/EvaluationBrain";
import { cn } from "@/lib/utils";

type Load<T> = { state: "loading" } | { state: "ok"; data: T } | { state: "denied" } | { state: "error"; message: string };
const initial = <T,>(): Load<T> => ({ state: "loading" });
function run<T>(p: Promise<T>, set: (l: Load<T>) => void, off: () => boolean) {
  p.then((data) => !off() && set({ state: "ok", data })).catch((e: ApiError) => !off() && set(e.status === 401 || e.status === 403 ? { state: "denied" } : { state: "error", message: e.message }));
}

const USE: Record<string, { label: string; tone: "ok" | "warn" | "neutral" }> = {
  EXTERNAL_MARKETING_OK: { label: "Approved for external marketing", tone: "ok" },
  INTERNAL_ONLY: { label: "Internal only", tone: "warn" },
  UNDETERMINED: { label: "Usage not decided", tone: "neutral" },
};
const APPROVAL: Record<string, { label: string; tone: "ok" | "warn" | "danger" | "neutral" }> = {
  APPROVED: { label: "Approved", tone: "ok" }, PENDING: { label: "Pending review", tone: "warn" }, REJECTED: { label: "Rejected", tone: "danger" },
};

const EARLY_ACCESS = process.env.NEXT_PUBLIC_EARLY_ACCESS === "1";

/** Hosted Early Access build: the evaluation set only. Local development / the official Brain keeps the full overview below. */
export default function CompanyBrainPage() {
  return EARLY_ACCESS ? <EvaluationBrain /> : <OfficialBrainPage />;
}

function OfficialBrainPage() {
  const identity = useIdentity();
  const [ready, setReady] = useState<Load<Readiness>>(initial());
  const [constitution, setConstitution] = useState<Load<ConstitutionDetail | null>>(initial());
  const [sources, setSources] = useState<Load<KnowledgeSource[]>>(initial());
  const [docs, setDocs] = useState<Load<KnowledgeDocument[]>>(initial());
  const key = `${identity.userId}|${identity.roles.join(",")}|${identity.brainRead}`;
  useEffect(() => {
    if (!identity.userId) return;
    let cancelled = false; const off = () => cancelled;
    setReady(initial()); setConstitution(initial()); setSources(initial()); setDocs(initial());
    run(blogApi.readiness(), setReady, off); run(brainApi.activeConstitution(), setConstitution, off); run(brainApi.sources(), setSources, off); run(brainApi.documents(), setDocs, off);
    return () => { cancelled = true; };
  }, [key]); // eslint-disable-line react-hooks/exhaustive-deps

  const r = constitution.state === "ok" ? constitution.data?.rules : undefined;

  return (
    <div className="mx-auto w-full max-w-6xl px-4 pb-20 pt-8 sm:px-6">
      <header className="max-w-3xl">
        <div className="mb-3 flex h-10 w-10 items-center justify-center rounded-xl bg-accent-soft text-accent"><Brain className="h-5 w-5" /></div>
        <h1 className="text-2xl font-semibold tracking-tight text-ink sm:text-3xl">Company Brain</h1>
        <p className="mt-2 text-[15px] leading-relaxed text-ink-2">The Evolutyz Brain is the single source of company truth behind every article: what Evolutyz does, how it sounds, and which documents are approved to be used. Writers can only draw from what is approved here.</p>
      </header>

      <HowItWorks />

      {/* knowledge health */}
      <section aria-label="Brain status" className="mt-8 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Tile loading={ready.state === "loading"} label="Brand Constitution" value={ready.state === "ok" ? (ready.data.constitution.approved ? `v${ready.data.constitution.version} approved` : "Not approved") : "—"} tone={ready.state === "ok" && ready.data.constitution.approved ? "ok" : "warn"} />
        <Tile loading={ready.state === "loading"} label="Approved documents" value={ready.state === "ok" ? String(ready.data.evidence.approved_documents) : "—"} />
        <Tile loading={ready.state === "loading"} label="Searchable passages" value={ready.state === "ok" ? String(ready.data.evidence.approved_chunks) : "—"} />
        <Tile loading={ready.state === "loading"} label="Blog Writer" value={ready.state === "ok" ? (ready.data.can_generate ? "Ready to write" : "Needs attention") : "—"} tone={ready.state === "ok" ? (ready.data.can_generate ? "ok" : "warn") : undefined} />
      </section>
      {ready.state === "ok" && ready.data.blockers.length > 0 && <ul className="mt-3 space-y-1 rounded-lg border border-warn/30 bg-warn-soft p-3 text-xs text-ink">{ready.data.blockers.map((b) => <li key={b.code}>{b.message}</li>)}</ul>}

      <div className="mt-8 grid gap-6 lg:grid-cols-2">
        {/* identity */}
        <Panel icon={Building2} title="Company identity and positioning" state={constitution}>
          {r ? (
            <div className="space-y-4 text-sm">
              <Field k="Company" v={r.company_identity?.brand_name} />
              {r.company_identity?.website && <Field k="Website" v={<a className="text-accent hover:underline" href={r.company_identity.website} target="_blank" rel="noopener noreferrer">{r.company_identity.website}</a>} />}
              <Field k="Boilerplate" v={r.company_identity?.boilerplate || r.company_description?.short} />
              <Field k="Positioning" v={r.positioning?.statement} />
              {!!r.positioning?.differentiators?.length && <div><p className={eyebrow}>Differentiators</p><ul className="mt-1.5 list-disc space-y-1 pl-5 text-ink-2">{r.positioning.differentiators.map((d, i) => <li key={i}>{typeof d === "string" ? d : JSON.stringify(d)}</li>)}</ul></div>}
              {!r.company_identity?.brand_name && !r.positioning?.statement && <p className="text-ink-3">No identity details are recorded in the active constitution.</p>}
            </div>
          ) : <Unavailable what="the Brand Constitution" empty={constitution.state === "ok"} />}
        </Panel>

        {/* constitution */}
        <Panel icon={ScrollText} title="Active Brand Constitution" state={constitution}>
          {constitution.state === "ok" && constitution.data ? (
            <div className="space-y-4 text-sm">
              <div className="flex flex-wrap items-center gap-2"><Pill tone="ok">Version {constitution.data.version_number} · {humanize(constitution.data.status)}</Pill>{constitution.data.approved_at && <span className="text-xs text-ink-3">Approved {new Date(constitution.data.approved_at).toLocaleDateString()}{constitution.data.reviewer_id ? ` by ${constitution.data.reviewer_id}` : ""}</span>}</div>
              <p className="font-medium text-ink">{constitution.data.title}</p>
              {constitution.data.change_summary && <VersionNote text={constitution.data.change_summary} />}
              <dl className="grid grid-cols-2 gap-2 text-xs">
                <Count k="Voice attributes" n={r?.voice_and_tone?.voice_attributes?.length} />
                <Count k="Preferred terms" n={r?.preferred_terminology?.length} />
                <Count k="Discouraged phrases" n={r?.banned_phrases?.length} />
                <Count k="Restricted claims" n={r?.restricted_claims?.length} />
              </dl>
              {r?.writing_style && <p className="text-xs text-ink-2">{[r.writing_style.spelling_variant, r.writing_style.reading_level].filter(Boolean).join(" · ")}</p>}
              <div className="flex items-center gap-2 rounded-lg bg-subtle p-2.5 text-xs text-ink-2"><Palette className="h-4 w-4 shrink-0 text-ink-3" />{(r?.visual_identity?.colors?.length || r?.visual_identity?.typography?.length) ? "Visual identity rules are defined." : "Visual identity (colours, fonts, logo rules) is not yet defined in this constitution."}</div>
            </div>
          ) : <Unavailable what="the Brand Constitution" empty={constitution.state === "ok"} />}
        </Panel>

        {/* services */}
        <Panel icon={Wrench} title="Services" state={constitution}>
          {r?.services?.length ? (
            <ul className="divide-y divide-line text-sm">{r.services.map((s, i) => (
              <li key={i} className="py-3 first:pt-0 last:pb-0"><p className="font-medium text-ink">{s.name}</p>{s.description && <p className="mt-0.5 line-clamp-3 text-[13px] leading-relaxed text-ink-2">{s.description}</p>}
                {!!s.capabilities?.length && <div className="mt-1.5 flex flex-wrap gap-1">{s.capabilities.slice(0, 6).map((c, j) => <Pill key={j}>{typeof c === "string" ? c : JSON.stringify(c)}</Pill>)}</div>}</li>))}</ul>
          ) : <Unavailable what="services" empty={constitution.state === "ok"} />}
        </Panel>

        {/* audiences */}
        <Panel icon={Users} title="Audiences and voice" state={constitution}>
          {r ? (
            <div className="space-y-4 text-sm">
              {r.target_audiences?.length ? <ul className="space-y-2">{r.target_audiences.map((a, i) => <li key={i}><p className="font-medium text-ink">{a.name}</p>{a.description && <p className="text-[13px] text-ink-2">{a.description}</p>}</li>)}</ul> : <p className="text-ink-3">No audiences recorded.</p>}
              {r.voice_and_tone?.tone_by_context?.blog && <div><p className={eyebrow}>Tone for blog articles</p><p className="mt-1 text-[13px] leading-relaxed text-ink-2">{r.voice_and_tone.tone_by_context.blog}</p></div>}
            </div>
          ) : <Unavailable what="audiences" empty={constitution.state === "ok"} />}
        </Panel>
      </div>

      {/* knowledge */}
      <section className="mt-10" aria-label="Knowledge">
        <div className="mb-4 flex items-center gap-2"><BookOpen className="h-4 w-4 text-accent" /><h2 className="text-base font-semibold text-ink">Knowledge</h2></div>
        <div className="grid gap-6 lg:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
          <div className={cn(card, "p-4")}>
            <h3 className="mb-3 text-sm font-semibold text-ink">Knowledge sources</h3>
            <Body state={sources} label="knowledge sources">{(list) => list.length === 0 ? <p className="text-sm text-ink-3">No sources registered yet.</p> : (
              <ul className="space-y-3">{list.map((s) => (
                <li key={s.id} className="text-sm"><div className="flex items-start gap-2">{s.source_url ? <Globe className="mt-0.5 h-4 w-4 shrink-0 text-ink-3" /> : <FileCheck2 className="mt-0.5 h-4 w-4 shrink-0 text-ink-3" />}<div className="min-w-0 flex-1">
                  <p className="font-medium leading-snug text-ink">{s.title}</p>
                  <div className="mt-1 flex flex-wrap gap-1"><Pill tone={APPROVAL[s.approval_status]?.tone ?? "neutral"}>{APPROVAL[s.approval_status]?.label ?? humanize(s.approval_status)}</Pill><Pill>{humanize(s.source_type)}</Pill><Pill>{humanize(s.access_classification)}</Pill></div>
                </div></div></li>))}</ul>
            )}</Body>
          </div>
          <div className={cn(card, "p-4")}>
            <div className="mb-3 flex items-center justify-between"><h3 className="text-sm font-semibold text-ink">Knowledge documents</h3>{docs.state === "ok" && <span className="text-xs text-ink-3">{docs.data.length} total</span>}</div>
            <Body state={docs} label="knowledge documents">{(list) => <DocList list={list} />}</Body>
          </div>
        </div>
      </section>

      <section className="mt-10 flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-line bg-surface p-5">
        <div><h2 className="text-base font-semibold text-ink">See the Brain at work</h2><p className="mt-1 max-w-xl text-sm text-ink-2">Every article cites the approved passages it used. Open any draft and choose the Evidence tab to inspect them.</p></div>
        <div className="flex gap-2"><Link href="/library" className={btnSecondary}>Open library</Link><Link href="/blog" className={btnPrimary}>Write an article <ArrowRight className="h-4 w-4" /></Link></div>
      </section>
      <p className="mt-6 text-[11px] text-ink-3">Knowledge approval, usage permissions and constitution changes are managed through the governance workflow, not on this page. This view is read-only.</p>
    </div>
  );
}

function HowItWorks() {
  const steps = [
    { n: 1, t: "Approved knowledge", d: "Documents and web pages a reviewer has approved, with permission to use them in marketing." },
    { n: 2, t: "Brand Constitution", d: "Voice, terminology, banned phrases and claim rules every article must follow." },
    { n: 3, t: "Blog Writer", d: "Retrieves relevant passages, writes the article and ties its claims to sources." },
    { n: 4, t: "Human review", d: "A different person approves or rejects. Approved content is not published automatically." },
  ];
  return (
    <ol aria-label="How the Brain powers the Blog Writer" className="mt-8 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
      {steps.map((s) => (
        <li key={s.n} className="relative rounded-xl border border-line bg-surface p-4">
          <span className="mb-2 flex h-6 w-6 items-center justify-center rounded-full bg-accent-soft text-xs font-semibold text-accent-ink">{s.n}</span>
          <p className="text-sm font-semibold text-ink">{s.t}</p><p className="mt-1 text-xs leading-relaxed text-ink-2">{s.d}</p>
        </li>
      ))}
    </ol>
  );
}

function Tile({ label, value, tone, loading }: { label: string; value: string; tone?: "ok" | "warn"; loading?: boolean }) {
  return (
    <div className="rounded-xl border border-line bg-surface p-4">
      <p className="text-xs text-ink-3">{label}</p>
      {loading ? <Skeleton className="mt-2 h-6 w-24" /> : <p className={cn("mt-1 text-lg font-semibold", tone === "ok" ? "text-ok" : tone === "warn" ? "text-warn" : "text-ink")}>{value}</p>}
    </div>
  );
}

function Panel<T>({ icon: Icon, title, state, children }: { icon: React.ComponentType<{ className?: string }>; title: string; state: Load<T>; children: React.ReactNode }) {
  return (
    <section className={cn(card, "p-5")} aria-label={title}>
      <div className="mb-4 flex items-center gap-2"><Icon className="h-4 w-4 text-accent" /><h2 className="text-sm font-semibold text-ink">{title}</h2></div>
      {state.state === "loading" ? <div className="space-y-2"><Skeleton className="h-4 w-3/4" /><Skeleton className="h-4 w-full" /><Skeleton className="h-4 w-2/3" /></div>
        : state.state === "denied" ? <Denied /> : state.state === "error" ? <p className="text-sm text-danger">{state.message}</p> : children}
    </section>
  );
}

function Body<T>({ state, label, children }: { state: Load<T>; label: string; children: (d: T) => React.ReactNode }) {
  if (state.state === "loading") return <div className="space-y-2">{[0, 1, 2].map((i) => <Skeleton key={i} className="h-10" />)}</div>;
  if (state.state === "denied") return <Denied />;
  if (state.state === "error") return <p className="text-sm text-danger">Could not load {label}: {state.message}</p>;
  return <>{children(state.data)}</>;
}

const Denied = () => <div className="flex items-start gap-2.5 rounded-lg bg-subtle p-3 text-xs text-ink-2"><Lock className="mt-0.5 h-4 w-4 shrink-0 text-ink-3" /><span>Your current access does not include this information. Enable <strong className="font-medium text-ink">Brain read access</strong> in the developer controls, or sign in with a knowledge or brand role.</span></div>;
const Unavailable = ({ what, empty }: { what: string; empty: boolean }) => <p className="text-sm text-ink-3">{empty ? `No approved ${what} is available yet.` : `Details about ${what} are unavailable.`}</p>;
const Field = ({ k, v }: { k: string; v?: React.ReactNode }) => (v ? <div><p className={eyebrow}>{k}</p><p className="mt-1 leading-relaxed text-ink-2">{v}</p></div> : null);
const Count = ({ k, n }: { k: string; n?: number }) => <div className="rounded-lg bg-subtle px-2.5 py-2"><dt className="text-ink-3">{k}</dt><dd className="mt-0.5 text-sm font-semibold text-ink">{n ?? "—"}</dd></div>;

function VersionNote({ text }: { text: string }) {
  const [more, setMore] = useState(false);
  return <div className="rounded-lg border border-line bg-subtle/60 p-2.5 text-xs leading-relaxed text-ink-2"><p className={cn(!more && "line-clamp-3")}>{text}</p>{text.length > 180 && <button className="mt-1 font-medium text-accent hover:underline" onClick={() => setMore((m) => !m)}>{more ? "Show less" : "Show more"}</button>}</div>;
}

function DocList({ list }: { list: KnowledgeDocument[] }) {
  const [all, setAll] = useState(false);
  if (list.length === 0) return <p className="text-sm text-ink-3">No documents have been ingested yet.</p>;
  const rows = all ? list : list.slice(0, 8);
  return (
    <>
      <ul className="divide-y divide-line">{rows.map((d) => {
        const use = USE[d.usage_permission]; const ap = APPROVAL[d.approval_status];
        return (
          <li key={d.id} className="py-2.5 text-sm first:pt-0"><p className="font-medium leading-snug text-ink">{d.title}</p>
            <div className="mt-1 flex flex-wrap gap-1"><Pill tone={ap?.tone ?? "neutral"}>{ap?.label ?? humanize(d.approval_status)}</Pill><Pill tone={use?.tone ?? "neutral"}>{use?.label ?? humanize(d.usage_permission)}</Pill>{d.document_category && <Pill>{humanize(d.document_category)}</Pill>}<Pill>{provenanceLabel(d.provenance_class)}</Pill>{d.chunk_count != null && <Pill>{d.chunk_count} passages</Pill>}</div></li>);
      })}</ul>
      {list.length > 8 && <button className="mt-3 text-xs font-medium text-accent hover:underline" onClick={() => setAll((a) => !a)}>{all ? "Show fewer" : `Show all ${list.length}`}</button>}
    </>
  );
}
