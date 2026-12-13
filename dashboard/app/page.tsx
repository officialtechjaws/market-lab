"use client";

import Link from "next/link";
import useSWR from "swr";
import { RunsTable } from "@/components/RunsTable";
import { fetcher, inr, tone, type RunSummary, type StrategyItem } from "@/lib/api";
import { type Activity, type Approval, type FirmStatus, istTime } from "@/lib/firm";
import { useRefresh } from "@/lib/live";

export default function Overview() {
  const { data: runs } = useSWR<RunSummary[]>("/api/backtests?limit=500", fetcher);
  const { data: strategies } = useSWR<StrategyItem[]>("/api/strategies", fetcher);
  const done = runs?.filter((r) => r.status === "done") ?? [];
  const tested = new Set(done.map((r) => r.strategy.id));
  const { data: st } = useSWR<FirmStatus>("/api/firm/status", fetcher, { refreshInterval: useRefresh(3000) });
  const { data: pending } = useSWR<Approval[]>("/api/approvals?status=pending", fetcher, { refreshInterval: useRefresh(3000) });
  const { data: feed } = useSWR<Activity[]>("/api/activity?limit=12", fetcher, { refreshInterval: useRefresh(3000) });
  const openPos = st ? Math.round(st.funds.exposure) : 0;

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-2xl font-extrabold tracking-tight">Overview</h1>
        <p className="text-sm text-muted">{st?.mode === "live" ? <b className="text-red-700">LIVE: real orders go to FYERS.</b> : "Paper trading: no real orders are placed. Live trading is armed on the Live trading page."}</p>
      </div>

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">
        <Tile label="P&L today ₹" value={st ? inr(st.day_pnl) : "…"} sub={st ? `total ${inr(st.total_pnl)} · equity ${inr(st.funds.equity)}` : ""} cls={tone(st?.day_pnl)} />
        <Tile label="Exposure ₹" value={inr(openPos)} sub={st?.running ? `agents running · ${istTime(st.sim_time)}` : st?.halted ? "HALTED by kill switch" : "agents paused"} />
        <Tile label="Waiting for you" value={String(pending?.length ?? 0)} sub="approval requests" cls={pending?.length ? "text-amber-600" : ""} />
        <Tile label="Strategies" value={String(strategies?.length ?? "…")} sub={`${tested.size} with a saved backtest`} />
        <Tile label="Backtests run" value={String(done.length)} sub={`${runs?.filter((r) => r.status === "failed").length ?? 0} failed`} />
      </div>

      <div className="grid gap-5 lg:grid-cols-4">
        <Step n={1} title="Write or upload a strategy" href="/strategies" cta="Strategies →">
          Start from the template or the EMA / RSI examples. Code runs in a sandbox and every save is a new version.
        </Step>
        <Step n={2} title="Backtest it" href="/backtest" cta="Backtest →">
          Pick symbols, timeframe, dates, capital, sizing, slippage and charges. Try grid search and walk-forward.
        </Step>
        <Step n={3} title="Compare runs" href="/runs" cta="Saved runs →">
          Put runs side by side. A strategy can paper trade any time, but it can only go live with a saved backtest.
        </Step>
        <Step n={4} title="Give it to an agent" href="/agents" cta="Agents →">
          Agents propose trades, the risk manager decides (10% daily loss limit, 30% profit target), you approve sure trades.
        </Step>
      </div>

      <section className="card">
        <div className="mb-2 flex items-center"><h2 className="font-bold">Latest activity</h2><Link href="/audit" className="ml-auto text-sm text-brand">all →</Link></div>
        <ul className="space-y-1 text-xs">
          {feed?.map((e) => <li key={e.id}><span className="num text-muted">{istTime(e.ts)}</span> <b className="num">{e.agent_id}</b> {e.message}</li>)}
          {feed?.length === 0 && <li className="text-muted">Nothing yet.</li>}
        </ul>
      </section>

      <section className="card">
        <h2 className="mb-3 font-bold">Latest backtests</h2>
        <RunsTable limit={8} />
      </section>
    </div>
  );
}

function Tile({ label, value, sub, cls = "" }: { label: string; value: string; sub: string; cls?: string }) {
  return (
    <div className="card">
      <div className="label">{label}</div>
      <div className={`num mt-1 text-2xl font-extrabold ${cls}`}>{value}</div>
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
