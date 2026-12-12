"use client";

import { useEffect, useState } from "react";
import useSWR from "swr";
import { fetcher, inr } from "@/lib/api";
import { firm, istTime, secsLeft, type Approval } from "@/lib/firm";
import { useRefresh } from "@/lib/live";

export default function ApprovalsPage() {
  const { data: pending, mutate } = useSWR<Approval[]>("/api/approvals?status=pending", fetcher, { refreshInterval: useRefresh(2000) });
  const { data: all, mutate: mAll } = useSWR<Approval[]>("/api/approvals?limit=50", fetcher, { refreshInterval: useRefresh(5000) });
  const [, tick] = useState(0);
  useEffect(() => { const t = setInterval(() => tick((x) => x + 1), 1000); return () => clearInterval(t); }, []);
  const done = () => { mutate(); mAll(); };
  const history = all?.filter((a) => a.status !== "PENDING") ?? [];

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-2xl font-bold">Approval queue</h1>
        <p className="text-sm text-muted">
          Trades the risk manager sent to you (after the daily loss limit or profit target, or by your settings). No answer before
          the timer runs out = rejected. Approving re-checks the hard risk rules first.
        </p>
      </div>
      {pending?.length === 0 && <div className="card text-sm text-muted">Nothing waiting for you.</div>}
      <div className="grid gap-4 lg:grid-cols-2">
        {pending?.map((a) => <Card key={a.id} a={a} onDone={done} />)}
      </div>
      <div className="card overflow-x-auto p-0">
        <div className="label px-4 pt-3">History</div>
        <table className="mt-2 w-full text-sm">
          <thead className="bg-slate-50 text-left text-xs uppercase text-muted">
            <tr><th className="px-3 py-2">#</th><th className="px-3 py-2">Trade</th><th className="px-3 py-2">Agent</th><th className="px-3 py-2">Result</th><th className="px-3 py-2">By</th><th className="px-3 py-2">When</th><th className="px-3 py-2">Note</th></tr>
          </thead>
          <tbody>
            {history.map((a) => (
              <tr key={a.id} className="border-t border-line">
                <td className="num px-3 py-2">{a.proposal_id}</td>
                <td className="px-3 py-2">{a.proposal?.side} {a.proposal?.qty} {a.proposal?.symbol}</td>
                <td className="num px-3 py-2">{a.proposal?.agent_id}</td>
                <td className="px-3 py-2"><Pill s={a.status} /></td>
                <td className="px-3 py-2">{a.decided_by}</td>
                <td className="px-3 py-2 text-xs">{istTime(a.decided_at)}</td>
                <td className="max-w-sm px-3 py-2 text-xs text-muted">{a.note}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function Pill({ s }: { s: string }) {
  const c = s === "APPROVED" ? "bg-emerald-100 text-emerald-800" : s === "EXPIRED" ? "bg-slate-200 text-slate-700" : "bg-red-100 text-red-800";
  return <span className={`rounded-full px-2 py-0.5 text-xs font-bold ${c}`}>{s}</span>;
}

function Card({ a, onDone }: { a: Approval; onDone: () => void }) {
  const p = a.proposal!;
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [gone, setGone] = useState(false);
  const left = secsLeft(a.expires_at);
  const px = p.entry ?? a.ltp ?? 0;
  const risk = p.stop_loss ? Math.abs(px - p.stop_loss) * p.qty : null;
  const reward = p.target ? Math.abs(p.target - px) * p.qty : null;
  const go = async (approve: boolean) => {
    setBusy(true); setErr(null);
    try { await (approve ? firm.approve(a.id, note) : firm.reject(a.id, note)); setGone(true); onDone(); } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  };
  if (gone) return null;
  return (
    <div className="card space-y-3 border-amber-300">
      <div className="flex items-start justify-between">
        <div>
          <div className={`text-xl font-extrabold ${p.side === "BUY" ? "text-up" : "text-down"}`}>{p.side} {p.qty} {p.symbol}</div>
          <div className="text-xs text-muted">from <b className="num">{p.agent_id}</b> · {p.segment} · confidence <b>{p.confidence.toFixed(2)}</b></div>
        </div>
        <div className={`num rounded-lg px-3 py-1 text-lg font-bold ${left < 20 ? "bg-red-100 text-red-700" : "bg-amber-100 text-amber-800"}`}>{left}s</div>
      </div>
      <div className="grid grid-cols-4 gap-2 text-sm">
        <div><div className="label">Price</div><div className="num">{inr(px, 2)}</div></div>
        <div><div className="label">Stop</div><div className="num">{inr(p.stop_loss, 2)}</div></div>
        <div><div className="label">Target</div><div className="num">{inr(p.target, 2)}</div></div>
        <div><div className="label">Value ₹</div><div className="num">{inr(px * p.qty)}</div></div>
      </div>
      <div className="text-xs">Risk ₹<b className="num">{inr(risk)}</b> · reward ₹<b className="num">{inr(reward)}</b>{risk && reward ? ` · ${(reward / risk).toFixed(1)}R` : ""}</div>
      <div className="rounded-lg bg-slate-50 p-2 text-sm">{p.rationale}</div>
      <ul className="list-disc pl-5 text-xs text-amber-900">{a.reasons.map((r) => <li key={r}>{r}</li>)}</ul>
      <input className="input" placeholder="note (optional, saved in the audit log)" value={note} onChange={(e) => setNote(e.target.value)} />
      {err && <div className="text-sm text-red-700">{err}</div>}
      <div className="flex gap-2">
        <button className="btn flex-1 bg-emerald-600 text-white hover:bg-emerald-700" disabled={busy || left === 0} onClick={() => go(true)}>Approve</button>
        <button className="btn flex-1 bg-red-600 text-white hover:bg-red-700" disabled={busy} onClick={() => go(false)}>Reject</button>
      </div>
    </div>
  );
}
