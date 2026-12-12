// Typed client for the FastAPI backend (proxied at /api by next.config.ts).

export type Metrics = {
  initial_capital: number; final_equity: number; net_pnl: number; total_return_pct: number;
  cagr_pct: number | null; volatility_pct: number | null; sharpe: number | null; sortino: number | null; calmar: number | null;
  max_drawdown_pct: number; max_drawdown_days: number; num_trades: number; win_rate_pct: number | null;
  profit_factor: number | null; avg_win: number | null; avg_loss: number | null; payoff_ratio: number | null;
  expectancy: number | null; largest_win: number | null; largest_loss: number | null; total_charges: number;
  avg_bars_held: number | null; exposure_pct: number | null; long_trades: number; short_trades: number; years: number;
  best_params?: Record<string, unknown>;
};

export type Point = [string, number];

export type Trade = {
  id: number; symbol: string; side: "LONG" | "SHORT"; qty: number; entry_ts: string; entry_px: number;
  exit_ts: string; exit_px: number; exit_reason: string; entry_reason: string; stop_loss: number | null;
  target: number | null; bars_held: number; gross_pnl: number; charges: number; net_pnl: number;
  return_pct: number; mae_pct: number; mfe_pct: number;
};

export type Sizing = { mode: "fixed_qty" | "pct_equity" | "fixed_risk" | "lots"; qty: number; pct: number; risk_pct: number; lot_size: number };

export type RunConfig = {
  symbols: string[]; timeframe: string; start: string | null; end: string | null; capital: number; segment: string;
  sizing: Sizing; slippage_pct: number; slippage_points: number; charges: Record<string, unknown> | null;
  allow_short: boolean | null; squareoff_time: string | null; stop_first: boolean; max_positions: number | null;
  risk_free_pct: number; params: Record<string, unknown>;
};

export type GridRow = { params: Record<string, unknown>; metrics: Partial<Metrics>; score: number | null; error?: string };
export type WfWindow = {
  is_start: string; is_end: string; oos_start: string; oos_end: string; best_params: Record<string, unknown> | null;
  is_score: number | null; oos: Partial<Metrics> | null; note?: string;
};

export type RunSummary = {
  id: number; kind: "single" | "grid" | "walkforward"; label: string; status: "queued" | "running" | "done" | "failed";
  error: string | null; data_source: string; strategy: { id: number; name: string; version: number; version_id: number };
  config: RunConfig; metrics: Metrics | null; charges_version: string; duration_s: number | null; created_at: string;
};

export type RunDetail = RunSummary & {
  code: string;
  request: { grid?: Record<string, unknown[]>; objective?: string; walkforward?: Record<string, unknown> };
  result: {
    equity?: Point[]; drawdown?: Point[]; benchmark?: Point[]; monthly?: { year: number; month: number; ret_pct: number | null }[];
    warnings?: string[]; logs?: string[]; stdout?: string; counters?: Record<string, number>;
    grid?: GridRow[]; windows?: WfWindow[]; meta?: { name: string; params: Record<string, unknown> };
    sandbox?: Record<string, boolean>;
  } | null;
};

export type StrategyVersion = { id: number; version: number; sha: string; params: Record<string, unknown>; param_grid: Record<string, unknown[]>; created_at: string; code?: string };
export type StrategyItem = { id: number; name: string; kind: string; description: string; latest: StrategyVersion | null; versions: number; runs: number };
export type Issue = { line: number; message: string };

export class ApiError extends Error {
  constructor(public status: number, message: string, public body?: unknown) { super(message); }
}

// Session expired / not logged in: go to the login page (once), then come back.
export function authGuard(r: Response) {
  if (r.status === 401 && typeof window !== "undefined" && !location.pathname.startsWith("/login")) {
    location.href = `/login?next=${encodeURIComponent(location.pathname + location.search)}`;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const r = await fetch(path, { ...init, headers: { ...(init?.body && !(init.body instanceof FormData) ? { "content-type": "application/json" } : {}), ...init?.headers } });
  if (!path.startsWith("/api/auth/")) authGuard(r);
  const text = await r.text();
  const body = text ? JSON.parse(text) : null;
  if (!r.ok) {
    const d = body?.detail;
    const msg = typeof d === "string" ? d : Array.isArray(d) ? d.map((x: { loc?: string[]; msg: string }) => `${(x.loc ?? []).slice(1).join(".")}: ${x.msg}`).join("; ")
      : body?.issues ? (body.issues as Issue[]).map((i) => `line ${i.line}: ${i.message}`).join("\n") : `HTTP ${r.status}`;
    throw new ApiError(r.status, msg, body);
  }
  return body as T;
}

export const fetcher = <T,>(path: string) => request<T>(path);

export const api = {
  strategies: () => request<StrategyItem[]>("/api/strategies"),
  strategy: (id: number) => request<StrategyItem & { versions: StrategyVersion[] }>(`/api/strategies/${id}`),
  template: () => request<{ code: string }>("/api/strategies/template"),
  validate: (code: string) => request<{ ok: boolean; issues?: Issue[]; meta?: { name: string; params: Record<string, unknown>; param_grid: Record<string, unknown[]> } }>(
    "/api/strategies/validate", { method: "POST", body: JSON.stringify({ code }) }),
  saveStrategy: (name: string, code: string) => request<{ ok: boolean; strategy_id: number; version_id: number; version: number; unchanged?: boolean }>(
    "/api/strategies", { method: "POST", body: JSON.stringify({ name, code }) }),
  runBacktest: (body: unknown) => request<{ id: number }>("/api/backtests", { method: "POST", body: JSON.stringify(body) }),
  runOptimize: (body: unknown) => request<{ id: number; combinations: number }>("/api/optimize", { method: "POST", body: JSON.stringify(body) }),
  uploadCsv: (symbol: string, timeframe: string, file: File) => {
    const f = new FormData();
    f.set("symbol", symbol); f.set("timeframe", timeframe); f.set("file", file);
    return request<{ symbol: string; rows: number; from: string; to: string }>("/api/data/csv", { method: "POST", body: f });
  },
};

export const inr = (v: number | null | undefined, digits = 0) =>
  v == null ? "—" : v.toLocaleString("en-IN", { maximumFractionDigits: digits, minimumFractionDigits: digits });
export const pct = (v: number | null | undefined, digits = 2) => (v == null ? "—" : `${v.toFixed(digits)}%`);
export const num = (v: number | null | undefined, digits = 2) => (v == null ? "—" : v.toFixed(digits));
export const tone = (v: number | null | undefined) => (v == null || v === 0 ? "" : v > 0 ? "text-up" : "text-down");
