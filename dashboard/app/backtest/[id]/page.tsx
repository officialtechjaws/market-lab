"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useMemo, useState } from "react";
import useSWR from "swr";
import { CandleChart } from "@/components/CandleChart";
import { DrawdownChart, EquityChart, MonthlyHeatmap } from "@/components/charts";
import { StatusPill } from "@/components/RunsTable";
import { TradeTable } from "@/components/TradeTable";
import { api, fetcher, inr, num, pct, tone, type Metrics, type RunDetail, type Trade } from "@/lib/api";

export default function RunPage() {
  const { id } = useParams<{ id: string }>();
  const { data: run, error } = useSWR<RunDetail>(`/api/backtests/${id}`, fetcher, {
    refreshInterval: (d) => (!d || d.status === "queued" || d.status === "running" ? 1000 : 0),
  });
  const done = run?.status === "done";
  const { data: trades } = useSWR<Trade[]>(done ? `/api/backtests/${id}/trades` : null, fetcher);

  if (error) return <div className="card text-down">{String(error.message)}</div>;
  if (!run) return <div className="card text-muted">Loading run #{id}…</div>;

  const c = run.config;
  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2 text-xs text-muted">
            <Link href="/runs" className="hover:underline">Saved runs</Link> / #{run.id} <StatusPill s={run.status} />
          </div>
          <h1 className="mt-1 text-2xl font-extrabold tracking-tight">
            {run.strategy.name} <span className="text-base font-semibold text-muted">v{run.strategy.version} · {run.kind === "single" ? "backtest" : run.kind === "grid" ? "grid search" : "walk-forward"}</span>
          </h1>
          <p className="text-sm text-muted">
            {c.symbols.join(", ")} · {c.timeframe} · {c.start ?? "…"} → {c.end ?? "…"} · ₹{inr(c.capital)} · {c.segment} · {c.sizing.mode}
            {" "}· slippage {c.slippage_pct}% · data: {run.data_source} · charges {run.charges_version}
            {Object.keys(c.params ?? {}).length ? ` · params ${JSON.stringify(c.params)}` : ""}
            {run.duration_s != null ? ` · ${run.duration_s}s` : ""}
          </p>
          {run.label && <p className="text-sm font-medium">{run.label}</p>}
        </div>
        <div className="flex gap-2">
          {done && <Link className="btn-ghost" href={`/runs?select=${run.id}`}>Compare…</Link>}
          <Link className="btn-primary" href="/backtest">New backtest</Link>
        </div>
      </div>

      {run.data_source === "sample" && (
        <p className="rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-900">⚠ This run used synthetic sample data. Results demonstrate the engine, not the strategy.</p>
      )}
      {(run.status === "queued" || run.status === "running") && <div className="card animate-pulse text-sm">Running in the sandbox… this page updates by itself.</div>}
      {run.status === "failed" && (
        <div className="card border-red-200 bg-red-50">
          <h2 className="font-bold text-down">✗ The run failed</h2>
          <pre className="mt-2 whitespace-pre-wrap text-xs">{run.error}</pre>
        </div>
      )}

      {done && run.result && (
        <>
          {run.kind === "grid" && <GridResults run={run} />}
          {run.kind === "walkforward" && <WalkForward run={run} />}
          {run.kind !== "grid" && run.metrics && <MetricGrid m={run.metrics} />}
          {run.kind !== "grid" && run.result.equity && (
            <section className="card">
              <h2 className="mb-1 font-bold">{run.kind === "walkforward" ? "Out-of-sample equity (stitched)" : "Equity curve"}</h2>
              <EquityChart equity={run.result.equity} benchmark={run.result.benchmark} />
              {run.result.drawdown && (<><h3 className="label mt-3">Drawdown</h3><DrawdownChart drawdown={run.result.drawdown} /></>)}
            </section>
          )}
          {run.kind === "single" && run.result.monthly && (
            <section className="card"><h2 className="mb-3 font-bold">Monthly returns</h2><MonthlyHeatmap monthly={run.result.monthly} /></section>
          )}
          {run.kind !== "grid" && trades && <Trades run={run} trades={trades} />}
          <Notes run={run} />
        </>
      )}
    </div>
  );
}

function Card({ label, value, sub, cls = "" }: { label: string; value: React.ReactNode; sub?: string; cls?: string }) {
  return (
    <div className="rounded-xl border border-line bg-white px-3.5 py-3">
      <div className="label">{label}</div>
      <div className={`num mt-1 text-lg font-bold ${cls}`}>{value}</div>
      {sub && <div className="text-[11px] text-muted">{sub}</div>}
    </div>
  );
}

function MetricGrid({ m }: { m: Metrics }) {
  return (
    <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3 lg:grid-cols-6">
      <Card label="Net P&L" value={`₹ ${inr(m.net_pnl)}`} sub={`${pct(m.total_return_pct)} on ₹${inr(m.initial_capital)}`} cls={tone(m.net_pnl)} />
      <Card label="CAGR" value={pct(m.cagr_pct)} sub={`${num(m.years, 1)} years`} cls={tone(m.cagr_pct)} />
      <Card label="Max drawdown" value={pct(m.max_drawdown_pct)} sub={`${m.max_drawdown_days} days under water`} cls="text-down" />
      <Card label="Sharpe" value={num(m.sharpe)} sub={`Sortino ${num(m.sortino)} · Calmar ${num(m.calmar)}`} />
      <Card label="Win rate" value={pct(m.win_rate_pct, 1)} sub={`${m.num_trades} trades (${m.long_trades}L / ${m.short_trades}S)`} />
      <Card label="Profit factor" value={num(m.profit_factor)} sub={`payoff ${num(m.payoff_ratio)}`} />
      <Card label="Avg win" value={`₹ ${inr(m.avg_win)}`} cls="text-up" sub={`largest ₹${inr(m.largest_win)}`} />
      <Card label="Avg loss" value={`₹ ${inr(m.avg_loss)}`} cls="text-down" sub={`largest ₹${inr(m.largest_loss)}`} />
      <Card label="Expectancy / trade" value={`₹ ${inr(m.expectancy)}`} cls={tone(m.expectancy)} sub="after charges" />
      <Card label="Exposure" value={pct(m.exposure_pct, 1)} sub={`avg ${num(m.avg_bars_held, 1)} bars held`} />
      <Card label="Charges paid" value={`₹ ${inr(m.total_charges)}`} sub="brokerage, STT, fees, GST…" />
      <Card label="Volatility" value={pct(m.volatility_pct, 1)} sub="annualised" />
    </div>
  );
}

function Trades({ run, trades }: { run: RunDetail; trades: Trade[] }) {
  const symbols = run.config.symbols;
  const [sym, setSym] = useState(symbols[0]);
  const { data } = useSWR<{ candles: { time: number; open: number; high: number; low: number; close: number; volume: number }[]; trades: Trade[] }>(
    `/api/backtests/${run.id}/candles?symbol=${encodeURIComponent(sym)}`, fetcher);
  return (
    <>
      <section className="card">
        <div className="mb-2 flex flex-wrap items-center gap-2">
          <h2 className="font-bold">Trades on the chart</h2>
          <div className="flex flex-wrap gap-1">
            {symbols.map((s) => (
              <button key={s} onClick={() => setSym(s)} className={`rounded-md px-2.5 py-1 text-xs font-semibold ${s === sym ? "bg-ink text-white" : "bg-slate-100"}`}>{s}</button>
            ))}
          </div>
          <span className="ml-auto text-[11px] text-muted">▲ entry (fill bar) · ● exit, green = profit, red = loss</span>
        </div>
        {data ? <CandleChart candles={data.candles} trades={data.trades} /> : <div className="h-[420px] animate-pulse rounded bg-slate-50" />}
      </section>
      <section className="card">
        <h2 className="mb-3 font-bold">Trade log</h2>
        <TradeTable trades={trades} csvHref={`/api/backtests/${run.id}/trades.csv`} onPick={(t) => setSym(t.symbol)} />
      </section>
    </>
  );
}

function GridResults({ run }: { run: RunDetail }) {
  const router = useRouter();
  const rows = run.result?.grid ?? [];
  const keys = useMemo(() => [...new Set(rows.flatMap((r) => Object.keys(r.params)))], [rows]);
  const [busy, setBusy] = useState(false);
  async function runBest(params: Record<string, unknown>) {
    setBusy(true);
    const r = await api.runBacktest({ strategy_version_id: run.strategy.version_id, source: run.data_source,
      config: { ...run.config, params: { ...run.config.params, ...params } }, label: `best of grid #${run.id}` });
    router.push(`/backtest/${r.id}`);
  }
  return (
    <section className="card">
      <h2 className="font-bold">Grid search · {rows.length} combinations, ranked by {run.request.objective}</h2>
      <p className="mb-3 text-xs text-muted">The best in-sample row is usually over-fitted. Confirm it with a walk-forward test before trusting it.</p>
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead className="text-left text-muted"><tr className="border-b border-line">
            <th className="p-2">Rank</th>{keys.map((k) => <th key={k} className="p-2">{k}</th>)}
            <th className="p-2 text-right">Score</th><th className="p-2 text-right">Net ₹</th><th className="p-2 text-right">Sharpe</th>
            <th className="p-2 text-right">Max DD</th><th className="p-2 text-right">Trades</th><th className="p-2 text-right">Win %</th><th className="p-2" />
          </tr></thead>
          <tbody>
            {rows.map((r, i) => (
              <tr key={i} className={`border-b border-line/70 ${i === 0 ? "bg-blue-50/60" : ""}`}>
                <td className="p-2 font-semibold">{i + 1}</td>
                {keys.map((k) => <td key={k} className="num p-2">{String(r.params[k] ?? "")}</td>)}
                <td className="num p-2 text-right">{num(r.score, 3)}</td>
                <td className={`num p-2 text-right ${tone(r.metrics.net_pnl)}`}>{inr(r.metrics.net_pnl)}</td>
                <td className="num p-2 text-right">{num(r.metrics.sharpe)}</td>
                <td className="num p-2 text-right">{pct(r.metrics.max_drawdown_pct, 1)}</td>
                <td className="num p-2 text-right">{r.metrics.num_trades ?? "—"}</td>
                <td className="num p-2 text-right">{pct(r.metrics.win_rate_pct, 1)}</td>
                <td className="p-2 text-right">{r.error ? <span className="text-down" title={r.error}>error</span> :
                  <button className="text-brand hover:underline disabled:opacity-40" disabled={busy} onClick={() => runBest(r.params)}>full run →</button>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function WalkForward({ run }: { run: RunDetail }) {
  const w = run.result?.windows ?? [];
  return (
    <section className="card">
      <h2 className="font-bold">Walk-forward windows</h2>
      <p className="mb-3 text-xs text-muted">Each row: the grid is optimised on the in-sample period, then the winner trades the next out-of-sample period unchanged. Only out-of-sample results go into the equity curve and metrics below.</p>
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead className="text-left text-muted"><tr className="border-b border-line">
            <th className="p-2">In-sample</th><th className="p-2">Out-of-sample</th><th className="p-2">Chosen params</th>
            <th className="p-2 text-right">IS score</th><th className="p-2 text-right">OOS net ₹</th><th className="p-2 text-right">OOS Sharpe</th><th className="p-2 text-right">OOS trades</th>
          </tr></thead>
          <tbody>
            {w.map((x, i) => (
              <tr key={i} className="border-b border-line/70">
                <td className="p-2 whitespace-nowrap">{x.is_start} → {x.is_end}</td>
                <td className="p-2 whitespace-nowrap">{x.oos_start} → {x.oos_end}</td>
                <td className="num p-2">{x.best_params ? JSON.stringify(x.best_params) : <span className="text-muted">{x.note}</span>}</td>
                <td className="num p-2 text-right">{num(x.is_score, 3)}</td>
                <td className={`num p-2 text-right ${tone(x.oos?.net_pnl)}`}>{inr(x.oos?.net_pnl)}</td>
                <td className="num p-2 text-right">{num(x.oos?.sharpe)}</td>
                <td className="num p-2 text-right">{x.oos?.num_trades ?? "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function Notes({ run }: { run: RunDetail }) {
  const r = run.result;
  const [showCode, setShowCode] = useState(false);
  if (!r) return null;
  return (
    <section className="card space-y-3 text-sm">
      <h2 className="font-bold">Run details</h2>
      {!!r.warnings?.length && <ul className="list-disc space-y-1 pl-5 text-amber-800">{r.warnings.map((w, i) => <li key={i}>{w}</li>)}</ul>}
      {r.counters && <p className="text-xs text-muted">Signals {r.counters.signals} · ignored {r.counters.ignored_signals} · orders {r.counters.orders} · not enough cash {r.counters.rejected_no_cash}</p>}
      {r.sandbox && <p className="text-xs text-muted">Sandbox: network namespace {r.sandbox.network_namespace ? "on" : "off (process-level blocks only)"} · resource limits {r.sandbox.rlimits ? "on" : "off"}</p>}
      {!!r.logs?.length && (
        <details><summary className="cursor-pointer text-xs font-semibold">Strategy log ({r.logs.length})</summary>
          <pre className="mt-2 max-h-64 overflow-auto rounded bg-slate-50 p-2 text-[11px]">{r.logs.join("\n")}</pre></details>
      )}
      {r.stdout && (
        <details><summary className="cursor-pointer text-xs font-semibold">print() output</summary>
          <pre className="mt-2 max-h-64 overflow-auto rounded bg-slate-50 p-2 text-[11px]">{r.stdout}</pre></details>
      )}
      <button className="text-xs font-semibold text-brand" onClick={() => setShowCode((s) => !s)}>{showCode ? "Hide" : "Show"} the exact strategy code used (v{run.strategy.version})</button>
      {showCode && <pre className="max-h-96 overflow-auto rounded bg-slate-900 p-3 text-[11px] text-slate-100">{run.code}</pre>}
    </section>
  );
}
