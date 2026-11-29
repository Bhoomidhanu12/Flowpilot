"use client";

import type { DocumentKind } from "../_lib/api";
import { DOC_LABELS, placeholderCount } from "../_lib/api";

interface Props {
  docs: Partial<Record<DocumentKind, string>>;
  included: Set<DocumentKind>;
  readOnly: boolean;
  busyKind: DocumentKind | null;
  registrationNo: string;
  onRegistrationNo: (v: string) => void;
  onDraft: (kind: DocumentKind) => void;
  onChange: (kind: DocumentKind, text: string) => void;
  onToggle: (kind: DocumentKind, include: boolean) => void;
}

const KINDS = Object.keys(DOC_LABELS) as DocumentKind[];

export function DocumentsPanel({ docs, included, readOnly, busyKind, registrationNo, onRegistrationNo, onDraft, onChange, onToggle }: Props) {
  return (
    <section aria-labelledby="docs-title" className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h2 id="docs-title" className="font-semibold">Documents</h2>
          <p className="text-xs text-slate-500">Filled from the note above. Anything not in the note appears as [blanks] to fill before signing.</p>
        </div>
        {!readOnly && (
          <label className="text-xs text-slate-600">
            Registration no.
            <input value={registrationNo} onChange={(e) => onRegistrationNo(e.target.value)} placeholder="e.g. MP-12345"
              className="ml-2 w-32 rounded-md border border-slate-300 px-2 py-1 text-sm" />
          </label>
        )}
      </div>
      {!readOnly && (
        <div className="mt-3 flex flex-wrap gap-2">
          {KINDS.map((kind) => (
            <button key={kind} type="button" disabled={busyKind !== null} onClick={() => onDraft(kind)}
              className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm font-medium hover:border-teal hover:bg-teal/5 disabled:opacity-50">
              {busyKind === kind ? "Drafting…" : `${docs[kind] ? "Redraft" : "Draft"} ${DOC_LABELS[kind].toLowerCase()}`}
            </button>
          ))}
        </div>
      )}
      <div className="mt-3 space-y-3">
        {KINDS.filter((k) => docs[k] !== undefined).map((kind) => {
          const text = docs[kind] ?? "";
          const blanks = placeholderCount(text);
          const on = included.has(kind);
          return (
            <div key={kind} className={`rounded-xl border p-3 ${on ? "border-slate-200" : "border-dashed border-slate-300 opacity-70"}`}>
              <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-sm font-semibold">{DOC_LABELS[kind]}</h3>
                <div className="flex items-center gap-3 text-xs">
                  {blanks > 0 && on && <span className="font-semibold text-amber-800">{blanks} blank{blanks > 1 ? "s" : ""} to fill</span>}
                  {!readOnly && (
                    <label className="flex items-center gap-1">
                      <input type="checkbox" checked={on} onChange={(e) => onToggle(kind, e.target.checked)} />
                      Include when signing
                    </label>
                  )}
                </div>
              </div>
              <textarea aria-label={DOC_LABELS[kind]} value={text} readOnly={readOnly} onChange={(e) => onChange(kind, e.target.value)}
                rows={Math.min(24, text.split("\n").length + 1)}
                className="w-full rounded-lg border border-slate-200 bg-slate-50 p-2 font-mono text-xs leading-relaxed focus:border-teal focus:outline-none focus:ring-2 focus:ring-teal/30" />
            </div>
          );
        })}
      </div>
    </section>
  );
}
