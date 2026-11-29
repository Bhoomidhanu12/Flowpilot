"use client";

import { FormEvent, useEffect, useState } from "react";

import { ChangePassword } from "../../_auth/ChangePassword";
import { API_URL, ApiError, type DummyAccount, type QuickRole, api, tokenStore } from "../_lib/api";

const ROLE_ICON: Record<string, string> = {
  medical_superintendent: "🏥", doctor: "🩺", nurse: "💉", bed_manager: "🛏️", cmho: "🗺️", admin: "⚙️",
};

export function LoginCard({ onToken, title = "FlowPilot" }: { onToken: (token: string) => void; title?: string }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [mustChange, setMustChange] = useState(false);
  const [roles, setRoles] = useState<QuickRole[] | null>(null);
  const [dummies, setDummies] = useState<DummyAccount[]>([]);
  const [usePassword, setUsePassword] = useState(false);
  const [picking, setPicking] = useState<string | null>(null);

  useEffect(() => {
    api.signInOptions().then((o) => { setRoles(o.quick_signin ? o.roles : []); setDummies(o.dummy_accounts ?? []); })
      .catch(() => setRoles([]));
  }, []);

  async function signInDummy(d: DummyAccount) {
    setEmail(d.email);
    setPassword(d.password);
    setPicking(d.role);
    setError(null);
    try {
      const r = await api.login(d.email, d.password);
      onToken(r.token);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Cannot reach the FlowPilot server at " + API_URL + ".");
      setPicking(null);
    }
  }

  async function pick(role: string) {
    setPicking(role);
    setError(null);
    try {
      onToken(await api.quickSignIn(role));
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Cannot reach the FlowPilot server at " + API_URL + ".");
      setPicking(null);
    }
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const r = await api.login(email.trim(), password);
      if (r.mustChange) {
        tokenStore.set(r.token);  // only /auth/me and /auth/password work until the password is changed
        setMustChange(true);
      } else {
        onToken(r.token);
      }
    } catch (err) {
      setError(err instanceof ApiError
        ? (err.status === 401 ? "Incorrect email or password." : err.message)
        : "Cannot reach the FlowPilot server at " + API_URL + ". Is FlowPilot running on that computer?");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="flex min-h-screen items-center justify-center bg-slate-50 p-6">
      <div className="w-full max-w-sm rounded-2xl border border-slate-200 bg-white p-6 shadow-sm">
        <div className="mb-5 flex items-center gap-3">
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src="/icons/icon-192.png" alt="" className="h-11 w-11 rounded-xl" />
          <div>
            <h1 className="text-lg font-bold">{title}</h1>
            <p className="text-xs text-slate-500">{mustChange ? "Choose your password" : ((roles && roles.length > 0) || dummies.length > 0) && !usePassword ? "Hospital operations" : "Sign in with your hospital account"}</p>
          </div>
        </div>
        {dummies.length > 0 && !usePassword && !mustChange ? (
          <div>
            <p className="text-sm font-medium">Try FlowPilot with a dummy account</p>
            <p className="mb-3 text-xs text-slate-500">Simulated hospital data. Password for every dummy account: <code className="rounded bg-slate-100 px-1">{dummies[0].password}</code></p>
            <ul className="grid gap-2">
              {dummies.map((d) => (
                <li key={d.email}>
                  <button type="button" disabled={picking !== null} onClick={() => signInDummy(d)}
                    className="flex w-full items-center gap-3 rounded-xl border border-slate-200 px-3 py-2.5 text-left hover:border-teal hover:bg-teal/5 disabled:opacity-60">
                    <span aria-hidden className="text-2xl">{ROLE_ICON[d.role] ?? "👤"}</span>
                    <span className="min-w-0 flex-1">
                      <span className="block text-sm font-semibold">{d.label}</span>
                      <span className="block truncate font-mono text-[11px] text-slate-500">{d.email}</span>
                    </span>
                    <span className="text-xs font-medium text-teal">{picking === d.role ? "Signing in…" : "Sign in →"}</span>
                  </button>
                </li>
              ))}
            </ul>
            {error && <p role="alert" className="mt-3 text-sm text-red-700">{error}</p>}
            <button type="button" onClick={() => { setUsePassword(true); setEmail(""); setPassword(""); setError(null); }} className="mt-4 text-xs text-teal underline">
              Sign in with your own account
            </button>
          </div>
        ) : roles && roles.length > 0 && !usePassword && !mustChange ? (
          <div>
            <p className="mb-3 text-sm font-medium">Choose your role</p>
            <ul className="grid gap-2">
              {roles.map((r) => (
                <li key={r.role}>
                  <button type="button" disabled={picking !== null} onClick={() => pick(r.role)}
                    className="flex w-full items-center gap-3 rounded-xl border border-slate-200 px-3 py-2.5 text-left hover:border-teal hover:bg-teal/5 disabled:opacity-60">
                    <span aria-hidden className="text-2xl">{ROLE_ICON[r.role] ?? "👤"}</span>
                    <span className="flex-1">
                      <span className="block text-sm font-semibold">{r.label}</span>
                      <span className="block text-xs text-slate-500">{r.name} · {r.hint}</span>
                    </span>
                    <span className="text-sm text-teal">{picking === r.role ? "…" : "→"}</span>
                  </button>
                </li>
              ))}
            </ul>
            {error && <p role="alert" className="mt-3 text-sm text-red-700">{error}</p>}
            <button type="button" onClick={() => { setUsePassword(true); setError(null); }} className="mt-4 text-xs text-teal underline">
              Sign in with email and password instead
            </button>
            <p className="mt-2 text-[11px] text-slate-400">Prototype: choosing a role signs in directly, without a password.</p>
          </div>
        ) : mustChange ? (
          <ChangePassword required currentPassword={password} onDone={(t) => { setPassword(""); onToken(t); }} />
        ) : (
          <form onSubmit={submit}>
            <label className="block text-sm font-medium" htmlFor="email">Email</label>
            <input id="email" type="email" autoComplete="username" required value={email} onChange={(e) => setEmail(e.target.value)}
              className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-teal focus:outline-none focus:ring-2 focus:ring-teal/30" />
            <label className="mt-3 block text-sm font-medium" htmlFor="password">Password</label>
            <input id="password" type="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)}
              className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-teal focus:outline-none focus:ring-2 focus:ring-teal/30" />
            {error && <p role="alert" className="mt-3 text-sm text-red-700">{error}</p>}
            <button type="submit" disabled={busy} className="mt-5 w-full rounded-lg bg-teal px-3 py-2 text-sm font-semibold text-white hover:brightness-110 disabled:opacity-60">
              {busy ? "Signing in…" : "Sign in"}
            </button>
            <p className="mt-4 text-[11px] text-slate-500">Forgot your password? Ask your hospital administrator to reset it.</p>
            {((roles && roles.length > 0) || dummies.length > 0) && (
              <button type="button" onClick={() => { setUsePassword(false); setError(null); }} className="mt-2 text-xs text-teal underline">
                {dummies.length > 0 ? "← Use a dummy account" : "← Choose a role instead"}</button>
            )}
          </form>
        )}
      </div>
    </main>
  );
}
