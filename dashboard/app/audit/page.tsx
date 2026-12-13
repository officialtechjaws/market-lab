"use client";

import { Fragment, useState } from "react";
import useSWR from "swr";
import { fetcher } from "@/lib/api";
import { istTime, type Activity, type AuditRow } from "@/lib/firm";
import { useRefresh } from "@/lib/live";

export default function AuditPage() {
  const [filter, setFilter] = useState("");
  const { data: verify, mutate } = useSWR<{ ok: boolean; rows: number; broken_at?: number; head?: string }>("/api/audit/verify", fetcher);
  const { data: rows } = useSWR<AuditRow[]>(`/api/audit?limit=300${filter ? `&action=${encodeURIComponent(filter)}` : ""}`, fetcher, { refreshInterval: useRefresh(4000) });
  const { data: feed } = useSWR<Activity[]>("/api/activity?limit=200", fetcher, { refreshInterval: useRefresh(3000) });
  const [open, setOpen] = useState<number | null>(null);

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-2xl font-bold">Activity & audit log</h1>
        <p className="text-sm text-muted">Every proposal, risk decision, approval, order, fill, setting change and kill-switch action. The log is hash-chained: editing or deleting any row breaks the chain.</p>
      </div>
      <div className="card flex flex-wrap items-center gap-3">
        {verify && (verify.ok
          ? <span className="rounded-full bg-emerald-100 px-3 py-1 text-sm font-bold text-emerald-800">chain intact · {verify.rows} entries</span>
          : <span className="rounded-full bg-red-600 px-3 py-1 text-sm font-bold text-white">CHAIN BROKEN at entry #{verify.broken_at}</span>)}
        {verify?.head && <span className="num text-xs text-muted">head {verify.head.slice(0, 16)}…</span>}
        <button className="btn-ghost px-3 py-1 text-xs" onClick={() => mutate()}>Verify again</button>
        <select className="input ml-auto w-48" value={filter} onChange={(e) => setFilter(e.target.value)}>
          <option value="">all actions</option>
          {["proposal", "risk", "approval", "order", "fill", "killswitch", "agent", "firm", "risk.config"].map((a) => <option key={a}>{a}</option>)}
        </select>
      </div>
      <div className="grid gap-5 xl:grid-cols-[1fr_420px]">
        <div className="card overflow-x-auto p-0">
          <table className="w-full text-sm">
            <thead className="bg-slate-50 text-left text-xs uppercase text-muted">
              <tr><th className="px-3 py-2">#</th><th className="px-3 py-2">Time</th><th className="px-3 py-2">Actor</th><th className="px-3 py-2">Action</th><th className="px-3 py-2">Entity</th><th className="px-3 py-2">Hash</th></tr>
            </thead>
            <tbody>
              {rows?.map((r) => (
                <Fragment key={r.id}>
                  <tr className="cursor-pointer border-t border-line hover:bg-slate-50" onClick={() => setOpen(open === r.id ? null : r.id)}>
                    <td className="num px-3 py-1.5">{r.id}</td>
                    <td className="px-3 py-1.5 text-xs">{istTime(r.ts)}</td>
                    <td className="num px-3 py-1.5">{r.actor}</td>
                    <td className="px-3 py-1.5 font-semibold">{r.action}</td>
                    <td className="px-3 py-1.5 text-xs">{r.entity} {r.entity_id}</td>
                    <td className="num px-3 py-1.5 text-xs text-muted">{r.hash.slice(0, 10)}</td>
                  </tr>
                  {open === r.id && (
                    <tr><td colSpan={6} className="bg-slate-50 px-3 py-2"><pre className="num whitespace-pre-wrap text-xs">{JSON.stringify(r.data, null, 2)}</pre></td></tr>
                  )}
                </Fragment>
              ))}
            </tbody>
          </table>
        </div>
        <div className="card max-h-[800px] overflow-y-auto">
          <div className="label mb-2">Activity feed</div>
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
