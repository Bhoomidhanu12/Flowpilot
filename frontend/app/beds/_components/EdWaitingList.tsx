"use client";

import { formatMinutes } from "../_lib/api";
import type { EdWaitingResponse } from "../_lib/types";
import { TRIAGE_META } from "./status";

export function EdWaitingList({ data }: { data: EdWaitingResponse }) {
  const { patients, counts } = data;
  return (
    <section aria-labelledby="ed-title" className="rounded-2xl border border-slate-200 bg-white shadow-sm">
      <header className="border-b border-slate-100 p-4">
        <div className="flex items-baseline justify-between">
          <h2 id="ed-title" className="font-semibold">ED waiting list</h2>
          <span className="text-xs text-slate-500">{counts.in_ed} in ED</span>
        </div>
        <p className="mt-1 text-xs text-slate-500">
          {counts.boarding} admitted and waiting for a bed · {counts.awaiting_triage} awaiting triage
          {counts.elective_waiting_for_bed > 0 && <> · {counts.elective_waiting_for_bed} elective admissions waiting</>}
        </p>
        <p className="mt-1 text-[11px] text-slate-400">Triage levels are assigned by nurses. FlowPilot never sets them.</p>
      </header>
      {patients.length === 0 ? (
        <p className="p-4 text-sm text-slate-500">No patients in the ED.</p>
      ) : (
        <div className="max-h-[28rem] overflow-y-auto">
          <table className="w-full text-sm">
            <thead className="sticky top-0 bg-slate-50 text-left text-xs text-slate-500">
              <tr>
                <th scope="col" className="px-4 py-2 font-medium">Triage</th>
                <th scope="col" className="px-2 py-2 font-medium">Patient</th>
                <th scope="col" className="px-2 py-2 text-right font-medium">Waited</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {patients.map((p) => {
                const t = p.triage_level ? TRIAGE_META[p.triage_level] : null;
                const longWait = p.waited_minutes >= 240;
                return (
                  <tr key={p.encounter_id} className={p.status === "boarding" ? "bg-violet-50/40" : undefined}>
                    <td className="px-4 py-2 align-top">
                      {t ? (
                        <span
                          className={`inline-flex min-w-[2.5rem] justify-center rounded-md px-1.5 py-0.5 text-xs font-bold ${t.chip}`}
                          title={`Triage ${p.triage_level}: ${t.label}, set by ${p.triage_assessed_by ?? "nurse"}`}
                        >
                          T{p.triage_level}
                        </span>
                      ) : (
                        <span className="inline-flex rounded-md border border-dashed border-slate-300 px-1.5 py-0.5 text-[11px] text-slate-500">
                          Awaiting
                        </span>
                      )}
                    </td>
                    <td className="px-2 py-2 align-top">
                      <p className="font-medium leading-tight">
                        {p.patient?.name ?? "Unknown"}
                        <span className="ml-1 text-xs font-normal text-slate-500">
                          {p.patient?.age ?? "?"}
                          {p.patient?.sex ? p.patient.sex[0].toUpperCase() : ""}
                        </span>
                      </p>
                      <p className="text-xs text-slate-500">{p.status_label}</p>
                      {p.bed_request && (
                        <p className="text-xs text-violet-700">
                          {p.bed_request.assigned_bed
                            ? `Bed ${p.bed_request.assigned_bed} assigned`
                            : `Needs ${p.bed_request.requested_ward} bed · ${formatMinutes(p.bed_request.waiting_minutes)}`}
                        </p>
                      )}
                    </td>
                    <td className={`whitespace-nowrap px-4 py-2 text-right align-top tabular-nums ${longWait ? "font-semibold text-red-700" : ""}`}>
                      {formatMinutes(p.waited_minutes)}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
