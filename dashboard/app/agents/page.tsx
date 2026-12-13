"use client";

import Link from "next/link";
import { useState } from "react";
import useSWR from "swr";
import { fetcher, inr, tone, type StrategyItem } from "@/lib/api";
import { ago, firm, istTime, type Activity, type Agent, type FirmStatus } from "@/lib/firm";
import { useLive, useRefresh } from "@/lib/live";

export default function AgentsPage() {
  const { data: st, mutate: mst } = useSWR<FirmStatus>("/api/firm/status", fetcher, { refreshInterval: useRefresh(2000) });
  const { data: agents, mutate: mag } = useSWR<Agent[]>("/api/agents", fetcher, { refreshInterval: useRefresh(3000) });
  const { data: feed } = useSWR<Activity[]>("/api/activity?limit=60", fetcher, { refreshInterval: useRefresh(2000) });
  const [err, setErr] = useState<string | null>(null);
  const act = async (fn: () => Promise<unknown>) => {
    setErr(null);
    try { await fn(); } catch (e) { setErr((e as Error).message); }
    mst(); mag();
  };

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-2xl font-bold">Agents & paper trading</h1>
        <p className="text-sm text-muted">
          Strategy agents run your saved strategies; the research agent asks Claude. They only <i>propose</i> trades: the risk
          manager decides, you approve when needed, and only the execution agent talks to the (paper) broker.
        </p>
      </div>
      {err && <div className="card border-red-300 bg-red-50 text-sm text-red-800">{err}</div>}
      {st && <FirmPanel st={st} onAct={act} />}

      <div className="grid gap-5 xl:grid-cols-[1fr_420px]">
        <div className="space-y-5">
          <div className="card overflow-x-auto p-0">
            <table className="w-full text-sm">
              <thead className="bg-slate-50 text-left text-xs uppercase text-muted">
                <tr>
                  <th className="px-3 py-2">Agent / tag</th><th className="px-3 py-2">Watches</th><th className="px-3 py-2">Status</th>
                  <th className="px-3 py-2 text-right">Proposals</th><th className="px-3 py-2 text-right">Orders</th>
                  <th className="whitespace-nowrap px-3 py-2 text-right">W / L</th><th className="whitespace-nowrap px-3 py-2 text-right">Net P&L ₹</th><th className="px-3 py-2"></th>
                </tr>
              </thead>
              <tbody>
                {agents?.map((a) => (
                  <tr key={a.id} className="border-t border-line align-top">
                    <td className="px-3 py-2">
                      <div className="font-semibold">{a.name}</div>
                      <div className="text-xs text-muted"><span className="num">{a.id}</span> · {a.kind}
                        {a.kind === "strategy" && (a.backtest_run_id
                          ? <> · <Link className="text-brand" href={`/backtest/${a.backtest_run_id}`}>backtest #{a.backtest_run_id}</Link></>
                          : <span className="text-amber-700"> · no saved backtest (paper only)</span>)}
                      </div>
                      {a.last_error && <div className="mt-1 max-w-md whitespace-pre-wrap text-xs text-red-700">{a.last_error}</div>}
                    </td>
                    <td className="px-3 py-2 text-xs">{a.config.symbols.join(", ")}<div className="text-muted">{a.config.timeframe} · {a.config.segment}</div></td>
                    <td className="px-3 py-2"><StatusDot a={a} /><div className="text-xs text-muted">{ago(a.last_run_at)}</div></td>
                    <td className="num px-3 py-2 text-right">{a.stats.proposals}<div className="text-xs text-muted">{a.stats.approved}✓ {a.stats.rejected}✗ {a.stats.needs_human}?</div></td>
                    <td className="num px-3 py-2 text-right">{a.stats.orders}<div className="text-xs text-muted">{a.stats.fills} fills</div></td>
                    <td className="num whitespace-nowrap px-3 py-2 text-right">{a.stats.wins} / {a.stats.losses}</td>
                    <td className={`num px-3 py-2 text-right font-semibold ${tone(a.stats.net)}`}>{inr(a.stats.net)}<div className="text-xs font-normal text-muted">chg {inr(a.stats.charges)}</div></td>
                    <td className="px-3 py-2 text-right">
                      <button className="btn-ghost px-3 py-1 text-xs" onClick={() => act(() => firm.enable(a.id, !a.enabled))}>
                        {a.enabled ? "Disable" : "Enable"}
                      </button>
                    </td>
                  </tr>
                ))}
                {agents?.length === 0 && <tr><td colSpan={8} className="px-3 py-6 text-center text-muted">No agents yet: create one below.</td></tr>}
              </tbody>
            </table>
          </div>
          <NewAgent onCreated={() => mag()} onError={setErr} />
        </div>

        <div className="card max-h-[760px] overflow-y-auto">
          <div className="label mb-2">Live activity <span className="normal-case font-normal">(clock = when it was logged)</span></div>
          <ul className="space-y-1.5 text-xs">
            {feed?.map((e) => (
              <li key={e.id} className={`rounded-md px-2 py-1.5 ${e.level === "error" ? "bg-red-50 text-red-800" : e.level === "warn" ? "bg-amber-50 text-amber-900" : "bg-slate-50"}`}>
                <span className="num text-muted">{istTime(e.ts)}</span> <b className="num">{e.agent_id}</b> {e.message}
              </li>
            ))}
          </ul>
        </div>
      </div>
    </div>
  );
}

function StatusDot({ a }: { a: Agent }) {
  const c = a.status === "running" ? "bg-emerald-500" : a.status === "error" ? "bg-red-500" : a.enabled ? "bg-blue-400" : "bg-slate-300";
  const label = a.status === "running" ? "running" : a.status === "error" ? "error" : a.enabled ? "enabled" : "off";
  return <span className="inline-flex items-center gap-1.5 text-xs font-semibold"><span className={`h-2.5 w-2.5 rounded-full ${c}`} />{label}</span>;
}

function FirmPanel({ st, onAct }: { st: FirmStatus; onAct: (fn: () => Promise<unknown>) => void }) {
  const [src, setSrc] = useState("sample");
  const [tf, setTf] = useState("5m");
  const [days, setDays] = useState(20);
  const [step, setStep] = useState(2);
  const [kind, setKind] = useState<"replay" | "live">(st.mode === "live" ? "live" : "replay");
  const { prices } = useLive();
  const prog = st.replay_progress;
  const tiles: [string, string, string][] = [
    ["Equity ₹", inr(st.funds.equity), ""],
    ["Today P&L ₹", inr(st.day_pnl), tone(st.day_pnl)],
    ["Total P&L ₹", inr(st.total_pnl), tone(st.total_pnl)],
    ["Exposure ₹", inr(st.funds.exposure), ""],
    ["Charges ₹", inr(st.funds.charges), ""],
    ["Market time", istTime(st.sim_time), ""],
  ];
  return (
    <div className="card space-y-4">
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
        {tiles.map(([k, v, c]) => (
          <div key={k}><div className="label">{k}</div><div className={`num text-lg font-bold ${c}`}>{v}</div></div>
        ))}
      </div>
      {Object.keys(prices).length > 0 && (
        <div className="flex flex-wrap gap-x-4 gap-y-1 border-t border-line pt-2 text-xs">
          <span className="label">Last price</span>
          {Object.entries(prices).sort().map(([k, v]) => <span key={k}><b>{k}</b> <span className="num">{v.toFixed(2)}</span></span>)}
        </div>
      )}
      <div className="flex flex-wrap items-end gap-3 border-t border-line pt-3">
        {st.running ? (
          <>
            <div className="text-sm">
              <b className="text-emerald-700">Running</b> · {st.feed.kind} {st.feed.source} {st.feed.timeframe} · {st.feed.symbols?.join(", ")}
              {prog && <span className="text-muted"> · bar {prog[0]} / {prog[1]}</span>}
              {st.live && <span className="text-muted"> · {st.live.ticks} ticks, last {ago(st.live.last_tick_at)}</span>}
            </div>
            <button className="btn-ghost ml-auto" onClick={() => onAct(firm.stop)}>Pause agents</button>
          </>
        ) : (
          <>
            <div><div className="label">Feed</div>
              <select className="input mt-1 w-40" value={kind} onChange={(e) => { const k = e.target.value as "replay" | "live"; setKind(k); if (k === "live") { setSrc("fyers"); setStep(1); setDays(10); } }}>
                <option value="replay" disabled={st.mode === "live"}>Replay (any time)</option><option value="live">Live FYERS ticks</option>
              </select></div>
            <div><div className="label">{kind === "live" ? "Warm-up history" : "Data"}</div>
              <select className="input mt-1 w-36" value={src} onChange={(e) => setSrc(e.target.value)}>
                <option value="sample">sample (synthetic)</option><option value="csv">csv uploads</option><option value="yahoo">yahoo</option><option value="fyers">fyers history</option>
              </select></div>
            <div><div className="label">Bars</div>
              <select className="input mt-1 w-24" value={tf} onChange={(e) => setTf(e.target.value)}>
                {["1m", "5m", "15m", "60m", "1d"].map((x) => <option key={x}>{x}</option>)}
              </select></div>
            <div><div className="label">History days</div><input type="number" className="input mt-1 w-24" value={days} onChange={(e) => setDays(+e.target.value)} /></div>
            <div><div className="label">Sec / bar</div><input type="number" step="0.5" className="input mt-1 w-20" value={step} onChange={(e) => setStep(+e.target.value)} /></div>
            <button className="btn-primary" disabled={st.halted}
              onClick={() => onAct(() => firm.start({ source: src, timeframe: tf, days, step_seconds: step, feed: kind }))}>
              ▶ Start paper trading ({kind})
            </button>
            <p className="w-full text-xs text-muted">
              Replay steps through stored bars one at a time so you can watch the whole pipeline at any hour. Agents only act on
              bars of their own timeframe. <b>Live</b> streams real FYERS ticks during market hours (needs today&apos;s FYERS
              token in .env) and still trades on the <b>paper</b> broker. {st.halted && <b className="text-red-700">Kill switch active: reset it on the Risk page.</b>}
            </p>
          </>
        )}
      </div>
    </div>
  );
}

function NewAgent({ onCreated, onError }: { onCreated: () => void; onError: (e: string | null) => void }) {
  const { data: strategies } = useSWR<StrategyItem[]>("/api/strategies", fetcher);
  const [kind, setKind] = useState<"strategy" | "research">("strategy");
  const [name, setName] = useState("");
  const [sid, setSid] = useState<number | "">("");
  const [symbols, setSymbols] = useState("RELIANCE, TCS, INFY, HDFCBANK");
  const [tf, setTf] = useState("5m");
  const [segment, setSegment] = useState("EQ_INTRADAY");
  const [pct, setPct] = useState(10);
  const [conf, setConf] = useState(0.6);
  const [every, setEvery] = useState(10);
  const strat = strategies?.find((s) => s.id === sid);
  const create = async () => {
    onError(null);
    try {
      await firm.createAgent({
        kind, name: name || (kind === "research" ? "Claude research" : strat?.name ?? "agent"),
        strategy_version_id: kind === "strategy" ? strat?.latest?.id : null,
        symbols: symbols.split(/[\s,]+/).filter(Boolean), timeframe: tf, segment,
        sizing: { mode: "pct_equity", pct }, confidence: conf, every_n_bars: every,
      });
      setName("");
      onCreated();
    } catch (e) { onError((e as Error).message); }
  };
  return (
    <div className="card space-y-3">
      <div className="label">New agent</div>
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <div><div className="label">Type</div>
          <select className="input mt-1" value={kind} onChange={(e) => setKind(e.target.value as "strategy" | "research")}>
            <option value="strategy">Strategy (saved code)</option><option value="research">Research (Claude)</option>
          </select></div>
        {kind === "strategy" ? (
          <div><div className="label">Strategy</div>
            <select className="input mt-1" value={sid} onChange={(e) => setSid(e.target.value ? +e.target.value : "")}>
              <option value="">choose…</option>
              {strategies?.map((s) => <option key={s.id} value={s.id}>{s.name} v{s.latest?.version} ({s.runs} runs)</option>)}
            </select></div>
        ) : (
          <div><div className="label">Run every N bars</div><input type="number" className="input mt-1" value={every} onChange={(e) => setEvery(+e.target.value)} /></div>
        )}
        <div><div className="label">Name</div><input className="input mt-1" value={name} onChange={(e) => setName(e.target.value)} placeholder="optional" /></div>
        <div><div className="label">Symbols</div><input className="input mt-1" value={symbols} onChange={(e) => setSymbols(e.target.value)} /></div>
        <div><div className="label">Timeframe</div>
          <select className="input mt-1" value={tf} onChange={(e) => setTf(e.target.value)}>{["1m", "5m", "15m", "60m", "1d"].map((x) => <option key={x}>{x}</option>)}</select></div>
        <div><div className="label">Segment</div>
          <select className="input mt-1" value={segment} onChange={(e) => setSegment(e.target.value)}>
            <option value="EQ_INTRADAY">Equity intraday (MIS)</option><option value="EQ_DELIVERY">Equity delivery (CNC)</option><option value="FUT">Futures</option>
          </select></div>
        <div><div className="label">Size: % of equity / trade</div><input type="number" className="input mt-1" value={pct} onChange={(e) => setPct(+e.target.value)} /></div>
        {kind === "strategy" && <div><div className="label">Confidence of its signals</div><input type="number" step="0.05" min={0} max={1} className="input mt-1" value={conf} onChange={(e) => setConf(+e.target.value)} /></div>}
      </div>
      {kind === "strategy" && strat && strat.runs === 0 && (
        <p className="text-xs text-amber-700">This strategy has no saved backtest: it can paper trade, but it can never go live until you run one.</p>
      )}
      {kind === "research" && <p className="text-xs text-muted">Needs ANTHROPIC_API_KEY in .env. Uses the cheaper model set in CLAUDE_MODEL.</p>}
      <button className="btn-primary" disabled={kind === "strategy" && !strat} onClick={create}>Create agent</button>
    </div>
  );
}
