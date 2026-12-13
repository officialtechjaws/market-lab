"use client";

import { useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import useSWR from "swr";
import { CompareChart, SERIES } from "@/components/charts";
import { RunsTable } from "@/components/RunsTable";
import { fetcher, inr, num, pct, tone, type Metrics, type Point, type RunConfig } from "@/lib/api";

type CompareRow = { id: number; kind: string; label: string; strategy: { name: string; version: number }; config: RunConfig; metrics: Metrics | null; data_source: string; equity: Point[] };

const ROWS: { key: keyof Metrics; label: string; fmt: (v: number | null) => string; good?: "high" | "low" }[] = [
  { key: "net_pnl", label: "Net P&L ₹", fmt: (v) => inr(v), good: "high" },
  { key: "total_return_pct", label: "Total return", fmt: (v) => pct(v), good: "high" },
  { key: "cagr_pct", label: "CAGR", fmt: (v) => pct(v), good: "high" },
  { key: "sharpe", label: "Sharpe", fmt: (v) => num(v), good: "high" },
  { key: "sortino", label: "Sortino", fmt: (v) => num(v), good: "high" },
  { key: "max_drawdown_pct", label: "Max drawdown", fmt: (v) => pct(v), good: "high" },
  { key: "win_rate_pct", label: "Win rate", fmt: (v) => pct(v, 1), good: "high" },
  { key: "profit_factor", label: "Profit factor", fmt: (v) => num(v), good: "high" },
  { key: "expectancy", label: "Expectancy ₹", fmt: (v) => inr(v), good: "high" },
  { key: "avg_win", label: "Avg win ₹", fmt: (v) => inr(v) },
  { key: "avg_loss", label: "Avg loss ₹", fmt: (v) => inr(v) },
  { key: "num_trades", label: "Trades", fmt: (v) => String(v ?? "—") },
  { key: "exposure_pct", label: "Exposure", fmt: (v) => pct(v, 1) },
  { key: "total_charges", label: "Charges ₹", fmt: (v) => inr(v), good: "low" },
];

function Inner() {
  const sp = useSearchParams();
  const [sel, setSel] = useState<number[]>(() => (sp.get("select") ?? "").split(",").filter(Boolean).map(Number));
  const toggle = (id: number) => setSel((s) => (s.includes(id) ? s.filter((x) => x !== id) : s.length >= 8 ? s : [...s, id]));
  const { data } = useSWR<CompareRow[]>(sel.length >= 2 ? `/api/compare?ids=${sel.join(",")}` : null, fetcher);

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-2xl font-extrabold tracking-tight">Saved runs</h1>
        <p className="text-sm text-muted">Every run is stored with the exact strategy version, parameters, charges table and results. Tick 2 to 8 finished runs to compare them side by side.</p>
      </div>

      {sel.length >= 2 && data && (
        <section className="card space-y-4">
          <div className="flex items-center justify-between">
            <h2 className="font-bold">Comparison</h2>
            <button className="btn-ghost py-1 text-xs" onClick={() => setSel([])}>Clear selection</button>
          </div>
          <div>
            <h3 className="label">Equity, indexed to 100 at each run&apos;s start</h3>
            <CompareChart runs={data.map((r) => ({ id: r.id, name: `${r.strategy.name}${r.label ? ` · ${r.label}` : ""}`, equity: r.equity }))} />
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead>
                <tr className="border-b border-line text-left">
                  <th className="p-2 text-muted">Metric</th>
                  {data.map((r, i) => (
                    <th key={r.id} className="p-2 text-right">
                      <span className="mr-1 inline-block h-2.5 w-2.5 rounded-sm align-middle" style={{ background: SERIES[i % SERIES.length] }} />
                      #{r.id} {r.strategy.name} v{r.strategy.version}
                      <div className="font-normal text-muted">{r.config.symbols.join(", ").slice(0, 30)} · {r.config.timeframe} · {r.data_source}</div>
                      {Object.keys(r.config.params).length > 0 && <div className="num font-normal text-muted">{JSON.stringify(r.config.params)}</div>}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {ROWS.map((row) => {
                  const vals = data.map((r) => (r.metrics?.[row.key] as number | null) ?? null);
                  const valid = vals.filter((v): v is number => v != null);
                  const best = row.good && valid.length > 1 ? (row.good === "high" ? Math.max(...valid) : Math.min(...valid)) : null;
                  return (
                    <tr key={row.key} className="border-b border-line/70">
                      <td className="p-2 font-medium">{row.label}</td>
                      {vals.map((v, i) => (
                        <td key={i} className={`num p-2 text-right ${["net_pnl", "expectancy", "cagr_pct", "total_return_pct"].includes(row.key) ? tone(v) : ""} ${v != null && v === best ? "font-extrabold underline decoration-2 underline-offset-4" : ""}`}>
                          {row.fmt(v)}
                        </td>
                      ))}
                    </tr>
                  );
                })}
              </tbody>
            </table>
            <p className="mt-2 text-[11px] text-muted">Underlined = best in the row.</p>
          </div>
        </section>
      )}

      <section className="card">
        <RunsTable selected={sel} onToggle={toggle} />
      </section>
    </div>
  );
}

export default function RunsPage() {
  return <Suspense fallback={<div className="card">Loading…</div>}><Inner /></Suspense>;
}
