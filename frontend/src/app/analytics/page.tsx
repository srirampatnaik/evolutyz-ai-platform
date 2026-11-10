import React from "react";
import { BarChart3, ArrowLeft } from "lucide-react";
import Link from "next/link";

export default function AnalyticsPage() {
  return (
    <div className="max-w-4xl mx-auto space-y-6">
      <Link href="/" className="inline-flex items-center gap-1.5 text-xs font-semibold text-slate-500 hover:text-slate-900 transition-colors">
        <ArrowLeft className="w-3.5 h-3.5" /> Back to Platform Overview
      </Link>
      <div className="bg-white border border-slate-200 rounded-xl p-8 shadow-sm">
        <div className="w-12 h-12 rounded-lg bg-indigo-50 border border-indigo-100 flex items-center justify-center text-indigo-600 mb-4">
          <BarChart3 className="w-6 h-6" />
        </div>
        <h1 className="text-2xl font-bold text-slate-900">Analytics & Evals</h1>
        <p className="mt-2 text-sm text-slate-600 leading-relaxed">
          Operational metrics and evaluation dashboard. Track execution budgets, token usage,
          latency traces via Langfuse, and output quality evaluations.
        </p>
        <div className="mt-6 p-4 rounded-lg bg-slate-50 border border-slate-200">
          <span className="text-xs font-bold uppercase tracking-wider text-indigo-600">Roadmap Milestone 10</span>
          <p className="text-xs text-slate-600 mt-1">
            Implementation scheduled for Milestone 10: Evals, execution budget tracking, and Langfuse tracing.
          </p>
        </div>
      </div>
    </div>
  );
}

