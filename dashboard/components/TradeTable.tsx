"use client";

import { useMemo, useState } from "react";
import type { Trade } from "@/lib/api";
import { inr, tone } from "@/lib/api";

type Col = { key: keyof Trade; label: string; num?: boolean; fmt?: (t: Trade) => React.ReactNode };

const COLS: Col[] = [
  { key: "symbol", label: "Symbol" },
  { key: "side", label: "Side" },
  { key: "qty", label: "Qty", num: true },
  { key: "entry_ts", label: "Entry", fmt: (t) => t.entry_ts.replace("T", " ").slice(0, 16) },
  { key: "entry_px", label: "Entry ₹", num: true, fmt: (t) => inr(t.entry_px, 2) },
  { key: "exit_ts", label: "Exit", fmt: (t) => t.exit_ts.replace("T", " ").slice(0, 16) },
  { key: "exit_px", label: "Exit ₹", num: true, fmt: (t) => inr(t.exit_px, 2) },
  { key: "exit_reason", label: "Exit reason" },
  { key: "bars_held", label: "Bars", num: true },
  { key: "gross_pnl", label: "Gross ₹", num: true, fmt: (t) => <span className={tone(t.gross_pnl)}>{inr(t.gross_pnl)}</span> },
  { key: "charges", label: "Charges ₹", num: true, fmt: (t) => inr(t.charges) },
  { key: "net_pnl", label: "Net ₹", num: true, fmt: (t) => <b className={tone(t.net_pnl)}>{inr(t.net_pnl)}</b> },
  { key: "return_pct", label: "Ret %", num: true, fmt: (t) => <span className={tone(t.return_pct)}>{t.return_pct.toFixed(2)}</span> },
  { key: "mae_pct", label: "MAE %", num: true, fmt: (t) => t.mae_pct.toFixed(2) },
  { key: "mfe_pct", label: "MFE %", num: true, fmt: (t) => t.mfe_pct.toFixed(2) },
  { key: "entry_reason", label: "Why entered" },
];

export function TradeTable({ trades, csvHref, onPick }: { trades: Trade[]; csvHref: string; onPick?: (t: Trade) => void }) {
  const [sort, setSort] = useState<{ key: keyof Trade; dir: 1 | -1 }>({ key: "entry_ts", dir: 1 });
  const [q, setQ] = useState("");
  const [page, setPage] = useState(0);
  const per = 50;

  const rows = useMemo(() => {
    const f = q.trim().toUpperCase();
    const filtered = f ? trades.filter((t) => t.symbol.includes(f) || t.exit_reason.toUpperCase().includes(f) || t.side.includes(f)) : trades;
    return [...filtered].sort((a, b) => {
      const x = a[sort.key] ?? "", y = b[sort.key] ?? "";
      return (x < y ? -1 : x > y ? 1 : 0) * sort.dir;
    });
  }, [trades, sort, q]);
  const pages = Math.max(1, Math.ceil(rows.length / per));
  const view = rows.slice(page * per, page * per + per);

  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <input className="input max-w-60" placeholder="Filter: symbol, side, exit reason" value={q} onChange={(e) => { setQ(e.target.value); setPage(0); }} />
        <span className="text-xs text-muted">{rows.length} trades · click a header to sort{onPick ? " · click a row to see it on the chart" : ""}</span>
        <a className="btn-ghost ml-auto py-1.5" href={csvHref}>⬇ Export CSV</a>
      </div>
      <div className="overflow-x-auto rounded-lg border border-line">
        <table className="w-full text-xs">
          <thead className="bg-slate-50">
            <tr>
              {COLS.map((c) => (
                <th key={c.key} onClick={() => setSort((s) => ({ key: c.key, dir: s.key === c.key ? (s.dir === 1 ? -1 : 1) : -1 }))}
                  className={`cursor-pointer select-none whitespace-nowrap px-2.5 py-2 font-semibold text-muted hover:text-ink ${c.num ? "text-right" : "text-left"}`}>
                  {c.label}{sort.key === c.key ? (sort.dir === 1 ? " ▲" : " ▼") : ""}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {view.map((t) => (
              <tr key={t.id} onClick={() => onPick?.(t)} className={`border-t border-line ${onPick ? "cursor-pointer hover:bg-blue-50" : ""}`}>
                {COLS.map((c) => (
                  <td key={c.key} className={`whitespace-nowrap px-2.5 py-1.5 ${c.num ? "num text-right" : ""} ${c.key === "entry_reason" ? "max-w-64 truncate" : ""}`}>
                    {c.fmt ? c.fmt(t) : String(t[c.key] ?? "")}
                  </td>
                ))}
              </tr>
            ))}
            {!view.length && <tr><td colSpan={COLS.length} className="p-6 text-center text-muted">No trades.</td></tr>}
          </tbody>
        </table>
      </div>
      {pages > 1 && (
        <div className="mt-2 flex items-center justify-end gap-2 text-xs">
          <button className="btn-ghost py-1" disabled={page === 0} onClick={() => setPage((p) => p - 1)}>‹ Prev</button>
          <span>{page + 1} / {pages}</span>
          <button className="btn-ghost py-1" disabled={page >= pages - 1} onClick={() => setPage((p) => p + 1)}>Next ›</button>
        </div>
      )}
    </div>
  );
}
