"use client";

import { FormEvent, useEffect, useState } from "react";

import { ApiError, formatDateTime, request } from "../../beds/_lib/api";

interface Info {
  facility: { name: string; code: string; kind: string; beds_total: number; icu_total: number };
  last: { reported_at: string; beds_free: number; icu_free: number; ed_waiting: number } | null;
}
const FIELDS = [
  ["beds_free", "Beds free now", "खाली बेड"], ["icu_free", "ICU beds free", "खाली ICU बेड"], ["ed_waiting", "Patients waiting in emergency", "इमरजेंसी में प्रतीक्षारत"],
  ["fever_cases", "Fever cases today", "आज बुखार के केस"], ["dengue_cases", "Suspected dengue today", "आज संदिग्ध डेंगू"],
  ["diarrhoea_cases", "Diarrhoea cases today", "आज दस्त के केस"],
] as const;

/** No-login page for a facility's in-charge, opened from the secret link the CMHO office sends. */
export default function FacilityUpdate({ params }: { params: { token: string } }) {
  const [info, setInfo] = useState<Info | null>(null);
  const [vals, setVals] = useState<Record<string, string>>({});
  const [name, setName] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [sent, setSent] = useState<string | null>(null);

  useEffect(() => {
    request<Info>(`/integrations/facility-link/${encodeURIComponent(params.token)}`).then(setInfo)
      .catch((e) => setError(e instanceof ApiError ? e.message : "Cannot reach FlowPilot."));
  }, [params.token]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    const body: Record<string, number | string | null> = { reported_by: name.trim() || null };
    for (const [k] of FIELDS) body[k] = vals[k] === undefined || vals[k] === "" ? (k === "beds_free" ? 0 : null) : Number(vals[k]);
    for (const k of ["beds_total", "icu_total"]) if (vals[k]) body[k] = Number(vals[k]);
    try {
      const r = await request<{ reported_at: string }>(`/integrations/facility-link/${encodeURIComponent(params.token)}`,
        { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      setSent(r.reported_at);
    } catch (err) { setError(err instanceof ApiError ? err.message : "Could not send. Try again."); }
  }

  return (
    <main className="flex min-h-screen justify-center bg-slate-50 p-4">
      <div className="mt-6 w-full max-w-md rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
        <div className="mb-4 flex items-center gap-3">
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src="/icons/icon-192.png" alt="" className="h-10 w-10 rounded-xl" />
          <div><h1 className="font-bold leading-tight">{info?.facility.name ?? "Facility update"}</h1>
            <p className="text-xs text-slate-500">Daily capacity report to the CMHO office · CMHO कार्यालय को रिपोर्ट</p></div>
        </div>
        {error && <p role="alert" className="mb-3 rounded-lg bg-red-50 p-3 text-sm text-red-800">{error}</p>}
        {sent ? (
          <div className="rounded-lg bg-emerald-50 p-4 text-sm text-emerald-900">
            <p className="font-semibold">Sent. Thank you. · भेज दिया गया, धन्यवाद।</p>
            <p className="mt-1">Received {formatDateTime(sent)}. Please send again when the numbers change, at least twice a day.</p>
            <button type="button" onClick={() => setSent(null)} className="mt-3 text-sm underline">Send another update</button>
          </div>
        ) : info && (
          <form onSubmit={submit} className="space-y-3">
            {info.last && <p className="text-xs text-slate-500">Last report {formatDateTime(info.last.reported_at)}: {info.last.beds_free} beds, {info.last.icu_free} ICU free.</p>}
            {(info.facility.beds_total === 0 || info.facility.icu_total === 0) && (
              <div className="rounded-lg bg-sky-50 p-3 text-sm">
                <p className="font-medium">First report: how many beds does your facility have? · आपकी सुविधा में कुल कितने बेड हैं?</p>
                <div className="mt-2 flex gap-2">
                  {info.facility.beds_total === 0 && <label className="flex-1 text-xs">Total beds · कुल बेड<input id="f-beds_total" type="number" min={1} required
                    value={vals.beds_total ?? ""} onChange={(e) => setVals({ ...vals, beds_total: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-base" /></label>}
                  {info.facility.icu_total === 0 && <label className="flex-1 text-xs">ICU beds (0 if none) · ICU बेड<input id="f-icu_total" type="number" min={0} required
                    value={vals.icu_total ?? ""} onChange={(e) => setVals({ ...vals, icu_total: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-base" /></label>}
                </div>
              </div>
            )}
            {FIELDS.map(([k, en, hi]) => (
              (k !== "icu_free" || info.facility.icu_total > 0 || Number(vals.icu_total || 0) > 0) && (
                <label key={k} className="block text-sm font-medium">{en} <span className="font-normal text-slate-500">· {hi}</span>
                  <input id={`f-${k}`} type="number" inputMode="numeric" min={0} required={k === "beds_free"}
                    max={k === "beds_free" ? (info.facility.beds_total || Number(vals.beds_total) || undefined)
                      : k === "icu_free" ? (info.facility.icu_total || Number(vals.icu_total) || undefined) : undefined}
                    value={vals[k] ?? ""} onChange={(e) => setVals({ ...vals, [k]: e.target.value })}
                    className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-base" />
                </label>
              )
            ))}
            <label className="block text-sm font-medium">Your name and post <span className="font-normal text-slate-500">· आपका नाम और पद</span>
              <input id="f-name" value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Staff nurse Rekha, night in-charge"
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-base" /></label>
            <button type="submit" className="w-full rounded-lg bg-teal py-2.5 font-semibold text-white">Send report · रिपोर्ट भेजें</button>
          </form>
        )}
      </div>
    </main>
  );
}
