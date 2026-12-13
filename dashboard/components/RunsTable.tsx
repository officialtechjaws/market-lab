"use client";

import Link from "next/link";
import useSWR from "swr";
import { fetcher, inr, num, pct, tone, type RunSummary } from "@/lib/api";

export function StatusPill({ s }: { s: RunSummary["status"] }) {
  const cls = { queued: "bg-slate-100 text-slate-700", running: "bg-blue-100 text-blue-800", done: "bg-emerald-100 text-emerald-800", failed: "bg-red-100 text-red-800" }[s];
  const icon = { queued: "…", running: "◔", done: "✓", failed: "✗" }[s];
  return <span className={`rounded-full px-2 py-0.5 text-[11px] font-bold ${cls}`}>{icon} {s}</span>;
}

export function RunsTable({ limit = 200, selected, onToggle }: { limit?: number; selected?: number[]; onToggle?: (id: number) => void }) {
  const { data: runs } = useSWR<RunSummary[]>(`/api/backtests?limit=${limit}`, fetcher, {
    refreshInterval: (d) => (d?.some((r) => r.status === "queued" || r.status === "running") ? 1500 : 10000),
  });
  if (!runs) return <p className="text-sm text-muted">Loading…</p>;
  if (!runs.length) return <p className="text-sm text-muted">No runs yet.</p>;
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-xs">
        <thead className="text-left text-muted">
          <tr className="border-b border-line">
            {onToggle && <th className="p-2" />}
            <th className="p-2">#</th><th className="p-2">Strategy</th><th className="p-2">Type</th><th className="p-2">Symbols · TF</th>
            <th className="p-2">Status</th><th className="p-2 text-right">Net P&amp;L ₹</th><th className="p-2 text-right">CAGR</th>
            <th className="p-2 text-right">Sharpe</th><th className="p-2 text-right">Max DD</th><th className="p-2 text-right">Trades</th><th className="p-2">When</th>
          </tr>
        </thead>
        <tbody>
          {runs.map((r) => (
            <tr key={r.id} className="border-b border-line/70 hover:bg-slate-50">
              {onToggle && (
                <td className="p-2"><input type="checkbox" disabled={r.status !== "done"} checked={selected?.includes(r.id) ?? false} onChange={() => onToggle(r.id)} aria-label={`select run ${r.id}`} /></td>
              )}
              <td className="p-2"><Link className="font-semibold text-brand hover:underline" href={`/backtest/${r.id}`}>{r.id}</Link></td>
              <td className="p-2">
                <Link href={`/backtest/${r.id}`} className="hover:underline">{r.strategy.name} <span className="text-muted">v{r.strategy.version}</span></Link>
                {r.label && <div className="text-[11px] text-muted">{r.label}</div>}
              </td>
              <td className="p-2">{r.kind}</td>
              <td className="p-2">{r.config.symbols.join(", ").slice(0, 40)} · {r.config.timeframe} <span className="text-muted">({r.data_source})</span></td>
              <td className="p-2"><StatusPill s={r.status} /></td>
              <td className={`num p-2 text-right ${tone(r.metrics?.net_pnl)}`}>{inr(r.metrics?.net_pnl)}</td>
              <td className="num p-2 text-right">{pct(r.metrics?.cagr_pct, 1)}</td>
              <td className="num p-2 text-right">{num(r.metrics?.sharpe)}</td>
              <td className="num p-2 text-right">{pct(r.metrics?.max_drawdown_pct, 1)}</td>
              <td className="num p-2 text-right">{r.metrics?.num_trades ?? "—"}</td>
              <td className="whitespace-nowrap p-2 text-muted">{r.created_at?.slice(0, 16).replace("T", " ")}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
