"use client";

import React from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  Brain,
  Database,
  PenTool,
  CheckSquare,
  BarChart3,
  Cpu,
  Layers,
  FileText,
} from "lucide-react";
import { cn } from "@/lib/utils";

interface NavItem {
  name: string;
  href: string;
  icon: React.ComponentType<{ className?: string }>;
  badge?: string;
}

const navigationItems: NavItem[] = [
  { name: "Platform Overview", href: "/", icon: Layers },
  { name: "Brain Dashboard", href: "/brain", icon: Brain },
  { name: "Knowledge Sources", href: "/knowledge", icon: Database },
  { name: "Marketing Studio", href: "/marketing-studio", icon: PenTool, badge: "Initial Agent" },
  { name: "Blog Writer", href: "/blog", icon: FileText, badge: "Demo" },
  { name: "Review Queue", href: "/review-queue", icon: CheckSquare },
  { name: "Analytics", href: "/analytics", icon: BarChart3 },
];

export function Sidebar() {
  const pathname = usePathname();

  return (
    <aside className="hidden md:flex w-64 shrink-0 border-r border-slate-200 bg-white flex-col h-screen select-none sticky top-0">
      {/* Brand Header */}
      <div className="h-16 flex items-center px-6 border-b border-slate-200 gap-3">
        <div className="w-9 h-9 rounded-lg bg-indigo-600 flex items-center justify-center text-white shadow-sm shadow-indigo-200">
          <Cpu className="w-5 h-5" />
        </div>
        <div>
          <h1 className="font-bold text-slate-900 text-sm leading-tight tracking-tight">Evolutyz AI</h1>
          <p className="text-[11px] text-slate-500 font-medium">Marketing Platform</p>
        </div>
      </div>

      {/* Principle Banner */}
      <div className="px-4 py-3 mx-4 my-3 bg-indigo-50/60 rounded-lg border border-indigo-100">
        <div className="flex items-center gap-1.5 text-indigo-700 font-semibold text-xs mb-0.5">
          <Brain className="w-3.5 h-3.5" />
          <span>Core Principle</span>
        </div>
        <p className="text-[11px] text-indigo-900/80 leading-relaxed">
          <strong>Thin Agents, Fat Brain.</strong> Deterministic harness controls agent access & execution.
        </p>
      </div>

      {/* Navigation List */}
      <nav className="flex-1 px-3 py-2 space-y-1 overflow-y-auto">
        <div className="px-3 py-1.5 text-[10px] font-bold uppercase tracking-wider text-slate-400">
          Navigation
        </div>
        {navigationItems.map((item) => {
          const Icon = item.icon;
          const isActive = pathname === item.href || (item.href !== "/" && pathname.startsWith(item.href + "/"));
          return (
            <Link
              key={item.name}
              href={item.href}
              className={cn(
                "flex items-center justify-between px-3 py-2 rounded-lg text-sm font-medium transition-colors",
                isActive
                  ? "bg-indigo-50 text-indigo-700 font-semibold"
                  : "text-slate-600 hover:bg-slate-50 hover:text-slate-900"
              )}
            >
              <div className="flex items-center gap-3">
                <Icon
                  className={cn(
                    "w-4 h-4",
                    isActive ? "text-indigo-600" : "text-slate-400"
                  )}
                />
                <span>{item.name}</span>
              </div>
              {item.badge && (
                <span className="text-[10px] uppercase font-semibold px-1.5 py-0.5 rounded bg-indigo-100 text-indigo-700">
                  {item.badge}
                </span>
              )}
            </Link>
          );
        })}
      </nav>

      {/* Footer Info */}
      <div className="p-4 border-t border-slate-200 text-xs text-slate-500 bg-slate-50/50">
        <div className="flex items-center justify-between">
          <span className="font-medium text-slate-600">Foundation v0.1.0</span>
          <span className="inline-flex items-center px-1.5 py-0.5 rounded text-[10px] font-medium bg-emerald-100 text-emerald-800">
            Active
          </span>
        </div>
        <p className="text-[11px] text-slate-400 mt-1">Evolutyz Brain &copy; 2026</p>
      </div>
    </aside>
  );
}

