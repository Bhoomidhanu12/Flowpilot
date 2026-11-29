"use client";

import { useCallback, useEffect, useState } from "react";

import { ApiError, api, formatClock, request, tokenStore } from "../beds/_lib/api";
import { LoginCard } from "../beds/_components/LoginCard";
import type { CurrentUser } from "../beds/_lib/types";

interface Flag { severity: "high" | "medium" | "info"; kind: string; text: string }
interface Item {
  encounter_id: number; bed_number: string; patient: string; news2: number | null; news2_risk: string | null;
  flags: Flag[]; sbar: { situation: string; background: string; assessment: string; recommendation: string };
  outgoing_note: string; read: boolean;
}
interface Handover {
  id: number; ward: string; ward_id: number; status: "draft" | "confirmed" | "acknowledged";
  shift_from: string; shift_to: string; shift_end_at: string;
  outgoing: { id: number; name: string }; incoming: { id: number; name: string } | null;
  generated_at: string; confirmed_at: string | null; acknowledged_at: string | null;
  patients: number; patients_with_red_flags: number; items: Item[];
}
interface WardsResponse { wards: { id: number; name: string }[]; shift: { shift: string; next_shift: string; ends_at: string; minutes_left: number } }

const KEY = "flowpilot.nurse.ward";
const RISK_STYLE: Record<string, string> = {
  high: "bg-red-600 text-white", medium: "bg-orange-500 text-white", "low-medium": "bg-amber-400 text-amber-950", low: "bg-emerald-600 text-white",
};
const FLAG_STYLE = { high: "bg-red-50 text-red-800 border-red-200", medium: "bg-amber-50 text-amber-900 border-amber-200", info: "bg-sky-50 text-sky-800 border-sky-200" };

export default function NursePage() {
  const [token, setToken] = useState<string | null>(null);
  const [ready, setReady] = useState(false);
  useEffect(() => { setToken(tokenStore.get()); setReady(true); }, []);
  const logout = useCallback(() => { tokenStore.clear(); setToken(null); }, []);
  if (!ready) return null;
  if (!token) return <LoginCard title="Nurse handover" onToken={(t) => { tokenStore.set(t); setToken(t); }} />;
  return <NurseHandover onLogout={logout} />;
}

function NurseHandover({ onLogout }: { onLogout: () => void }) {
  const [user, setUser] = useState<CurrentUser | null>(null);
  const [wards, setWards] = useState<WardsResponse | null>(null);
  const [wardId, setWardId] = useState<number | null>(null);
  const [handover, setHandover] = useState<Handover | null>(null);
  const [read, setRead] = useState<Set<number>>(new Set());
  const [notes, setNotes] = useState<Record<number, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.me().then(setUser).catch(onLogout);
    request<WardsResponse>("/handover/wards").then((w) => {
      setWards(w);
      const saved = Number(window.localStorage.getItem(KEY));
      setWardId(w.wards.some((x) => x.id === saved) ? saved : w.wards[0]?.id ?? null);
    }).catch((e) => setError(e instanceof ApiError && e.status === 403 ? "Handover is for nurses." : "Could not load wards."));
  }, [onLogout]);

  const loadLatest = useCallback(() => {
    if (!wardId) return;
    request<Handover[]>(`/handover?ward_id=${wardId}`).then((list) => {
      const h = list[0] ?? null;
      setHandover(h);
      setNotes(Object.fromEntries((h?.items ?? []).map((i) => [i.encounter_id, i.outgoing_note])));
      setRead(new Set());
    }).catch(() => undefined);
  }, [wardId]);
  useEffect(loadLatest, [loadLatest]);

  async function run(fn: () => Promise<Handover>) {
    setBusy(true);
    setError(null);
    try {
      const h = await fn();
      setHandover(h);
      setNotes(Object.fromEntries(h.items.map((i) => [i.encounter_id, i.outgoing_note])));
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Something went wrong");
    } finally {
      setBusy(false);
    }
  }

  const json = (method: string, body: unknown): RequestInit => ({ method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const generate = () => run(() => request<Handover>("/handover", json("POST", { ward_id: wardId })));
  const confirm = () => run(async () => {
    await request<Handover>(`/handover/${handover!.id}`, json("PUT", { notes }));
    return request<Handover>(`/handover/${handover!.id}/confirm`, { method: "POST" });
  });
  const acknowledge = () => run(() => request<Handover>(`/handover/${handover!.id}/acknowledge`, json("POST", { read_encounter_ids: Array.from(read) })));

  const isOutgoing = handover && user && handover.outgoing.id === user.id;
  const canAck = handover?.status === "confirmed" && user && !isOutgoing;
  const redFlagIds = (handover?.items ?? []).filter((i) => i.flags.some((f) => f.severity === "high")).map((i) => i.encounter_id);
  const redReviewed = redFlagIds.filter((id) => read.has(id)).length;

  return (
    <main className="mx-auto min-h-[100dvh] max-w-md bg-canvas pb-28">
      <header className="sticky top-0 z-10 border-b border-slate-200 bg-white px-4 py-3">
        <div className="flex items-center justify-between">
          <div>
            <h1 className="font-bold leading-tight">Shift handover</h1>
            <p className="text-xs text-slate-500">{user?.full_name ?? ""}</p>
          </div>
          <button type="button" onClick={onLogout} className="rounded-lg border border-slate-200 px-2.5 py-1 text-xs">Sign out</button>
        </div>
        <div className="mt-2 flex items-center gap-2">
          <select aria-label="Ward" value={wardId ?? ""} onChange={(e) => { setWardId(Number(e.target.value)); window.localStorage.setItem(KEY, e.target.value); }}
            className="min-w-0 flex-1 rounded-lg border border-slate-300 px-2 py-1.5 text-sm">
            {wards?.wards.map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}
          </select>
          <button type="button" disabled={busy || !wardId} onClick={generate}
            className="rounded-lg bg-teal px-3 py-1.5 text-sm font-semibold text-white disabled:opacity-50">{busy ? "…" : handover?.status === "draft" && isOutgoing ? "Refresh" : "Generate"}</button>
        </div>
        {wards && (
          <p className="mt-1 text-[11px] text-slate-500">
            {wards.shift.shift} shift ends {formatClock(wards.shift.ends_at)} ({wards.shift.minutes_left} min) → {wards.shift.next_shift}
          </p>
        )}
      </header>

      <div className="space-y-3 px-3 py-3">
        {error && <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-800">{error}</p>}
        {!handover && <p className="p-6 text-center text-sm text-slate-500">No handover yet for this ward. The outgoing nurse taps Generate near shift end.</p>}
        {handover && (
          <section className="rounded-xl bg-white p-3 text-sm shadow-sm">
            <p><b>{handover.ward}</b> · {handover.shift_from} → {handover.shift_to}</p>
            <p className="text-xs text-slate-500">
              {handover.patients} patients · <b className="text-red-700">{handover.patients_with_red_flags} with red flags</b> · generated {formatClock(handover.generated_at)}
            </p>
            <p className="mt-1 text-xs">
              <StatusPill status={handover.status} /> Outgoing: {handover.outgoing.name}
              {handover.confirmed_at && ` (confirmed ${formatClock(handover.confirmed_at)})`}
              {handover.incoming && ` · Incoming: ${handover.incoming.name} (acknowledged ${formatClock(handover.acknowledged_at)})`}
            </p>
          </section>
        )}
        {handover?.items.map((item) => (
          <PatientCard key={item.encounter_id} item={item}
            editable={handover.status === "draft" && !!isOutgoing}
            note={notes[item.encounter_id] ?? ""} onNote={(v) => setNotes((n) => ({ ...n, [item.encounter_id]: v }))}
            reviewable={!!canAck} reviewed={read.has(item.encounter_id) || item.read}
            onReviewed={(v) => setRead((s) => { const n = new Set(s); if (v) n.add(item.encounter_id); else n.delete(item.encounter_id); return n; })} />
        ))}
        <p className="px-2 text-[11px] text-slate-500">NEWS2 and flags are decision support from the record; follow ward protocol and escalate clinically.</p>
      </div>

      {handover && (handover.status === "draft" && isOutgoing || canAck) && (
        <div className="fixed inset-x-0 bottom-0 z-10 mx-auto max-w-md border-t border-slate-200 bg-white p-3">
          {handover.status === "draft" && isOutgoing && (
            <button type="button" disabled={busy} onClick={confirm} className="w-full rounded-xl bg-ink py-3 text-sm font-semibold text-white">
              Confirm handover ({handover.patients} patients)
            </button>
          )}
          {canAck && (
            <>
              <p className="mb-1 text-center text-xs text-slate-600">Red-flag patients reviewed: {redReviewed}/{redFlagIds.length}</p>
              <button type="button" disabled={busy || redReviewed < redFlagIds.length} onClick={acknowledge}
                className="w-full rounded-xl bg-emerald-600 py-3 text-sm font-semibold text-white disabled:opacity-50">
                Acknowledge and take over
              </button>
            </>
          )}
        </div>
      )}
    </main>
  );
}

function StatusPill({ status }: { status: Handover["status"] }) {
  const s = { draft: "bg-slate-100 text-slate-700", confirmed: "bg-sky-100 text-sky-800", acknowledged: "bg-emerald-100 text-emerald-800" }[status];
  return <span className={`mr-1 rounded-full px-2 py-0.5 font-semibold ${s}`}>{status}</span>;
}

function PatientCard({ item, editable, note, onNote, reviewable, reviewed, onReviewed }: {
  item: Item; editable: boolean; note: string; onNote: (v: string) => void;
  reviewable: boolean; reviewed: boolean; onReviewed: (v: boolean) => void;
}) {
  const red = item.flags.some((f) => f.severity === "high");
  return (
    <article className={`rounded-xl bg-white p-3 shadow-sm ${red ? "border-l-4 border-red-500" : ""}`}>
      <div className="flex items-start justify-between gap-2">
        <p className="min-w-0"><b>{item.bed_number}</b> · <span className="text-sm">{item.patient}</span></p>
        {item.news2 !== null && (
          <span className={`shrink-0 rounded-md px-2 py-0.5 text-xs font-bold ${RISK_STYLE[item.news2_risk ?? "low"]}`} title={`${item.news2_risk} risk`}>
            NEWS2 {item.news2}
          </span>
        )}
      </div>
      {item.flags.length > 0 && (
        <ul className="mt-2 space-y-1">
          {item.flags.map((f, i) => <li key={i} className={`rounded-md border px-2 py-1 text-xs ${FLAG_STYLE[f.severity]}`}>{f.severity === "high" ? "⚠ " : ""}{f.text}</li>)}
        </ul>
      )}
      <details className="mt-2 text-sm" open={red}>
        <summary className="cursor-pointer text-xs font-semibold uppercase tracking-wide text-slate-500">SBAR</summary>
        <dl className="mt-1 space-y-1.5">
          {(["situation", "background", "assessment", "recommendation"] as const).map((k) => (
            <div key={k}>
              <dt className="text-[11px] font-bold uppercase text-teal">{k[0].toUpperCase()} · {k}</dt>
              <dd className="leading-snug">{item.sbar[k]}</dd>
            </div>
          ))}
        </dl>
      </details>
      {editable ? (
        <textarea aria-label={`Note for ${item.bed_number}`} value={note} onChange={(e) => onNote(e.target.value)} rows={2}
          placeholder="Add anything the next nurse should know" className="mt-2 w-full rounded-lg border border-slate-300 p-2 text-sm" />
      ) : item.outgoing_note ? <p className="mt-2 rounded-lg bg-slate-50 p-2 text-sm">📝 {item.outgoing_note}</p> : null}
      {reviewable && (
        <label className="mt-2 flex items-center gap-2 text-sm font-medium">
          <input type="checkbox" className="h-4 w-4" checked={reviewed} onChange={(e) => onReviewed(e.target.checked)} /> Reviewed
        </label>
      )}
    </article>
  );
}
