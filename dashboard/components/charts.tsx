"use client";

import { Area, AreaChart, CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import type { Point } from "@/lib/api";
import { inr } from "@/lib/api";

// Reference palette (validated with the dataviz validator): categorical order is fixed, never cycled.
export const SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"];
const BENCH = "#9c9c9c";
const AXIS = { fontSize: 11, fill: "#64748b" };
const GRID = "#eef2f6";

function thin<T>(rows: T[], max = 2500): T[] {
  if (rows.length <= max) return rows;
  const k = Math.ceil(rows.length / max);
  return rows.filter((_, i) => i % k === 0 || i === rows.length - 1);
}

const dayFmt = (iso: string) => iso.slice(0, 10);
const shortInr = (v: number) => (Math.abs(v) >= 1e7 ? `${(v / 1e7).toFixed(2)} Cr` : Math.abs(v) >= 1e5 ? `${(v / 1e5).toFixed(1)} L` : inr(v));

export function EquityChart({ equity, benchmark }: { equity: Point[]; benchmark?: Point[] }) {
  const b = new Map((benchmark ?? []).map(([t, v]) => [t, v]));
  const rows = thin(equity.map(([t, v]) => ({ t, strategy: v, benchmark: b.get(t) })));
  const hasBench = rows.some((r) => r.benchmark != null);
  return (
    <ResponsiveContainer width="100%" height={300}>
      <LineChart data={rows} margin={{ top: 8, right: 16, bottom: 0, left: 8 }}>
        <CartesianGrid stroke={GRID} vertical={false} />
        <XAxis dataKey="t" tickFormatter={dayFmt} tick={AXIS} minTickGap={60} stroke="#cbd5e1" />
        <YAxis tickFormatter={shortInr} tick={AXIS} width={70} domain={["auto", "auto"]} stroke="#cbd5e1" />
        <Tooltip formatter={(v) => `₹ ${inr(Number(v))}`} labelFormatter={(l) => String(l).replace("T", " ").slice(0, 16)}
          contentStyle={{ fontSize: 12, borderRadius: 8 }} cursor={{ stroke: "#94a3b8", strokeDasharray: "3 3" }} />
        {hasBench && <Legend verticalAlign="top" height={24} iconType="plainline" wrapperStyle={{ fontSize: 12 }} />}
        <Line dataKey="strategy" name="Strategy (net of charges)" stroke={SERIES[0]} strokeWidth={2} dot={false} isAnimationActive={false} />
        {hasBench && <Line dataKey="benchmark" name="Buy & hold, equal weight (no costs)" stroke={BENCH} strokeWidth={1.5}
          strokeDasharray="4 3" dot={false} isAnimationActive={false} />}
      </LineChart>
    </ResponsiveContainer>
  );
}

export function DrawdownChart({ drawdown }: { drawdown: Point[] }) {
  const rows = thin(drawdown.map(([t, v]) => ({ t, dd: v })));
  return (
    <ResponsiveContainer width="100%" height={170}>
      <AreaChart data={rows} margin={{ top: 4, right: 16, bottom: 0, left: 8 }}>
        <CartesianGrid stroke={GRID} vertical={false} />
        <XAxis dataKey="t" tickFormatter={dayFmt} tick={AXIS} minTickGap={60} stroke="#cbd5e1" />
        <YAxis tickFormatter={(v) => `${v}%`} tick={AXIS} width={70} stroke="#cbd5e1" />
        <Tooltip formatter={(v) => [`${Number(v).toFixed(2)}%`, "Drawdown"]} labelFormatter={(l) => String(l).replace("T", " ").slice(0, 16)}
          contentStyle={{ fontSize: 12, borderRadius: 8 }} />
        <Area dataKey="dd" stroke="#ec4647" strokeWidth={1.5} fill="#ec4647" fillOpacity={0.15} isAnimationActive={false} />
      </AreaChart>
    </ResponsiveContainer>
  );
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

// Diverging: blue (gain) <-> red (loss) around a neutral gray, equal steps per arm.
const POS = ["#efefef", "#d3e5fa", "#a8cbf3", "#6fa8e9", "#257de0"];
const NEG = ["#efefef", "#fbd9d9", "#f6b0b0", "#f17f7f", "#ec4647"];
function cellColor(v: number | null, cap: number) {
  if (v == null) return { background: "transparent", color: "#94a3b8" };
  const step = Math.min(4, Math.ceil((Math.abs(v) / cap) * 4));
  const bg = (v >= 0 ? POS : NEG)[step];
  return { background: bg, color: step >= 4 ? "#fff" : "#0f172a" };
}

export function MonthlyHeatmap({ monthly }: { monthly: { year: number; month: number; ret_pct: number | null }[] }) {
  if (!monthly.length) return <p className="text-sm text-muted">No data.</p>;
  const years = [...new Set(monthly.map((m) => m.year))].sort();
  const get = (y: number, mo: number) => monthly.find((m) => m.year === y && m.month === mo)?.ret_pct ?? null;
  const cap = Math.max(1, ...monthly.map((m) => Math.abs(m.ret_pct ?? 0)));
  const yearRet = (y: number) => {
    const r = monthly.filter((m) => m.year === y && m.ret_pct != null).reduce((a, m) => a * (1 + (m.ret_pct as number) / 100), 1);
    return (r - 1) * 100;
  };
  return (
    <div className="overflow-x-auto">
      <table className="w-full border-separate border-spacing-0.5 text-center text-xs">
        <thead>
          <tr className="text-muted">
            <th className="text-left font-semibold">Year</th>
            {MONTHS.map((m) => <th key={m} className="font-semibold">{m}</th>)}
            <th className="font-semibold">Year</th>
          </tr>
        </thead>
        <tbody>
          {years.map((y) => (
            <tr key={y}>
              <td className="pr-2 text-left font-semibold">{y}</td>
              {MONTHS.map((_, i) => {
                const v = get(y, i + 1);
                return (
                  <td key={i} className="num h-8 min-w-12 rounded" style={cellColor(v, cap)} title={v == null ? "" : `${MONTHS[i]} ${y}: ${v.toFixed(2)}%`}>
                    {v == null ? "" : v.toFixed(1)}
                  </td>
                );
              })}
              <td className={`num px-1 font-bold ${yearRet(y) >= 0 ? "text-blue-700" : "text-down"}`}>{yearRet(y).toFixed(1)}%</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="mt-2 text-[11px] text-muted">Monthly return in %, from the previous month&apos;s closing equity. Blue = gain, red = loss, grey ≈ flat.</p>
    </div>
  );
}

export function CompareChart({ runs }: { runs: { id: number; name: string; equity: Point[] }[] }) {
  // Indexed to 100 at each run's start so runs with different capital share one axis.
  const map = new Map<string, Record<string, number | string>>();
  runs.forEach((r) => {
    const base = r.equity[0]?.[1] || 1;
    r.equity.forEach(([t, v]) => {
      const k = t.slice(0, 10);
      const row = map.get(k) ?? { t: k };
      row[`r${r.id}`] = +((v / base) * 100).toFixed(2);
      map.set(k, row);
    });
  });
  const rows = thin([...map.values()].sort((a, b) => String(a.t).localeCompare(String(b.t))));
  return (
    <ResponsiveContainer width="100%" height={320}>
      <LineChart data={rows} margin={{ top: 8, right: 16, bottom: 0, left: 8 }}>
        <CartesianGrid stroke={GRID} vertical={false} />
        <XAxis dataKey="t" tick={AXIS} minTickGap={60} stroke="#cbd5e1" />
        <YAxis tick={AXIS} width={50} domain={["auto", "auto"]} stroke="#cbd5e1" />
        <Tooltip contentStyle={{ fontSize: 12, borderRadius: 8 }} formatter={(v) => Number(v).toFixed(2)} />
        <Legend verticalAlign="top" height={28} iconType="plainline" wrapperStyle={{ fontSize: 12 }} />
        {runs.map((r, i) => (
          <Line key={r.id} dataKey={`r${r.id}`} name={`#${r.id} ${r.name}`} stroke={SERIES[i % SERIES.length]} strokeWidth={2}
            dot={false} connectNulls isAnimationActive={false} />
        ))}
      </LineChart>
    </ResponsiveContainer>
  );
}
