"use client";

import { useCallback, useEffect, useState } from "react";

import { ApiError, formatMinutes } from "../../beds/_lib/api";
import type { EncounterInfo, OpdRegistrationInfo, QueueToken } from "../_lib/api";
import { scribeApi } from "../_lib/api";

const DEPARTMENTS = ["MED", "PAED", "OBG", "SURG", "ORTHO", "ENT", "EYE", "DERM", "DENT", "PSY", "CHEST"];
const KEY = "flowpilot.doctor.department";

/** The doctor's OPD queue: call the next patient; their registration details load into the scribe. */
export function OpdQueuePanel({ onPatient }: { onPatient: (e: EncounterInfo) => void }) {
  const [dept, setDept] = useState("MED");
  const [tokens, setTokens] = useState<QueueToken[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => { setDept(window.localStorage.getItem(KEY) ?? "MED"); }, []);

  const load = useCallback(() => {
    scribeApi.opdQueue(dept).then((q) => setTokens(q.tokens)).catch(() => setTokens([]));
  }, [dept]);

  useEffect(() => {
    load();
    const t = setInterval(load, 10000);
    return () => clearInterval(t);
  }, [load]);

  async function pick(fn: () => Promise<QueueToken>) {
    setBusy(true);
    setError(null);
    try {
      const token = await fn();
      onPatient(await scribeApi.encounter(token.encounter_id));
      load();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not call the patient");
    } finally {
      setBusy(false);
    }
  }

  const waiting = tokens.filter((t) => t.status === "waiting");
  const serving = tokens.filter((t) => t.status === "called");

  return (
    <section aria-labelledby="queue-title" className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
      <div className="flex items-center justify-between gap-2">
        <h2 id="queue-title" className="font-semibold">OPD queue</h2>
        <select aria-label="Department" value={dept} onChange={(e) => { setDept(e.target.value); window.localStorage.setItem(KEY, e.target.value); }}
          className="rounded-md border border-slate-300 px-2 py-1 text-sm">
          {DEPARTMENTS.map((d) => <option key={d}>{d}</option>)}
        </select>
      </div>
      <button type="button" disabled={!waiting.length || busy} onClick={() => pick(() => scribeApi.callNext(dept))}
        className="mt-3 w-full rounded-xl bg-teal px-4 py-2.5 text-sm font-semibold text-white disabled:opacity-40">
        {busy ? "Calling…" : waiting.length ? `Call next patient (${waiting[0].token})` : "Nobody waiting"}
      </button>
      {error && <p className="mt-2 text-xs text-red-700">{error}</p>}
      <ul className="mt-3 max-h-72 space-y-1 overflow-y-auto text-sm">
        {[...serving, ...waiting].slice(0, 25).map((t) => (
          <li key={t.id}>
            <button type="button" disabled={busy} onClick={() => pick(async () => (t.status === "waiting" ? scribeApi.callToken(t.id) : t))}
              className="flex w-full items-start justify-between gap-2 rounded-lg px-2 py-1.5 text-left hover:bg-slate-50">
              <span className="min-w-0">
                <span className="font-mono text-xs font-semibold">{t.token}</span>{" "}
                <b>{t.patient?.name}</b> <span className="text-xs text-slate-500">{t.patient?.age}{t.patient?.sex?.[0]?.toUpperCase()}</span>
                {t.registration && <span className="block truncate text-xs text-slate-500">“{t.registration.symptoms}”</span>}
              </span>
              <span className={`shrink-0 text-[11px] ${t.status === "called" ? "font-semibold text-emerald-700" : "text-slate-500"}`}>
                {t.status === "called" ? "with you" : `waited ${formatMinutes(t.waited_minutes)}`}
              </span>
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}

export function RegistrationCard({ reg, token }: { reg: OpdRegistrationInfo; token: string | null }) {
  return (
    <div className="mt-3 rounded-xl border border-sky-200 bg-sky-50 p-3 text-sm">
      <p className="text-xs font-semibold uppercase tracking-wide text-sky-800">
        From OPD registration {token ? `· token ${token}` : ""} · via {reg.channel} ({reg.language === "hi" ? "Hindi" : "English"})
      </p>
      <p className="mt-1">Patient&apos;s words: <b>“{reg.symptoms}”</b></p>
      <p className="mt-1 text-xs text-slate-600">
        Department {reg.department}{reg.department_set_by === "front_desk" ? " (set by front desk" : " (suggested"}
        {reg.suggested_department && reg.department_set_by === "front_desk" ? `; chat suggested ${reg.suggested_department})` : ")"}
        {reg.suggestion_reasons.length ? ` · ${reg.suggestion_reasons.join(", ")}` : ""}
        {" · "}ABHA {reg.abha_status.replace("_", " ")}
      </p>
      {reg.red_flags.length > 0 && <p className="mt-1 text-xs font-semibold text-red-700">Red flags mentioned: {reg.red_flags.join(", ")}</p>}
      <p className="mt-1 text-[11px] text-slate-500">Self-reported by the patient; the department was a routing suggestion, not a diagnosis.</p>
    </div>
  );
}
