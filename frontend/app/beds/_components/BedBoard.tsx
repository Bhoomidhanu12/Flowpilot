"use client";

import type { BedForecastItem, BedTile, WardBoard } from "../_lib/types";
import { STATUS_META, STATUS_ORDER } from "./status";

interface Props {
  wards: WardBoard[];
  forecastByBed: Map<number, BedForecastItem>;
  selectedBedId: number | null;
  onSelect: (bed: BedTile, ward: WardBoard) => void;
}

export function StatusLegend() {
  return (
    <ul className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-slate-600" aria-label="Bed status legend">
      {STATUS_ORDER.map((s) => (
        <li key={s} className="flex items-center gap-1.5">
          <span className={`inline-flex h-4 w-4 items-center justify-center rounded text-[9px] font-bold ${STATUS_META[s].tile}`}>
            {STATUS_META[s].letter}
          </span>
          {STATUS_META[s].label}
        </li>
      ))}
      <li className="flex items-center gap-1.5">
        <span className="relative inline-block h-4 w-4 rounded bg-slate-600">
          <span className="absolute -right-0.5 -top-0.5 h-2 w-2 rounded-full bg-violet-300 ring-2 ring-white" />
        </span>
        Discharge order signed
      </li>
    </ul>
  );
}

export function BedBoard({ wards, forecastByBed, selectedBedId, onSelect }: Props) {
  return (
    <div className="space-y-4">
      {wards.map((ward) => {
        const occupied = ward.counts.occupied + ward.counts.freeing;
        const pct = ward.beds.length ? Math.round((100 * occupied) / ward.beds.length) : 0;
        return (
          <section key={ward.id} aria-labelledby={`ward-${ward.id}`} className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
            <header className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
              <h3 id={`ward-${ward.id}`} className="font-semibold">
                {ward.name}
                <span className="ml-2 text-xs font-normal text-slate-500">Floor {ward.floor ?? "—"}</span>
              </h3>
              <p className="text-xs text-slate-600">
                <span className={pct >= 95 ? "font-semibold text-red-700" : ""}>{pct}% occupied</span>
                {" · "}
                <span className="font-medium text-emerald-700">{ward.counts.free} free</span>
                {ward.counts.cleaning > 0 && <> · {ward.counts.cleaning} cleaning</>}
                {ward.counts.reserved > 0 && <> · {ward.counts.reserved} reserved</>}
              </p>
            </header>
            <ul className="grid grid-cols-[repeat(auto-fill,minmax(2.75rem,1fr))] gap-1.5">
              {ward.beds.map((bed) => {
                const meta = STATUS_META[bed.status];
                const fc = forecastByBed.get(bed.id);
                const short = bed.bed_number.split("-").pop();
                const hint = fc && fc.status !== "cleaning" && fc.probabilities["4h"] >= 0.5;
                return (
                  <li key={bed.id}>
                    <button
                      type="button"
                      onClick={() => onSelect(bed, ward)}
                      aria-label={`Bed ${bed.bed_number}, ${meta.label}${bed.discharge_ordered ? ", discharge ordered" : ""}`}
                      aria-pressed={selectedBedId === bed.id}
                      title={`${bed.bed_number} · ${meta.label}${bed.patient ? ` · ${bed.patient.name}` : ""}`}
                      className={`relative flex h-11 w-full flex-col items-center justify-center rounded-lg text-xs font-semibold transition hover:brightness-110 focus:outline-none focus-visible:ring-2 focus-visible:ring-teal focus-visible:ring-offset-1 ${meta.tile} ${selectedBedId === bed.id ? "ring-2 ring-ink ring-offset-1" : ""}`}
                    >
                      <span>{short}</span>
                      <span className="text-[9px] font-bold opacity-70">{meta.letter}</span>
                      {bed.discharge_ordered && bed.status === "occupied" && (
                        <span className="absolute -right-0.5 -top-0.5 h-2.5 w-2.5 rounded-full bg-violet-300 ring-2 ring-white" />
                      )}
                      {hint && (
                        <span className="absolute bottom-0.5 left-1/2 h-0.5 w-5 -translate-x-1/2 rounded bg-white/80" aria-hidden />
                      )}
                    </button>
                  </li>
                );
              })}
            </ul>
          </section>
        );
      })}
    </div>
  );
}
