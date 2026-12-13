"use client";

import { Suspense, useState } from "react";
import { useSearchParams } from "next/navigation";
import useSWR from "swr";
import { ago, fetcher, firm, type LiveStatus } from "@/lib/firm";
import { useRefresh } from "@/lib/live";

export default function LivePage() {
  return <Suspense><Live /></Suspense>;
}

function Live() {
  const q = useSearchParams();
  const { data: st, mutate } = useSWR<LiveStatus>("/api/live/status", fetcher, { refreshInterval: useRefresh(5000) });
  const [typed, setTyped] = useState("");
  const [reason, setReason] = useState("");
  const [msg, setMsg] = useState<string | null>(q.get("fyers") === "ok" ? "FYERS login ok: today's token is ready." :
    q.get("fyers") === "error" ? `FYERS login failed${q.get("msg") ? `: ${q.get("msg")}` : ""}. See the activity log.` : null);
  const [busy, setBusy] = useState(false);
  const run = async (fn: () => Promise<unknown>, ok: string) => {
    setBusy(true); setMsg(null);
    try { await fn(); setMsg(ok); setTyped(""); } catch (e) { setMsg((e as Error).message); }
    setBusy(false); mutate();
  };
  if (!st) return <div className="text-muted">Loading…</div>;
  const live = st.mode === "live";
  const fy = st.fyers;

  return (
    <div className="max-w-4xl space-y-5">
      <div>
        <h1 className="text-2xl font-bold">Live trading</h1>
        <p className="text-sm text-muted">Real money. Off by default; it switches back to paper whenever the API restarts.</p>
      </div>
      {msg && <div className="card text-sm">{msg}</div>}

      <div className={`card border-2 ${live ? "border-red-600 bg-red-50" : "border-emerald-300"}`}>
        <div className="label">Now trading on</div>
        <div className={`text-2xl font-extrabold ${live ? "text-red-700" : "text-emerald-700"}`}>
          {live ? "LIVE: REAL MONEY (FYERS)" : "PAPER (simulated)"}
        </div>
        {live && <div className="text-sm">since {ago(st.live_since)}. To stop: kill switch (flattens everything), then “Back to paper”.</div>}
      </div>

      <div className="card space-y-3 text-sm">
        <div className="label">1 · FYERS login (every trading day)</div>
        {!fy.configured ? (
          <p>Set <code>FYERS_APP_ID</code>, <code>FYERS_SECRET_KEY</code> and <code>FYERS_REDIRECT_URI</code> in <code>.env</code>
            (README → FYERS app). The redirect URI must be exactly: <code>{fy.redirect_uri}</code></p>
        ) : (
          <>
            <div>
              App <span className="num">{fy.app_id}</span> ·{" "}
              {fy.logged_in ? <b className="text-up">logged in {ago(fy.since)}{fy.name ? ` as ${fy.name}` : ""}</b> : <b className="text-down">not logged in today</b>}
            </div>
            {fy.last_error && <div className="text-xs text-red-700">{fy.last_error}</div>}
            <div className="flex flex-wrap gap-2">
              <button className="btn-primary" disabled={busy} onClick={() => run(async () => { location.href = (await firm.fyersLogin()).url; }, "Opening FYERS…")}>
                Log in to FYERS
              </button>
              {fy.logged_in && <button className="btn-ghost" disabled={busy} onClick={() => run(firm.fyersCheck, "FYERS token works.")}>Check token</button>}
            </div>
            <p className="text-xs text-muted">You log in on fyers.in (with FYERS&apos; own 2FA); FYERS sends you back here. The token stays in memory
              only and expires daily (SEBI: no long-lived sessions). Orders are accepted only from the static IP registered in your FYERS app.</p>
          </>
        )}
      </div>

      {!live ? (
        <div className="card space-y-3 text-sm">
          <div className="label">2 · Checklist</div>
          {st.blockers.length ? (
            <ul className="space-y-1">{st.blockers.map((b) => <li key={b} className="text-red-700">✗ {b}</li>)}</ul>
          ) : <div className="text-up font-semibold">✓ everything is ready</div>}
          <div className="label pt-2">3 · Confirm</div>
          <p>Type <code className="font-bold">{st.confirm_phrase}</code> to send real orders to FYERS. The same risk rules, approvals,
            kill switch and audit log apply. Start the agents afterwards with the <b>Live FYERS ticks</b> feed.</p>
          <input className="input font-mono" value={typed} onChange={(e) => setTyped(e.target.value)} placeholder={st.confirm_phrase} />
          <button className="btn bg-red-600 text-white hover:bg-red-700" disabled={busy || typed !== st.confirm_phrase || st.blockers.length > 0}
            onClick={() => run(() => firm.arm(typed), "LIVE armed. Real orders go to FYERS from now on.")}>
            Go live
          </button>
        </div>
      ) : (
        <div className="card space-y-3 text-sm">
          <div className="label">Back to paper</div>
          <p>Allowed when the agents are paused and you are flat with no open orders (the kill switch does that).</p>
          <input className="input" value={reason} onChange={(e) => setReason(e.target.value)} placeholder="reason (audit log)" />
          <button className="btn-ghost" disabled={busy} onClick={() => run(() => firm.disarm(reason), "Back on paper.")}>Back to paper</button>
        </div>
      )}
    </div>
  );
}
