"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { ApiError, api, formatClock, request, tokenStore } from "../beds/_lib/api";
import { LoginCard } from "../beds/_components/LoginCard";
import type { CurrentUser } from "../beds/_lib/types";

interface Snapshot { ward: string; patients: number; nurses: number; patients_per_nurse: number | null; limit: number; load_pct: number | null }
interface StaffRow { shift_id: number; staff_id: number; name: string; role: string; status: string; home: string | null; hours_this_week: number }
interface WardRoster extends Snapshot { ward_id: number; ward_type: string; rostered_nurses: number; absent: number; staff: StaffRow[] }
interface Roster { shift: string; starts_at: string; ends_at: string; weekly_hours_cap: number; wards: WardRoster[];
  other_teams: { group: string; present: number; absent: number }[]; hospital: { simulation_live: boolean; name: string } }
interface Suggestion { kind: "redeploy" | "call_in"; staff_id: number; name: string; from_ward: string | null;
  hours_this_week: number; hours_after: number; before: { target: Snapshot; donor?: Snapshot }; after: { target: Snapshot; donor?: Snapshot }; reasons: string[] }
interface Suggestions { absent: { shift_id: number; name: string; role: string; ward: string }; ward_now: Snapshot; suggestions: Suggestion[]; note: string }

const SHIFTS = ["morning", "evening", "night"] as const;
const json = (body: unknown): RequestInit => ({ method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

export default function StaffingPage() {
  const [token, setToken] = useState<string | null>(null);
  const [ready, setReady] = useState(false);
  useEffect(() => { setToken(tokenStore.get()); setReady(true); }, []);
  const logout = useCallback(() => { tokenStore.clear(); setToken(null); }, []);
  if (!ready) return null;
  if (!token) return <LoginCard title="Staffing" onToken={(t) => { tokenStore.set(t); setToken(t); }} />;
  return <Staffing onLogout={logout} />;
}

function Ratio({ s }: { s: Snapshot }) {
  const over = (s.load_pct ?? 0) > 100;
  return (
    <span className={`tabular-nums ${over ? "font-semibold text-red-700" : ""}`}>
      1:{s.patients_per_nurse ?? "—"} <span className="text-xs text-slate-500">({s.load_pct ?? "—"}% of 1:{s.limit})</span>
    </span>
  );
}

function Staffing({ onLogout }: { onLogout: () => void }) {
  const [user, setUser] = useState<CurrentUser | null>(null);
  const [shift, setShift] = useState<string | null>(null);
  const [roster, setRoster] = useState<Roster | null>(null);
  const [sugg, setSugg] = useState<Suggestions | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    request<Roster>(`/staffing/roster${shift ? `?shift=${shift}` : ""}`).then((r) => { setRoster(r); setShift((s) => s ?? r.shift); })
      .catch((e) => e instanceof ApiError && e.status === 401 ? onLogout() : setError("Could not load the roster."));
  }, [shift, onLogout]);
  useEffect(() => { api.me().then(setUser).catch(onLogout); }, [onLogout]);
  useEffect(load, [load]);

  async function act<T>(fn: () => Promise<T>): Promise<T | undefined> {
    setBusy(true); setError(null);
    try { return await fn(); } catch (e) { setError(e instanceof ApiError ? e.message : "Action failed"); return undefined; }
    finally { setBusy(false); }
  }

  const canApprove = user && ["medical_superintendent", "admin"].includes(user.role);

  return (
    <main className="min-h-screen pb-10">
      <header className="border-b border-slate-200 bg-white">
        <div className="mx-auto flex max-w-[1400px] flex-wrap items-center justify-between gap-3 px-6 py-3">
          <div className="flex items-center gap-3">
            <Link href="/" className="flex h-9 w-9 items-center justify-center rounded-xl bg-teal font-bold text-white" aria-label="FlowPilot home">F</Link>
            <div><h1 className="font-bold leading-tight">Staffing</h1><p className="text-xs text-slate-500">Roster · absences · replacements</p></div>
          </div>
          <div className="flex items-center gap-2">
            <div role="tablist" aria-label="Shift" className="flex rounded-lg bg-slate-100 p-0.5 text-xs">
              {SHIFTS.map((s) => (
                <button key={s} role="tab" type="button" aria-selected={shift === s} onClick={() => setShift(s)}
                  className={`rounded-md px-3 py-1 font-medium capitalize ${shift === s ? "bg-white shadow-sm" : "text-slate-600"}`}>{s}</button>
              ))}
            </div>
            <button type="button" onClick={onLogout} className="rounded-lg border border-slate-200 px-3 py-1.5 text-xs">Sign out</button>
          </div>
        </div>
      </header>

      <div className="mx-auto max-w-[1400px] space-y-4 px-6 py-5">
        {error && <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-800">{error}</p>}
        {done && <p role="status" className="rounded-lg bg-emerald-50 p-3 text-sm text-emerald-900">✓ {done}</p>}
        {roster && (
          <p className="text-sm text-slate-600">
            {roster.hospital.name.split(" [")[0]} · <b className="capitalize">{roster.shift}</b> shift {formatClock(roster.starts_at)}–{formatClock(roster.ends_at)} ·
            weekly hours cap {roster.weekly_hours_cap} h · {roster.other_teams.map((g) => `${g.group}: ${g.present}${g.absent ? ` (${g.absent} absent)` : ""}`).join(" · ")}
          </p>
        )}
        {roster && roster.wards.every((w) => w.staff.length === 0) && <p className="text-sm text-slate-500">No shifts recorded for this shift yet.</p>}
        <div className="grid gap-4 lg:grid-cols-2">
          {roster?.wards.map((w) => (
            <section key={w.ward_id} className={`rounded-2xl border bg-white p-4 shadow-sm ${(w.load_pct ?? 0) > 100 ? "border-red-300" : "border-slate-200"}`}>
              <div className="flex items-baseline justify-between gap-2">
                <h2 className="font-semibold">{w.ward}</h2>
                <p className="text-sm">{w.patients} patients · {w.nurses}/{w.rostered_nurses} nurses · <Ratio s={w} /></p>
              </div>
              <div className="mt-2 h-2 overflow-hidden rounded bg-slate-100" aria-hidden>
                <div className={`h-full ${(w.load_pct ?? 0) > 100 ? "bg-red-500" : "bg-teal"}`} style={{ width: `${Math.min(100, w.load_pct ?? 0)}%` }} />
              </div>
              <ul className="mt-3 flex flex-wrap gap-2">
                {w.staff.map((s) => (
                  <li key={s.shift_id} className={`flex items-center gap-2 rounded-lg border px-2 py-1 text-xs ${s.status === "absent" ? "border-red-200 bg-red-50" : "border-slate-200"}`}>
                    <span><b>{s.name}</b> <span className="text-slate-500">{s.hours_this_week}h/wk{s.home && s.home !== w.ward ? ` · ${s.home}` : ""}</span></span>
                    {s.status === "absent" ? (
                      <button type="button" className="font-semibold text-red-700 hover:underline" disabled={busy}
                        onClick={() => act(() => request<Suggestions>(`/staffing/shifts/${s.shift_id}/suggestions`)).then((r) => r && setSugg(r))}>
                        absent · cover
                      </button>
                    ) : (
                      <button type="button" className="text-slate-500 hover:text-red-700" disabled={busy || roster?.hospital.simulation_live}
                        onClick={() => act(() => request<Suggestions>(`/staffing/shifts/${s.shift_id}/absent`, json({ reason: "called in sick" })))
                          .then((r) => { if (r) { setSugg(r); setDone(null); load(); } })}>
                        Mark absent
                      </button>
                    )}
                  </li>
                ))}
              </ul>
            </section>
          ))}
        </div>
      </div>

      {sugg && (
        <div role="dialog" aria-modal="true" aria-labelledby="sugg-title" className="fixed inset-0 z-30 flex items-center justify-center bg-black/40 p-4">
          <div className="w-full max-w-2xl rounded-2xl bg-white p-5 shadow-xl">
            <h2 id="sugg-title" className="text-lg font-semibold">Cover for {sugg.absent.name} ({sugg.absent.role}, {sugg.absent.ward})</h2>
            <p className="text-sm text-slate-600">Now: {sugg.ward_now.patients} patients, {sugg.ward_now.nurses} nurses · <Ratio s={sugg.ward_now} /></p>
            {sugg.suggestions.length === 0 && <p className="mt-3 text-sm text-amber-800">No one with the same skill is available within the hours cap and ratio limits.</p>}
            <ul className="mt-3 space-y-2">
              {sugg.suggestions.map((s) => (
                <li key={s.staff_id} className="rounded-xl border border-slate-200 p-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <p><b>{s.name}</b> · {s.kind === "redeploy" ? `move from ${s.from_ward}` : "call in (off duty)"} · {s.hours_this_week}h → {s.hours_after}h this week</p>
                    <button type="button" disabled={busy || !canApprove}
                      onClick={() => act(() => request<{ summary: string; ratio: string; notifications: number }>(`/staffing/shifts/${sugg.absent.shift_id}/approve`, json({ staff_id: s.staff_id })))
                        .then((r) => { if (r) { setDone(`${r.summary}. Ratio ${r.ratio}. ${r.notifications} notifications sent.`); setSugg(null); load(); } })}
                      className="rounded-lg bg-emerald-600 px-3 py-1 text-sm font-semibold text-white disabled:opacity-40">Approve</button>
                  </div>
                  <table className="mt-2 w-full text-sm">
                    <thead className="text-left text-xs text-slate-500"><tr><th className="font-medium">Ward</th><th className="font-medium">Before</th><th className="font-medium">After</th></tr></thead>
                    <tbody>
                      <tr><td>{s.before.target.ward}</td><td><Ratio s={s.before.target} /></td><td><Ratio s={s.after.target} /></td></tr>
                      {s.before.donor && s.after.donor && <tr><td>{s.before.donor.ward}</td><td><Ratio s={s.before.donor} /></td><td><Ratio s={s.after.donor} /></td></tr>}
                    </tbody>
                  </table>
                  <p className="mt-1 text-xs text-slate-500">{s.reasons.join(" · ")}</p>
                </li>
              ))}
            </ul>
            {!canApprove && <p className="mt-2 text-xs text-slate-500">The medical superintendent approves replacements.</p>}
            <p className="mt-2 text-xs text-slate-500">{sugg.note}</p>
            <button type="button" onClick={() => setSugg(null)} className="mt-3 rounded-lg border border-slate-300 px-3 py-1.5 text-sm">Close</button>
          </div>
        </div>
      )}
    </main>
  );
}
