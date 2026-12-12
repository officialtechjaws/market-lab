"use client";

import Link from "next/link";
import useSWR from "swr";
import { RunsTable } from "@/components/RunsTable";
import { fetcher, type RunSummary, type StrategyItem } from "@/lib/api";

export default function Overview() {
  const { data: runs } = useSWR<RunSummary[]>("/api/backtests?limit=500", fetcher);
  const { data: strategies } = useSWR<StrategyItem[]>("/api/strategies", fetcher);
  const done = runs?.filter((r) => r.status === "done") ?? [];
  const tested = new Set(done.map((r) => r.strategy.id));

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-2xl font-extrabold tracking-tight">Overview</h1>
        <p className="text-sm text-muted">Phase 2: backtesting. Live P&amp;L, open positions and agents appear here from Phase 3 (paper trading first).</p>
      </div>

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Tile label="P&L today" value="—" sub="no agents running yet" />
        <Tile label="Open positions" value="0" sub="paper mode" />
        <Tile label="Strategies" value={String(strategies?.length ?? "…")} sub={`${tested.size} with a saved backtest`} />
        <Tile label="Backtests run" value={String(done.length)} sub={`${runs?.filter((r) => r.status === "failed").length ?? 0} failed`} />
      </div>

      <div className="grid gap-5 lg:grid-cols-3">
        <Step n={1} title="Write or upload a strategy" href="/strategies" cta="Strategies →">
          Start from the template or the EMA / RSI examples. Code runs in a sandbox and every save is a new version.
        </Step>
        <Step n={2} title="Backtest it" href="/backtest" cta="Backtest →">
          Pick symbols, timeframe, dates, capital, sizing, slippage and charges. Try grid search and walk-forward.
        </Step>
        <Step n={3} title="Compare runs" href="/runs" cta="Saved runs →">
          Put runs side by side. Only strategies with a saved backtest can be given to an agent (Phase 3).
        </Step>
      </div>

      <section className="card">
        <h2 className="mb-3 font-bold">Latest backtests</h2>
        <RunsTable limit={8} />
      </section>
    </div>
  );
}

function Tile({ label, value, sub }: { label: string; value: string; sub: string }) {
  return (
    <div className="card">
      <div className="label">{label}</div>
      <div className="num mt-1 text-2xl font-extrabold">{value}</div>
      <div className="text-xs text-muted">{sub}</div>
    </div>
  );
}

function Step({ n, title, href, cta, children }: { n: number; title: string; href: string; cta: string; children: React.ReactNode }) {
  return (
    <div className="card flex flex-col">
      <div className="flex items-center gap-2"><span className="grid h-7 w-7 place-items-center rounded-full bg-brand text-sm font-bold text-white">{n}</span><h3 className="font-bold">{title}</h3></div>
      <p className="mt-2 flex-1 text-sm text-muted">{children}</p>
      <Link href={href} className="mt-3 text-sm font-semibold text-brand hover:underline">{cta}</Link>
    </div>
  );
}
