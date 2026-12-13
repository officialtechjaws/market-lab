"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useState } from "react";
import useSWR from "swr";
import { firm, type Approval, type FirmStatus } from "@/lib/firm";
import { fetcher, inr, tone } from "@/lib/api";
import { LiveDot, LiveProvider, useRefresh } from "@/lib/live";

const NAV: { href: string; label: string; soon?: string; badge?: "approvals" }[] = [
  { href: "/", label: "Overview" },
  { href: "/backtest", label: "Backtest" },
  { href: "/runs", label: "Saved runs & compare" },
  { href: "/strategies", label: "Strategies" },
  { href: "/agents", label: "Agents & paper trading" },
  { href: "/approvals", label: "Approval queue", badge: "approvals" },
  { href: "/orders", label: "Orders & positions" },
  { href: "/risk", label: "Risk settings" },
  { href: "/live", label: "Live trading" },
  { href: "/audit", label: "Activity & audit log" },
];

const RESEARCH = process.env.NEXT_PUBLIC_RESEARCH_URL ?? "http://localhost:8810";

export function Shell({ children }: { children: React.ReactNode }) {
  const path = usePathname();
  if (path.startsWith("/login")) return <main className="mx-auto max-w-[1500px] p-4 md:p-6">{children}</main>;
  return <LiveProvider><Frame>{children}</Frame></LiveProvider>;
}

function Frame({ children }: { children: React.ReactNode }) {
  const path = usePathname();
  const [open, setOpen] = useState(false);
  const { data: health, error } = useSWR<{ mode: string; version: string }>("/api/health", fetcher, { refreshInterval: useRefresh(15000) });
  const { data: auth } = useSWR<{ enabled: boolean; logged_in: boolean }>("/api/auth/status", fetcher);
  const { data: st } = useSWR<FirmStatus>("/api/firm/status", fetcher, { refreshInterval: useRefresh(3000) });
  const { data: pending } = useSWR<Approval[]>("/api/approvals?status=pending", fetcher, { refreshInterval: useRefresh(3000) });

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
                className={`flex items-center justify-between rounded-lg px-3 py-2 text-sm font-medium ${active ? "bg-slate-700 text-white" : "hover:bg-slate-800"}`}>
                {n.label}
                {n.badge && !!pending?.length && <span className="rounded-full bg-amber-400 px-2 text-xs font-bold text-slate-900">{pending.length}</span>}
              </Link>
            );
          })}
          {auth?.enabled && (
            <button className="mt-2 rounded-lg px-3 py-2 text-left text-sm text-slate-300 hover:bg-slate-800"
              onClick={async () => { await firm.logout(); location.href = "/login"; }}>Log out</button>
          )}
          <a href={RESEARCH} target="_blank" rel="noreferrer" className="mt-4 rounded-lg px-3 py-2 text-sm text-slate-300 hover:bg-slate-800">
            Research (Market Lab) ↗
          </a>
        </nav>
      </aside>

      <div className="min-w-0">
        <header className="sticky top-0 z-20 flex items-center gap-2 sm:gap-3 border-b border-line bg-white/90 px-4 py-2.5 backdrop-blur md:px-6">
          <button className="btn-ghost px-2.5 py-1.5 md:hidden" onClick={() => setOpen((o) => !o)} aria-label="Menu">☰</button>
          <ModeBadge mode={health?.mode} offline={!!error} />
          {st?.halted && <Link href="/risk" className="rounded-full bg-red-600 px-3 py-1 text-xs font-bold text-white">HALTED</Link>}
          {st?.running && <span className="hidden rounded-full bg-blue-100 px-3 py-1 text-xs font-bold text-blue-800 sm:inline">AGENTS RUNNING</span>}
          {!!pending?.length && (
            <Link href="/approvals" className="whitespace-nowrap rounded-full bg-amber-400 px-3 py-1 text-xs font-bold text-slate-900">
              {pending.length}<span className="hidden sm:inline"> to approve</span>
            </Link>
          )}
          <LiveDot />
          {st && (
            <span className="hidden text-xs lg:inline">
              <span className="text-muted">Equity</span> <b className="num">₹{inr(st.funds.equity)}</b>
              <span className="ml-3 text-muted">Today</span> <b className={`num ${tone(st.day_pnl)}`}>₹{inr(st.day_pnl)}</b>
            </span>
          )}
          <div className="ml-auto" />
          <KillSwitch halted={!!st?.halted} />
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
    <Link href="/live" className={`whitespace-nowrap rounded-full px-3 py-1 text-xs font-bold ${live ? "bg-red-600 text-white" : "bg-emerald-100 text-emerald-800"}`}>
      {live ? "LIVE TRADING" : "PAPER MODE"}
    </Link>
  );
}

function KillSwitch({ halted }: { halted: boolean }) {
  const [open, setOpen] = useState(false);
  const [typed, setTyped] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const fire = async () => {
    setBusy(true);
    try {
      const r = await firm.kill(reason);
      setMsg(`Done: ${r.cancelled_orders} orders cancelled, ${r.squared_off} positions squared off, all agents stopped.` +
        (r.positions_left.length ? ` NOT FLAT: ${r.positions_left.join(", ")}` : "") + (r.errors.length ? ` Errors: ${r.errors.join("; ")}` : ""));
      setTyped("");
    } catch (e) {
      setMsg(`Kill switch failed: ${(e as Error).message}`);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="relative shrink-0">
      <button aria-label="Kill switch" onClick={() => { setOpen(true); setMsg(null); }}
        className={`whitespace-nowrap rounded-lg px-3 py-2 text-sm font-extrabold tracking-wide text-white shadow-md ring-2 md:px-6 ${halted ? "bg-red-900 ring-red-400" : "bg-red-600 ring-red-300 hover:bg-red-700"}`}
        title="Kill switch: cancel all orders, square off all positions, stop all agents">
        ■ KILL<span className="hidden sm:inline"> SWITCH</span>
      </button>
      {open && (
        <div className="fixed inset-0 z-40 flex items-start justify-center bg-slate-900/50 p-4 pt-24" onClick={() => !busy && setOpen(false)}>
          <div className="w-full max-w-md rounded-xl border-4 border-red-600 bg-white p-5 shadow-2xl" onClick={(e) => e.stopPropagation()}>
            <div className="text-lg font-extrabold text-red-700">Stop everything now?</div>
            <ul className="mt-2 list-disc pl-5 text-sm text-slate-700">
              <li>cancel every pending order</li>
              <li>square off every open position at market</li>
              <li>stop and disable all agents; reject pending approvals</li>
              <li>block trading until you reset it (Risk settings page)</li>
            </ul>
            {msg ? (
              <div className="mt-4 rounded-lg bg-slate-100 p-3 text-sm">{msg}</div>
            ) : (
              <>
                <label className="label mt-4 block">Reason (for the audit log)</label>
                <input className="input mt-1" value={reason} onChange={(e) => setReason(e.target.value)} placeholder="optional" />
                <label className="label mt-3 block">Type KILL to confirm</label>
                <input className="input mt-1 font-mono" value={typed} onChange={(e) => setTyped(e.target.value)} autoFocus />
              </>
            )}
            <div className="mt-4 flex justify-end gap-2">
              <button className="btn-ghost" onClick={() => setOpen(false)} disabled={busy}>{msg ? "Close" : "Cancel"}</button>
              {!msg && (
                <button className="btn bg-red-600 text-white hover:bg-red-700" disabled={typed !== "KILL" || busy} onClick={fire}>
                  {busy ? "Stopping…" : "■ KILL"}
                </button>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
