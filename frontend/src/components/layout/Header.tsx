"use client";

import React from "react";
import { ShieldCheck, Activity } from "lucide-react";

interface HeaderProps {
  title?: string;
}

export function Header({ title = "Evolutyz AI Marketing Platform" }: HeaderProps) {
  return (
    <header className="h-16 border-b border-slate-200 bg-white flex items-center justify-between px-4 md:px-8 sticky top-0 z-10">
      <div className="flex items-center gap-3">
        <h2 className="truncate text-base md:text-lg font-semibold text-slate-800">{title}</h2>
        <span className="hidden sm:inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-xs font-medium bg-indigo-50 text-indigo-700 border border-indigo-200">
          <ShieldCheck className="w-3.5 h-3.5 text-indigo-600" />
          Harness Protected
        </span>
      </div>

      <div className="flex items-center gap-4">
        <div className="hidden lg:flex items-center gap-2 text-xs text-slate-600 bg-slate-50 border border-slate-200 px-3 py-1.5 rounded-md">
          <Activity className="w-3.5 h-3.5 text-emerald-500 animate-pulse" />
          <span>Architecture: <strong>Thin Agents, Fat Brain</strong></span>
        </div>
      </div>
    </header>
  );
}

