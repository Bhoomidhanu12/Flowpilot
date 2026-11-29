"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { ApiError, api, formatMinutes, request, tokenStore } from "../beds/_lib/api";
import { LoginCard } from "../beds/_components/LoginCard";
import type { CurrentUser } from "../beds/_lib/types";

interface Registration {
  symptoms: string;
  language: string;
  channel: string;
  suggested_department: string | null;
  suggestion_reasons: string[];
  department: string | null;
  department_set_by: string;
  red_flags: string[];
  abha_status: string;
  registered_at: string;
}

interface TokenRow {
  id: number;
  token: string;
  department: string;
  status: "waiting" | "called" | "completed" | "not_seen";
  issued_at: string;
  called_at: string | null;
  self_registered: boolean;
  waited_minutes: number;
  patient: { name: string; sex: string | null; phone: string | null; age: number | null; abha_id: string | null } | null;
  registration: Registration | null;
}

interface Dept {
  code: string;
  name: string;
  name_hi: string;
  issued: number;
  waiting: number;
  completed: number;
  now_serving: string[];
  minutes_per_patient: number;
  speed_source: string;
  longest_wait_minutes: number;
}

interface FrontDeskData {
  hospital: { name: string; is_simulation: boolean; simulation_live: boolean; as_of: string };
  departments: Dept[];
  tokens: TokenRow[];
  emergency_redirects: Registration[];
}

const post = (path: string, body?: unknown) => request<TokenRow>(path, {
  method: "POST", headers: { "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined });

export default function FrontDeskPage() {
  const [token, setToken] = useState<string | null>(null);
  const [ready, setReady] = useState(false);
  useEffect(() => { setToken(tokenStore.get()); setReady(true); }, []);
  const logout = useCallback(() => { tokenStore.clear(); setToken(null); }, []);
  if (!ready) return null;
  if (!token) return <LoginCard title="OPD front desk" onToken={(t) => { tokenStore.set(t); setToken(t); }} />;
  return <FrontDesk onLogout={logout} />;
}

const STATUS_STYLE: Record<TokenRow["status"], string> = {
  waiting: "bg-sky-50 text-sky-800", called: "bg-emerald-50 text-emerald-800",
  completed: "bg-slate-100 text-slate-600", not_seen: "bg-red-50 text-red-700",
};

function FrontDesk({ onLogout }: { onLogout: () => void }) {
  const [user, setUser] = useState<CurrentUser | null>(null);
  const [data, setData] = useState<FrontDeskData | null>(null);
  const [filter, setFilter] = useState<string>("all");
  const [onlyChat, setOnlyChat] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const load = useCallback(() => {
    request<FrontDeskData>("/opd/front-desk").then((d) => { setData(d); setError(null); })
      .catch((e) => {
        if (e instanceof ApiError && e.status === 401) onLogout();
        else setError(e instanceof ApiError && e.status === 403 ? "The front desk is for nurses and administrators." : "Could not load the OPD.");
      });
  }, [onLogout]);

  useEffect(() => {
    api.me().then(setUser).catch(onLogout);
    load();
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, [load, onLogout]);

  async function act(label: string, fn: () => Promise<unknown>) {
    setBusy(label);
    setError(null);
    try { await fn(); load(); } catch (e) { setError(e instanceof ApiError ? e.message : "Action failed"); } finally { setBusy(null); }
  }

  const rows = (data?.tokens ?? []).filter((t) => (filter === "all" || t.department === filter) && (!onlyChat || t.self_registered));

  return (
    <main className="min-h-screen pb-10">
      <header className="border-b border-slate-200 bg-white">
        <div className="mx-auto flex max-w-[1500px] flex-wrap items-center justify-between gap-3 px-6 py-3">
          <div className="flex items-center gap-3">
            <Link href="/" className="flex h-9 w-9 items-center justify-center rounded-xl bg-teal font-bold text-white" aria-label="FlowPilot home">F</Link>
            <div>
              <h1 className="font-bold leading-tight">OPD front desk</h1>
              <p className="text-xs text-slate-500">{data?.hospital.name ?? "Loading…"} · today&apos;s tokens</p>
            </div>
          </div>
          <div className="flex items-center gap-2 text-sm">
            <Link href="/opd" target="_blank" className="rounded-lg border border-slate-200 px-3 py-1.5 text-xs font-medium hover:bg-slate-50">Patient chat ↗</Link>
            <Link href="/front-desk/tv" target="_blank" className="rounded-lg bg-ink px-3 py-1.5 text-xs font-semibold text-white">Open TV display ↗</Link>
            {user && <span className="hidden text-xs text-slate-500 md:inline">{user.full_name}</span>}
            <button type="button" onClick={onLogout} className="rounded-lg border border-slate-200 px-3 py-1.5 text-xs font-medium hover:bg-slate-50">Sign out</button>
          </div>
        </div>
      </header>

      <div className="mx-auto max-w-[1500px] space-y-5 px-6 py-5">
        {error && <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-800">{error}</p>}
        {data?.hospital.simulation_live && (
          <p className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900">A simulation is running this hospital: queue actions are disabled until it finishes. Chat registrations still work.</p>
        )}

        {data && data.emergency_redirects.length > 0 && (
          <section aria-labelledby="em-title" className="rounded-2xl border-2 border-red-300 bg-red-50 p-4">
            <h2 id="em-title" className="font-semibold text-red-800">🚨 Sent to Emergency by the chat ({data.emergency_redirects.length})</h2>
            <ul className="mt-2 space-y-1 text-sm text-red-900">
              {data.emergency_redirects.slice(0, 5).map((r, i) => (
                <li key={i}><b>{r.red_flags.join(", ")}</b>: “{r.symptoms}” <span className="text-xs text-red-700">({r.channel}, {r.language})</span></li>
              ))}
            </ul>
          </section>
        )}

        <section aria-label="Departments" className="grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-6">
          {data?.departments.map((d) => (
            <div key={d.code} className={`rounded-2xl border bg-white p-3 shadow-sm ${filter === d.code ? "border-teal ring-1 ring-teal" : "border-slate-200"}`}>
              <button type="button" onClick={() => setFilter(filter === d.code ? "all" : d.code)} className="w-full text-left">
                <p className="text-xs font-semibold text-slate-500">{d.code}</p>
                <p className="truncate text-sm font-semibold">{d.name}</p>
                <p className="mt-1 text-2xl font-bold tabular-nums">{d.waiting}<span className="ml-1 text-xs font-normal text-slate-500">waiting</span></p>
                <p className="text-[11px] text-slate-500">
                  Serving {d.now_serving.length ? d.now_serving[d.now_serving.length - 1] : "—"} · {d.completed}/{d.issued} done
                </p>
                <p className="text-[11px] text-slate-500" title={d.speed_source === "observed" ? "Learned from today's calls" : "Typical consult time ÷ doctors"}>
                  ~{d.minutes_per_patient} min/patient ({d.speed_source}) · longest {formatMinutes(d.longest_wait_minutes)}
                </p>
              </button>
              <button type="button" disabled={!d.waiting || !!busy} onClick={() => act(`next-${d.code}`, () => post(`/opd/departments/${d.code}/call-next`))}
                className="mt-2 w-full rounded-lg bg-teal px-2 py-1 text-xs font-semibold text-white disabled:opacity-40">
                {busy === `next-${d.code}` ? "…" : "Call next"}
              </button>
            </div>
          ))}
        </section>

        <section className="rounded-2xl border border-slate-200 bg-white shadow-sm">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 p-4">
            <h2 className="font-semibold">Tokens {filter !== "all" && `· ${filter}`} <span className="text-sm font-normal text-slate-500">({rows.length})</span></h2>
            <label className="flex items-center gap-2 text-sm">
              <input type="checkbox" checked={onlyChat} onChange={(e) => setOnlyChat(e.target.checked)} />
              Self-registered only (chat / WhatsApp)
            </label>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full min-w-[60rem] text-sm">
              <thead className="bg-slate-50 text-left text-xs text-slate-500">
                <tr>
                  {["Token", "Patient", "Symptoms (patient's words)", "Department", "Status", ""].map((h) => (
                    <th key={h} scope="col" className="px-3 py-2 font-medium">{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {rows.slice(0, 150).map((t) => (
                  <tr key={t.id} className={t.status === "called" ? "bg-emerald-50/40" : undefined}>
                    <td className="px-3 py-2 font-mono font-semibold">{t.token}
                      <span className="block text-[11px] font-sans font-normal text-slate-500">
                        {new Date(t.issued_at).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", timeZone: "Asia/Kolkata" })}
                        {` · ${formatMinutes(t.waited_minutes)}`}
                        {t.self_registered && ` · ${t.registration?.channel}`}
                      </span>
                    </td>
                    <td className="px-3 py-2">
                      <b>{t.patient?.name}</b> <span className="text-xs text-slate-500">{t.patient?.age ?? "?"}{t.patient?.sex?.[0]?.toUpperCase()}</span>
                      <span className="block text-xs text-slate-500">{t.patient?.phone ?? ""}{t.patient?.abha_id ? ` · ABHA ${t.registration?.abha_status === "verified" ? "✓" : ""}` : ""}</span>
                    </td>
                    <td className="max-w-xs px-3 py-2 text-xs">{t.registration ? `“${t.registration.symptoms}”` : <span className="text-slate-400">walk-in</span>}</td>
                    <td className="px-3 py-2">
                      {t.status === "waiting" ? (
                        <select aria-label={`Department for ${t.token}`} value={t.department} disabled={!!busy}
                          onChange={(e) => act(`dept-${t.id}`, () => post(`/opd/tokens/${t.id}/department`, { department: e.target.value }))}
                          className="rounded border border-slate-300 px-1 py-0.5 text-xs">
                          {data?.departments.map((d) => <option key={d.code} value={d.code}>{d.code}</option>)}
                        </select>
                      ) : <span className="text-xs">{t.department}</span>}
                      {t.registration?.suggested_department && (
                        <span className="block text-[11px] text-slate-500" title={t.registration.suggestion_reasons.join(", ")}>
                          {t.registration.department_set_by === "front_desk" ? `changed from ${t.registration.suggested_department}` : `suggested ${t.registration.suggested_department}`}
                        </span>
                      )}
                    </td>
                    <td className="px-3 py-2"><span className={`rounded-full px-2 py-0.5 text-xs font-medium ${STATUS_STYLE[t.status]}`}>{t.status.replace("_", " ")}</span></td>
                    <td className="space-x-1 whitespace-nowrap px-3 py-2 text-right">
                      {t.status === "waiting" && (
                        <button type="button" disabled={!!busy} onClick={() => act(`call-${t.id}`, () => post(`/opd/tokens/${t.id}/call`))}
                          className="rounded border border-teal px-2 py-0.5 text-xs font-semibold text-teal">Call</button>
                      )}
                      {t.status === "called" && (
                        <button type="button" disabled={!!busy} onClick={() => act(`done-${t.id}`, () => post(`/opd/tokens/${t.id}/status`, { status: "completed" }))}
                          className="rounded border border-slate-300 px-2 py-0.5 text-xs">Done</button>
                      )}
                      {(t.status === "waiting" || t.status === "called") && (
                        <button type="button" disabled={!!busy} onClick={() => act(`ns-${t.id}`, () => post(`/opd/tokens/${t.id}/status`, { status: "not_seen" }))}
                          className="rounded border border-slate-300 px-2 py-0.5 text-xs text-slate-600">No-show</button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {!rows.length && <p className="p-4 text-sm text-slate-500">No tokens yet today.</p>}
          </div>
        </section>
      </div>
    </main>
  );
}
