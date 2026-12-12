"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useState } from "react";
import useSWR from "swr";
import { fetcher } from "@/lib/api";

const NAV: { href: string; label: string; soon?: string }[] = [
  { href: "/", label: "Overview" },
  { href: "/backtest", label: "Backtest" },
  { href: "/runs", label: "Saved runs & compare" },
  { href: "/strategies", label: "Strategies" },
  { href: "/agents", label: "Agents", soon: "Phase 3" },
  { href: "/approvals", label: "Approval queue", soon: "Phase 3" },
  { href: "/orders", label: "Orders & positions", soon: "Phase 4" },
];

const RESEARCH = process.env.NEXT_PUBLIC_RESEARCH_URL ?? "http://localhost:8810";

export function Shell({ children }: { children: React.ReactNode }) {
  const path = usePathname();
  const [open, setOpen] = useState(false);
  const { data: health, error } = useSWR<{ mode: string; version: string }>("/api/health", fetcher, { refreshInterval: 15000 });

  return (
    <div className="min-h-screen md:grid md:grid-cols-[230px_1fr]">
      <aside className={`${open ? "block" : "hidden"} border-r border-line bg-slate-900 text-slate-200 md:block`}>
        <div className="px-5 py-5">
          <div className="text-lg font-extrabold tracking-tight text-white">AI Firm</div>
          <div className="text-xs text-slate-400">on Market Lab</div>
        </div>
        <nav className="flex flex-col gap-0.5 px-3 pb-6">
          {NAV.map((n) => {
            const active = n.href === "/" ? path === "/" : path.startsWith(n.href);
            return n.soon ? (
              <span key={n.href} className="flex items-center justify-between rounded-lg px-3 py-2 text-sm text-slate-500">
                {n.label}<span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px]">{n.soon}</span>
              </span>
            ) : (
              <Link key={n.href} href={n.href} onClick={() => setOpen(false)}
                className={`rounded-lg px-3 py-2 text-sm font-medium ${active ? "bg-slate-700 text-white" : "hover:bg-slate-800"}`}>
                {n.label}
              </Link>
            );
          })}
          <a href={RESEARCH} target="_blank" rel="noreferrer" className="mt-4 rounded-lg px-3 py-2 text-sm text-slate-300 hover:bg-slate-800">
            Research (Market Lab) ↗
          </a>
        </nav>
      </aside>

      <div className="min-w-0">
        <header className="sticky top-0 z-20 flex items-center gap-3 border-b border-line bg-white/90 px-4 py-2.5 backdrop-blur md:px-6">
          <button className="btn-ghost px-2.5 py-1.5 md:hidden" onClick={() => setOpen((o) => !o)} aria-label="Menu">☰</button>
          <ModeBadge mode={health?.mode} offline={!!error} />
          <div className="ml-auto" />
          <KillSwitch />
        </header>
        <main className="mx-auto max-w-[1500px] p-4 md:p-6">{children}</main>
      </div>
    </div>
  );
}

function ModeBadge({ mode, offline }: { mode?: string; offline: boolean }) {
  if (offline) return <span className="rounded-full bg-amber-100 px-3 py-1 text-xs font-bold text-amber-800">API OFFLINE</span>;
  if (!mode) return <span className="text-xs text-muted">connecting…</span>;
  const live = mode === "live";
  return (
    <span className={`rounded-full px-3 py-1 text-xs font-bold ${live ? "bg-red-600 text-white" : "bg-emerald-100 text-emerald-800"}`}>
      {live ? "LIVE TRADING" : "PAPER MODE"}
    </span>
  );
}

function KillSwitch() {
  const [msg, setMsg] = useState<string | null>(null);
  return (
    <div className="relative">
      <button
        onClick={() => setMsg("No agents or orders are running yet: the kill switch is wired up in Phase 3 (cancel all orders, square off, stop agents).")}
        className="rounded-lg bg-red-600 px-4 py-2 text-sm font-extrabold tracking-wide text-white shadow-md ring-2 ring-red-300 hover:bg-red-700 md:px-6"
        title="Kill switch: cancel all orders, square off all positions, stop all agents">
        ■ KILL SWITCH
      </button>
      {msg && (
        <div className="absolute right-0 top-12 z-30 w-72 rounded-lg border border-line bg-white p-3 text-xs shadow-lg" onClick={() => setMsg(null)}>
          {msg}
        </div>
      )}
    </div>
  );
}
