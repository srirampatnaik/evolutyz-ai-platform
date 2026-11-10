import React from "react";
import { PenTool, ArrowLeft } from "lucide-react";
import Link from "next/link";

export default function MarketingStudioPage() {
  return (
    <div className="max-w-4xl mx-auto space-y-6">
      <Link href="/" className="inline-flex items-center gap-1.5 text-xs font-semibold text-slate-500 hover:text-slate-900 transition-colors">
        <ArrowLeft className="w-3.5 h-3.5" /> Back to Platform Overview
      </Link>
      <div className="bg-white border border-slate-200 rounded-xl p-8 shadow-sm">
        <div className="w-12 h-12 rounded-lg bg-indigo-50 border border-indigo-100 flex items-center justify-center text-indigo-600 mb-4">
          <PenTool className="w-6 h-6" />
        </div>
        <h1 className="text-2xl font-bold text-slate-900">Marketing Studio</h1>
        <p className="mt-2 text-sm text-slate-600 leading-relaxed">
          The collaborative workspace for executing specialized marketing agents powered by LangGraph.
          Initial Agent: <strong>Blog Writing Agent</strong>. Future Agents: LinkedIn Post Writing Agent,
          Email Marketing Agent, and SEO Agent.
        </p>
        <div className="mt-6 p-4 rounded-lg bg-slate-50 border border-slate-200">
          <span className="text-xs font-bold uppercase tracking-wider text-indigo-600">Roadmap Milestone 7 & 11</span>
          <p className="text-xs text-slate-600 mt-1">
            Implementation scheduled for Milestone 7 (Blog Writing Agent) and Milestone 11 (Interactive Marketing Studio UI).
          </p>
        </div>
      </div>
    </div>
  );
}

