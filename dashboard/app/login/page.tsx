"use client";

import { Suspense, useState } from "react";
import { useSearchParams } from "next/navigation";
import { firm } from "@/lib/firm";

export default function LoginPage() {
  return <Suspense><LoginForm /></Suspense>;
}

function LoginForm() {
  const next = useSearchParams().get("next") || "/";
  const [pw, setPw] = useState("");
  const [code, setCode] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true); setErr(null);
    try {
      await firm.login(pw, code);
      location.href = next.startsWith("/") && !next.startsWith("//") ? next : "/";
    } catch (e) {
      setErr((e as Error).message);
      setCode("");
    } finally { setBusy(false); }
  };
  return (
    <div className="flex min-h-[70vh] items-center justify-center">
      <form onSubmit={submit} className="card w-full max-w-sm space-y-4">
        <div>
          <div className="text-xl font-extrabold">AI Firm</div>
          <div className="text-sm text-muted">Owner login: password and the 6-digit code from your authenticator app.</div>
        </div>
        <label className="block"><span className="label">Password</span>
          <input type="password" autoComplete="current-password" className="input mt-1" value={pw} onChange={(e) => setPw(e.target.value)} autoFocus /></label>
        <label className="block"><span className="label">Authenticator code</span>
          <input inputMode="numeric" autoComplete="one-time-code" maxLength={6} className="input mt-1 font-mono tracking-widest" value={code}
            onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))} /></label>
        {err && <div className="rounded-lg bg-red-50 p-2 text-sm text-red-800">{err}</div>}
        <button className="btn-primary w-full" disabled={busy || !pw}>{busy ? "Checking…" : "Log in"}</button>
      </form>
    </div>
  );
}
