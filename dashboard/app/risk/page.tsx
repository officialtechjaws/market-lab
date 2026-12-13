"use client";

import { useEffect, useState } from "react";
import useSWR from "swr";
import { fetcher, inr } from "@/lib/api";
import { ago, firm, type FirmStatus, type RiskConfig, type TelegramInfo } from "@/lib/firm";
import { useRefresh } from "@/lib/live";

type Field = { k: keyof RiskConfig; label: string; help: string; step?: number; kind?: "bool" | "list" | "opt" | "time" | "scope" };
const FIELDS: Field[] = [
  { k: "capital", label: "Total capital ₹", help: "The % limits below are measured against this." },
  { k: "daily_loss_limit_pct", label: "Daily loss limit %", help: "Your rule: 10%. Once today's loss reaches it, only sure trades reach you." },
  { k: "profit_target_pct", label: "Profit target %", help: "Your rule: 30% of the total account. After it, only sure trades reach you." },
  { k: "profit_target_scope", label: "Profit target counts", help: "total = since the start of the account; daily = today only.", kind: "scope" },
  { k: "hitl_min_confidence", label: "'Sure trade' confidence", help: "After a limit is hit, trades at or above this go to your approval queue; the rest are rejected.", step: 0.05 },
  { k: "max_trades_per_day", label: "Max trades / day", help: "Empty = unlimited (your choice).", kind: "opt" },
  { k: "max_position_pct", label: "Max position % of capital", help: "Value of one position." },
  { k: "max_risk_per_trade_pct", label: "Max risk / trade %", help: "(entry − stop) × qty.", step: 0.1 },
  { k: "max_gross_exposure_pct", label: "Max total exposure %", help: "Sum of all open positions." },
  { k: "max_open_positions", label: "Max open positions", help: "" },
  { k: "min_confidence", label: "Minimum confidence", help: "Below this a proposal is rejected outright.", step: 0.05 },
  { k: "approval_ttl_s", label: "Approval timeout (s)", help: "No answer in time = rejected." },
  { k: "human_above_notional", label: "Ask me above ₹", help: "Orders bigger than this always need approval. Empty = off.", kind: "opt" },
  { k: "require_stop_loss", label: "Stop-loss required", help: "", kind: "bool" },
  { k: "approve_all", label: "Approve every trade myself", help: "Training wheels: every trade waits for you.", kind: "bool" },
  { k: "enforce_market_hours", label: "Only during market hours", help: "Entries 09:15–15:00 IST, Mon–Fri. Exits are always allowed.", kind: "bool" },
  { k: "blocked_symbols", label: "Blocked symbols", help: "Comma separated.", kind: "list" },
  { k: "allowed_symbols", label: "Only these symbols", help: "Empty = any.", kind: "list" },
];

export default function RiskPage() {
  const { data: st, mutate } = useSWR<FirmStatus>("/api/firm/status", fetcher, { refreshInterval: useRefresh(5000) });
  const [cfg, setCfg] = useState<RiskConfig | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  useEffect(() => { if (st && !cfg) setCfg(st.risk); }, [st, cfg]);
  if (!cfg || !st) return <div className="text-muted">Loading…</div>;
  const set = (k: keyof RiskConfig, v: unknown) => setCfg({ ...cfg, [k]: v } as RiskConfig);
  const save = async () => {
    setMsg(null);
    try { setCfg(await firm.saveRisk(cfg)); setMsg("Saved (and written to the audit log)."); mutate(); } catch (e) { setMsg((e as Error).message); }
  };
  const lossLeft = cfg.capital * cfg.daily_loss_limit_pct / 100 + Math.min(0, st.day_pnl);
  const base = cfg.profit_target_scope === "total" ? st.total_pnl : st.day_pnl;

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-2xl font-bold">Risk settings</h1>
        <p className="text-sm text-muted">The risk manager is plain, deterministic Python: no AI. It decides REJECT, AUTO-APPROVE or ASK YOU for every proposal.</p>
      </div>
      {st.halted && <KillReset onDone={() => mutate()} />}
      <div className="grid gap-3 sm:grid-cols-3">
        <div className="card"><div className="label">Loss room left today</div><div className={`num text-xl font-bold ${lossLeft <= 0 ? "text-down" : ""}`}>₹{inr(lossLeft)}</div>
          <div className="text-xs text-muted">of ₹{inr(cfg.capital * cfg.daily_loss_limit_pct / 100)} ({cfg.daily_loss_limit_pct}%)</div></div>
        <div className="card"><div className="label">Profit toward target ({cfg.profit_target_scope})</div><div className="num text-xl font-bold">₹{inr(base)}</div>
          <div className="text-xs text-muted">target ₹{inr(cfg.capital * cfg.profit_target_pct / 100)} ({cfg.profit_target_pct}%)</div></div>
        <div className="card"><div className="label">Trading</div><div className={`text-xl font-bold ${st.halted ? "text-down" : "text-up"}`}>{st.halted ? "HALTED" : "allowed"}</div>
          <div className="text-xs text-muted">{st.mode.toUpperCase()} · broker {st.broker}</div></div>
      </div>
      <div className="card grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
        {FIELDS.map((f) => (
          <label key={f.k} className="block">
            <span className="label">{f.label}</span>
            {f.kind === "bool" ? (
              <div className="mt-1"><input type="checkbox" className="h-5 w-5" checked={!!cfg[f.k]} onChange={(e) => set(f.k, e.target.checked)} /></div>
            ) : f.kind === "scope" ? (
              <select className="input mt-1" value={cfg.profit_target_scope} onChange={(e) => set(f.k, e.target.value)}><option value="total">total account</option><option value="daily">today only</option></select>
            ) : f.kind === "list" ? (
              <input className="input mt-1" value={(cfg[f.k] as string[]).join(", ")} onChange={(e) => set(f.k, e.target.value.split(/[\s,]+/).filter(Boolean).map((x) => x.toUpperCase()))} />
            ) : f.kind === "opt" ? (
              <input type="number" className="input mt-1" value={(cfg[f.k] as number | null) ?? ""} onChange={(e) => set(f.k, e.target.value === "" ? null : +e.target.value)} />
            ) : (
              <input type="number" step={f.step ?? 1} className="input mt-1" value={cfg[f.k] as number} onChange={(e) => set(f.k, +e.target.value)} />
            )}
            {f.help && <span className="mt-1 block text-xs text-muted">{f.help}</span>}
          </label>
        ))}
      </div>
      <div className="flex items-center gap-3">
        <button className="btn-primary" onClick={save}>Save risk settings</button>
        <button className="btn-ghost" onClick={() => setCfg(st.risk)}>Undo changes</button>
        {msg && <span className="text-sm">{msg}</span>}
      </div>
      <Monitoring st={st} />
    </div>
  );
}

function Monitoring({ st }: { st: FirmStatus }) {
  const { data: tg, mutate } = useSWR<TelegramInfo>("/api/telegram", fetcher, { refreshInterval: 15000 });
  const [msg, setMsg] = useState<string | null>(null);
  const test = async () => {
    setMsg(null);
    try { await firm.telegramTest(); setMsg("Sent: check your Telegram."); } catch (e) { setMsg((e as Error).message); }
    mutate();
  };
  const rec = st.reconcile;
  return (
    <div className="grid gap-3 md:grid-cols-2">
      <div className="card space-y-2 text-sm">
        <div className="label">Telegram approvals</div>
        {tg?.enabled ? (
          <>
            <div><b className={tg.running ? "text-up" : "text-down"}>{tg.running ? "connected" : "stopped"}</b> · chat {tg.chat_id} · {tg.sent} messages sent · {tg.tracked_approvals} open cards</div>
            {tg.last_error && <div className="text-xs text-red-700">Last error: {tg.last_error}</div>}
            <button className="btn-ghost" onClick={test}>Send test message</button>
            <p className="text-xs text-muted">Approval requests arrive with ✅ Approve / ❌ Reject buttons. Commands: /status /pending /pause /kill KILL reason.</p>
          </>
        ) : (
          <p className="text-muted">Off. Create a bot with @BotFather, put <code>TELEGRAM_BOT_TOKEN</code> and your <code>TELEGRAM_CHAT_ID</code> in
            <code> .env</code>, then restart the API (README → Telegram).</p>
        )}
        {msg && <div className="text-xs">{msg}</div>}
      </div>
      <div className="card space-y-1 text-sm">
        <div className="label">Reconciliation (every minute, wall clock)</div>
        <div>
          <b className={rec?.ok === false ? "text-down" : "text-up"}>{rec?.ts ? (rec.ok ? "positions match the broker" : "MISMATCH") : "not run yet"}</b>
          {rec?.ts && <span className="text-muted"> · {ago(rec.ts)}</span>}
        </div>
        {rec?.diff && Object.keys(rec.diff).length > 0 && (
          <ul className="text-xs text-red-700">{Object.entries(rec.diff).map(([k, v]) => <li key={k}>{k}: ours {v.ours}, broker {v.broker}</li>)}</ul>
        )}
        <p className="text-xs text-muted">Runs even when the agents are paused; pending approvals also expire on time (= reject). Housekeeper {st.housekeeper ? "running" : "not running"}.</p>
      </div>
    </div>
  );
}

function KillReset({ onDone }: { onDone: () => void }) {
  const [typed, setTyped] = useState("");
  const [reason, setReason] = useState("");
  const [err, setErr] = useState<string | null>(null);
  return (
    <div className="card space-y-2 border-red-400 bg-red-50">
      <div className="font-bold text-red-800">Kill switch is active. Trading is blocked.</div>
      <p className="text-sm">Resetting allows trading again. Agents stay disabled until you enable them one by one.</p>
      <div className="flex flex-wrap gap-2">
        <input className="input w-60" placeholder="reason" value={reason} onChange={(e) => setReason(e.target.value)} />
        <input className="input w-40 font-mono" placeholder="type RESET" value={typed} onChange={(e) => setTyped(e.target.value)} />
        <button className="btn-ghost" disabled={typed !== "RESET"} onClick={async () => {
          try { await firm.reset(reason); onDone(); } catch (e) { setErr((e as Error).message); }
        }}>Reset kill switch</button>
      </div>
      {err && <div className="text-sm text-red-700">{err}</div>}
    </div>
  );
}
