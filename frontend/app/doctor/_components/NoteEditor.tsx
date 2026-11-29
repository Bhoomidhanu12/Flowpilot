"use client";

import type { Medicine, Note, NoteItem } from "../_lib/api";
import { SECTION_LABELS } from "../_lib/api";

interface Props {
  note: Note;
  readOnly: boolean;
  onChange: (note: Note) => void;
}

const FREQUENCIES = ["Once a day (OD)", "Twice a day (BD)", "Three times a day (TDS)", "Four times a day (QID)",
  "Once at night (HS)", "When needed (SOS)", "Sips through the day"];

const input = "w-full rounded-md border border-slate-300 px-2 py-1 text-sm focus:border-teal focus:outline-none focus:ring-2 focus:ring-teal/30 disabled:border-transparent disabled:bg-transparent disabled:px-0";

export function NoteEditor({ note, readOnly, onChange }: Props) {
  const setSection = (key: keyof Note, items: NoteItem[]) => onChange({ ...note, [key]: items });
  const setMed = (i: number, patch: Partial<Medicine>) =>
    onChange({ ...note, medicines: note.medicines.map((m, j) => (j === i ? { ...m, ...patch, needs_check: false } : m)) });

  return (
    <div className="space-y-4">
      {SECTION_LABELS.map(([key, label]) => {
        const items = (note[key] as NoteItem[]) ?? [];
        if (readOnly && !items.length) return null;
        return (
          <fieldset key={key} className="rounded-xl border border-slate-200 p-3">
            <legend className={`px-1 text-xs font-semibold uppercase tracking-wide ${key === "assessment" ? "text-rose-700" : "text-slate-500"}`}>
              {label}
            </legend>
            {items.length === 0 && <p className="text-sm text-slate-400">Not mentioned.</p>}
            <ul className="space-y-1.5">
              {items.map((item, i) => (
                <li key={i} className="flex items-start gap-2">
                  <textarea aria-label={`${label} ${i + 1}`} disabled={readOnly} rows={Math.max(1, Math.ceil(item.text.length / 90))}
                    value={item.text} title={`From transcript: “${item.evidence}”`}
                    onChange={(e) => setSection(key, items.map((x, j) => (j === i ? { ...x, text: e.target.value } : x)))}
                    className={`${input} ${readOnly ? "resize-none" : "resize-y"}`} />
                  {!readOnly && (
                    <button type="button" aria-label={`Remove ${label} ${i + 1}`} onClick={() => setSection(key, items.filter((_, j) => j !== i))}
                      className="mt-1 rounded px-1.5 text-slate-400 hover:bg-red-50 hover:text-red-700">✕</button>
                  )}
                </li>
              ))}
            </ul>
            {!readOnly && (
              <button type="button" onClick={() => setSection(key, [...items, { text: "", evidence: "added by doctor" }])}
                className="mt-1.5 text-xs font-medium text-teal hover:underline">+ Add</button>
            )}
          </fieldset>
        );
      })}

      <fieldset className="rounded-xl border border-slate-200 p-3">
        <legend className="px-1 text-xs font-semibold uppercase tracking-wide text-slate-500">Medicines</legend>
        {note.medicines.length === 0 && <p className="text-sm text-slate-400">No medicines mentioned.</p>}
        {note.medicines.length > 0 && (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[50rem] text-sm">
              <thead className="text-left text-xs text-slate-500">
                <tr>
                  {["Form", "Medicine", "Dose", "Frequency", "Duration", "Instructions", ""].map((h) => (
                    <th key={h} scope="col" className="px-1 py-1 font-medium">{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {note.medicines.map((m, i) => (
                  <tr key={i} className={m.needs_check && !readOnly ? "bg-amber-50" : undefined} title={`From transcript: “${m.evidence}”`}>
                    <td className="w-20 px-1 py-1"><input aria-label="Form" disabled={readOnly} className={input} value={m.form ?? ""} onChange={(e) => setMed(i, { form: e.target.value || null })} /></td>
                    <td className="px-1 py-1"><input aria-label="Medicine" disabled={readOnly} className={`${input} font-semibold`} value={m.name} onChange={(e) => setMed(i, { name: e.target.value })} /></td>
                    <td className="w-24 px-1 py-1"><input aria-label="Dose" disabled={readOnly} className={input} value={m.dose ?? ""} placeholder={readOnly ? "" : "dose"} onChange={(e) => setMed(i, { dose: e.target.value || null })} /></td>
                    <td className="w-56 px-1 py-1">
                      <input aria-label="Frequency" list="frequencies" disabled={readOnly} className={input} value={m.frequency ?? ""} placeholder={readOnly ? "" : "frequency"}
                        onChange={(e) => setMed(i, { frequency: e.target.value || null })} />
                    </td>
                    <td className="w-24 px-1 py-1"><input aria-label="Duration" disabled={readOnly} className={input} value={m.duration ?? ""} placeholder={readOnly ? "" : "duration"} onChange={(e) => setMed(i, { duration: e.target.value || null })} /></td>
                    <td className="px-1 py-1"><input aria-label="Instructions" disabled={readOnly} className={input} value={m.instructions ?? ""} onChange={(e) => setMed(i, { instructions: e.target.value || null })} /></td>
                    <td className="w-8 px-1 py-1 text-right">
                      {!readOnly && (
                        <button type="button" aria-label={`Remove ${m.name}`} className="rounded px-1.5 text-slate-400 hover:bg-red-50 hover:text-red-700"
                          onClick={() => onChange({ ...note, medicines: note.medicines.filter((_, j) => j !== i) })}>✕</button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            <datalist id="frequencies">{FREQUENCIES.map((f) => <option key={f} value={f} />)}</datalist>
            {!readOnly && note.medicines.some((m) => m.needs_check) && (
              <p className="mt-1 text-xs text-amber-800">Highlighted rows could not be fully verified against the transcript: check dose, frequency and duration.</p>
            )}
          </div>
        )}
        {!readOnly && (
          <button type="button" className="mt-1.5 text-xs font-medium text-teal hover:underline"
            onClick={() => onChange({ ...note, medicines: [...note.medicines, { name: "", form: "Tab", dose: null, frequency: null,
              duration: null, instructions: null, evidence: "added by doctor", needs_check: false }] })}>
            + Add medicine
          </button>
        )}
      </fieldset>

      {(note.referral || note.rest_days || !readOnly) && (
        <div className="grid gap-3 sm:grid-cols-2">
          <fieldset className="rounded-xl border border-slate-200 p-3">
            <legend className="px-1 text-xs font-semibold uppercase tracking-wide text-slate-500">Referral</legend>
            <input aria-label="Referred to" disabled={readOnly} className={input} placeholder="Not referred"
              value={note.referral?.to ?? ""} onChange={(e) => onChange({ ...note, referral: e.target.value
                ? { to: e.target.value, reason: note.referral?.reason ?? null, evidence: note.referral?.evidence ?? "added by doctor" } : null })} />
            {note.referral && (
              <input aria-label="Reason for referral" disabled={readOnly} className={`${input} mt-1`} placeholder="Reason"
                value={note.referral.reason ?? ""} onChange={(e) => onChange({ ...note, referral: { ...note.referral!, reason: e.target.value || null } })} />
            )}
          </fieldset>
          <fieldset className="rounded-xl border border-slate-200 p-3">
            <legend className="px-1 text-xs font-semibold uppercase tracking-wide text-slate-500">Rest advised (days)</legend>
            <input aria-label="Rest days" type="number" min={0} max={90} disabled={readOnly} className={input} placeholder="None"
              value={note.rest_days?.days ?? ""} onChange={(e) => onChange({ ...note, rest_days: e.target.value
                ? { days: Number(e.target.value), evidence: note.rest_days?.evidence ?? "added by doctor" } : null })} />
          </fieldset>
        </div>
      )}
    </div>
  );
}
