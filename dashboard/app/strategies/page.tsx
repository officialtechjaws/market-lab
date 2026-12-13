"use client";

import Link from "next/link";
import { useState } from "react";
import useSWR from "swr";
import { api, fetcher, type Issue, type StrategyItem, type StrategyVersion } from "@/lib/api";

export default function StrategiesPage() {
  const { data: list, mutate } = useSWR<StrategyItem[]>("/api/strategies", fetcher);
  const [name, setName] = useState("");
  const [code, setCode] = useState("");
  const [issues, setIssues] = useState<Issue[] | null>(null);
  const [ok, setOk] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [openId, setOpenId] = useState<number | null>(null);
  const { data: detail } = useSWR<StrategyItem & { versions: StrategyVersion[] }>(openId ? `/api/strategies/${openId}` : null, fetcher);

  async function loadTemplate() { setCode((await api.template()).code); setIssues(null); setOk(null); }
  async function validate() {
    setBusy(true); setOk(null);
    try {
      const r = await api.validate(code);
      setIssues(r.ok ? [] : r.issues ?? []);
      if (r.ok && r.meta) setOk(`Valid ✓ "${r.meta.name}" with params ${JSON.stringify(r.meta.params)}`);
    } catch (e) { setIssues([{ line: 0, message: (e as Error).message }]); }
    setBusy(false);
  }
  async function save() {
    setBusy(true); setOk(null);
    try {
      const r = await api.saveStrategy(name, code);
      setIssues([]);
      setOk(r.unchanged ? `No change: identical to v${r.version}` : `Saved "${name}" as v${r.version}`);
      mutate();
    } catch (e) {
      const body = (e as { body?: { issues?: Issue[] } }).body;
      setIssues(body?.issues ?? [{ line: 0, message: (e as Error).message }]);
    }
    setBusy(false);
  }
  function onFile(f: File | undefined) {
    if (!f) return;
    f.text().then((t) => { setCode(t); setIssues(null); setOk(null); if (!name) setName(f.name.replace(/\.py$/, "").replace(/[_-]+/g, " ")); });
  }

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-2xl font-extrabold tracking-tight">Strategies</h1>
        <p className="text-sm text-muted">
          A strategy is a Python file with <code>class Strategy(BaseStrategy)</code> and an <code>on_bar(bar, ctx)</code> method that returns signals.
          Uploaded code runs in a sandbox: no files, network or processes. Saving under an existing name creates a new version; old versions and their runs are kept.
        </p>
      </div>

      <div className="grid gap-5 xl:grid-cols-[1.4fr_1fr]">
        <section className="card space-y-3">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="mr-auto font-bold">Upload or write</h2>
            <button className="btn-ghost py-1.5 text-xs" onClick={loadTemplate}>Load template</button>
            <label className="btn-ghost cursor-pointer py-1.5 text-xs">Open .py file<input type="file" accept=".py,text/x-python" className="hidden" onChange={(e) => onFile(e.target.files?.[0])} /></label>
          </div>
          <input className="input" placeholder="Strategy name, e.g. My breakout" value={name} onChange={(e) => setName(e.target.value)} />
          <textarea className="input h-[460px] resize-y font-mono text-xs leading-5" spellCheck={false} placeholder="Paste your strategy here, or load the template"
            value={code} onChange={(e) => { setCode(e.target.value); setOk(null); }} />
          <div className="flex flex-wrap gap-2">
            <button className="btn-ghost" disabled={!code || busy} onClick={validate}>Validate</button>
            <button className="btn-primary" disabled={!code || !name || busy} onClick={save}>Save version</button>
            {busy && <span className="self-center text-xs text-muted">Checking in the sandbox…</span>}
          </div>
          {ok && <p className="rounded-lg bg-emerald-50 px-3 py-2 text-sm text-emerald-900">{ok} · <Link className="font-semibold underline" href="/backtest">backtest it →</Link></p>}
          {issues && issues.length > 0 && (
            <div className="rounded-lg bg-red-50 px-3 py-2 text-sm text-red-900">
              <b>Fix these before saving:</b>
              <ul className="mt-1 list-disc pl-5 font-mono text-xs">{issues.map((i, k) => <li key={k} className="whitespace-pre-wrap">{i.line ? `line ${i.line}: ` : ""}{i.message}</li>)}</ul>
            </div>
          )}
        </section>

        <section className="card">
          <h2 className="mb-3 font-bold">Library</h2>
          <ul className="divide-y divide-line">
            {list?.map((s) => (
              <li key={s.id} className="py-2.5">
                <button className="w-full text-left" onClick={() => setOpenId(openId === s.id ? null : s.id)}>
                  <div className="flex items-center gap-2">
                    <span className="font-semibold">{s.name}</span>
                    {s.kind === "builtin" && <span className="rounded bg-slate-100 px-1.5 text-[10px] font-bold text-muted">BUILT-IN</span>}
                    <span className="ml-auto text-xs text-muted">v{s.latest?.version} · {s.runs} runs</span>
                  </div>
                  {s.description && <p className="text-xs text-muted">{s.description}</p>}
                </button>
                {openId === s.id && detail && (
                  <div className="mt-2 space-y-2">
                    {detail.versions.slice().reverse().map((v) => (
                      <div key={v.id} className="rounded-lg border border-line p-2 text-xs">
                        <div className="flex items-center gap-2">
                          <b>v{v.version}</b><span className="num text-muted">{v.sha}</span><span className="text-muted">{v.created_at?.slice(0, 16).replace("T", " ")}</span>
                          <button className="ml-auto text-brand" onClick={() => { setName(s.kind === "builtin" ? `${s.name} (my copy)` : s.name); setCode(v.code ?? ""); setIssues(null); setOk(null); }}>
                            {s.kind === "builtin" ? "copy & edit" : "edit"}
                          </button>
                        </div>
                        <div className="num mt-1 text-muted">{JSON.stringify(v.params)}</div>
                      </div>
                    ))}
                  </div>
                )}
              </li>
            ))}
          </ul>
        </section>
      </div>
    </div>
  );
}
