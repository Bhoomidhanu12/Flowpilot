"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { ApiError, api, formatClock, request, tokenStore } from "../beds/_lib/api";
import { LoginCard } from "../beds/_components/LoginCard";
import type { CurrentUser } from "../beds/_lib/types";

interface Step { key: string; label: string; status: string; done: boolean; detail?: string; role?: string; done_at?: string | null }
interface ActiveDischarge {
  encounter_id: number; bed_number: string; ward: string; bed_status: string;
  patient: { name: string; age: number | null; sex: string | null };
  managed_by: "flowpilot" | "simulation"; ready: boolean; started_at: string; expected_free_at: string | null;
  done: number; total: number; pct: number; items: Step[];
}
interface Forecast {
  date: string; total_expected: number; note: string;
  wards: { ward_id: number; ward: string; expected: number; beds_total_occupied: number;
           likely: { encounter_id: number; bed_number: string; patient: string; probability: number; basis: string }[] }[];
}
interface Inpatient {
  encounter_id: number; bed_number: string; ward: string; ward_id: number; day: number; status: string;
  patient: { name: string; age: number | null; sex: string | null };
}
interface ChainEvent { id: number; type: string; at: string; source: string; caused_by: string | null; detail: Record<string, unknown> }

const STEP_ROLES: Record<string, string[]> = {
  summary: ["doctor"], pharmacy: ["nurse", "admin"], billing: ["bed_manager", "admin", "nurse"], transport: ["nurse", "bed_manager", "admin"],
};
const CHAIN_LABEL: Record<string, string> = {
  "ipd.discharge_ordered": "Doctor signed the discharge order", "discharge.checklist_started": "Discharge agent started 4 steps in parallel",
  "task.created": "Task raised", "task.completed": "Task done", "discharge.summary_signed": "Discharge summary signed",
  "discharge.step_completed": "Checklist step ticked", "discharge.ready": "Ready to leave", "ipd.discharged": "Patient left",
  "bed.status_changed": "Bed status changed", "bed.available": "Bed free: bed manager notified",
};
const post = <T,>(path: string, body?: unknown) => request<T>(path, {
  method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body ?? {}) });

export default function DischargePage() {
  const [token, setToken] = useState<string | null>(null);
  const [ready, setReady] = useState(false);
  useEffect(() => { setToken(tokenStore.get()); setReady(true); }, []);
  const logout = useCallback(() => { tokenStore.clear(); setToken(null); }, []);
  if (!ready) return null;
  if (!token) return <LoginCard title="Discharges" onToken={(t) => { tokenStore.set(t); setToken(t); }} />;
  return <Discharges onLogout={logout} />;
}

function Discharges({ onLogout }: { onLogout: () => void }) {
  const [user, setUser] = useState<CurrentUser | null>(null);
  const [active, setActive] = useState<ActiveDischarge[]>([]);
  const [forecast, setForecast] = useState<Forecast | null>(null);
  const [inpatients, setInpatients] = useState<Inpatient[]>([]);
  const [wardId, setWardId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [summary, setSummary] = useState<{ eid: number; text: string } | null>(null);
  const [chains, setChains] = useState<Record<number, ChainEvent[]>>({});

  const load = useCallback(() => {
    request<ActiveDischarge[]>("/discharge/active").then(setActive).catch((e) => e instanceof ApiError && e.status === 401 && onLogout());
    request<Forecast>("/discharge/forecast").then((f) => { setForecast(f); setWardId((w) => w ?? f.wards[0]?.ward_id ?? null); }).catch(() => undefined);
  }, [onLogout]);

  useEffect(() => {
    api.me().then(setUser).catch(onLogout);
    load();
    const t = setInterval(load, 10000);
    return () => clearInterval(t);
  }, [load, onLogout]);

  useEffect(() => {
    if (wardId) request<Inpatient[]>(`/discharge/inpatients?ward_id=${wardId}`).then(setInpatients).catch(() => undefined);
  }, [wardId, active.length]);

  async function act(label: string, fn: () => Promise<unknown>) {
    setBusy(label);
    setError(null);
    try { await fn(); load(); } catch (e) { setError(e instanceof ApiError ? e.message : "Action failed"); } finally { setBusy(null); }
  }

  const toggleChain = (eid: number) => {
    if (chains[eid]) { setChains((c) => { const n = { ...c }; delete n[eid]; return n; }); return; }
    request<ChainEvent[]>(`/discharge/${eid}/chain`).then((ev) => setChains((c) => ({ ...c, [eid]: ev })));
  };

  const role = user?.role ?? "";
  const likely = new Map((forecast?.wards ?? []).flatMap((w) => w.likely.map((l) => [l.encounter_id, l] as const)));
  const flowpilot = active.filter((a) => a.managed_by === "flowpilot");
  const simulated = active.filter((a) => a.managed_by === "simulation");

  return (
    <main className="min-h-screen pb-12">
      <header className="border-b border-slate-200 bg-white">
        <div className="mx-auto flex max-w-[1400px] flex-wrap items-center justify-between gap-3 px-6 py-3">
          <div className="flex items-center gap-3">
            <Link href="/" className="flex h-9 w-9 items-center justify-center rounded-xl bg-teal font-bold text-white" aria-label="FlowPilot home">F</Link>
            <div>
              <h1 className="font-bold leading-tight">Discharges</h1>
              <p className="text-xs text-slate-500">Discharge agent · parallel checklist · event chain</p>
            </div>
          </div>
          <div className="flex items-center gap-3 text-xs text-slate-500">
            {user && <span>{user.full_name} · {user.role.replace("_", " ")}</span>}
            <button type="button" onClick={onLogout} className="rounded-lg border border-slate-200 px-3 py-1.5 font-medium hover:bg-slate-50">Sign out</button>
          </div>
        </div>
      </header>

      <div className="mx-auto max-w-[1400px] space-y-5 px-6 py-5">
        {error && <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-800">{error}</p>}

        {forecast && (
          <section aria-labelledby="fc-title" className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <h2 id="fc-title" className="font-semibold">Likely discharges tomorrow ({forecast.date}): ~{Math.round(forecast.total_expected)}</h2>
              <p className="text-xs text-slate-500">{forecast.note}</p>
            </div>
            <div className="mt-3 grid gap-3 md:grid-cols-3 xl:grid-cols-7">
              {forecast.wards.map((w) => (
                <button key={w.ward_id} type="button" onClick={() => setWardId(w.ward_id)}
                  className={`rounded-xl border p-3 text-left ${wardId === w.ward_id ? "border-teal ring-1 ring-teal" : "border-slate-200"}`}>
                  <p className="truncate text-xs font-semibold text-slate-500">{w.ward}</p>
                  <p className="text-2xl font-bold tabular-nums">~{Math.round(w.expected)}</p>
                  <p className="text-[11px] text-slate-500">{w.likely.length} likely · {w.beds_total_occupied} in beds</p>
                </button>
              ))}
            </div>
          </section>
        )}

        <section aria-labelledby="active-title" className="space-y-3">
          <h2 id="active-title" className="font-semibold">In progress ({flowpilot.length})</h2>
          {flowpilot.length === 0 && <p className="text-sm text-slate-500">No FlowPilot discharges in progress. A doctor signs an order below.</p>}
          {flowpilot.map((d) => (
            <article key={d.encounter_id} className={`rounded-2xl border bg-white p-4 shadow-sm ${d.ready ? "border-emerald-300" : "border-slate-200"}`}>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p><b>{d.bed_number}</b> · {d.patient.name} <span className="text-sm text-slate-500">{d.patient.age}{d.patient.sex?.[0]?.toUpperCase()} · {d.ward}</span></p>
                <p className="text-xs text-slate-500">
                  Started {formatClock(d.started_at)}{d.expected_free_at && ` · bed expected free ~${formatClock(d.expected_free_at)}`}
                </p>
              </div>
              <div className="mt-2 flex items-center gap-3">
                <div className="flex h-3 flex-1 gap-1" role="progressbar" aria-valuenow={d.pct} aria-valuemin={0} aria-valuemax={100} aria-label={`${d.patient.name} discharge progress`}>
                  {d.items.map((s) => <span key={s.key} className={`flex-1 rounded-full ${s.done ? "bg-emerald-500" : "bg-slate-200"}`} title={s.label} />)}
                </div>
                <span className="w-24 text-right text-sm font-semibold tabular-nums">{d.done}/{d.total} · {d.pct}%</span>
              </div>
              <ul className="mt-3 grid gap-2 md:grid-cols-4">
                {d.items.map((s) => {
                  const mine = STEP_ROLES[s.key]?.includes(role);
                  return (
                    <li key={s.key} className={`rounded-xl border p-2.5 text-sm ${s.done ? "border-emerald-200 bg-emerald-50" : "border-slate-200"}`}>
                      <p className="font-medium">{s.done ? "✓ " : ""}{s.label}</p>
                      {s.detail && <p className="mt-0.5 text-[11px] leading-snug text-slate-500">{s.detail}</p>}
                      {!s.done && (mine ? (
                        s.key === "summary" ? (
                          <button type="button" disabled={!!busy} className="mt-1.5 rounded-md bg-teal px-2.5 py-1 text-xs font-semibold text-white"
                            onClick={() => act(`sum-${d.encounter_id}`, async () => setSummary({ eid: d.encounter_id,
                              text: (await request<{ text: string }>(`/discharge/${d.encounter_id}/summary-draft`)).text }))}>
                            Draft &amp; sign summary
                          </button>
                        ) : (
                          <button type="button" disabled={!!busy} className="mt-1.5 rounded-md border border-teal px-2.5 py-1 text-xs font-semibold text-teal"
                            onClick={() => act(`${s.key}-${d.encounter_id}`, () => post(`/discharge/${d.encounter_id}/steps/${s.key}`))}>
                            Mark done
                          </button>
                        )
                      ) : <p className="mt-1 text-[11px] text-slate-400">Waiting for {STEP_ROLES[s.key]?.[0]?.replace("_", " ")}</p>)}
                    </li>
                  );
                })}
              </ul>
              <div className="mt-3 flex flex-wrap items-center gap-3">
                {d.ready && ["nurse", "bed_manager", "admin"].includes(role) && (
                  <button type="button" disabled={!!busy} onClick={() => act(`dep-${d.encounter_id}`, () => post(`/discharge/${d.encounter_id}/depart`))}
                    className="rounded-lg bg-emerald-600 px-4 py-1.5 text-sm font-semibold text-white">Patient has left</button>
                )}
                {d.ready && <span className="text-sm font-medium text-emerald-700">All steps done: ready to leave</span>}
                <button type="button" onClick={() => toggleChain(d.encounter_id)} className="text-xs text-teal hover:underline">
                  {chains[d.encounter_id] ? "Hide" : "Show"} event chain
                </button>
              </div>
              {chains[d.encounter_id] && <ChainTimeline events={chains[d.encounter_id]} />}
            </article>
          ))}
          {simulated.length > 0 && (
            <details className="rounded-2xl border border-slate-200 bg-white p-4">
              <summary className="cursor-pointer text-sm font-medium">{simulated.length} discharges run by the simulation (read-only)</summary>
              <ul className="mt-2 grid gap-2 md:grid-cols-3">
                {simulated.slice(0, 30).map((d) => (
                  <li key={d.encounter_id} className="text-sm">
                    <b>{d.bed_number}</b> {d.patient.name}
                    <span className="ml-2 inline-block h-2 w-24 overflow-hidden rounded bg-slate-200 align-middle">
                      <span className="block h-full bg-emerald-500" style={{ width: `${d.pct}%` }} />
                    </span> <span className="text-xs text-slate-500">{d.done}/{d.total}</span>
                  </li>
                ))}
              </ul>
            </details>
          )}
        </section>

        {role === "doctor" && (
          <section aria-labelledby="order-title" className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
            <h2 id="order-title" className="font-semibold">Sign a discharge order · {forecast?.wards.find((w) => w.ward_id === wardId)?.ward}</h2>
            <p className="text-xs text-slate-500">Your decision. Signing starts the summary, pharmacy, billing/PM-JAY and transport steps at once.</p>
            <ul className="mt-3 grid gap-2 md:grid-cols-2 xl:grid-cols-3">
              {inpatients.filter((p) => p.status !== "discharge_ordered").sort((a, b) => (likely.get(b.encounter_id)?.probability ?? 0) - (likely.get(a.encounter_id)?.probability ?? 0))
                .slice(0, 30).map((p) => {
                  const l = likely.get(p.encounter_id);
                  return (
                    <li key={p.encounter_id} className="flex items-center justify-between gap-2 rounded-xl border border-slate-200 p-2.5 text-sm">
                      <span className="min-w-0">
                        <b>{p.bed_number}</b> {p.patient.name} <span className="text-xs text-slate-500">{p.patient.age}{p.patient.sex?.[0]?.toUpperCase()} · day {p.day}</span>
                        {l && <span className="block text-[11px] text-teal">Likely tomorrow ({Math.round(l.probability * 100)}%): {l.basis}</span>}
                      </span>
                      <button type="button" disabled={!!busy} onClick={() => act(`order-${p.encounter_id}`, () => post(`/discharge/${p.encounter_id}/order`))}
                        className="shrink-0 rounded-md bg-ink px-2.5 py-1 text-xs font-semibold text-white">Sign order</button>
                    </li>
                  );
                })}
            </ul>
          </section>
        )}
      </div>

      {summary && (
        <div role="dialog" aria-modal="true" aria-labelledby="sum-title" className="fixed inset-0 z-30 flex items-center justify-center bg-black/40 p-4">
          <div className="w-full max-w-2xl rounded-2xl bg-white p-4 shadow-xl">
            <h2 id="sum-title" className="font-semibold">Discharge summary</h2>
            <p className="text-xs text-amber-800">Draft from the record. Fill every [blank]; nothing is saved until you sign.</p>
            <textarea value={summary.text} onChange={(e) => setSummary({ ...summary, text: e.target.value })} rows={20}
              className="mt-2 w-full rounded-lg border border-slate-300 p-2 font-mono text-xs" aria-label="Discharge summary text" />
            <div className="mt-2 flex items-center justify-between gap-2">
              <span className="text-xs text-slate-500">{(summary.text.match(/\[[^\]\n]{1,80}\]/g) ?? []).length} blanks left</span>
              <div className="flex gap-2">
                <button type="button" onClick={() => setSummary(null)} className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm">Cancel</button>
                <button type="button" disabled={!!busy} onClick={() => act("sign-summary", async () => {
                  await post(`/discharge/${summary.eid}/steps/summary`, { text: summary.text }); setSummary(null); })}
                  className="rounded-lg bg-ink px-3 py-1.5 text-sm font-semibold text-white">Sign summary</button>
              </div>
            </div>
          </div>
        </div>
      )}
    </main>
  );
}

function ChainTimeline({ events }: { events: ChainEvent[] }) {
  return (
    <ol className="mt-3 space-y-1 border-l-2 border-teal/40 pl-4 text-xs">
      {events.map((e) => (
        <li key={e.id} className="relative">
          <span className="absolute -left-[1.4rem] top-1 h-2.5 w-2.5 rounded-full bg-teal" />
          <span className="tabular-nums text-slate-400">{formatClock(e.at)}</span>{" "}
          <b>{CHAIN_LABEL[e.type] ?? e.type}</b>
          {e.detail.type ? ` (${String(e.detail.type)})` : ""}{e.detail.step ? ` (${String(e.detail.step)} ${String(e.detail.done)}/${String(e.detail.total)})` : ""}
          {e.detail.new ? ` → ${String(e.detail.new)}` : ""}
          {e.detail.waiting_for_ward !== undefined ? `: ${String(e.detail.waiting_for_ward)} waiting` : ""}
          <span className="text-slate-400"> · {e.source}{e.caused_by ? ` ← ${e.caused_by}` : ""}</span>
        </li>
      ))}
    </ol>
  );
}
