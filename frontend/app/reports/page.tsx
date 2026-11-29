"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { API_URL, ApiError, api, formatDateTime, request, tokenStore } from "../beds/_lib/api";
import { LoginCard } from "../beds/_components/LoginCard";
import type { CurrentUser } from "../beds/_lib/types";
import { useRecorder } from "../doctor/_lib/useRecorder";

interface Stat { n: number; mean: number | null; median: number | null }
interface Content {
  day: string; hospital: string; generated_at: string;
  executive_summary: { en: string[]; hi: string[]; source: string; llm_note?: string };
  census: { inpatients: number; total_beds: number; free_beds: number; occupancy_pct: number | null; admissions_today: number; discharges_today: number;
    rows: { ward: string; beds: number; occupied: number; free: number; occupancy_pct: number | null; admissions: number; discharges: number }[] };
  opd: { total: number; busiest: string | null; rows: { department: string; visits: number; seen: number; not_seen: number; median_wait_minutes: number | null }[] };
  waits: { opd_wait: Stat; ed_door_to_doctor: Stat; ed_to_bed: Stat; discharge_order_to_departure: Stat; ed_arrivals: number; ed_lwbs: number; ed_lwbs_pct: number | null };
  surveillance: { rows: { key: string; label: string; label_hi: string; form: string; count: number; avg_previous_7_days: number | null }[]; flags: string[]; note: string; baseline: string };
  quality: { indicator: string; value: number | null; unit: string; definition: string }[]; quality_note: string;
  incidents: { total: number; rows: { id: number; reported_at: string; category: string; severity: string; location: string; summary: string }[] };
}
interface ReportFull { id: number; status: "draft" | "reviewed" | "submitted"; trigger: string; content: Content;
  reviewed_by: string | null; reviewed_at: string | null; submitted_at: string | null; submission_ref: string | null }
interface ReportItem { id: number; status: string; trigger: string; day: string; period_end: string }
interface IncidentResult { id: number; category: string; severity: string; structured: Record<string, unknown>; structuring_source: string; transcript: string }

const STATUS_STYLE: Record<string, string> = { draft: "bg-slate-100 text-slate-700", reviewed: "bg-sky-100 text-sky-800", submitted: "bg-emerald-100 text-emerald-800" };

export default function ReportsPage() {
  const [token, setToken] = useState<string | null>(null);
  const [ready, setReady] = useState(false);
  useEffect(() => { setToken(tokenStore.get()); setReady(true); }, []);
  const logout = useCallback(() => { tokenStore.clear(); setToken(null); }, []);
  if (!ready) return null;
  if (!token) return <LoginCard title="Reports" onToken={(t) => { tokenStore.set(t); setToken(t); }} />;
  return <Reports onLogout={logout} />;
}

async function download(path: string, filename: string) {
  const r = await fetch(`${API_URL}/api/v1${path}`, { headers: { Authorization: `Bearer ${tokenStore.get() ?? ""}` } });
  if (!r.ok) throw new ApiError(r.status, "Download failed");
  const url = URL.createObjectURL(await r.blob());
  const a = document.createElement("a");
  a.href = url; a.download = filename; a.click();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

function Reports({ onLogout }: { onLogout: () => void }) {
  const [user, setUser] = useState<CurrentUser | null>(null);
  const [list, setList] = useState<ReportItem[]>([]);
  const [report, setReport] = useState<ReportFull | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [ack, setAck] = useState("");

  const loadList = useCallback(() => request<ReportItem[]>("/reports").then((l) => { setList(l); return l; }), []);
  useEffect(() => {
    api.me().then(setUser).catch(onLogout);
    loadList().then((l) => { if (l[0]) request<ReportFull>(`/reports/${l[0].id}`).then(setReport); })
      .catch((e) => setError(e instanceof ApiError && e.status === 403 ? "Reports are for the medical superintendent, CMHO and administrators." : "Could not load reports."));
  }, [loadList, onLogout]);

  async function act(fn: () => Promise<ReportFull | void>) {
    setBusy(true); setError(null);
    try { const r = await fn(); if (r) setReport(r); await loadList(); }
    catch (e) { setError(e instanceof ApiError ? e.message : "Action failed"); } finally { setBusy(false); }
  }

  const c = report?.content;
  const approver = user && ["medical_superintendent", "admin"].includes(user.role);

  return (
    <main className="min-h-screen pb-12">
      <header className="border-b border-slate-200 bg-white">
        <div className="mx-auto flex max-w-[1400px] flex-wrap items-center justify-between gap-3 px-6 py-3">
          <div className="flex items-center gap-3">
            <Link href="/" className="flex h-9 w-9 items-center justify-center rounded-xl bg-teal font-bold text-white" aria-label="FlowPilot home">F</Link>
            <div><h1 className="font-bold leading-tight">Auto-reports</h1><p className="text-xs text-slate-500">Daily operations · surveillance draft · quality · incidents</p></div>
          </div>
          <div className="flex items-center gap-2">
            <button type="button" disabled={busy} onClick={() => act(() => request<ReportFull>("/reports/generate", { method: "POST" }))}
              className="rounded-lg bg-ink px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">{busy ? "…" : "Generate now"}</button>
            <button type="button" onClick={onLogout} className="rounded-lg border border-slate-200 px-3 py-1.5 text-xs">Sign out</button>
          </div>
        </div>
      </header>
      <div className="mx-auto grid max-w-[1400px] gap-5 px-6 py-5 lg:grid-cols-[16rem,minmax(0,1fr)]">
        <aside className="space-y-4">
          <section className="rounded-2xl border border-slate-200 bg-white p-3 shadow-sm">
            <h2 className="mb-2 text-sm font-semibold">Reports</h2>
            <p className="mb-2 text-[11px] text-slate-500">Also generated nightly. Draft → reviewed → uploaded to IHIP (download the IHIP sheet, upload it on the IHIP portal, then record the acknowledgement number).</p>
            <ul className="space-y-1 text-sm">
              {list.map((r) => (
                <li key={r.id}>
                  <button type="button" onClick={() => request<ReportFull>(`/reports/${r.id}`).then(setReport)}
                    className={`flex w-full items-center justify-between rounded-lg px-2 py-1.5 text-left hover:bg-slate-50 ${report?.id === r.id ? "bg-slate-100" : ""}`}>
                    <span>{r.day} <span className="text-xs text-slate-500">#{r.id}{r.trigger === "nightly" ? " · nightly" : ""}</span></span>
                    <span className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${STATUS_STYLE[r.status]}`}>{r.status}</span>
                  </button>
                </li>
              ))}
              {!list.length && <li className="text-xs text-slate-500">No reports yet. Press “Generate now”.</li>}
            </ul>
          </section>
          <IncidentPanel onFiled={() => undefined} />
        </aside>

        <div className="min-w-0 space-y-5">
          {error && <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-800">{error}</p>}
          {report && c && (
            <>
              <section className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <h2 className="text-lg font-bold">{c.hospital}: {c.day}</h2>
                    <p className="text-xs text-slate-500">Report #{report.id} · generated {formatDateTime(c.generated_at)} · <span className={`rounded-full px-2 py-0.5 font-semibold ${STATUS_STYLE[report.status]}`}>{report.status}</span>
                      {report.submission_ref && <> · IHIP ref <b>{report.submission_ref}</b>{report.submission_ref.startsWith("MOCK-") ? " (mock: nothing was sent)" : ""}</>}</p>
                  </div>
                  <div className="flex flex-wrap gap-2">
                    <button type="button" onClick={() => download(`/reports/${report.id}/pdf`, `report-${c.day}.pdf`).catch(() => setError("Download failed"))}
                      className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm font-medium">PDF</button>
                    <button type="button" onClick={() => download(`/reports/${report.id}/xlsx`, `report-${c.day}.xlsx`).catch(() => setError("Download failed"))}
                      className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm font-medium">Excel</button>
                    <button type="button" onClick={() => download(`/reports/${report.id}/ihip.csv`, `ihip-${c.day}.csv`).catch(() => setError("Download failed"))}
                      className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm font-medium" title="Surveillance figures laid out for the IHIP portal">IHIP sheet</button>
                    {report.status === "draft" && approver && (
                      <button type="button" disabled={busy} onClick={() => act(() => request<ReportFull>(`/reports/${report.id}/review`, { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" }))}
                        className="rounded-lg bg-sky-600 px-3 py-1.5 text-sm font-semibold text-white">Mark reviewed</button>
                    )}
                    {report.status === "reviewed" && approver && (
                      <form className="flex flex-wrap items-center gap-2" onSubmit={(e) => { e.preventDefault();
                        act(() => request<ReportFull>(`/reports/${report.id}/submit`, { method: "POST", headers: { "Content-Type": "application/json" },
                          body: JSON.stringify({ ack_number: ack.trim() || null }) })).then(() => setAck("")); }}>
                        <label htmlFor="ihip-ack" className="sr-only">IHIP acknowledgement number</label>
                        <input id="ihip-ack" value={ack} onChange={(e) => setAck(e.target.value)} placeholder="IHIP acknowledgement no."
                          className="w-52 rounded-lg border border-slate-300 px-2 py-1.5 text-sm" />
                        <button type="submit" disabled={busy} className="rounded-lg bg-emerald-600 px-3 py-1.5 text-sm font-semibold text-white">Record IHIP submission</button>
                      </form>
                    )}
                  </div>
                </div>
                <div className="mt-4 grid gap-4 md:grid-cols-2">
                  {(["en", "hi"] as const).map((lang) => (
                    <div key={lang} className="rounded-xl bg-slate-50 p-3">
                      <h3 className="mb-1 text-xs font-semibold uppercase tracking-wide text-slate-500">{lang === "en" ? "Executive summary" : "कार्यकारी सारांश"}</h3>
                      <ul className="space-y-1 text-sm">{c.executive_summary[lang].map((b, i) => <li key={i}>• {b}</li>)}</ul>
                    </div>
                  ))}
                </div>
                <p className="mt-2 text-[11px] text-slate-500">Written by {c.executive_summary.source === "template" ? "the standard template" : "the AI model"}; every number comes from the tables below.{c.executive_summary.llm_note ? ` ${c.executive_summary.llm_note}` : ""}</p>
              </section>

              <Table title="Census and bed occupancy" head={["Ward", "Beds", "Occupied", "Free", "Occupancy %", "Admitted", "Discharged"]}
                rows={c.census.rows.map((r) => [r.ward, r.beds, r.occupied, r.free, r.occupancy_pct, r.admissions, r.discharges])}
                foot={`${c.census.inpatients} inpatients in ${c.census.total_beds} beds · ${c.census.occupancy_pct}% · ${c.census.admissions_today} admitted, ${c.census.discharges_today} discharged today`} />
              <div className="grid gap-5 xl:grid-cols-2">
                <Table title="OPD footfall by department" head={["Department", "Visits", "Seen", "Not seen", "Median wait (min)"]}
                  rows={c.opd.rows.map((r) => [r.department, r.visits, r.seen, r.not_seen, r.median_wait_minutes])} foot={`${c.opd.total} visits`} />
                <Table title="Average waits" head={["Measure", "Patients", "Mean (min)", "Median (min)"]}
                  rows={([["OPD token → doctor", c.waits.opd_wait], ["ED arrival → doctor", c.waits.ed_door_to_doctor], ["ED decision → bed", c.waits.ed_to_bed],
                    ["Discharge order → departure", c.waits.discharge_order_to_departure]] as [string, Stat][]).map(([l, s]) => [l, s.n, s.mean, s.median])}
                  foot={`ED: ${c.waits.ed_arrivals} arrivals, ${c.waits.ed_lwbs} left without being seen`} />
              </div>
              <section className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
                <h2 className="font-semibold">Disease surveillance: IDSP/IHIP-style draft</h2>
                <p className="text-xs text-slate-500">{c.surveillance.note} Baseline: {c.surveillance.baseline}.</p>
                {c.surveillance.flags.length > 0 && (
                  <p className="mt-2 rounded-lg bg-red-50 p-2 text-sm font-medium text-red-800">⚠ Possible cluster: {c.surveillance.rows.filter((r) => c.surveillance.flags.includes(r.key)).map((r) => r.label).join(", ")}. Verify and consider P-form reporting.</p>
                )}
                <table className="mt-2 w-full text-sm">
                  <thead className="text-left text-xs text-slate-500"><tr><th className="py-1 font-medium">Syndrome</th><th className="font-medium">Form</th><th className="font-medium">Today</th><th className="font-medium">Avg prev. 7 days</th></tr></thead>
                  <tbody className="divide-y divide-slate-100">
                    {c.surveillance.rows.map((r) => (
                      <tr key={r.key} className={c.surveillance.flags.includes(r.key) ? "bg-red-50" : undefined}>
                        <td className="py-1">{r.label} <span className="text-xs text-slate-500">{r.label_hi}</span></td><td>{r.form}</td>
                        <td className="font-semibold tabular-nums">{r.count}</td><td className="tabular-nums">{r.avg_previous_7_days ?? "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </section>
              <Table title="Quality indicators (NABH-style)" head={["Indicator", "Value", "Unit", "Definition"]}
                rows={c.quality.map((q) => [q.indicator, q.value, q.unit, q.definition])} foot={c.quality_note} />
              <Table title="Incident log" head={["Time", "Category", "Severity", "Location", "Summary"]}
                rows={c.incidents.rows.map((r) => [r.reported_at.slice(11, 16), r.category.replace("_", " "), r.severity.replace("_", " "), r.location, r.summary])}
                foot={`${c.incidents.total} incidents`} />
            </>
          )}
        </div>
      </div>
    </main>
  );
}

function Table({ title, head, rows, foot }: { title: string; head: string[]; rows: (string | number | null)[][]; foot?: string }) {
  return (
    <section className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
      <h2 className="font-semibold">{title}</h2>
      <div className="mt-2 overflow-x-auto">
        <table className="w-full text-sm">
          <thead className="text-left text-xs text-slate-500"><tr>{head.map((h) => <th key={h} className="py-1 pr-3 font-medium">{h}</th>)}</tr></thead>
          <tbody className="divide-y divide-slate-100">
            {rows.map((r, i) => <tr key={i}>{r.map((v, j) => <td key={j} className="py-1 pr-3 tabular-nums">{v ?? "—"}</td>)}</tr>)}
            {!rows.length && <tr><td colSpan={head.length} className="py-2 text-slate-500">No records.</td></tr>}
          </tbody>
        </table>
      </div>
      {foot && <p className="mt-2 text-xs text-slate-500">{foot}</p>}
    </section>
  );
}

function IncidentPanel({ onFiled }: { onFiled: () => void }) {
  const rec = useRecorder();
  const [text, setText] = useState("");
  const [result, setResult] = useState<IncidentResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submitText() {
    setBusy(true); setError(null);
    try { setResult(await request<IncidentResult>("/reports/incidents", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text }) })); setText(""); onFiled(); }
    catch (e) { setError(e instanceof ApiError ? e.message : "Could not file the incident"); } finally { setBusy(false); }
  }
  async function stopAndSend() {
    const blob = await rec.stop();
    setBusy(true); setError(null);
    try {
      const form = new FormData();
      form.append("audio", blob, "incident.webm");
      const r = await fetch(`${API_URL}/api/v1/reports/incidents/voice`, { method: "POST", body: form, headers: { Authorization: `Bearer ${tokenStore.get() ?? ""}` } });
      if (!r.ok) throw new ApiError(r.status, r.status === 503 ? "Speech-to-text is not configured: type the incident instead." : "Upload failed");
      setResult(await r.json()); onFiled();
    } catch (e) { setError(e instanceof ApiError ? e.message : "Upload failed"); } finally { setBusy(false); }
  }

  return (
    <section className="rounded-2xl border border-slate-200 bg-white p-3 shadow-sm">
      <h2 className="text-sm font-semibold">File an incident</h2>
      <p className="mb-2 text-[11px] text-slate-500">Speak or type what happened; the incident agent structures it.</p>
      {rec.state === "recording" ? (
        <button type="button" onClick={stopAndSend} className="w-full rounded-lg bg-red-600 py-1.5 text-sm font-semibold text-white">Stop ({rec.seconds}s) &amp; file</button>
      ) : (
        <button type="button" disabled={busy} onClick={() => rec.start()} className="w-full rounded-lg border border-red-300 py-1.5 text-sm font-semibold text-red-700">● Record voice note</button>
      )}
      <textarea aria-label="Incident description" value={text} onChange={(e) => setText(e.target.value)} rows={3}
        placeholder="e.g. Patient in bed MED-M-12 fell at night, small cut, doctor informed"
        className="mt-2 w-full rounded-lg border border-slate-300 p-2 text-sm" />
      <button type="button" disabled={busy || text.trim().length < 5} onClick={submitText}
        className="mt-1 w-full rounded-lg bg-teal py-1.5 text-sm font-semibold text-white disabled:opacity-40">File typed incident</button>
      {error && <p className="mt-2 text-xs text-red-700">{error}</p>}
      {result && (
        <dl className="mt-2 rounded-lg bg-slate-50 p-2 text-xs">
          <dt className="font-semibold">Structured ({result.structuring_source})</dt>
          {Object.entries(result.structured).map(([k, v]) => (
            <dd key={k}><span className="text-slate-500">{k.replace(/_/g, " ")}:</span> {Array.isArray(v) ? v.join(", ") || "—" : String(v)}</dd>
          ))}
        </dl>
      )}
    </section>
  );
}
