// Phase 3: agents, approvals, orders, risk, kill switch.
import { authGuard, fetcher } from "./api";

export type Funds = { capital: number; realized: number; unrealized: number; charges: number; equity: number; exposure: number };
export type RiskConfig = {
  capital: number; daily_loss_limit_pct: number; profit_target_pct: number; profit_target_scope: "daily" | "total";
  hitl_min_confidence: number; min_confidence: number; max_position_pct: number; max_gross_exposure_pct: number;
  max_risk_per_trade_pct: number; max_open_positions: number; max_trades_per_day: number | null; require_stop_loss: boolean;
  human_above_notional: number | null; approve_all: boolean; allowed_segments: string[]; blocked_symbols: string[];
  allowed_symbols: string[]; market_open: string; last_entry: string; enforce_market_hours: boolean; approval_ttl_s: number;
};
export type FirmStatus = {
  mode: string; broker: string; running: boolean; halted: boolean; tick: number; sim_time: string | null;
  feed: { source?: string; timeframe?: string; symbols?: string[]; bars?: number; kind?: string };
  replay_progress: [number, number] | null; live: { ticks: number; last_tick_at: string | null; ltp: Record<string, number> } | null;
  housekeeper: boolean; allow_live: boolean; live_since: string | null; funds: Funds; day_pnl: number; total_pnl: number; risk: RiskConfig;
  reconcile: { ts?: string; ok?: boolean; diff?: Record<string, { ours: number; broker: number }> }; agents_loaded: string[];
};
export type AgentStats = {
  orders: number; rejected_orders: number; fills: number; proposals: number; approved: number; rejected: number;
  needs_human: number; realized: number; charges: number; net: number; wins: number; losses: number; open_qty: number;
};
export type Agent = {
  id: string; kind: "strategy" | "research"; name: string; strategy_version_id: number | null; backtest_run_id: number | null;
  config: Record<string, unknown> & { symbols: string[]; timeframe?: string; segment?: string };
  enabled: boolean; status: string; last_run_at: string | null; last_error: string | null; created_at: string; stats: AgentStats;
};
export type Proposal = {
  symbol: string; side: "BUY" | "SELL"; qty: number; order_type: string; entry: number | null; stop_loss: number | null;
  target: number | null; rationale: string; confidence: number; agent_id: string; segment: string;
};
export type Approval = {
  id: number; proposal_id: number; status: "PENDING" | "APPROVED" | "REJECTED" | "EXPIRED"; reasons: string[];
  expires_at: string; decided_at: string | null; decided_by: string | null; note: string; created_at: string;
  proposal: Proposal | null; ltp: number | null;
};
export type Order = {
  id: number; client_id: string; proposal_id: number | null; agent_id: string; broker: string; broker_order_id: string | null;
  symbol: string; side: string; qty: number; order_type: string; segment: string; tag: string; limit_price: number | null;
  trigger_price: number | null; status: string; filled_qty: number; avg_price: number | null; message: string;
  attempts: number; purpose: string; created_at: string;
};
export type Position = { symbol: string; qty: number; avg_price: number; ltp: number; unrealized: number; realized: number; segment: string; agent_id: string | null };
export type ProposalRow = {
  id: number; agent_id: string; symbol: string; side: string; qty: number; status: string; ltp: number | null;
  created_at: string; proposal: Proposal; verdict: string | null; reasons: string[];
};
export type TelegramInfo = { enabled: boolean; hint?: string; chat_id?: string; running?: boolean; sent?: number; tracked_approvals?: number; last_error?: string | null };
export type FyersInfo = { configured: boolean; logged_in: boolean; since: string | null; name: string | null; redirect_uri: string; app_id: string; last_error: string | null };
export type LiveStatus = { mode: "paper" | "live"; allow_live: boolean; live_since: string | null; blockers: string[]; confirm_phrase: string; fyers: FyersInfo };
export type Activity = { id: number; ts: string; agent_id: string; level: "info" | "warn" | "error"; kind: string; message: string };
export type AuditRow = { id: number; ts: string; actor: string; action: string; entity: string; entity_id: string; data: Record<string, unknown>; hash: string };

async function send<T>(path: string, body?: unknown, method = "POST"): Promise<T> {
  const r = await fetch(path, { method, headers: { "content-type": "application/json" }, body: body === undefined ? undefined : JSON.stringify(body) });
  if (!path.startsWith("/api/auth/")) authGuard(r);
  const text = await r.text();
  const j = text ? JSON.parse(text) : null;
  if (!r.ok) {
    const d = j?.detail;
    throw new Error(typeof d === "string" ? d : Array.isArray(d) ? d.map((x: { loc?: string[]; msg: string }) => `${(x.loc ?? []).slice(1).join(".")}: ${x.msg}`).join("; ") : `HTTP ${r.status}`);
  }
  return j as T;
}

export const firm = {
  start: (b: { source: string; timeframe: string; days?: number | null; step_seconds: number; feed?: "replay" | "live" }) => send<FirmStatus>("/api/firm/start", b),
  stop: () => send<FirmStatus>("/api/firm/stop"),
  reconcile: () => send<FirmStatus["reconcile"]>("/api/firm/reconcile"),
  createAgent: (b: unknown) => send<Agent>("/api/agents", b),
  enable: (id: string, on: boolean) => send<Agent>(`/api/agents/${id}/${on ? "enable" : "disable"}`),
  approve: (id: number, note = "") => send<Approval>(`/api/approvals/${id}/approve`, { note }),
  reject: (id: number, note = "") => send<Approval>(`/api/approvals/${id}/reject`, { note }),
  saveRisk: (cfg: RiskConfig) => send<RiskConfig>("/api/risk/config", cfg, "PUT"),
  kill: (reason: string) => send<{ cancelled_orders: number; squared_off: number; positions_left: string[]; errors: string[] }>("/api/killswitch", { confirm: "KILL", reason }),
  login: (password: string, code: string) => send<{ ok: boolean }>("/api/auth/login", { password, code }),
  logout: () => send<{ ok: boolean }>("/api/auth/logout"),
  fyersLogin: () => send<{ url: string }>("/api/fyers/login", undefined, "GET"),
  fyersCheck: () => send<{ ok: boolean; name: string }>("/api/fyers/check"),
  arm: (confirm: string) => send<FirmStatus>("/api/live/arm", { confirm }),
  disarm: (reason: string) => send<FirmStatus>("/api/live/disarm", { reason }),
  telegramTest: () => send<{ ok: boolean }>("/api/telegram/test"),
  reset: (reason: string) => send<FirmStatus>("/api/killswitch/reset", { confirm: "RESET", reason }),
};

export { fetcher };

export const ago = (iso: string | null | undefined) => {
  if (!iso) return "—";
  const t = new Date(iso.endsWith("Z") || iso.includes("+") ? iso : iso + "Z").getTime();
  const s = Math.round((Date.now() - t) / 1000);
  return s < 60 ? `${s}s ago` : s < 3600 ? `${Math.round(s / 60)}m ago` : `${Math.round(s / 3600)}h ago`;
};
export const secsLeft = (iso: string) => Math.max(0, Math.round((new Date(iso.endsWith("Z") || iso.includes("+") ? iso : iso + "Z").getTime() - Date.now()) / 1000));
export const istTime = (iso: string | null | undefined) =>
  iso ? new Date(iso).toLocaleString("en-IN", { timeZone: "Asia/Kolkata", day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" }) : "—";
