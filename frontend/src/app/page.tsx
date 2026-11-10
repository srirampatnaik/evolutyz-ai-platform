"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import {
  Brain,
  Database,
  PenTool,
  CheckSquare,
  BarChart3,
  Server,
  Zap,
  ArrowRight,
  RefreshCw,
  CheckCircle2,
  XCircle,
} from "lucide-react";
import { fetchBackendHealth } from "@/lib/api";
import { HealthResponse } from "@/types/health";

export default function Home() {
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [lastChecked, setLastChecked] = useState<string>("");

  const checkHealth = async () => {
    setLoading(true);
    const data = await fetchBackendHealth();
    setHealth(data);
    setLastChecked(new Date().toLocaleTimeString());
    setLoading(false);
  };

  useEffect(() => {
    checkHealth();
  }, []);

  const navigationSections = [
    {
      title: "Brain Dashboard",
      description: "Manage Brand Constitution, core company voice, persona guidelines, and global tone boundaries.",
      href: "/brain",
      icon: Brain,
      tag: "Shared Brain",
      status: "Ready for Milestone 2",
    },
    {
      title: "Knowledge Sources",
      description: "Manage ingested company documentation, capability sheets, case studies, and hybrid RAG indexes.",
      href: "/knowledge",
      icon: Database,
      tag: "Knowledge Base",
      status: "Scheduled Milestone 3",
    },
    {
      title: "Marketing Studio",
      description: "Launch specialized marketing workflows: Blog Writing Agent, LinkedIn Post Agent, and Email Campaigns.",
      href: "/marketing-studio",
      icon: PenTool,
      tag: "Initial Agent",
      status: "Scheduled Milestone 7",
    },
    {
      title: "Review Queue",
      description: "Human-in-the-loop review station for inspecting, editing, approving, or rejecting agent-generated content.",
      href: "/review-queue",
      icon: CheckSquare,
      tag: "Approval Gate",
      status: "Scheduled Milestone 9",
    },
    {
      title: "Analytics & Evals",
      description: "Execution budgets, token consumption metrics, Langfuse tracing, and content quality evaluations.",
      href: "/analytics",
      icon: BarChart3,
      tag: "Observability",
      status: "Scheduled Milestone 10",
    },
  ];

  return (
    <div className="max-w-6xl mx-auto space-y-8">
      {/* Hero Banner */}
      <div className="bg-white border border-slate-200 rounded-xl p-8 shadow-sm relative overflow-hidden">
        <div className="relative z-10 max-w-2xl">
          <div className="inline-flex items-center gap-2 px-3 py-1 rounded-full text-xs font-semibold bg-indigo-50 text-indigo-700 border border-indigo-200 mb-4">
            <Zap className="w-3.5 h-3.5" /> Initial Foundation Established
          </div>
          <h1 className="text-3xl font-extrabold text-slate-900 tracking-tight">
            Evolutyz AI Marketing Platform
          </h1>
          <p className="mt-3 text-slate-600 leading-relaxed text-sm">
            A centralized AI system built upon the <strong>Thin Agents, Fat Brain</strong> architecture.
            The centralized Brain maintains shared brand constitution, multi-source knowledge, and feedback memory,
            while the deterministic AI Harness strictly governs tool execution, permissions, and budgets.
          </p>
        </div>
      </div>

      {/* Backend & Infrastructure Connectivity Card */}
      <div className="bg-white border border-slate-200 rounded-xl p-6 shadow-sm">
        <div className="flex items-center justify-between pb-4 border-b border-slate-100">
          <div className="flex items-center gap-3">
            <div className="p-2 rounded-lg bg-slate-100 text-slate-700">
              <Server className="w-5 h-5" />
            </div>
            <div>
              <h2 className="text-sm font-bold text-slate-900">Infrastructure & Backend Connection</h2>
              <p className="text-xs text-slate-500">Live communication test with FastAPI backend health endpoint</p>
            </div>
          </div>
          <button
            onClick={checkHealth}
            disabled={loading}
            className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium text-slate-700 bg-slate-100 hover:bg-slate-200 rounded-lg transition-colors disabled:opacity-50"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? "animate-spin" : ""}`} />
            Refresh
          </button>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-3 gap-4 pt-4">
          {/* API Health */}
          <div className="p-4 rounded-lg bg-slate-50 border border-slate-100">
            <div className="flex items-center justify-between text-xs font-semibold text-slate-600 mb-1">
              <span>FastAPI Gateway</span>
              {health?.status === "ok" ? (
                <span className="flex items-center gap-1 text-emerald-600 font-bold">
                  <CheckCircle2 className="w-3.5 h-3.5" /> Healthy
                </span>
              ) : health?.status === "degraded" ? (
                <span className="flex items-center gap-1 text-amber-600 font-bold">
                  Degraded
                </span>
              ) : (
                <span className="flex items-center gap-1 text-rose-600 font-bold">
                  <XCircle className="w-3.5 h-3.5" /> Offline
                </span>
              )}
            </div>
            <p className="text-xs text-slate-500">
              Endpoint: <code className="text-[11px] bg-slate-200/60 px-1 py-0.5 rounded">/api/v1/health</code>
            </p>
          </div>

          {/* Database & pgvector */}
          <div className="p-4 rounded-lg bg-slate-50 border border-slate-100">
            <div className="flex items-center justify-between text-xs font-semibold text-slate-600 mb-1">
              <span>PostgreSQL + pgvector</span>
              {health?.database.status === "connected" ? (
                <span className="flex items-center gap-1 text-emerald-600 font-bold">
                  <CheckCircle2 className="w-3.5 h-3.5" /> Connected
                </span>
              ) : (
                <span className="flex items-center gap-1 text-slate-500 font-medium">
                  {health?.database.status || "Checking..."}
                </span>
              )}
            </div>
            <p className="text-xs text-slate-500">
              pgvector: {health?.database.pgvector_available ? "Enabled" : "Configured in Migration"}
            </p>
          </div>

          {/* Redis & Celery */}
          <div className="p-4 rounded-lg bg-slate-50 border border-slate-100">
            <div className="flex items-center justify-between text-xs font-semibold text-slate-600 mb-1">
              <span>Redis Queue</span>
              {health?.redis.status === "connected" ? (
                <span className="flex items-center gap-1 text-emerald-600 font-bold">
                  <CheckCircle2 className="w-3.5 h-3.5" /> Connected
                </span>
              ) : (
                <span className="flex items-center gap-1 text-slate-500 font-medium">
                  {health?.redis.status || "Checking..."}
                </span>
              )}
            </div>
            <p className="text-xs text-slate-500">
              Broker for Celery Workers & Task Distribution
            </p>
          </div>
        </div>

        {lastChecked && (
          <div className="text-[11px] text-slate-400 mt-3 text-right">
            Last checked at {lastChecked}
          </div>
        )}
      </div>

      {/* Navigation Placeholders Grid */}
      <div>
        <h2 className="text-base font-bold text-slate-900 mb-4">Platform Workspaces</h2>
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-5">
          {navigationSections.map((section) => {
            const Icon = section.icon;
            return (
              <Link
                key={section.title}
                href={section.href}
                className="group bg-white border border-slate-200 rounded-xl p-5 shadow-sm hover:border-indigo-400 hover:shadow-md transition-all flex flex-col justify-between"
              >
                <div>
                  <div className="flex items-center justify-between mb-3">
                    <div className="w-10 h-10 rounded-lg bg-indigo-50 border border-indigo-100 flex items-center justify-center text-indigo-600 group-hover:bg-indigo-600 group-hover:text-white transition-colors">
                      <Icon className="w-5 h-5" />
                    </div>
                    <span className="text-[10px] font-semibold uppercase px-2 py-0.5 rounded bg-slate-100 text-slate-600">
                      {section.tag}
                    </span>
                  </div>
                  <h3 className="text-sm font-bold text-slate-900 group-hover:text-indigo-600 transition-colors">
                    {section.title}
                  </h3>
                  <p className="mt-2 text-xs text-slate-600 leading-relaxed">
                    {section.description}
                  </p>
                </div>

                <div className="mt-4 pt-3 border-t border-slate-100 flex items-center justify-between text-xs">
                  <span className="text-slate-400 font-medium">{section.status}</span>
                  <span className="text-indigo-600 font-semibold inline-flex items-center gap-1 group-hover:translate-x-0.5 transition-transform">
                    Explore <ArrowRight className="w-3.5 h-3.5" />
                  </span>
                </div>
              </Link>
            );
          })}
        </div>
      </div>
    </div>
  );
}
