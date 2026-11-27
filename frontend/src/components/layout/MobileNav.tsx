"use client";

import React from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { FileText, Layers } from "lucide-react";
import { cn } from "@/lib/utils";

/** The sidebar is hidden on small screens; this strip keeps the main places reachable. */
export function MobileNav() {
  const pathname = usePathname();
  const items = [{ name: "Overview", href: "/", icon: Layers }, { name: "Blog Writer", href: "/blog", icon: FileText }];
  return (
    <nav aria-label="Main" className="flex gap-2 border-b border-slate-200 bg-white px-4 py-2 md:hidden">
      {items.map((i) => {
        const active = i.href === "/" ? pathname === "/" : pathname.startsWith(i.href);
        const Icon = i.icon;
        return (
          <Link key={i.href} href={i.href} className={cn("inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-sm font-medium",
            active ? "bg-indigo-50 text-indigo-700" : "text-slate-600 hover:bg-slate-50")}>
            <Icon className="h-4 w-4" />{i.name}
          </Link>
        );
      })}
    </nav>
  );
}
