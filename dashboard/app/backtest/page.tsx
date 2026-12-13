"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState } from "react";
import useSWR from "swr";
import { api, fetcher, type StrategyItem } from "@/lib/api";
import { RunsTable } from "@/components/RunsTable";

type Charges = { version: string; effective_from: string; gst_pct: number; sebi_fee: number; segments: Record<string, SegRates> };
type SegRates = { brokerage_pct: number; brokerage_max_rs: number; stt: { buy: number; sell: number }; exchange_txn: number; stamp: { buy: number; sell: number }; dp_charge_rs: number };

const SEGMENTS = [
  { id: "EQ_DELIVERY", label: "Equity delivery (CNC, long only)" },
  { id: "EQ_INTRADAY", label: "Equity intraday (MIS, square-off 15:15)" },
  { id: "FUT", label: "Futures (index / stock)" },
  { id: "OPT", label: "Options (charges on premium)" },
  { id: "COMMODITY_FUT", label: "Commodity futures (MCX)" },
];
const TFS = ["1m", "5m", "15m", "60m", "1d"];

function Field({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <label className="block">
      <span className="label">{label}</span>
      <div className="mt-1">{children}</div>
      {hint && <span className="mt-1 block text-[11px] text-muted">{hint}</span>}
    </label>
  );
}

export default function BacktestPage() {
  const router = useRouter();
  const { data: strategies } = useSWR<StrategyItem[]>("/api/strategies", fetcher);
  const { data: chargeDefaults } = useSWR<Charges>("/api/charges/defaults", fetcher);
  const { data: sources } = useSWR<{ id: string; label: string; note: string }[]>("/api/data/sources", fetcher);

  const [sid, setSid] = useState<number | null>(null);
  const strategy = strategies?.find((s) => s.id === sid) ?? strategies?.[0];
  const defaults = strategy?.latest?.params ?? {};
  const [params, setParams] = useState<Record<string, unknown>>({});
  const [mode, setMode] = useState<"single" | "grid" | "walkforward">("single");
  const [grid, setGrid] = useState<Record<string, string>>({});
  const [objective, setObjective] = useState("sharpe");
  const [wf, setWf] = useState({ is_months: 12, oos_months: 3, anchored: false, min_trades: 3 });

  const [source, setSource] = useState("sample");
  const [symbols, setSymbols] = useState("RELIANCE, TCS, HDFCBANK");
  const [tf, setTf] = useState("1d");
  const [start, setStart] = useState("2021-01-01");
  const [end, setEnd] = useState("2025-12-31");
  const [capital, setCapital] = useState(1000000);
  const [segment, setSegment] = useState("EQ_DELIVERY");
  const [sizing, setSizing] = useState({ mode: "pct_equity", qty: 1, pct: 20, risk_pct: 1, lot_size: 1 });
  const [slip, setSlip] = useState(0.05);
  const [stopFirst, setStopFirst] = useState(true);
  const [maxPos, setMaxPos] = useState<string>("");
  const [rf, setRf] = useState(0);
  const [label, setLabel] = useState("");
  const [charges, setCharges] = useState<Record<string, SegRates>>({});
  const [gst, setGst] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {                                     // new strategy -> reset params & grid to its defaults
    if (!strategy?.latest) return;
    setParams({ ...strategy.latest.params });
    setGrid(Object.fromEntries(Object.entries(strategy.latest.param_grid ?? {}).map(([k, v]) => [k, (v as unknown[]).join(", ")])));
  }, [strategy?.id, strategy?.latest]);                // eslint-disable-line react-hooks/exhaustive-deps

  const seg = charges[segment] ?? chargeDefaults?.segments[segment];

  const config = useMemo(() => {
    const changed = Object.fromEntries(Object.entries(params).filter(([k, v]) => JSON.stringify(v) !== JSON.stringify(defaults[k])));
    const chargeOverride: Record<string, unknown> = {};
    if (Object.keys(charges).length) chargeOverride.segments = charges;
    if (gst != null) chargeOverride.gst_pct = gst;
    return {
      symbols: symbols.split(/[\s,]+/).filter(Boolean), timeframe: tf, start: start || null, end: end || null, capital, segment,
      sizing, slippage_pct: slip, stop_first: stopFirst, max_positions: maxPos ? Number(maxPos) : null, risk_free_pct: rf,
      params: changed, charges: Object.keys(chargeOverride).length ? chargeOverride : null,
    };
  }, [params, defaults, charges, gst, symbols, tf, start, end, capital, segment, sizing, slip, stopFirst, maxPos, rf]);

  async function submit() {
    if (!strategy?.latest) return;
    setBusy(true); setErr(null);
    try {
      const base = { strategy_version_id: strategy.latest.id, source, config, label };
      let id: number;
      if (mode === "single") {
        id = (await api.runBacktest(base)).id;
      } else {
        const g = Object.fromEntries(Object.entries(grid).filter(([, v]) => v.trim()).map(([k, v]) => [k, v.split(",").map((x) => parse(x.trim(), defaults[k]))]));
        id = (await api.runOptimize({ ...base, grid: g, objective, walkforward: mode === "walkforward" ? wf : null })).id;
      }
      router.push(`/backtest/${id}`);
    } catch (e) {
      setErr((e as Error).message);
      setBusy(false);
    }
  }

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-extrabold tracking-tight">Backtest a strategy</h1>
          <p className="text-sm text-muted">Signals act at the next bar&apos;s open. Stops are checked inside each bar (a gap through the stop fills at the open). All Indian charges are applied per order.</p>
        </div>
        <Link href="/strategies" className="btn-ghost">+ Upload / edit a strategy</Link>
      </div>

      <div className="grid gap-5 xl:grid-cols-[1.1fr_1fr]">
        {/* strategy & parameters */}
        <section className="card space-y-4">
          <h2 className="font-bold">1 · Strategy</h2>
          <Field label="Strategy">
            <select className="input" value={strategy?.id ?? ""} onChange={(e) => setSid(Number(e.target.value))}>
              {strategies?.map((s) => <option key={s.id} value={s.id}>{s.name} (v{s.latest?.version}){s.kind === "builtin" ? " · built-in" : ""}</option>)}
            </select>
          </Field>
          {strategy?.description && <p className="text-xs text-muted">{strategy.description}</p>}

          <div className="flex gap-1 rounded-lg bg-slate-100 p-1 text-sm">
            {(["single", "grid", "walkforward"] as const).map((m) => (
              <button key={m} onClick={() => setMode(m)} className={`flex-1 rounded-md px-3 py-1.5 font-semibold ${mode === m ? "bg-white shadow-sm" : "text-muted"}`}>
                {m === "single" ? "Single run" : m === "grid" ? "Grid search" : "Walk-forward"}
              </button>
            ))}
          </div>

          {mode === "single" ? (
            <div className="grid gap-3 sm:grid-cols-2">
              {Object.entries(params).map(([k, v]) => (
                <Field key={k} label={k}>
                  {typeof v === "boolean" ? (
                    <select className="input" value={String(v)} onChange={(e) => setParams({ ...params, [k]: e.target.value === "true" })}>
                      <option value="true">true</option><option value="false">false</option>
                    </select>
                  ) : (
                    <input className="input num" value={String(v)} onChange={(e) => setParams({ ...params, [k]: parse(e.target.value, defaults[k]) })} />
                  )}
                </Field>
              ))}
              {!Object.keys(params).length && <p className="text-sm text-muted">This strategy has no parameters.</p>}
            </div>
          ) : (
            <div className="space-y-3">
              <p className="text-xs text-muted">Comma-separated values per parameter (empty = keep the single value). Combinations are capped at 200.</p>
              <div className="grid gap-3 sm:grid-cols-2">
                {Object.keys(params).map((k) => (
                  <Field key={k} label={k}>
                    <input className="input num" placeholder={String(params[k])} value={grid[k] ?? ""} onChange={(e) => setGrid({ ...grid, [k]: e.target.value })} />
                  </Field>
                ))}
              </div>
              <Field label="Optimise for">
                <select className="input" value={objective} onChange={(e) => setObjective(e.target.value)}>
                  {["sharpe", "sortino", "net_pnl", "cagr_pct", "profit_factor", "calmar", "expectancy"].map((o) => <option key={o}>{o}</option>)}
                </select>
              </Field>
              {mode === "walkforward" && (
                <div className="grid gap-3 sm:grid-cols-4">
                  <Field label="In-sample months"><input type="number" min={1} className="input" value={wf.is_months} onChange={(e) => setWf({ ...wf, is_months: +e.target.value })} /></Field>
                  <Field label="Out-of-sample months"><input type="number" min={1} className="input" value={wf.oos_months} onChange={(e) => setWf({ ...wf, oos_months: +e.target.value })} /></Field>
                  <Field label="Min trades"><input type="number" min={0} className="input" value={wf.min_trades} onChange={(e) => setWf({ ...wf, min_trades: +e.target.value })} /></Field>
                  <Field label="Window">
                    <select className="input" value={String(wf.anchored)} onChange={(e) => setWf({ ...wf, anchored: e.target.value === "true" })}>
                      <option value="false">Rolling</option><option value="true">Anchored</option>
                    </select>
                  </Field>
                </div>
              )}
            </div>
          )}
        </section>

        {/* data & money */}
        <section className="card space-y-4">
          <h2 className="font-bold">2 · Market, data &amp; money</h2>
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Data source" hint={sources?.find((s) => s.id === source)?.note}>
              <select className="input" value={source} onChange={(e) => setSource(e.target.value)}>
                {sources?.map((s) => <option key={s.id} value={s.id}>{s.label}</option>)}
              </select>
            </Field>
            <Field label="Timeframe">
              <select className="input" value={tf} onChange={(e) => setTf(e.target.value)}>{TFS.map((t) => <option key={t}>{t}</option>)}</select>
            </Field>
            <div className="sm:col-span-2">
              <Field label="Symbols" hint="Comma-separated NSE symbols, e.g. RELIANCE, TCS. For FYERS you can also give full codes like NSE:NIFTY25DECFUT.">
                <input className="input" value={symbols} onChange={(e) => setSymbols(e.target.value)} />
              </Field>
            </div>
            <Field label="From"><input type="date" className="input" value={start} onChange={(e) => setStart(e.target.value)} /></Field>
            <Field label="To"><input type="date" className="input" value={end} onChange={(e) => setEnd(e.target.value)} /></Field>
            <Field label="Capital (₹)"><input type="number" min={1000} step={10000} className="input num" value={capital} onChange={(e) => setCapital(+e.target.value)} /></Field>
            <Field label="Segment">
              <select className="input" value={segment} onChange={(e) => setSegment(e.target.value)}>{SEGMENTS.map((s) => <option key={s.id} value={s.id}>{s.label}</option>)}</select>
            </Field>
          </div>
          {source === "sample" && <p className="rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-900">⚠ Sample data is synthetic (random prices). Use it to try the app, never to judge a strategy.</p>}
          {source === "csv" && <CsvUpload tf={tf} />}

          <h3 className="label pt-1">Position sizing</h3>
          <div className="grid gap-3 sm:grid-cols-3">
            <Field label="Mode">
              <select className="input" value={sizing.mode} onChange={(e) => setSizing({ ...sizing, mode: e.target.value })}>
                <option value="pct_equity">% of equity</option><option value="fixed_risk">Fixed risk to stop</option>
                <option value="fixed_qty">Fixed quantity</option><option value="lots">F&amp;O lots</option>
              </select>
            </Field>
            {sizing.mode === "pct_equity" && <Field label="% of equity / position"><input type="number" className="input num" value={sizing.pct} onChange={(e) => setSizing({ ...sizing, pct: +e.target.value })} /></Field>}
            {sizing.mode === "fixed_risk" && <Field label="Risk % of equity" hint="Needs a stop_loss on entries"><input type="number" step={0.1} className="input num" value={sizing.risk_pct} onChange={(e) => setSizing({ ...sizing, risk_pct: +e.target.value })} /></Field>}
            {(sizing.mode === "fixed_qty" || sizing.mode === "lots") && <Field label={sizing.mode === "lots" ? "Lots" : "Quantity"}><input type="number" min={1} className="input num" value={sizing.qty} onChange={(e) => setSizing({ ...sizing, qty: +e.target.value })} /></Field>}
            <Field label="Lot size"><input type="number" min={1} className="input num" value={sizing.lot_size} onChange={(e) => setSizing({ ...sizing, lot_size: +e.target.value })} /></Field>
            <Field label="Slippage % / side"><input type="number" step={0.01} min={0} className="input num" value={slip} onChange={(e) => setSlip(+e.target.value)} /></Field>
            <Field label="Max open positions"><input type="number" min={1} placeholder="no limit" className="input num" value={maxPos} onChange={(e) => setMaxPos(e.target.value)} /></Field>
            <Field label="Risk-free % / yr" hint="For Sharpe/Sortino"><input type="number" step={0.1} min={0} className="input num" value={rf} onChange={(e) => setRf(+e.target.value)} /></Field>
            <Field label="Stop & target in one bar">
              <select className="input" value={String(stopFirst)} onChange={(e) => setStopFirst(e.target.value === "true")}>
                <option value="true">Assume stop first</option><option value="false">Assume target first</option>
              </select>
            </Field>
          </div>

          {seg && chargeDefaults && (
            <details className="rounded-lg border border-line p-3">
              <summary className="cursor-pointer text-sm font-semibold">Charges for {segment} <span className="text-xs font-normal text-muted">(table {chargeDefaults.version}, from {chargeDefaults.effective_from}; edit to override)</span></summary>
              <ChargesEditor seg={seg} gst={gst ?? chargeDefaults.gst_pct} onGst={setGst}
                onChange={(s) => setCharges({ ...charges, [segment]: s })} onReset={() => { const c = { ...charges }; delete c[segment]; setCharges(c); setGst(null); }} />
            </details>
          )}
        </section>
      </div>

      <div className="card flex flex-wrap items-center gap-3">
        <input className="input max-w-sm" placeholder="Label for this run (optional)" value={label} onChange={(e) => setLabel(e.target.value)} />
        <button className="btn-primary px-6" disabled={busy || !strategy} onClick={submit}>
          {busy ? "Starting…" : mode === "single" ? "▶ Run backtest" : mode === "grid" ? "▶ Run grid search" : "▶ Run walk-forward"}
        </button>
        {err && <pre className="whitespace-pre-wrap text-xs text-down">{err}</pre>}
      </div>

      <section className="card">
        <h2 className="mb-3 font-bold">Recent runs</h2>
        <RunsTable limit={10} />
      </section>
    </div>
  );
}

function parse(raw: string, like: unknown): unknown {
  if (typeof like === "number") { const n = Number(raw); return raw === "" || Number.isNaN(n) ? raw : n; }
  if (typeof like === "boolean") return raw === "true";
  return raw;
}

function ChargesEditor({ seg, gst, onGst, onChange, onReset }: { seg: SegRates; gst: number; onGst: (v: number) => void; onChange: (s: SegRates) => void; onReset: () => void }) {
  const pctIn = (v: number, set: (n: number) => void) => (
    <input type="number" step="0.0001" className="input num py-1" value={+(v * 100).toFixed(6)} onChange={(e) => set(+e.target.value / 100)} />
  );
  return (
    <div className="mt-3 grid gap-2 text-xs sm:grid-cols-3">
      <Field label="Brokerage % / order">{pctIn(seg.brokerage_pct, (n) => onChange({ ...seg, brokerage_pct: n }))}</Field>
      <Field label="Brokerage cap ₹ / order"><input type="number" className="input num py-1" value={seg.brokerage_max_rs} onChange={(e) => onChange({ ...seg, brokerage_max_rs: +e.target.value })} /></Field>
      <Field label="GST % (on brokerage+fees)"><input type="number" className="input num py-1" value={gst} onChange={(e) => onGst(+e.target.value)} /></Field>
      <Field label="STT/CTT % buy">{pctIn(seg.stt.buy, (n) => onChange({ ...seg, stt: { ...seg.stt, buy: n } }))}</Field>
      <Field label="STT/CTT % sell">{pctIn(seg.stt.sell, (n) => onChange({ ...seg, stt: { ...seg.stt, sell: n } }))}</Field>
      <Field label="Exchange txn %">{pctIn(seg.exchange_txn, (n) => onChange({ ...seg, exchange_txn: n }))}</Field>
      <Field label="Stamp duty % buy">{pctIn(seg.stamp.buy, (n) => onChange({ ...seg, stamp: { ...seg.stamp, buy: n } }))}</Field>
      <Field label="DP charge ₹ / sell"><input type="number" className="input num py-1" value={seg.dp_charge_rs} onChange={(e) => onChange({ ...seg, dp_charge_rs: +e.target.value })} /></Field>
      <div className="flex items-end"><button type="button" className="btn-ghost py-1.5 text-xs" onClick={onReset}>Reset to defaults</button></div>
      <p className="text-muted sm:col-span-3">SEBI fee (₹10/crore) is applied on both sides. Rates come from <code>firm/core/charges.yaml</code>; check them against current NSE/MCX circulars and your broker before relying on results.</p>
    </div>
  );
}

function CsvUpload({ tf }: { tf: string }) {
  const [sym, setSym] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  const [file, setFile] = useState<File | null>(null);
  return (
    <div className="rounded-lg border border-dashed border-line p-3 text-sm">
      <p className="mb-2 text-xs text-muted">Upload OHLCV for one symbol at the selected timeframe ({tf}). Columns: <code>datetime</code> (or <code>date</code>), open, high, low, close, volume. Times are read as IST.</p>
      <div className="flex flex-wrap gap-2">
        <input className="input max-w-36" placeholder="SYMBOL" value={sym} onChange={(e) => setSym(e.target.value)} />
        <input type="file" accept=".csv,text/csv" className="text-xs" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
        <button className="btn-ghost py-1.5" disabled={!sym || !file} onClick={async () => {
          try { const r = await api.uploadCsv(sym, tf, file as File); setMsg(`✓ ${r.symbol}: ${r.rows} bars, ${r.from.slice(0, 10)} → ${r.to.slice(0, 10)}`); }
          catch (e) { setMsg(`✗ ${(e as Error).message}`); }
        }}>Upload</button>
      </div>
      {msg && <p className="mt-2 text-xs">{msg}</p>}
    </div>
  );
}
