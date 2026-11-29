"use client";

import { useState } from "react";

import { ApiError, api, formatClock, formatDateTime } from "../_lib/api";
import type { BedForecastItem, BedStatus, BedTile, WardBoard } from "../_lib/types";
import { STATUS_META, TRANSITION_LABELS } from "./status";

interface Props {
  bed: BedTile;
  ward: WardBoard;
  forecast: BedForecastItem | undefined;
  canUpdate: boolean;
  simulationLive: boolean;
  onClose: () => void;
  onChanged: () => void;
}

export function BedDetail({ bed, ward, forecast, canUpdate, simulationLive, onClose, onChanged }: Props) {
  const [busy, setBusy] = useState<BedStatus | null>(null);
  const [message, setMessage] = useState<{ kind: "ok" | "error"; text: string } | null>(null);
  const meta = STATUS_META[bed.status];

  async function change(status: BedStatus) {
    setBusy(status);
    setMessage(null);
    try {
      await api.setStatus(bed.id, status);
      setMessage({ kind: "ok", text: status === "cleaning" ? "Recorded. Bed agent raised a cleaning task." : "Recorded." });
      onChanged();
    } catch (err) {
      setMessage({ kind: "error", text: err instanceof ApiError ? err.message : "Could not update the bed" });
    } finally {
      setBusy(null);
    }
  }

  const disabledReason = !canUpdate
    ? "Your role can view beds but not change them."
    : simulationLive
      ? "A simulation is driving this hospital right now, so manual changes are disabled."
      : null;

  return (
    <aside aria-labelledby="bed-detail-title" className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
      <div className="flex items-start justify-between gap-2">
        <div>
          <h2 id="bed-detail-title" className="text-lg font-bold">Bed {bed.bed_number}</h2>
          <p className="text-xs text-slate-500">{ward.name}</p>
        </div>
        <button type="button" onClick={onClose} className="rounded-md px-2 py-1 text-sm text-slate-500 hover:bg-slate-100" aria-label="Close bed details">
          ✕
        </button>
      </div>
      <p className="mt-3 flex items-center gap-2 text-sm">
        <span className={`inline-flex h-5 w-5 items-center justify-center rounded text-[10px] font-bold ${meta.tile}`}>{meta.letter}</span>
        <span className="font-medium">{meta.label}</span>
        {bed.discharge_ordered && bed.status === "occupied" && <span className="text-xs text-violet-700">· discharge order signed</span>}
      </p>

      {bed.patient && (
        <dl className="mt-3 grid grid-cols-[auto,1fr] gap-x-3 gap-y-1 text-sm">
          <dt className="text-slate-500">Patient</dt>
          <dd className="font-medium">
            {bed.patient.name} <span className="text-slate-500">({bed.patient.age ?? "?"}{bed.patient.sex?.[0]?.toUpperCase()})</span>
          </dd>
          {bed.admitted_at && (
            <>
              <dt className="text-slate-500">Admitted</dt>
              <dd>{formatDateTime(bed.admitted_at)}</dd>
            </>
          )}
        </dl>
      )}

      {forecast && (
        <div className="mt-3 rounded-lg bg-slate-50 p-3 text-sm">
          <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">Bed agent forecast</p>
          <p className="mt-1 tabular-nums">
            Free within 2 h <b>{Math.round(forecast.probabilities["2h"] * 100)}%</b> · 4 h{" "}
            <b>{Math.round(forecast.probabilities["4h"] * 100)}%</b> · 8 h <b>{Math.round(forecast.probabilities["8h"] * 100)}%</b>
          </p>
          {forecast.expected_free_at && <p className="text-xs text-slate-600">Most likely around {formatClock(forecast.expected_free_at)}</p>}
          <p className="mt-1 text-xs text-slate-500">{forecast.basis}</p>
        </div>
      )}

      <div className="mt-4">
        <p className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-500">Record a change</p>
        {disabledReason && <p className="mb-2 text-xs text-amber-800">{disabledReason}</p>}
        <div className="flex flex-wrap gap-2">
          {bed.allowed_transitions.map((s) => (
            <button
              key={s}
              type="button"
              disabled={!!disabledReason || busy !== null}
              onClick={() => change(s)}
              className="rounded-lg border border-slate-200 px-3 py-1.5 text-sm font-medium hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {busy === s ? "Saving…" : TRANSITION_LABELS[s] ?? s}
            </button>
          ))}
        </div>
        {message && (
          <p role="status" className={`mt-2 text-sm ${message.kind === "ok" ? "text-emerald-700" : "text-red-700"}`}>
            {message.text}
          </p>
        )}
      </div>
    </aside>
  );
}
