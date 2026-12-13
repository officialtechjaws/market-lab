"use client";
// Live updates: one WebSocket (/api/ws) for the whole app. Every firm event triggers a debounced SWR revalidation of
// the data it affects, so pages update within a fraction of a second instead of waiting for their polling timer.
// If the socket cannot connect (proxy without WebSocket support, API restarting) it falls back to polling
// /api/events?after=<last id> every 2 s, so nothing is ever missed.
import { createContext, useContext, useEffect, useRef, useState } from "react";
import { useSWRConfig } from "swr";
import { authGuard } from "./api";

export type FirmEvent = { id: number; ts: string; kind: string; agent_id: string; data: Record<string, unknown> & { message?: string; level?: string } };
type Live = { mode: "connecting" | "live" | "polling"; events: FirmEvent[]; prices: Record<string, number>; last: FirmEvent | null };

const Ctx = createContext<Live>({ mode: "connecting", events: [], prices: {}, last: null });
export const useLive = () => useContext(Ctx);
// polling interval to use for a page: slow when pushes arrive, the given value otherwise
export const useRefresh = (ms: number) => (useContext(Ctx).mode === "live" ? Math.max(ms, 15000) : ms);

const AFFECTS: Record<string, string[]> = {
  bar: ["/api/firm/status", "/api/positions"],
  status: ["/api/firm/status", "/api/positions"],
  proposal: ["/api/proposals"],
  risk: ["/api/proposals", "/api/agents"],
  approval: ["/api/approvals", "/api/proposals", "/api/firm/status"],
  order: ["/api/orders", "/api/positions", "/api/agents"],
  fill: ["/api/orders", "/api/positions", "/api/agents", "/api/fills", "/api/firm/status"],
  killswitch: ["/api/"],
  live: ["/api/"],
  firm: ["/api/firm/status", "/api/agents"],
  config: ["/api/risk", "/api/firm/status"],
  error: ["/api/agents"],
};
const ALWAYS = ["/api/activity", "/api/audit"];

export function LiveProvider({ children }: { children: React.ReactNode }) {
  const { mutate } = useSWRConfig();
  const [state, setState] = useState<Live>({ mode: "connecting", events: [], prices: {}, last: null });
  const lastId = useRef(0);
  const pending = useRef<Set<string>>(new Set());
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    let ws: WebSocket | null = null;
    let poll: ReturnType<typeof setInterval> | null = null;
    let retry: ReturnType<typeof setTimeout> | null = null;
    let fails = 0;
    let closed = false;

    const flush = () => {
      const prefixes = [...pending.current];
      pending.current.clear();
      timer.current = null;
      mutate((key) => typeof key === "string" && prefixes.some((p) => key.startsWith(p)));
    };
    const onEvents = (evs: FirmEvent[]) => {
      const fresh = evs.filter((e) => e.id > lastId.current);
      if (!fresh.length) return;
      lastId.current = fresh[fresh.length - 1].id;
      for (const e of fresh) [...(AFFECTS[e.kind] ?? []), ...ALWAYS].forEach((p) => pending.current.add(p));
      if (!timer.current) timer.current = setTimeout(flush, 300);
      setState((s) => {
        const prices = { ...s.prices };
        for (const e of fresh) {
          if (e.kind === "bar") {
            const bars = (e.data.bars ?? {}) as Record<string, { close: number }>;
            for (const [sym, b] of Object.entries(bars)) prices[sym] = b.close;
          }
        }
        return { ...s, events: [...fresh.reverse(), ...s.events].slice(0, 300), prices, last: fresh[0] };
      });
    };
    const startPolling = () => {
      if (poll) return;
      setState((s) => ({ ...s, mode: "polling" }));
      const tick = async () => {
        try {
          const r = await fetch(`/api/events?after=${lastId.current}&limit=500`);
          authGuard(r);
          if (r.ok) onEvents(await r.json());
        } catch { /* API down: the header shows it */ }
      };
      tick();
      poll = setInterval(tick, 2000);
    };
    const connect = () => {
      if (closed) return;
      const url = `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api/ws`;
      try { ws = new WebSocket(url); } catch { fails++; startPolling(); return; }
      ws.onopen = () => {
        fails = 0;
        if (poll) { clearInterval(poll); poll = null; }
        setState((s) => ({ ...s, mode: "live" }));
      };
      ws.onmessage = (m) => { try { onEvents([JSON.parse(m.data)]); } catch { /* ignore */ } };
      ws.onclose = () => {
        ws = null;
        if (closed) return;
        fails++;
        startPolling();                                   // never go blind while reconnecting
        retry = setTimeout(connect, Math.min(30000, 1000 * 2 ** Math.min(fails, 5)));
      };
      ws.onerror = () => ws?.close();
    };
    connect();
    return () => {
      closed = true;
      ws?.close();
      if (poll) clearInterval(poll);
      if (retry) clearTimeout(retry);
      if (timer.current) clearTimeout(timer.current);
    };
  }, [mutate]);

  return <Ctx.Provider value={state}>{children}</Ctx.Provider>;
}

export function LiveDot() {
  const { mode } = useLive();
  const c = mode === "live" ? "bg-emerald-500" : mode === "polling" ? "bg-amber-400" : "bg-slate-300";
  const label = mode === "live" ? "REAL-TIME" : mode === "polling" ? "POLLING" : "…";   // not "LIVE": that word means real money
  return (
    <span className="inline-flex items-center gap-1.5 text-[11px] font-bold text-slate-600" title={mode === "live" ? "Real-time updates over WebSocket" : "WebSocket unavailable: polling every 2 s"}>
      <span className={`relative h-2.5 w-2.5 rounded-full ${c}`}>
        {mode === "live" && <span className="absolute inset-0 animate-ping rounded-full bg-emerald-400 opacity-60" />}
      </span>
      <span className="hidden sm:inline">{label}</span>
    </span>
  );
}
