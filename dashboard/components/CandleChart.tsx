"use client";

import { CandlestickSeries, ColorType, createChart, createSeriesMarkers, HistogramSeries, type SeriesMarker, type Time, type UTCTimestamp } from "lightweight-charts";
import { useEffect, useRef } from "react";
import type { Trade } from "@/lib/api";

type Candle = { time: number; open: number; high: number; low: number; close: number; volume: number };
const IST = 19800; // lightweight-charts shows UTC: shift so the axis reads Indian time

export function CandleChart({ candles, trades }: { candles: Candle[]; trades: Trade[] }) {
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!ref.current || !candles.length) return;
    const chart = createChart(ref.current, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: "#ffffff" }, textColor: "#475569", fontSize: 11 },
      grid: { vertLines: { color: "#f1f5f9" }, horzLines: { color: "#f1f5f9" } },
      timeScale: { timeVisible: true, secondsVisible: false, borderColor: "#e2e8f0" },
      rightPriceScale: { borderColor: "#e2e8f0" },
      crosshair: { mode: 0 },
    });
    const series = chart.addSeries(CandlestickSeries, {
      upColor: "#16a34a", downColor: "#dc2626", borderVisible: false, wickUpColor: "#16a34a", wickDownColor: "#dc2626",
    });
    series.setData(candles.map((c) => ({ time: (c.time + IST) as UTCTimestamp, open: c.open, high: c.high, low: c.low, close: c.close })));
    const vol = chart.addSeries(HistogramSeries, { priceScaleId: "vol", priceFormat: { type: "volume" }, color: "#cbd5e1" });
    vol.priceScale().applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
    vol.setData(candles.map((c) => ({ time: (c.time + IST) as UTCTimestamp, value: c.volume, color: c.close >= c.open ? "#bbf7d0" : "#fecaca" })));

    // A marker sits on the bar where the fill happened (the bar AFTER the signal).
    const times = candles.map((c) => c.time);
    const snap = (iso: string) => {
      const t = Math.floor(new Date(iso).getTime() / 1000);
      let lo = 0, hi = times.length - 1;
      while (lo < hi) { const mid = (lo + hi + 1) >> 1; if (times[mid] <= t) lo = mid; else hi = mid - 1; }
      return (times[lo] + IST) as UTCTimestamp;
    };
    // Labels only when they stay readable; with many trades the shapes and colours carry the meaning.
    const labels = trades.length <= 25;
    const k = (v: number) => (Math.abs(v) >= 1000 ? `${(v / 1000).toFixed(1)}k` : `${Math.round(v)}`);
    const markers: SeriesMarker<Time>[] = [];
    for (const t of trades) {
      const long = t.side === "LONG";
      markers.push({ time: snap(t.entry_ts), position: long ? "belowBar" : "aboveBar", shape: long ? "arrowUp" : "arrowDown",
        color: "#257de0", text: labels ? (long ? "B" : "S") : "" });
      markers.push({ time: snap(t.exit_ts), position: long ? "aboveBar" : "belowBar", shape: "circle",
        color: t.net_pnl >= 0 ? "#16a34a" : "#dc2626", text: labels ? `${t.net_pnl >= 0 ? "+" : ""}${k(t.net_pnl)}` : "" });
    }
    markers.sort((a, b) => (a.time as number) - (b.time as number));
    createSeriesMarkers(series, markers);
    chart.timeScale().fitContent();
    return () => chart.remove();
  }, [candles, trades]);

  return <div ref={ref} className="h-[420px] w-full" />;
}
