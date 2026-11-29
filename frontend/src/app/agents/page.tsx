"use client";

import React from "react";
import Link from "next/link";
import { ArrowRight, Brain, FileText, Linkedin, Mail, Newspaper, Presentation } from "lucide-react";
import { useReadiness } from "@/components/blog/ReadinessBanner";
import { Pill, card, eyebrow } from "@/components/blog/ui";

const PLANNED = [
  { name: "LinkedIn Writer", icon: Linkedin, text: "Posts and thought leadership in the company voice." },
  { name: "Email Writer", icon: Mail, text: "Campaign and nurture emails from the same facts." },
  { name: "Newsletter Writer", icon: Newspaper, text: "Regular roundups drawn from published content." },
  { name: "Case Study Writer", icon: Presentation, text: "Customer stories, with approvals built in." },
];

export default function AgentsPage() {
  const { readiness } = useReadiness();
  const n = readiness?.evidence.approved_documents ?? 0;
  return (
    <div className="mx-auto w-full max-w-4xl px-4 pb-20 pt-8 sm:px-6 sm:pt-12">
      <p className={eyebrow}>AI agents</p>
      <h1 className="mt-1 text-3xl font-semibold tracking-tight text-ink">Specialists, one shared brain.</h1>
      <p className="mt-2 max-w-xl text-[15px] leading-relaxed text-ink-2">Each agent is good at one kind of content. All of them write from the same Evolutyz Brain, so facts, voice and sources stay consistent everywhere.</p>

      <Link href="/brain" className={`${card} mt-8 flex items-center gap-4 p-4 transition-all hover:border-line-strong hover:shadow-pop`}>
        <span className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-ink text-white"><Brain className="h-5 w-5" /></span>
        <span className="min-w-0 flex-1"><span className="block text-[15px] font-semibold text-ink">Evolutyz Brain</span>
          <span className="block text-sm text-ink-2">Company identity, services, audiences, voice and approved sources{readiness ? ` · ${n} connected` : ""}</span></span>
        <ArrowRight className="h-4 w-4 shrink-0 text-ink-3" />
      </Link>
      <div aria-hidden className="mx-auto h-5 w-px bg-line-strong" />

      <div className="grid gap-4 sm:grid-cols-2">
        <Link href="/blog" className={`${card} group p-5 transition-all hover:-translate-y-0.5 hover:border-line-strong hover:shadow-pop`}>
          <div className="flex items-center justify-between"><span className="flex h-10 w-10 items-center justify-center rounded-lg bg-accent-soft text-accent"><FileText className="h-5 w-5" /></span><Pill tone="ok">Available</Pill></div>
          <h2 className="mt-4 text-base font-semibold text-ink">Blog Writer</h2>
          <p className="mt-1 text-sm leading-relaxed text-ink-2">Researches the Brain, writes a full article with citations and images, then helps you refine, review and export it.</p>
          <span className="mt-4 inline-flex items-center gap-1 text-sm font-medium text-accent">Open Blog Writer<ArrowRight className="h-4 w-4 transition-transform group-hover:translate-x-0.5" /></span>
        </Link>
        {PLANNED.map((a) => (
          <div key={a.name} className="rounded-xl border border-dashed border-line-strong p-5" aria-disabled="true">
            <div className="flex items-center justify-between"><span className="flex h-10 w-10 items-center justify-center rounded-lg bg-subtle text-ink-3"><a.icon className="h-5 w-5" /></span><Pill>Planned</Pill></div>
            <h2 className="mt-4 text-base font-semibold text-ink-2">{a.name}</h2>
            <p className="mt-1 text-sm leading-relaxed text-ink-3">{a.text}</p>
          </div>))}
      </div>
    </div>
  );
}
