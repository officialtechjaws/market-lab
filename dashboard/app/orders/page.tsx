"use client";

import { useState } from "react";
import useSWR from "swr";
import { fetcher, inr, tone } from "@/lib/api";
import { firm, istTime, type FirmStatus, type Order, type Position, type ProposalRow } from "@/lib/firm";
import { useRefresh } from "@/lib/live";

const STATUS_C: Record<string, string> = {
  FILLED: "bg-emerald-100 text-emerald-800", PENDING: "bg-blue-100 text-blue-800", PARTIAL: "bg-indigo-100 text-indigo-800",
  CANCELLED: "bg-slate-200 text-slate-700", REJECTED: "bg-red-100 text-red-800", NEW: "bg-slate-100",
  approved: "bg-emerald-100 text-emerald-800", executed: "bg-emerald-100 text-emerald-800", rejected: "bg-red-100 text-red-800",
  needs_human: "bg-amber-100 text-amber-900", expired: "bg-slate-200 text-slate-700", failed: "bg-red-100 text-red-800",
};
const Pill = ({ s }: { s: string }) => <span className={`rounded-full px-2 py-0.5 text-xs font-bold ${STATUS_C[s] ?? "bg-slate-100"}`}>{s}</span>;

export default function OrdersPage() {
  const { data: pos } = useSWR<Position[]>("/api/positions", fetcher, { refreshInterval: useRefresh(2000) });
  const { data: orders } = useSWR<Order[]>("/api/orders?limit=300", fetcher, { refreshInterval: useRefresh(2000) });
  const { data: props } = useSWR<ProposalRow[]>("/api/proposals?limit=100", fetcher, { refreshInterval: useRefresh(3000) });
  const { data: st, mutate } = useSWR<FirmStatus>("/api/firm/status", fetcher, { refreshInterval: useRefresh(5000) });
  const [tab, setTab] = useState<"orders" | "proposals">("orders");
  const open = pos?.filter((p) => p.qty) ?? [];
  const rec = st?.reconcile;

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-end gap-3">
        <div>
          <h1 className="text-2xl font-bold">Orders & positions</h1>
          <p className="text-sm text-muted">Broker: <b>{st?.broker ?? "—"}</b>. Every order carries the agent id as its order tag.</p>
        </div>
        <div className="ml-auto flex items-center gap-2 text-xs">
          {rec?.ts && (rec.ok ? <span className="rounded-full bg-emerald-100 px-2 py-1 font-semibold text-emerald-800">reconciled ✓</span>
            : <span className="rounded-full bg-red-100 px-2 py-1 font-semibold text-red-800">mismatch: {Object.keys(rec.diff ?? {}).join(", ")}</span>)}
          <button className="btn-ghost px-3 py-1 text-xs" onClick={async () => { await firm.reconcile(); mutate(); }}>Reconcile now</button>
        </div>
      </div>

      <div className="card overflow-x-auto p-0">
        <div className="label px-4 pt-3">Open positions ({open.length})</div>
        <table className="mt-2 w-full text-sm">
          <thead className="bg-slate-50 text-left text-xs uppercase text-muted">
            <tr><th className="px-3 py-2">Symbol</th><th className="px-3 py-2">Agent</th><th className="px-3 py-2 text-right">Qty</th><th className="px-3 py-2 text-right">Avg</th><th className="px-3 py-2 text-right">LTP</th><th className="px-3 py-2 text-right">Unrealized ₹</th><th className="px-3 py-2 text-right">Realized ₹</th><th className="px-3 py-2">Segment</th></tr>
          </thead>
          <tbody>
            {pos?.map((p) => (
              <tr key={p.symbol} className={`border-t border-line ${p.qty ? "" : "text-muted"}`}>
                <td className="px-3 py-2 font-semibold">{p.symbol}</td>
                <td className="num px-3 py-2">{p.agent_id ?? "—"}</td>
                <td className={`num px-3 py-2 text-right ${p.qty > 0 ? "text-up" : p.qty < 0 ? "text-down" : ""}`}>{p.qty}</td>
                <td className="num px-3 py-2 text-right">{inr(p.avg_price, 2)}</td>
                <td className="num px-3 py-2 text-right">{inr(p.ltp, 2)}</td>
                <td className={`num px-3 py-2 text-right ${tone(p.unrealized)}`}>{inr(p.unrealized)}</td>
                <td className={`num px-3 py-2 text-right ${tone(p.realized)}`}>{inr(p.realized)}</td>
                <td className="px-3 py-2 text-xs">{p.segment}</td>
              </tr>
            ))}
            {!pos?.length && <tr><td colSpan={8} className="px-3 py-5 text-center text-muted">No positions.</td></tr>}
          </tbody>
        </table>
      </div>

      <div className="flex gap-2">
        {(["orders", "proposals"] as const).map((t) => (
          <button key={t} className={tab === t ? "btn-primary" : "btn-ghost"} onClick={() => setTab(t)}>{t === "orders" ? "Order book" : "Proposals & risk decisions"}</button>
        ))}
      </div>

      {tab === "orders" ? (
        <div className="card overflow-x-auto p-0">
          <table className="w-full text-sm">
            <thead className="bg-slate-50 text-left text-xs uppercase text-muted">
              <tr><th className="px-3 py-2">#</th><th className="px-3 py-2">Time</th><th className="px-3 py-2">Tag</th><th className="px-3 py-2">Purpose</th><th className="px-3 py-2">Order</th><th className="px-3 py-2 text-right">Filled</th><th className="px-3 py-2 text-right">Avg ₹</th><th className="px-3 py-2">Status</th><th className="px-3 py-2">Note</th></tr>
            </thead>
            <tbody>
              {orders?.map((o) => (
                <tr key={o.id} className="border-t border-line">
                  <td className="num px-3 py-2">{o.id}</td>
                  <td className="px-3 py-2 text-xs">{istTime(o.created_at)}</td>
                  <td className="num px-3 py-2">{o.tag}</td>
                  <td className="px-3 py-2 text-xs">{o.purpose}</td>
                  <td className="px-3 py-2"><span className={o.side === "BUY" ? "text-up" : "text-down"}>{o.side}</span> {o.qty} {o.symbol} <span className="text-xs text-muted">{o.order_type}{o.limit_price ? ` @${o.limit_price}` : ""}{o.trigger_price ? ` trg ${o.trigger_price}` : ""}</span></td>
                  <td className="num px-3 py-2 text-right">{o.filled_qty}/{o.qty}</td>
                  <td className="num px-3 py-2 text-right">{inr(o.avg_price, 2)}</td>
                  <td className="px-3 py-2"><Pill s={o.status} />{o.attempts > 1 && <span className="ml-1 text-xs text-muted">{o.attempts} tries</span>}</td>
                  <td className="max-w-xs truncate px-3 py-2 text-xs text-muted" title={o.message}>{o.message}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <div className="card overflow-x-auto p-0">
          <table className="w-full text-sm">
            <thead className="bg-slate-50 text-left text-xs uppercase text-muted">
              <tr><th className="px-3 py-2">#</th><th className="px-3 py-2">Agent</th><th className="px-3 py-2">Trade</th><th className="px-3 py-2 text-right">Conf</th><th className="px-3 py-2">Risk verdict</th><th className="px-3 py-2">Why</th><th className="px-3 py-2">Status</th></tr>
            </thead>
            <tbody>
              {props?.map((p) => (
                <tr key={p.id} className="border-t border-line align-top">
                  <td className="num px-3 py-2">{p.id}</td>
                  <td className="num px-3 py-2">{p.agent_id}</td>
                  <td className="px-3 py-2"><span className={p.side === "BUY" ? "text-up" : "text-down"}>{p.side}</span> {p.qty} {p.symbol}
                    <div className="max-w-xs text-xs text-muted">{p.proposal.rationale}</div></td>
                  <td className="num px-3 py-2 text-right">{p.proposal.confidence.toFixed(2)}</td>
                  <td className="px-3 py-2 text-xs font-bold">{p.verdict}</td>
                  <td className="max-w-md px-3 py-2 text-xs">{p.reasons.join("; ")}</td>
                  <td className="px-3 py-2"><Pill s={p.status} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
