"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";

import { api, formatDateTime, tokenStore, UPDATE_ROLES } from "./_lib/api";
import type { BedForecastItem, CurrentUser, HospitalListItem } from "./_lib/types";
import { useBedData, type LiveState } from "./_lib/useBedData";
import { BedBoard, StatusLegend } from "./_components/BedBoard";
import { BedDetail } from "./_components/BedDetail";
import { EdWaitingList } from "./_components/EdWaitingList";
import { FreeingSoon } from "./_components/FreeingSoon";
import { LoginCard } from "./_components/LoginCard";

const LIVE_LABEL: Record<LiveState, { text: string; cls: string }> = {
  connecting: { text: "Connecting…", cls: "bg-slate-100 text-slate-600" },
  live: { text: "Live", cls: "bg-emerald-50 text-emerald-800" },
  reconnecting: { text: "Reconnecting…", cls: "bg-amber-50 text-amber-800" },
  offline: { text: "Offline", cls: "bg-red-50 text-red-700" },
};

export default function BedsPage() {
  const [token, setToken] = useState<string | null>(null);
  const [ready, setReady] = useState(false);

  useEffect(() => {
    setToken(tokenStore.get());
    setReady(true);
  }, []);

  const logout = useCallback(() => {
    tokenStore.clear();
    setToken(null);
  }, []);

  if (!ready) return null;
  if (!token) {
    return <LoginCard onToken={(t) => { tokenStore.set(t); setToken(t); }} />;
  }
  return <BedsWorkspace onLogout={logout} />;
}

function BedsWorkspace({ onLogout }: { onLogout: () => void }) {
  const [user, setUser] = useState<CurrentUser | null>(null);
  const [hospitals, setHospitals] = useState<HospitalListItem[]>([]);
  const [hospitalId, setHospitalId] = useState<number | null>(null);
  const [selected, setSelected] = useState<number | null>(null);
  const { board, forecast, ed, error, live, recent, refresh } = useBedData(hospitalId, onLogout);

  useEffect(() => {
    api.me().then(setUser).catch(onLogout);
    api.hospitals().then(setHospitals).catch(() => undefined);
  }, [onLogout]);

  const forecastByBed = useMemo(() => {
    const map = new Map<number, BedForecastItem>();
    forecast?.beds.forEach((b) => map.set(b.bed_id, b));
    return map;
  }, [forecast]);

  const selection = useMemo(() => {
    if (!board || selected == null) return null;
    for (const ward of board.wards) {
      const bed = ward.beds.find((b) => b.id === selected);
      if (bed) return { bed, ward };
    }
    return null;
  }, [board, selected]);

  const hospital = board?.hospital;
  const liveBadge = LIVE_LABEL[live];

  return (
    <main className="min-h-screen">
      <header className="border-b border-slate-200 bg-white">
        <div className="mx-auto flex max-w-[1500px] flex-wrap items-center justify-between gap-3 px-6 py-3">
          <div className="flex items-center gap-3">
            <Link href="/" className="flex h-9 w-9 items-center justify-center rounded-xl bg-teal font-bold text-white" aria-label="FlowPilot home">F</Link>
            <div>
              <h1 className="font-bold leading-tight">Bed &amp; patient flow</h1>
              <p className="text-xs text-slate-500">{hospital?.name ?? "Loading…"}</p>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2 text-sm">
            {hospitals.length > 1 && (
              <label className="flex items-center gap-2 text-xs text-slate-600">
                <span className="sr-only sm:not-sr-only">Hospital</span>
                <select
                  value={hospitalId ?? hospital?.id ?? ""}
                  onChange={(e) => { setSelected(null); setHospitalId(Number(e.target.value)); }}
                  className="max-w-[18rem] rounded-lg border border-slate-200 px-2 py-1.5 text-sm"
                >
                  {hospitals.map((h) => (
                    <option key={h.id} value={h.id}>
                      #{h.id} {h.is_simulation ? `sim · ${h.policy} · ${h.run_status}` : h.name}
                    </option>
                  ))}
                </select>
              </label>
            )}
            {hospital?.is_simulation && (
              <span className="rounded-full bg-indigo-50 px-3 py-1 text-xs font-medium text-indigo-800" title="Times shown are simulated hospital time">
                Simulated time {formatDateTime(hospital.as_of)}
                {!hospital.simulation_live && " · run finished"}
              </span>
            )}
            <span className={`rounded-full px-3 py-1 text-xs font-semibold ${liveBadge.cls}`} aria-live="polite">
              <span className={`mr-1.5 inline-block h-2 w-2 rounded-full ${live === "live" ? "animate-pulse bg-emerald-500" : "bg-current opacity-50"}`} />
              {liveBadge.text}
            </span>
            {user && <span className="hidden text-xs text-slate-500 md:inline">{user.full_name} · {user.role.replace("_", " ")}</span>}
            <button type="button" onClick={onLogout} className="rounded-lg border border-slate-200 px-3 py-1.5 text-xs font-medium hover:bg-slate-50">Sign out</button>
          </div>
        </div>
      </header>

      <div className="mx-auto max-w-[1500px] px-6 py-5">
        {error && <p role="alert" className="mb-4 rounded-lg bg-red-50 p-3 text-sm text-red-800">{error}</p>}

        {board && (
          <section aria-label="Bed summary" className="mb-5 grid grid-cols-2 gap-3 md:grid-cols-5">
            <Kpi label="Occupancy" value={`${board.summary.occupancy_pct ?? "—"}%`} note={`${board.summary.total} beds`} />
            <Kpi label="Free now" value={board.summary.by_status.free} note={`${board.summary.by_status.cleaning} being cleaned`} tone="good" />
            <Kpi label="Freeing in 4 h" value={forecast ? `~${Math.round(forecast.totals.expected_4h)}` : "—"} note="bed agent forecast" />
            <Kpi label="In ED" value={ed?.counts.in_ed ?? "—"} note={`${ed?.counts.awaiting_triage ?? 0} awaiting triage`} />
            <Kpi label="Waiting for a bed" value={ed?.counts.boarding ?? "—"} note={`+${ed?.counts.elective_waiting_for_bed ?? 0} elective`} tone={(ed?.counts.boarding ?? 0) > 5 ? "warn" : undefined} />
          </section>
        )}

        <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr),24rem]">
          <div className="min-w-0">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <h2 className="font-semibold">Bed board</h2>
              <StatusLegend />
            </div>
            {board ? (
              <BedBoard
                wards={board.wards}
                forecastByBed={forecastByBed}
                selectedBedId={selected}
                onSelect={(bed) => setSelected(bed.id)}
              />
            ) : (
              !error && <p className="text-sm text-slate-500">Loading beds…</p>
            )}
          </div>

          <div className="space-y-5">
            {selection && (
              <BedDetail
                bed={selection.bed}
                ward={selection.ward}
                forecast={forecastByBed.get(selection.bed.id)}
                canUpdate={!!user && UPDATE_ROLES.includes(user.role)}
                simulationLive={!!hospital?.simulation_live}
                onClose={() => setSelected(null)}
                onChanged={refresh}
              />
            )}
            {forecast && <FreeingSoon data={forecast} onSelectBed={setSelected} />}
            {ed && <EdWaitingList data={ed} />}
            {recent.length > 0 && (
              <section aria-labelledby="activity-title" className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
                <h2 id="activity-title" className="mb-2 text-sm font-semibold">Live activity</h2>
                <ul className="max-h-48 space-y-1 overflow-y-auto text-xs text-slate-600">
                  {recent.map((e) => (
                    <li key={e.id} className="flex gap-2">
                      <span className="w-11 shrink-0 tabular-nums text-slate-400">{e.at.slice(11, 16)}</span>
                      <span>{describe(e.type, e.payload)}</span>
                    </li>
                  ))}
                </ul>
              </section>
            )}
          </div>
        </div>
      </div>
    </main>
  );
}

function Kpi({ label, value, note, tone }: { label: string; value: string | number; note: string; tone?: "good" | "warn" }) {
  const color = tone === "good" ? "text-emerald-700" : tone === "warn" ? "text-red-700" : "";
  return (
    <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
      <p className="text-xs font-medium text-slate-500">{label}</p>
      <p className={`mt-1 text-2xl font-bold tabular-nums ${color}`}>{value}</p>
      <p className="text-xs text-slate-500">{note}</p>
    </div>
  );
}

function describe(type: string, p: Record<string, unknown>): string {
  switch (type) {
    case "bed.status_changed":
      return `Bed ${p.bed_number}: ${p.old} → ${p.new}`;
    case "bed.assigned":
      return `Bed ${p.bed_number} assigned${p.overflow ? " (overflow)" : ""}`;
    case "ed.arrival":
      return "New ED arrival";
    case "ed.triaged":
      return `ED patient triaged T${p.triage_level} by nurse`;
    case "ipd.discharge_ordered":
      return `Discharge ordered in ${p.ward}`;
    case "ipd.discharged":
      return `Patient left ${p.ward}`;
    case "task.created":
      return `${String(p.type)} task created${p.created_by ? ` by ${String(p.created_by).replace("_", " ")}` : ""}`;
    default:
      return type.replace(/[._]/g, " ");
  }
}
