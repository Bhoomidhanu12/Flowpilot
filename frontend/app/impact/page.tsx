"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { ApiError, api, formatDateTime, request, tokenStore } from "../beds/_lib/api";
import { LoginCard } from "../beds/_components/LoginCard";
import type { CurrentUser } from "../beds/_lib/types";
import { PairedBars } from "../_charts/Charts";

interface Row {
  key: string; label: string; unit: string; baseline: number | null; flowpilot: number | null;
  change_pct?: number | null; lower_is_better: boolean | null; improved?: boolean | null; source?: string;
}
interface Evaluation {
  id: number; created_at: string; days: number; seed: number; dengue_surge: boolean; rows: Row[]; method: string;
  volumes: Record<"baseline" | "flowpilot", { ed_arrivals: number; opd_visits: number; admissions: number; discharges: number }>;
}

const CHARTS: { title: string; keys: string[] }[] = [
  { title: "ED to bed (minutes)", keys: ["ed_to_bed_mean", "ed_to_bed_p90"] },
  { title: "High-priority patients, ED to bed (minutes)", keys: ["hp_ed_to_bed_mean", "hp_ed_to_bed_p90"] },
  { title: "Discharge order to bed ready (minutes)", keys: ["order_to_bed_ready", "order_to_bed_ready_p90"] },
  { title: "OPD wait and documentation (minutes)", keys: ["opd_wait_mean", "opd_wait_p90", "documentation"] },
];

export default function ImpactPage() {
  const [token, setToken] = useState<string | null>(null);
  const [ready, setReady] = useState(false);
  useEffect(() => { setToken(tokenStore.get()); setReady(true); }, []);
  const logout = useCallback(() => { tokenStore.clear(); setToken(null); }, []);
  if (!ready) return null;
  if (!token) return <LoginCard title="Impact" onToken={(t) => { tokenStore.set(t); setToken(t); }} />;
  return <Impact onLogout={logout} />;
}

function fmt(v: number | null | undefined, unit: string) {
  return v == null ? "—" : `${v}${unit === "%" ? "%" : ` ${unit}`}`;
}

function Impact({ onLogout }: { onLogout: () => void }) {
  const [user, setUser] = useState<CurrentUser | null>(null);
  const [ev, setEv] = useState<Evaluation | null | undefined>(undefined);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.me().then(setUser).catch(onLogout);
    request<{ evaluation: Evaluation | null }>("/impact").then((r) => setEv(r.evaluation)).catch(() => setError("Could not load results."));
  }, [onLogout]);

  async function rerun() {
    setBusy(true); setError(null);
    try {
      const r = await request<{ evaluation: Evaluation }>("/impact/run", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ days: 7, seed: ev?.seed ?? 42 }) });
      setEv(r.evaluation);
    } catch (e) { setError(e instanceof ApiError ? e.message : "Run failed"); } finally { setBusy(false); }
  }

  const canRun = user && ["medical_superintendent", "admin"].includes(user.role);
  const byKey = new Map((ev?.rows ?? []).map((r) => [r.key, r] as [string, Row]));
  const headline = ["ed_to_bed_p90", "hp_ed_to_bed_mean", "order_to_bed_ready", "documentation"].map((k) => byKey.get(k)).filter(Boolean) as Row[];

  return (
    <main className="min-h-screen">
      <header className="border-b border-slate-200 bg-white">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3 px-6 py-3">
          <div className="flex items-center gap-3">
            <Link href="/" className="flex h-9 w-9 items-center justify-center rounded-xl bg-teal font-bold text-white" aria-label="FlowPilot home">F</Link>
            <div><h1 className="font-bold leading-tight">Impact: baseline vs FlowPilot</h1>
              <p className="text-xs text-slate-500">{ev ? `${ev.days} simulated days · seed ${ev.seed} · run ${formatDateTime(ev.created_at)}` : "Simulation evaluation"}</p></div>
          </div>
          <div className="flex items-center gap-2 text-sm">
            <Link href="/" className="rounded-lg border border-slate-200 px-3 py-1.5">Home</Link>
            {canRun && <button type="button" disabled={busy} onClick={rerun} className="rounded-lg bg-teal px-3 py-1.5 font-semibold text-white disabled:opacity-50">
              {busy ? "Running both simulations (~30 s)…" : "Re-run evaluation"}</button>}
            <button type="button" onClick={onLogout} className="rounded-lg border border-slate-200 px-3 py-1.5">Sign out</button>
          </div>
        </div>
      </header>
      <div className="mx-auto max-w-7xl space-y-6 px-6 py-6">
        {error && <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-800">{error}</p>}
        {ev === null && (
          <p className="rounded-2xl border border-slate-200 bg-white p-6 text-sm">No evaluation yet. {canRun ? "Press “Re-run evaluation”, or run" : "Ask the MS to run"} <code>python -m backend.scripts.evaluate</code>.</p>
        )}
        {ev && (
          <>
            <section className="grid gap-3 md:grid-cols-4" aria-label="Headline results">
              {headline.map((r) => (
                <div key={r.key} className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
                  <p className="text-xs font-medium text-slate-500">{r.label}</p>
                  <p className="mt-1 text-2xl font-bold tabular-nums">
                    {r.change_pct != null ? <span className={r.improved ? "text-emerald-700" : "text-amber-700"}>{r.change_pct > 0 ? "+" : ""}{r.change_pct}%</span> : "—"}
                  </p>
                  <p className="text-xs text-slate-500">{fmt(r.baseline, r.unit)} → {fmt(r.flowpilot, r.unit)}</p>
                </div>
              ))}
            </section>
            <section className="grid gap-6 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm md:grid-cols-2">
              {CHARTS.map((c) => (
                <PairedBars key={c.title} title={c.title}
                  rows={c.keys.map((k) => byKey.get(k)).filter(Boolean).map((r) => ({ label: (r as Row).label, before: (r as Row).baseline, after: (r as Row).flowpilot, unit: (r as Row).unit }))} />
              ))}
            </section>
            <section className="overflow-x-auto rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
              <h2 className="mb-3 font-semibold">Summary</h2>
              <table className="w-full text-sm">
                <thead className="text-left text-xs text-slate-500"><tr><th className="py-1 font-medium">Metric</th><th className="font-medium">Baseline</th><th className="font-medium">FlowPilot</th><th className="font-medium">Change</th></tr></thead>
                <tbody className="divide-y divide-slate-100">
                  {ev.rows.map((r) => (
                    <tr key={r.key}>
                      <td className="py-1.5 pr-3">{r.label}{r.source && <p className="text-[11px] text-slate-400">{r.source}</p>}</td>
                      <td className="tabular-nums">{fmt(r.baseline, r.unit)}</td>
                      <td className="tabular-nums">{fmt(r.flowpilot, r.unit)}</td>
                      <td className={`tabular-nums ${r.improved === true ? "text-emerald-700" : r.improved === false ? "text-amber-700" : "text-slate-500"}`}>
                        {r.change_pct != null ? `${r.change_pct > 0 ? "+" : ""}${r.change_pct}%` : "—"}{r.lower_is_better === null && r.change_pct != null ? " (context)" : ""}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </section>
            <section className="rounded-2xl border border-slate-200 bg-white p-5 text-sm text-slate-600 shadow-sm">
              <h2 className="mb-2 font-semibold text-ink">Method</h2>
              <p>{ev.method}</p>
              <p className="mt-2">Volumes were identical: ED arrivals {ev.volumes.baseline.ed_arrivals} vs {ev.volumes.flowpilot.ed_arrivals}, OPD visits {ev.volumes.baseline.opd_visits} vs {ev.volumes.flowpilot.opd_visits}.
                Admissions {ev.volumes.baseline.admissions} vs {ev.volumes.flowpilot.admissions} and discharges {ev.volumes.baseline.discharges} vs {ev.volumes.flowpilot.discharges} can differ because faster flow lets more patients through.</p>
              <p className="mt-2">FlowPilot policy in the simulator: forecast-driven bed assignment, discharge checklist started in parallel at the order, cleaning dispatched on departure, and staff redeployment. Bed occupancy is context, not a target: lower occupancy with the same arrivals means beds turn over faster.</p>
            </section>
          </>
        )}
      </div>
    </main>
  );
}
