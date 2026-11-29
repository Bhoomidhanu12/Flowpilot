"use client";

import { useState } from "react";

import { formatClock, formatMinutes } from "../_lib/api";
import type { ForecastResponse } from "../_lib/types";

type Horizon = "2h" | "4h" | "8h";
const HORIZONS: Horizon[] = ["2h", "4h", "8h"];

function Bar({ p }: { p: number }) {
  return (
    <span className="flex items-center gap-1.5" aria-label={`${Math.round(p * 100)} percent`}>
      <span className="h-1.5 w-14 overflow-hidden rounded bg-slate-100">
        <span className="block h-full rounded bg-teal" style={{ width: `${Math.round(p * 100)}%` }} />
      </span>
      <span className="w-8 text-right tabular-nums text-xs text-slate-600">{Math.round(p * 100)}%</span>
    </span>
  );
}

export function FreeingSoon({ data, onSelectBed }: { data: ForecastResponse; onSelectBed: (bedId: number) => void }) {
  const [horizon, setHorizon] = useState<Horizon>("4h");
  const key = `expected_${horizon}` as const;
  const beds = data.beds
    .filter((b) => b.probabilities[horizon] >= 0.3)
    .sort((a, b) => b.probabilities[horizon] - a.probabilities[horizon])
    .slice(0, 25);
  const wards = [...data.wards].filter((w) => w[key] >= 0.1).sort((a, b) => b[key] - a[key]);
  const { order_to_departure: d, cleaning_turnaround: c } = data.model;

  return (
    <section aria-labelledby="freeing-title" className="rounded-2xl border border-slate-200 bg-white shadow-sm">
      <header className="border-b border-slate-100 p-4">
        <div className="flex items-center justify-between gap-2">
          <h2 id="freeing-title" className="font-semibold">Beds freeing soon</h2>
          <div role="tablist" aria-label="Forecast horizon" className="flex rounded-lg bg-slate-100 p-0.5 text-xs">
            {HORIZONS.map((h) => (
              <button
                key={h}
                role="tab"
                aria-selected={horizon === h}
                type="button"
                onClick={() => setHorizon(h)}
                className={`rounded-md px-2.5 py-1 font-medium ${horizon === h ? "bg-white shadow-sm" : "text-slate-600"}`}
              >
                {h}
              </button>
            ))}
          </div>
        </div>
        <dl className="mt-3 grid grid-cols-3 gap-2 text-center">
          {HORIZONS.map((h) => (
            <div key={h} className={`rounded-lg p-2 ${h === horizon ? "bg-teal/10" : "bg-slate-50"}`}>
              <dt className="text-[11px] text-slate-500">Next {h}</dt>
              <dd className="text-xl font-bold tabular-nums">~{Math.round(data.totals[`expected_${h}`])}</dd>
            </div>
          ))}
        </dl>
        <p className="mt-2 text-[11px] leading-snug text-slate-500">
          Expected beds becoming free. Learned from {d.samples} recent discharges (order to departure ~
          {formatMinutes(Math.round(d.median_minutes))}) and {c.samples} bed turnarounds (~{formatMinutes(Math.round(c.median_minutes))}).
          Forecast only: staff decide discharges and assignments.
        </p>
      </header>

      {wards.length > 0 && (
        <div className="border-b border-slate-100 px-4 py-3">
          <h3 className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-slate-500">By ward, next {horizon}</h3>
          <ul className="space-y-1 text-sm">
            {wards.map((w) => (
              <li key={w.ward_id} className="flex justify-between">
                <span className="truncate pr-2">{w.ward_name}</span>
                <span className="tabular-nums font-medium">~{w[key].toFixed(1)}</span>
              </li>
            ))}
          </ul>
        </div>
      )}

      <ul className="max-h-80 divide-y divide-slate-100 overflow-y-auto">
        {beds.length === 0 && <li className="p-4 text-sm text-slate-500">No beds likely to free in the next {horizon}.</li>}
        {beds.map((b) => (
          <li key={b.bed_id}>
            <button
              type="button"
              onClick={() => onSelectBed(b.bed_id)}
              className="flex w-full items-center justify-between gap-2 px-4 py-2 text-left hover:bg-slate-50"
            >
              <span className="min-w-0">
                <span className="font-semibold">{b.bed_number}</span>
                {b.expected_free_at && (
                  <span className="ml-2 text-xs text-slate-500">~{formatClock(b.expected_free_at)}</span>
                )}
                <span className="block truncate text-xs text-slate-500" title={b.basis}>{b.basis}</span>
              </span>
              <Bar p={b.probabilities[horizon]} />
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}
