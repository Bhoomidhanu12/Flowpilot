"use client";

import Link from "next/link";
import { FormEvent, useCallback, useEffect, useState } from "react";

import { LoginCard } from "../../beds/_components/LoginCard";
import { ApiError, api, formatDateTime, request, tokenStore } from "../../beds/_lib/api";
import type { CurrentUser } from "../../beds/_lib/types";

interface Row {
  facility_id: number; code: string; name: string; kind: string; block: string | null; hfr_id: string | null;
  beds_total: number; icu_total: number; beds_free: number; icu_free: number; ed_waiting: number;
  reported_at: string | null; report_age_minutes: number | null; data_status: "fresh" | "stale" | "missing"; has_update_link: boolean;
}
const json = (body: unknown): RequestInit => ({ method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
const STATUS = { fresh: "bg-emerald-50 text-emerald-800", stale: "bg-amber-50 text-amber-800", missing: "bg-red-50 text-red-800" };

function age(min: number | null) {
  if (min == null) return "never reported";
  if (min < 60) return `${min} min ago`;
  if (min < 48 * 60) return `${Math.round(min / 60)} h ago`;
  return `${Math.round(min / 1440)} days ago`;
}

export default function FacilitiesPage() {
  const [token, setToken] = useState<string | null>(null);
  const [ready, setReady] = useState(false);
  useEffect(() => { setToken(tokenStore.get()); setReady(true); }, []);
  const logout = useCallback(() => { tokenStore.clear(); setToken(null); }, []);
  if (!ready) return null;
  if (!token) return <LoginCard title="District facilities" onToken={(t) => { tokenStore.set(t); setToken(t); }} />;
  return <Facilities onLogout={logout} />;
}

function Facilities({ onLogout }: { onLogout: () => void }) {
  const [user, setUser] = useState<CurrentUser | null>(null);
  const [rows, setRows] = useState<Row[]>([]);
  const [staleHours, setStaleHours] = useState(12);
  const [csv, setCsv] = useState("");
  const [result, setResult] = useState<string | null>(null);
  const [link, setLink] = useState<{ name: string; url: string } | null>(null);
  const [entry, setEntry] = useState<Row | null>(null);
  const [nums, setNums] = useState({ beds_free: "", icu_free: "", ed_waiting: "", fever_cases: "", dengue_cases: "", diarrhoea_cases: "" });
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    request<{ facilities: Row[]; stale_after_hours: number }>("/district/facilities")
      .then((r) => { setRows(r.facilities); setStaleHours(r.stale_after_hours); })
      .catch((e) => setError(e instanceof ApiError && e.status === 403 ? "The facility register is for the CMHO office and the administrator." : "Could not load facilities."));
  }, []);
  useEffect(() => { api.me().then(setUser).catch(onLogout); load(); }, [load, onLogout]);

  async function act<T>(fn: () => Promise<T>): Promise<T | undefined> {
    setError(null);
    try { return await fn(); } catch (e) { setError(e instanceof ApiError ? e.message : "Action failed"); return undefined; }
  }

  async function importCsv(e: FormEvent) {
    e.preventDefault();
    const r = await act(() => request<{ created: number; updated: number; errors: string[] }>("/district/facilities/import", json({ csv })));
    if (r) { setResult(`${r.created} added, ${r.updated} updated${r.errors.length ? `; ${r.errors.length} rows skipped: ${r.errors.join(" · ")}` : ""}`); load(); }
  }

  async function newLink(f: Row) {
    if (f.has_update_link && !window.confirm(`Make a new update link for ${f.name}? Their old link will stop working.`)) return;
    const r = await act(() => request<{ token: string }>(`/district/facilities/${f.facility_id}/update-link`, { method: "POST" }));
    if (r) { setLink({ name: f.name, url: `${window.location.origin}/facility-update/${r.token}` }); load(); }
  }

  async function saveNumbers(e: FormEvent) {
    e.preventDefault();
    if (!entry) return;
    const body = Object.fromEntries(Object.entries(nums).map(([k, v]) => [k, v === "" ? null : Number(v)]));
    const r = await act(() => request(`/district/facilities/${entry.facility_id}/status`, json({ ...body, beds_free: Number(nums.beds_free || 0) })));
    if (r) { setEntry(null); setNums({ beds_free: "", icu_free: "", ed_waiting: "", fever_cases: "", dengue_cases: "", diarrhoea_cases: "" }); load(); }
  }

  async function template() {
    const r = await fetch(`${window.location.port === "3000" ? `${window.location.protocol}//${window.location.hostname}:8000` : ""}/api/v1/district/facilities/template.csv`,
      { headers: { Authorization: `Bearer ${tokenStore.get() ?? ""}` } });
    setCsv(await r.text());
  }

  const input = "rounded-lg border border-slate-300 px-2 py-1.5 text-sm";
  return (
    <main className="min-h-screen">
      <header className="border-b border-slate-200 bg-white">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-3 px-6 py-3">
          <div className="flex items-center gap-3">
            <Link href="/district" className="text-sm text-teal underline">← District map</Link>
            <div><h1 className="font-bold leading-tight">District facilities</h1><p className="text-xs text-slate-500">Register and capacity reports · stale after {staleHours} h</p></div>
          </div>
          <div className="flex items-center gap-2 text-sm">{user && <span className="hidden text-slate-500 md:inline">{user.full_name}</span>}
            <button type="button" onClick={onLogout} className="rounded-lg border border-slate-200 px-3 py-1.5">Sign out</button></div>
        </div>
      </header>
      <div className="mx-auto max-w-6xl space-y-6 px-6 py-6">
        {error && <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-800">{error}</p>}
        {link && (
          <section role="alert" className="rounded-2xl border border-amber-300 bg-amber-50 p-4 text-sm">
            <p className="font-semibold">Update link for {link.name}</p>
            <p className="mt-1 break-all"><code className="rounded bg-white px-2 py-0.5">{link.url}</code>
              <button type="button" onClick={() => navigator.clipboard?.writeText(link.url).catch(() => undefined)} className="ml-2 rounded border border-amber-300 bg-white px-2 py-0.5 text-xs">Copy</button></p>
            <p className="mt-1 text-amber-900">Send it to the facility&apos;s in-charge (for example on WhatsApp). Anyone with this link can report numbers for this facility; make a new link if it is shared wrongly. It is shown only now.</p>
            <button type="button" onClick={() => setLink(null)} className="mt-2 text-xs underline">Done, hide it</button>
          </section>
        )}

        <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <h2 className="font-semibold">Facilities <span className="text-sm font-normal text-slate-500">({rows.length})</span></h2>
            <p className="text-xs text-slate-500">108 recommendations use only fresh reports.</p>
          </div>
          {rows.length === 0 ? <p className="mt-3 text-sm text-slate-600">No facilities yet. Import the district list below; until then the map shows example facilities.</p> : (
            <div className="mt-3 overflow-x-auto">
              <table className="w-full text-sm">
                <thead className="text-left text-xs text-slate-500"><tr><th className="py-1 font-medium">Facility</th><th className="font-medium">Beds free</th><th className="font-medium">ICU free</th><th className="font-medium">ED waiting</th><th className="font-medium">Last report</th><th /></tr></thead>
                <tbody className="divide-y divide-slate-100">
                  {rows.map((f) => (
                    <tr key={f.facility_id}>
                      <td className="py-2 pr-2"><p className="font-medium">{f.name}</p><p className="text-xs text-slate-500">{f.code} · {f.kind}{f.block ? ` · ${f.block}` : ""}{f.hfr_id ? ` · HFR ${f.hfr_id}` : ""}</p></td>
                      <td className="tabular-nums">{f.data_status === "missing" ? "—" : `${f.beds_free}/${f.beds_total || "?"}`}</td>
                      <td className="tabular-nums">{f.data_status === "missing" ? "—" : `${f.icu_free}/${f.icu_total || "?"}`}</td>
                      <td className="tabular-nums">{f.data_status === "missing" ? "—" : f.ed_waiting}</td>
                      <td><span className={`rounded px-1.5 py-0.5 text-xs ${STATUS[f.data_status]}`}>{f.data_status === "fresh" ? "up to date" : f.data_status}</span>
                        <p className="text-[11px] text-slate-500">{age(f.report_age_minutes)}{f.reported_at ? ` · ${formatDateTime(f.reported_at)}` : ""}</p></td>
                      <td className="whitespace-nowrap text-right text-xs">
                        <button type="button" onClick={() => setEntry(f)} className="rounded border border-slate-200 px-2 py-1">Enter numbers</button>
                        <button type="button" onClick={() => newLink(f)} className="ml-1 rounded border border-slate-200 px-2 py-1">{f.has_update_link ? "New update link" : "Update link"}</button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {entry && (
            <form onSubmit={saveNumbers} className="mt-4 rounded-xl bg-slate-50 p-3 text-sm">
              <p className="mb-2 font-medium">Numbers for {entry.name} (e.g. received by phone)</p>
              <div className="flex flex-wrap gap-2">
                {([["beds_free", "Beds free"], ["icu_free", "ICU free"], ["ed_waiting", "ED waiting"], ["fever_cases", "Fever today"], ["dengue_cases", "Dengue today"], ["diarrhoea_cases", "Diarrhoea today"]] as const).map(([k, l]) => (
                  <label key={k} className="text-xs">{l}<input id={`n-${k}`} type="number" min={0} required={k === "beds_free"} value={nums[k]}
                    onChange={(e) => setNums({ ...nums, [k]: e.target.value })} className={`${input} mt-0.5 block w-28`} /></label>
                ))}
              </div>
              <div className="mt-2 flex gap-2"><button type="submit" className="rounded-lg bg-teal px-3 py-1.5 font-semibold text-white">Save</button>
                <button type="button" onClick={() => setEntry(null)} className="rounded-lg border border-slate-300 px-3 py-1.5">Cancel</button></div>
            </form>
          )}
        </section>

        <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
          <h2 className="font-semibold">Import facilities (CSV)</h2>
          <p className="text-sm text-slate-600">One row per facility. Existing codes are updated. Coordinates in decimal degrees; HFR ID from the ABDM Health Facility Registry if known.</p>
          <form onSubmit={importCsv} className="mt-3 space-y-2">
            <textarea id="csv" aria-label="CSV" rows={6} value={csv} onChange={(e) => setCsv(e.target.value)}
              placeholder="code,name,kind,block,lat,lon,hfr_id,beds_total,icu_total,ed_capacity"
              className="w-full rounded-lg border border-slate-300 p-2 font-mono text-xs" />
            <div className="flex flex-wrap gap-2">
              <button type="submit" disabled={csv.trim().length < 10} className="rounded-lg bg-teal px-4 py-2 text-sm font-semibold text-white disabled:opacity-40">Import</button>
              <button type="button" onClick={template} className="rounded-lg border border-slate-300 px-4 py-2 text-sm">Fill in the template</button>
              <label className="cursor-pointer rounded-lg border border-slate-300 px-4 py-2 text-sm">Choose a CSV file
                <input type="file" accept=".csv,text/csv" className="sr-only" onChange={(e) => { const f = e.target.files?.[0]; if (f) f.text().then(setCsv); }} /></label>
            </div>
          </form>
          {result && <p className="mt-2 text-sm text-emerald-800">{result}</p>}
        </section>
      </div>
    </main>
  );
}
