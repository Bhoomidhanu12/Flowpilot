"use client";

import dynamic from "next/dynamic";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { ApiError, api, formatDateTime, request, tokenStore } from "../beds/_lib/api";
import { LoginCard } from "../beds/_components/LoginCard";
import type { CurrentUser } from "../beds/_lib/types";
import type { Facility } from "./_components/DistrictMap";

const DistrictMap = dynamic(() => import("./_components/DistrictMap"), {
  ssr: false, loading: () => <div className="flex h-full items-center justify-center text-sm text-slate-500">Loading map…</div>,
});

interface Overview {
  as_of: string; facilities: Facility[]; note: string; source?: "register" | "synthetic";
  alerts: { facility: string; disease: string; today: number; baseline: number; text: string }[];
  totals: { beds_free: number; icu_free: number; facilities: number; high_ed_load: number };
  pickup_presets: { name: string; lat: number; lon: number }[];
}
interface Option { facility_id: string; facility: string; lat: number; lon: number; road_km: number; eta_minutes: number; icu_free: number; beds_free: number; ed_load: string }
interface Dispatch { ambulance: string | null; need: string; recommended: Option | null; alternatives: Option[]; nearest_without_capacity: Option | null; note: string; pickup: { lat: number; lon: number };
  capacity_unknown?: { facility: string; eta_minutes: number; data_status: string }[] }

export default function DistrictPage() {
  const [token, setToken] = useState<string | null>(null);
  const [ready, setReady] = useState(false);
  useEffect(() => { setToken(tokenStore.get()); setReady(true); }, []);
  const logout = useCallback(() => { tokenStore.clear(); setToken(null); }, []);
  if (!ready) return null;
  if (!token) return <LoginCard title="District view (CMHO)" onToken={(t) => { tokenStore.set(t); setToken(t); }} />;
  return <District onLogout={logout} />;
}

function District({ onLogout }: { onLogout: () => void }) {
  const [user, setUser] = useState<CurrentUser | null>(null);
  const [data, setData] = useState<Overview | null>(null);
  const [layer, setLayer] = useState<"capacity" | "disease">("capacity");
  const [pickup, setPickup] = useState<[number, number] | null>(null);
  const [need, setNeed] = useState<"icu" | "bed" | "ed">("icu");
  const [dispatch, setDispatch] = useState<Dispatch | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.me().then(setUser).catch(onLogout);
    const load = () => request<Overview>("/district/overview").then(setData)
      .catch((e) => setError(e instanceof ApiError && e.status === 403 ? "The district view is for the CMHO." : "Could not load the district."));
    load();
    const t = setInterval(load, 30000);
    return () => clearInterval(t);
  }, [onLogout]);

  async function request108() {
    if (!pickup) return;
    setError(null);
    try {
      setDispatch(await request<Dispatch>("/district/ambulance", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ lat: pickup[0], lon: pickup[1], need }) }));
    } catch (e) { setError(e instanceof ApiError ? e.message : "Request failed"); }
  }

  const route: [number, number][] | null = dispatch?.recommended && pickup ? [pickup, [dispatch.recommended.lat, dispatch.recommended.lon]] : null;

  return (
    <main className="flex min-h-screen flex-col">
      <header className="border-b border-slate-200 bg-white">
        <div className="flex flex-wrap items-center justify-between gap-3 px-6 py-3">
          <div className="flex items-center gap-3">
            <Link href="/" className="flex h-9 w-9 items-center justify-center rounded-xl bg-teal font-bold text-white" aria-label="FlowPilot home">F</Link>
            <div><h1 className="font-bold leading-tight">Indore district</h1><p className="text-xs text-slate-500">CMHO view · {data ? formatDateTime(data.as_of) : ""}</p></div>
          </div>
          <div className="flex items-center gap-2 text-xs">
            <div role="tablist" aria-label="Map layer" className="flex rounded-lg bg-slate-100 p-0.5">
              {(["capacity", "disease"] as const).map((l) => (
                <button key={l} role="tab" aria-selected={layer === l} type="button" onClick={() => setLayer(l)}
                  className={`rounded-md px-3 py-1 font-medium ${layer === l ? "bg-white shadow-sm" : "text-slate-600"}`}>{l === "capacity" ? "Capacity" : "Disease heatmap"}</button>
              ))}
            </div>
            <Link href="/district/facilities" className="rounded-lg border border-slate-200 px-3 py-1.5">Facilities</Link>
            {user && <span className="hidden text-slate-500 md:inline">{user.full_name}</span>}
            <button type="button" onClick={onLogout} className="rounded-lg border border-slate-200 px-3 py-1.5">Sign out</button>
          </div>
        </div>
      </header>
      {data && data.alerts.length > 0 && (
        <div role="alert" className="border-b border-red-300 bg-red-50 px-6 py-2 text-sm font-semibold text-red-900">
          ⚠ {data.alerts.map((a) => a.text).join(" · ")}. Consider an IDSP rapid response team visit and vector control.
        </div>
      )}
      <div className="grid flex-1 gap-4 p-4 lg:grid-cols-[minmax(0,1fr),24rem]">
        <div className="min-h-[60vh] overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-sm">
          {data && <DistrictMap facilities={data.facilities} layer={layer} pickup={pickup} route={route}
            onPick={(lat, lon) => { setPickup([lat, lon]); setDispatch(null); }} />}
        </div>
        <aside className="space-y-4">
          {error && <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-800">{error}</p>}
          {data && (
            <section className="grid grid-cols-2 gap-2">
              {[["Free beds", data.totals.beds_free], ["Free ICU beds", data.totals.icu_free], ["Facilities", data.totals.facilities], ["High ED load", data.totals.high_ed_load]].map(([l, v]) => (
                <div key={l} className="rounded-xl border border-slate-200 bg-white p-3"><p className="text-[11px] text-slate-500">{l}</p><p className="text-xl font-bold tabular-nums">{v}</p></div>
              ))}
            </section>
          )}
          <section className="rounded-2xl border border-violet-200 bg-white p-4 shadow-sm">
            <h2 className="font-semibold">108 ambulance request (mock)</h2>
            <p className="text-xs text-slate-500">Click the map to set the pickup point, or choose a village.</p>
            <div className="mt-2 flex flex-wrap gap-1">
              {data?.pickup_presets.map((p) => (
                <button key={p.name} type="button" onClick={() => { setPickup([p.lat, p.lon]); setDispatch(null); }}
                  className="rounded-full border border-slate-200 px-2 py-0.5 text-xs hover:border-violet-400">{p.name}</button>
              ))}
            </div>
            <label className="mt-2 block text-xs font-medium" htmlFor="need">Patient needs</label>
            <select id="need" value={need} onChange={(e) => setNeed(e.target.value as typeof need)} className="mt-1 w-full rounded-lg border border-slate-300 px-2 py-1.5 text-sm">
              <option value="icu">A free ICU bed</option><option value="bed">Any free bed</option><option value="ed">Emergency (not overloaded)</option>
            </select>
            <button type="button" disabled={!pickup} onClick={request108}
              className="mt-2 w-full rounded-lg bg-violet-600 py-2 text-sm font-semibold text-white disabled:opacity-40">
              {pickup ? `Find nearest hospital (${pickup[0].toFixed(3)}, ${pickup[1].toFixed(3)})` : "Set a pickup point first"}
            </button>
            {dispatch && (
              <div className="mt-3 space-y-2 text-sm">
                {dispatch.recommended ? (
                  <div className="rounded-xl bg-violet-50 p-3">
                    <p className="text-xs font-semibold uppercase tracking-wide text-violet-800">Recommended{dispatch.ambulance ? ` · ${dispatch.ambulance}` : ""}</p>
                    <p className="font-semibold">{dispatch.recommended.facility}</p>
                    <p>ETA <b>{dispatch.recommended.eta_minutes} min</b> · {dispatch.recommended.road_km} km · ICU free {dispatch.recommended.icu_free} · beds free {dispatch.recommended.beds_free}</p>
                  </div>
                ) : <p className="text-red-700">No facility has the needed capacity right now.</p>}
                {dispatch.nearest_without_capacity && (
                  <p className="text-xs text-slate-600">Skipped the nearest, {dispatch.nearest_without_capacity.facility} ({dispatch.nearest_without_capacity.eta_minutes} min): no {dispatch.need === "icu" ? "free ICU bed" : "capacity"}.</p>
                )}
                {dispatch.alternatives.length > 0 && (
                  <ul className="text-xs text-slate-600">{dispatch.alternatives.map((a) => <li key={a.facility_id}>Alternative: {a.facility}, {a.eta_minutes} min</li>)}</ul>
                )}
                {dispatch.capacity_unknown && dispatch.capacity_unknown.length > 0 && (
                  <p className="text-xs text-amber-800">Capacity unknown (report {dispatch.capacity_unknown.map((u) => `${u.facility}: ${u.data_status}`).join(", ")}): not recommended.</p>
                )}
                <p className="text-[11px] text-slate-400">{dispatch.note}</p>
              </div>
            )}
          </section>
          {data && (
            <section className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
              <h2 className="mb-2 text-sm font-semibold">Facilities</h2>
              <table className="w-full text-xs">
                <thead className="text-left text-slate-500"><tr><th className="font-medium">Facility</th><th className="font-medium">Beds</th><th className="font-medium">ICU</th><th className="font-medium">ED</th><th className="font-medium">Fever</th></tr></thead>
                <tbody className="divide-y divide-slate-100">
                  {data.facilities.map((f) => (
                    <tr key={f.id} className={f.surge.length ? "bg-red-50" : undefined}>
                      <td className="py-1 pr-1">{f.name.replace(" (synthetic)", "")}{f.synthetic ? "*" : ""}</td>
                      <td className="tabular-nums">{f.beds_free}/{f.beds_total}</td><td className="tabular-nums">{f.icu_free}/{f.icu_total}</td>
                      <td>{f.ed_load}</td><td className="tabular-nums">{f.disease_today.fever}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <p className={`mt-2 text-[11px] ${data.source === "synthetic" ? "text-amber-700" : "text-slate-400"}`}>{data.source === "synthetic" ? "* " : ""}{data.note}</p>
            </section>
          )}
        </aside>
      </div>
    </main>
  );
}
