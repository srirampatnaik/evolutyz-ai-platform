"use client";

import React, { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { BookOpen, Briefcase, ExternalLink, FileText, Flag, Megaphone, MessagesSquare, Shield, Users } from "lucide-react";
import { EvaluationOverview, evaluationOverview } from "@/lib/brainApi";
import { ErrorBox, Pill, Skeleton, card } from "@/components/blog/ui";
import { FEEDBACK_ENABLED, useFeedback } from "@/components/shell/Feedback";
import { humanize } from "@/components/studio/labels";

type R = Record<string, unknown>;
const obj = (v: unknown): R => (v && typeof v === "object" && !Array.isArray(v) ? (v as R) : {});
const arr = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);
const str = (v: unknown): string => (typeof v === "string" ? v : "");
const TO_CONFIRM = /^\s*\[TO CONFIRM[^\]]*\]\s*/i;

/** A value from the proposal. "[TO CONFIRM]" markers in the source are shown as a quiet "To confirm" tag instead of raw text. */
function Text({ v, className }: { v: unknown; className?: string }) {
  const s = str(v);
  if (!s) return null;
  const flagged = TO_CONFIRM.test(s);
  return <span className={className}>{s.replace(TO_CONFIRM, "")}{flagged && <Pill tone="warn" className="ml-2 align-middle">To confirm</Pill>}</span>;
}
const Missing = ({ what }: { what: string }) => <p className="flex items-center gap-2 text-sm text-ink-3"><Pill tone="neutral">Missing</Pill>{what} has not been provided yet.</p>;
const List = ({ items }: { items: unknown[] }) => items.length ? <ul className="mt-1.5 list-disc space-y-1 pl-5 text-sm text-ink-2">{items.map((x, i) => <li key={i}><Text v={x} /></li>)}</ul> : null;

function Section({ id, icon: Icon, title, hint, children }: { id: string; icon: React.ComponentType<{ className?: string }>; title: string; hint?: string; children: React.ReactNode }) {
  const feedback = useFeedback();
  return (
    <section id={id} className={`${card} scroll-mt-24 p-5`} aria-labelledby={`${id}-h`}>
      <div className="flex items-start justify-between gap-3">
        <div><h2 id={`${id}-h`} className="flex items-center gap-2 text-base font-semibold text-ink"><Icon className="h-4 w-4 text-accent" />{title}</h2>{hint && <p className="mt-0.5 text-xs text-ink-3">{hint}</p>}</div>
        {FEEDBACK_ENABLED && <button onClick={() => feedback({ context: title, prompt: `What is missing or incorrect in “${title}”?` })} className="inline-flex shrink-0 items-center gap-1 rounded-md px-2 py-1 text-xs text-ink-3 hover:bg-subtle hover:text-ink"><Flag className="h-3 w-3" />Flag something</button>}
      </div>
      <div className="mt-4 space-y-4">{children}</div>
    </section>
  );
}
const Field = ({ label, children }: { label: string; children: React.ReactNode }) => <div><p className="text-[11px] font-semibold uppercase tracking-wide text-ink-3">{label}</p><div className="mt-0.5 text-sm leading-relaxed text-ink">{children}</div></div>;

function countGaps(rules: R): { toConfirm: number; missing: number } {
  let toConfirm = 0;
  const walk = (v: unknown) => { if (typeof v === "string") { if (TO_CONFIRM.test(v)) toConfirm++; } else if (Array.isArray(v)) v.forEach(walk); else if (v && typeof v === "object") Object.values(v as R).forEach(walk); };
  walk(rules);
  const checks = [obj(rules.company_identity).tagline, obj(rules.company_description).long, obj(rules.vision_mission).vision, obj(rules.vision_mission).mission, arr(rules.services).length, arr(rules.target_audiences).length, arr(rules.banned_phrases).length, arr(rules.approved_claims).length];
  return { toConfirm, missing: checks.filter((c) => !c).length };
}

export function EvaluationBrain() {
  const [data, setData] = useState<EvaluationOverview | null>(null);
  const [error, setError] = useState<unknown>(null);
  const feedback = useFeedback();
  useEffect(() => { evaluationOverview().then(setData).catch(setError); }, []);
  const rules = useMemo<R>(() => obj(data?.constitution?.rules), [data]);
  const gaps = useMemo(() => countGaps(rules), [rules]);
  const id = obj(rules.company_identity), desc = obj(rules.company_description), pos = obj(rules.positioning), voice = obj(rules.voice_and_tone), style = obj(rules.writing_style);
  const cta = obj(rules.cta_guidelines), guide = obj(rules.content_guidelines), vm = obj(rules.vision_mission);

  return (
    <div className="mx-auto w-full max-w-4xl px-4 pb-20 pt-8 sm:px-6 sm:pt-12">
      <p className="text-[11px] font-semibold uppercase tracking-[0.1em] text-accent">Company Brain</p>
      <h1 className="mt-1 text-3xl font-semibold tracking-tight text-ink">What the agents know about Evolutyz</h1>
      <p className="mt-2 max-w-2xl text-[15px] leading-relaxed text-ink-2">This is the shared knowledge every agent writes from. For this review it is a <strong className="font-semibold text-ink">proposal</strong> built from the public website: it has not been approved by Evolutyz. Please tell us what is missing or wrong.</p>
      <div className="mt-4 flex flex-wrap items-center gap-2">
        <Pill tone="warn">Proposed for evaluation</Pill><Pill>Not approved</Pill>
        {data?.constitution && <><Pill tone="warn">{gaps.toConfirm} items to confirm</Pill><Pill>{gaps.missing} gaps</Pill></>}
        {FEEDBACK_ENABLED && <button onClick={() => feedback({ context: "Company Brain overall" })} className="ml-1 inline-flex items-center gap-1 text-sm font-medium text-accent hover:underline"><Flag className="h-3.5 w-3.5" />Share feedback</button>}
      </div>

      <ErrorBox error={error} />
      {!data && !error && <div className="mt-8 space-y-4"><Skeleton className="h-40" /><Skeleton className="h-40" /></div>}
      {data && !data.constitution && <div className={`${card} mt-8 p-6 text-sm text-ink-2`}>No proposed brand profile has been authorized for this review yet. The workspace owner will add it shortly.</div>}
      {data?.constitution && (
        <div className="mt-8 space-y-5">
          <Section id="identity" icon={Briefcase} title="Who we are" hint="Company identity and positioning">
            <Field label="Name"><Text v={id.brand_name} /></Field>
            <Field label="Tagline">{id.tagline ? <Text v={id.tagline} /> : <Missing what="The tagline" />}</Field>
            <Field label="Website">{id.website ? <a className="inline-flex items-center gap-1 text-accent hover:underline" href={str(id.website)} target="_blank" rel="noopener noreferrer">{str(id.website)}<ExternalLink className="h-3 w-3" /></a> : <Missing what="The website" />}</Field>
            <Field label="In short"><Text v={desc.short} /></Field>
            <Field label="In detail">{desc.long ? <Text v={desc.long} /> : <Missing what="The long description" />}</Field>
            <Field label="Positioning">{pos.statement ? <Text v={pos.statement} /> : <Missing what="The positioning statement" />}</Field>
            {arr(pos.differentiators).length > 0 && <Field label="What sets us apart"><List items={arr(pos.differentiators)} /></Field>}
            <Field label="Vision and mission">{vm.vision || vm.mission ? <><Text v={vm.vision} /> <Text v={vm.mission} /></> : <Missing what="The vision and mission" />}</Field>
          </Section>

          <Section id="services" icon={Briefcase} title="Services and expertise">
            {arr(rules.services).length === 0 ? <Missing what="The services list" /> : arr(rules.services).map((s, i) => (
              <div key={i}><p className="text-sm font-medium text-ink">{str(obj(s).name)}</p><p className="mt-0.5 text-sm leading-relaxed text-ink-2"><Text v={obj(s).description} /></p>{arr(obj(s).capabilities).length > 0 && <List items={arr(obj(s).capabilities)} />}</div>))}
          </Section>

          <Section id="audiences" icon={Users} title="Who we write for" hint="Target audiences">
            {arr(rules.target_audiences).length === 0 ? <Missing what="The audiences" /> : arr(rules.target_audiences).map((a, i) => (
              <div key={i}><p className="text-sm font-medium text-ink">{str(obj(a).name)}</p><p className="mt-0.5 text-sm leading-relaxed text-ink-2"><Text v={obj(a).description} /></p>
                {arr(obj(a).pain_points).length > 0 && <><p className="mt-2 text-[11px] font-semibold uppercase tracking-wide text-ink-3">Their challenges</p><List items={arr(obj(a).pain_points)} /></>}</div>))}
          </Section>

          <Section id="voice" icon={Megaphone} title="Brand voice and tone">
            {arr(voice.voice_attributes).length === 0 ? <Missing what="The voice description" /> : arr(voice.voice_attributes).map((v, i) => (
              <div key={i}><p className="text-sm font-medium text-ink"><Text v={obj(v).name} /></p><p className="mt-0.5 text-sm text-ink-2"><Text v={obj(v).description} /></p>
                <div className="mt-2 grid gap-3 sm:grid-cols-2">
                  {arr(obj(v).do).length > 0 && <div className="rounded-lg bg-ok-soft/60 p-3"><p className="text-[11px] font-semibold uppercase tracking-wide text-ok">Do</p><List items={arr(obj(v).do)} /></div>}
                  {arr(obj(v).dont).length > 0 && <div className="rounded-lg bg-danger-soft/60 p-3"><p className="text-[11px] font-semibold uppercase tracking-wide text-danger">Avoid</p><List items={arr(obj(v).dont)} /></div>}
                </div></div>))}
            {(str(style.point_of_view) || str(style.spelling_variant)) ? <div className="grid gap-3 sm:grid-cols-2">{style.point_of_view ? <Field label="Point of view"><Text v={style.point_of_view} /></Field> : null}{style.spelling_variant ? <Field label="Spelling"><Text v={style.spelling_variant} /></Field> : null}</div> : null}
          </Section>

          <Section id="guidelines" icon={Shield} title="Content guidelines" hint="Wording, calls to action and claims that need care">
            {arr(guide.general_rules).length > 0 && <Field label="General rules"><List items={arr(guide.general_rules)} /></Field>}
            {arr(cta.approved_ctas).length > 0 && <Field label="Calls to action">{arr(cta.approved_ctas).map((c, i) => <p key={i} className="text-sm text-ink-2">“{str(obj(c).text)}” <span className="text-ink-3"><Text v={obj(c).context} /></span></p>)}</Field>}
            {arr(rules.preferred_terminology).length > 0 && <Field label="Preferred terms">{arr(rules.preferred_terminology).map((t, i) => <p key={i} className="text-sm text-ink-2"><span className="font-medium text-ink">{str(obj(t).term)}</span>{str(obj(t).notes) ? <>: <Text v={obj(t).notes} /></> : null}</p>)}</Field>}
            {arr(rules.restricted_claims).length > 0 && <Field label="Needs legal review before use">{arr(rules.restricted_claims).map((c, i) => <p key={i} className="text-sm text-ink-2"><Text v={obj(c).claim} /></p>)}</Field>}
            {arr(rules.banned_phrases).length === 0 && <Missing what="The list of phrases to avoid" />}
          </Section>

          <Section id="sources" icon={BookOpen} title="Where this comes from" hint="Public sample information, authorized for this evaluation only">
            {data.documents.length === 0 ? <Missing what="Source material" /> : data.documents.map((d) => (
              <details key={d.id} className="group rounded-lg border border-line px-3 py-2">
                <summary className="flex cursor-pointer list-none items-center justify-between gap-3 text-sm"><span className="flex min-w-0 items-center gap-2"><FileText className="h-4 w-4 shrink-0 text-ink-3" /><span className="truncate font-medium text-ink">{d.title}</span></span><span className="shrink-0 text-xs text-ink-3 group-open:hidden">Details</span></summary>
                <div className="mt-2 space-y-1 border-t border-line pt-2 text-xs text-ink-3">
                  {d.source_url && <p><a className="inline-flex items-center gap-1 text-accent hover:underline" href={d.source_url} target="_blank" rel="noopener noreferrer">{d.source_url}<ExternalLink className="h-3 w-3" /></a></p>}
                  <p>Category: {d.category ? humanize(d.category) : "General"} · Status: {humanize(d.approval_status)} (not approved company knowledge) · Evaluation only</p>
                  <p>Source: {d.source_title}</p>
                </div>
              </details>))}
          </Section>

          <Section id="agents" icon={MessagesSquare} title="Agents using the Brain">
            <p className="text-sm text-ink-2">Every agent writes from everything above, and cites the sources it used.</p>
            <div className="flex flex-wrap items-center gap-2"><Link href="/blog" className="inline-flex items-center gap-1.5 rounded-lg border border-line px-3 py-1.5 text-sm font-medium text-ink hover:bg-subtle"><FileText className="h-4 w-4 text-accent" />Blog Writer<Pill tone="ok">Available</Pill></Link><span className="text-xs text-ink-3">Planned: LinkedIn, Email, Newsletter, Case study writers</span></div>
          </Section>
        </div>
      )}
    </div>
  );
}
