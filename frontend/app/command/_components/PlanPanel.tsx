"use client";

import { useEffect, useMemo, useState } from "react";

import { ApiError, formatDateTime, formatMinutes } from "../../beds/_lib/api";
import { TRIAGE_META } from "../../beds/_components/status";
import type { Explanation, Lang, Plan, PlanOption } from "../_lib/api";
import { planApi } from "../_lib/api";

const T = {
  en: {
    plan: "Plan", whatIf: "What-if scenario", recommended: "Recommended", avgWait: "Average expected wait",
    hpWait: "High-priority wait (T1–2)", placed: "Patients placed", nurseLoad: "Highest nurse load",
    staff: "Extra staff / moves", actions: "Actions in this option", noActions: "No extra actions: assign the beds that are free or freeing.",
    situation: "Situation", recommendation: "Recommendation", tradeoffs: "Trade-offs", risks: "Risks and re-check",
    onApproval: "Actions that run on approval",
    assignments: "Bed assignments", waiting: "Still waiting", approve: "Approve", edit: "Edit", reject: "Reject",
    save: "Save edits", cancel: "Cancel", note: "Note (optional)", reason: "Reason (optional)",
    leave: "Leave waiting", needsRole: "Needs approval by", aiExpl: "AI explanation", tmplExpl: "Standard explanation",
    within1h: "within 1 h", unplaced: "unplaced", vsA: "vs A", over: "over the nurse ratio", decided: "Decision",
    executed: "Approved and carried out", rejected: "Rejected", tasks: "Tasks created", notifications: "Notifications sent",
    skipped: "Skipped", advisory: "Advisory only: a simulation controls bed status, so beds were not reserved.",
    hypothetical: "hypothetical", overflow: "overflow", isolation: "isolation", min: "min",
    triage: "Triage", patient: "Patient", bed: "Bed", wait: "Wait", needs: "needs", waited: "waited",
    freeNow: "free now", cleaning: "being cleaned", discharge: "discharge", patients: "patients",
    perDoctor: "pts/doctor", numbersNote: "Numbers come from the optimiser; the text never changes them.",
  },
  hi: {
    plan: "योजना", whatIf: "क्या-अगर स्थिति", recommended: "सुझाया गया", avgWait: "औसत अनुमानित इंतज़ार",
    hpWait: "उच्च प्राथमिकता इंतज़ार (T1–2)", placed: "बेड मिले", nurseLoad: "सबसे ज़्यादा नर्स भार",
    staff: "अतिरिक्त स्टाफ़ / बदलाव", actions: "इस विकल्प के कदम", noActions: "कोई अतिरिक्त कदम नहीं: खाली या खाली होने वाले बेड आवंटित करें।",
    situation: "स्थिति", recommendation: "सुझाव", tradeoffs: "तुलना", risks: "जोखिम और दोबारा जाँच",
    onApproval: "मंज़ूरी पर होने वाले काम",
    assignments: "बेड आवंटन", waiting: "अभी भी इंतज़ार में", approve: "मंज़ूर करें", edit: "संपादित करें", reject: "अस्वीकार करें",
    save: "बदलाव सहेजें", cancel: "रद्द करें", note: "टिप्पणी (वैकल्पिक)", reason: "कारण (वैकल्पिक)",
    leave: "इंतज़ार में रखें", needsRole: "मंज़ूरी चाहिए", aiExpl: "AI व्याख्या", tmplExpl: "मानक व्याख्या",
    within1h: "1 घंटे में", unplaced: "बिना बेड", vsA: "A की तुलना में", over: "नर्स अनुपात से ऊपर", decided: "फ़ैसला",
    executed: "मंज़ूर और लागू", rejected: "अस्वीकृत", tasks: "बनाए गए काम", notifications: "भेजी गई सूचनाएँ",
    skipped: "छोड़े गए", advisory: "केवल सलाह: सिमुलेशन बेड स्थिति नियंत्रित करता है, इसलिए बेड आरक्षित नहीं किए गए।",
    hypothetical: "काल्पनिक", overflow: "ओवरफ़्लो", isolation: "आइसोलेशन", min: "मिनट",
    triage: "ट्रायेज", patient: "मरीज़", bed: "बेड", wait: "इंतज़ार", needs: "चाहिए", waited: "इंतज़ार किया",
    freeNow: "अभी खाली", cleaning: "सफ़ाई जारी", discharge: "डिस्चार्ज", patients: "मरीज़",
    perDoctor: "मरीज़/डॉक्टर", numbersNote: "आँकड़े ऑप्टिमाइज़र से हैं; व्याख्या इन्हें कभी नहीं बदलती।",
  },
};

const ROLE_LABEL: Record<string, string> = {
  bed_manager: "bed manager", medical_superintendent: "medical superintendent", admin: "admin",
};

interface Props {
  plan: Plan;
  lang: Lang;
  userRole: string | null;
  onUpdate: (plan: Plan) => void;
}

export function PlanPanel({ plan, lang, userRole, onUpdate }: Props) {
  const t = T[lang];
  const [selected, setSelected] = useState(plan.approved_option ?? plan.recommended_option);
  const [explanations, setExplanations] = useState(plan.explanations);
  const [loadingExpl, setLoadingExpl] = useState(false);
  const [mode, setMode] = useState<"view" | "edit" | "approve" | "reject">("view");
  const [text, setText] = useState("");
  const [edits, setEdits] = useState<Record<string, string | null>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setSelected(plan.approved_option ?? plan.recommended_option);
    setExplanations(plan.explanations);
    setMode("view");
    setError(null);
  }, [plan]);

  const option = plan.options.find((o) => o.id === selected) ?? plan.options[0];
  const base = plan.options[0];
  const explanation = explanations[option.id]?.[lang];

  useEffect(() => {
    if (explanation) return;
    let cancelled = false;
    setLoadingExpl(true);
    planApi.explanation(plan.id, option.id, lang)
      .then((e) => { if (!cancelled) setExplanations((prev) => ({ ...prev, [option.id]: { ...prev[option.id], [lang]: e } })); })
      .catch(() => undefined)
      .finally(() => { if (!cancelled) setLoadingExpl(false); });
    return () => { cancelled = true; };
  }, [plan.id, option.id, lang, explanation]);

  function startEdit() {
    const initial: Record<string, string | null> = {};
    option.assignments.forEach((a) => { initial[a.patient_key] = a.slot_key; });
    option.unassigned.forEach((u) => { initial[u.patient_key] = null; });
    setEdits(initial);
    setMode("edit");
    setError(null);
  }

  async function act(kind: "edit" | "approve" | "reject") {
    setBusy(true);
    setError(null);
    try {
      const updated = kind === "edit"
        ? await planApi.edit(plan.id, option.id, Object.entries(edits).map(([patient_key, slot_key]) => ({ patient_key, slot_key })))
        : kind === "approve" ? await planApi.approve(plan.id, option.id, text) : await planApi.reject(plan.id, text);
      setText("");
      onUpdate(updated);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Request failed");
    } finally {
      setBusy(false);
    }
  }

  const canApprove = !!userRole && option.requires_role.includes(userRole);
  const decided = plan.status !== "proposed";

  return (
    <section aria-labelledby="plan-title" className="rounded-2xl border border-slate-200 bg-white shadow-sm">
      <header className="border-b border-slate-100 p-4">
        <div className="flex flex-wrap items-center gap-2">
          <h2 id="plan-title" className="text-lg font-bold">{t.plan} #{plan.id}</h2>
          <StatusBadge status={plan.status} lang={lang} />
          {Object.keys(plan.scenario).length > 0 && (
            <span className="rounded-full bg-amber-50 px-2.5 py-0.5 text-xs font-semibold text-amber-800">{t.whatIf}</span>
          )}
          {plan.edited && <span className="rounded-full bg-slate-100 px-2.5 py-0.5 text-xs">edited</span>}
          <span className="ml-auto text-xs text-slate-500">{formatDateTime(plan.as_of)}</span>
        </div>
        {plan.situation.notes.length > 0 && (
          <ul className="mt-2 space-y-0.5 text-xs text-amber-900">
            {plan.situation.notes.map((n, i) => <li key={i}>• {n[lang] ?? n.en}</li>)}
          </ul>
        )}
        <div role="tablist" aria-label="Plan options" className="mt-3 grid gap-2 sm:grid-cols-3">
          {plan.options.map((o) => (
            <button key={o.id} role="tab" type="button" aria-selected={o.id === option.id}
              onClick={() => { setSelected(o.id); setMode("view"); }}
              className={`rounded-xl border p-2.5 text-left text-sm transition ${o.id === option.id
                ? "border-teal bg-teal/5 ring-1 ring-teal" : "border-slate-200 hover:border-slate-300"}`}>
              <span className="flex items-center justify-between gap-1">
                <span className="font-bold">{o.id}</span>
                {o.id === plan.recommended_option && (
                  <span className="rounded-full bg-teal px-2 py-0.5 text-[10px] font-semibold text-white">★ {t.recommended}</span>
                )}
                {o.id === plan.approved_option && <span className="text-[10px] font-semibold text-emerald-700">✓</span>}
              </span>
              <span className="mt-0.5 block text-xs leading-snug text-slate-700">{lang === "hi" ? o.title_hi : o.title}</span>
              <span className="mt-1 block text-xs tabular-nums text-slate-500">
                {formatMinutes(o.scores.expected_wait_minutes)} · T1–2 {formatMinutes(o.scores.high_priority_wait_minutes)}
              </span>
            </button>
          ))}
        </div>
      </header>

      <div className="space-y-5 p-4">
        <ScoreGrid option={option} base={base} t={t} />

        <div>
          <h3 className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-slate-500">{t.actions}</h3>
          {option.levers.length === 0 ? <p className="text-sm text-slate-600">{t.noActions}</p> : (
            <ul className="space-y-1 text-sm">
              {option.levers.map((l, i) => (
                <li key={i}><b>{lang === "hi" ? l.title_hi : l.title}.</b> {lang === "hi" ? l.description_hi : l.description}</li>
              ))}
            </ul>
          )}
        </div>

        <ExplanationBlock explanation={explanation} loading={loadingExpl} t={t} />

        <AssignmentTable option={option} t={t} lang={lang} mode={mode} edits={edits} setEdits={setEdits} />

        {error && <p role="alert" className="rounded-lg bg-red-50 p-2 text-sm text-red-800">{error}</p>}

        {decided ? (
          <Decision plan={plan} t={t} />
        ) : (
          <div className="rounded-xl border border-slate-200 bg-slate-50 p-3">
            {mode === "view" && (
              <div className="flex flex-wrap items-center gap-2">
                <button type="button" disabled={!canApprove} onClick={() => setMode("approve")}
                  className="rounded-lg bg-emerald-600 px-4 py-2 text-sm font-semibold text-white disabled:cursor-not-allowed disabled:opacity-50">
                  {t.approve} {option.id}
                </button>
                <button type="button" onClick={startEdit} className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-medium">{t.edit}</button>
                <button type="button" onClick={() => setMode("reject")} className="rounded-lg border border-red-200 bg-white px-4 py-2 text-sm font-medium text-red-700">{t.reject}</button>
                {!canApprove && (
                  <span className="text-xs text-slate-600">
                    {t.needsRole}: {option.requires_role.map((r) => ROLE_LABEL[r] ?? r).join(", ")}
                  </span>
                )}
              </div>
            )}
            {(mode === "approve" || mode === "reject") && (
              <div className="space-y-2">
                <label className="block text-xs font-medium text-slate-600" htmlFor="decision-text">
                  {mode === "approve" ? t.note : t.reason}
                </label>
                <input id="decision-text" value={text} onChange={(e) => setText(e.target.value)}
                  className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm" />
                <div className="flex gap-2">
                  <button type="button" disabled={busy} onClick={() => act(mode)}
                    className={`rounded-lg px-4 py-2 text-sm font-semibold text-white disabled:opacity-50 ${mode === "approve" ? "bg-emerald-600" : "bg-red-600"}`}>
                    {busy ? "…" : mode === "approve" ? `${t.approve} ${option.id}` : t.reject}
                  </button>
                  <button type="button" onClick={() => setMode("view")} className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm">{t.cancel}</button>
                </div>
              </div>
            )}
            {mode === "edit" && (
              <div className="flex gap-2">
                <button type="button" disabled={busy} onClick={() => act("edit")}
                  className="rounded-lg bg-teal px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">{busy ? "…" : t.save}</button>
                <button type="button" onClick={() => setMode("view")} className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm">{t.cancel}</button>
              </div>
            )}
          </div>
        )}
      </div>
    </section>
  );
}

function StatusBadge({ status, lang }: { status: Plan["status"]; lang: Lang }) {
  const label = { proposed: ["Awaiting decision", "फ़ैसला बाकी"], approved: ["Approved", "मंज़ूर"],
    executed: ["Approved & carried out", "मंज़ूर और लागू"], rejected: ["Rejected", "अस्वीकृत"] }[status][lang === "hi" ? 1 : 0];
  const cls = { proposed: "bg-sky-50 text-sky-800", approved: "bg-emerald-50 text-emerald-800",
    executed: "bg-emerald-50 text-emerald-800", rejected: "bg-red-50 text-red-700" }[status];
  return <span className={`rounded-full px-2.5 py-0.5 text-xs font-semibold ${cls}`}>{label}</span>;
}

function ScoreGrid({ option, base, t }: { option: PlanOption; base: PlanOption; t: (typeof T)["en"] }) {
  const s = option.scores;
  const delta = (a: number, b: number) => {
    const d = a - b;
    if (option.id === base.id || d === 0) return null;
    return <span className={d < 0 ? "text-emerald-700" : "text-red-700"}>{d < 0 ? "−" : "+"}{formatMinutes(Math.abs(d))} {t.vsA}</span>;
  };
  const cards = [
    { label: t.avgWait, value: formatMinutes(s.expected_wait_minutes), sub: delta(s.expected_wait_minutes, base.scores.expected_wait_minutes) },
    { label: t.hpWait, value: formatMinutes(s.high_priority_wait_minutes), sub: delta(s.high_priority_wait_minutes, base.scores.high_priority_wait_minutes)
      ?? <span>{s.high_priority_patients} {t.patients}</span> },
    { label: t.placed, value: `${s.placed}`, sub: <span>{s.placed_within_1h} {t.within1h} · {s.unplaced} {t.unplaced}</span> },
    { label: t.nurseLoad, value: s.max_ward_load_pct != null ? `${s.max_ward_load_pct}%` : "—",
      sub: s.wards_over_nurse_ratio ? <span className="text-red-700">{s.wards_over_nurse_ratio} {t.over}</span> : null },
    { label: t.staff, value: `${s.extra_staff_called} / ${s.nurse_moves}`,
      sub: s.ed_patients_per_doctor != null ? <span>ED: {s.ed_patients_per_doctor} {t.perDoctor}</span> : null },
  ];
  return (
    <dl className="grid grid-cols-2 gap-2 md:grid-cols-5">
      {cards.map((c) => (
        <div key={c.label} className="rounded-xl bg-slate-50 p-3">
          <dt className="text-[11px] font-medium leading-tight text-slate-500">{c.label}</dt>
          <dd className="mt-1 text-xl font-bold tabular-nums">{c.value}</dd>
          <dd className="text-[11px] text-slate-500">{c.sub}</dd>
        </div>
      ))}
    </dl>
  );
}

function ExplanationBlock({ explanation, loading, t }: { explanation?: Explanation; loading: boolean; t: (typeof T)["en"] }) {
  if (!explanation) return <p className="text-sm text-slate-500">{loading ? "…" : ""}</p>;
  const sections: [keyof Explanation, string][] = [
    ["situation", t.situation], ["recommendation", t.recommendation], ["tradeoffs", t.tradeoffs], ["risks", t.risks],
    ["actions", t.onApproval],
  ];
  return (
    <div className="rounded-xl border border-slate-200 p-3">
      <p className="mb-2 flex items-center gap-2 text-[11px] text-slate-500">
        <span className={`rounded-full px-2 py-0.5 font-medium ${explanation.source === "template" ? "bg-slate-100" : "bg-indigo-50 text-indigo-800"}`}>
          {explanation.source === "template" ? t.tmplExpl : t.aiExpl}
        </span>
        <span>{t.numbersNote}</span>
      </p>
      <dl className="grid gap-3 md:grid-cols-2">
        {sections.map(([key, label]) => (
          <div key={key}>
            <dt className="text-xs font-semibold uppercase tracking-wide text-slate-500">{label}</dt>
            <dd className="mt-0.5 text-sm leading-relaxed">{(explanation[key] as string | undefined) ?? "—"}</dd>
          </div>
        ))}
      </dl>
      {explanation.llm_note && <p className="mt-2 text-[11px] text-amber-800">{explanation.llm_note}</p>}
    </div>
  );
}

function TriageChip({ level }: { level: number | null }) {
  if (!level) return <span className="text-xs text-slate-400">OPD</span>;
  return <span className={`inline-flex min-w-[2rem] justify-center rounded px-1 text-xs font-bold ${TRIAGE_META[level].chip}`}>T{level}</span>;
}

function AssignmentTable({ option, t, lang, mode, edits, setEdits }: {
  option: PlanOption; t: (typeof T)["en"]; lang: Lang; mode: string;
  edits: Record<string, string | null>; setEdits: (e: Record<string, string | null>) => void;
}) {
  const editing = mode === "edit";
  const slots = option.candidate_slots;
  const used = useMemo(() => new Set(Object.values(edits).filter(Boolean)), [edits]);
  const rows = editing
    ? [...option.assignments.map((a) => ({ key: a.patient_key, a, u: undefined })),
       ...option.unassigned.map((u) => ({ key: u.patient_key, a: undefined, u }))]
    : option.assignments.map((a) => ({ key: a.patient_key, a, u: undefined }));

  return (
    <div className="space-y-3">
      <div>
        <h3 className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-slate-500">{t.assignments} ({option.assignments.length})</h3>
        <div className="max-h-80 overflow-auto rounded-xl border border-slate-200">
          <table className="w-full text-sm">
            <thead className="sticky top-0 bg-slate-50 text-left text-xs text-slate-500">
              <tr>
                <th scope="col" className="px-3 py-2 font-medium">{t.triage}</th>
                <th scope="col" className="px-2 py-2 font-medium">{t.patient}</th>
                <th scope="col" className="px-2 py-2 font-medium">{t.bed}</th>
                <th scope="col" className="px-3 py-2 text-right font-medium">{t.wait}</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {rows.map(({ key, a, u }) => {
                const p = a ?? u!;
                return (
                  <tr key={key}>
                    <td className="px-3 py-1.5"><TriageChip level={p.triage} /></td>
                    <td className="px-2 py-1.5">
                      <span className="font-medium">{p.patient}</span>
                      <span className="block text-xs text-slate-500">
                        {t.needs} {p.requested_ward} · {t.waited} {formatMinutes(p.waited_minutes)}
                        {p.isolation && <> · <b className="text-rose-700">{t.isolation}</b></>}
                        {p.hypothetical && <> · <i>{t.hypothetical}</i></>}
                      </span>
                    </td>
                    <td className="px-2 py-1.5">
                      {editing ? (
                        <select aria-label={`Bed for ${p.patient}`} value={edits[key] ?? ""}
                          onChange={(e) => setEdits({ ...edits, [key]: e.target.value || null })}
                          className="w-full max-w-[16rem] rounded border border-slate-300 px-1 py-1 text-xs">
                          <option value="">{t.leave}</option>
                          {slots.filter((s) => !used.has(s.slot_key) || edits[key] === s.slot_key).map((s) => (
                            <option key={s.slot_key} value={s.slot_key}>
                              {s.bed_number} · {s.ward} · {s.kind}{s.ready_in_minutes ? ` ${formatMinutes(s.ready_in_minutes)}` : ""}{s.isolation ? " · iso" : ""}
                            </option>
                          ))}
                        </select>
                      ) : a ? (
                        <>
                          <span className="font-semibold">{a.bed_number}</span>
                          <span className="block text-xs text-slate-500">
                            {a.ward} · {a.slot_kind === "free" ? t.freeNow : a.slot_kind === "cleaning" ? t.cleaning
                              : `${t.discharge}, ~${formatMinutes(a.bed_ready_in_minutes)} (${Math.round(a.bed_probability * 100)}%)`}
                            {a.overflow && <> · <b className="text-amber-700">{t.overflow}</b></>}
                          </span>
                        </>
                      ) : <span className="text-xs text-slate-400">—</span>}
                    </td>
                    <td className="px-3 py-1.5 text-right tabular-nums">{a && !editing ? formatMinutes(a.expected_wait_minutes) : ""}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>
      {!editing && option.unassigned.length > 0 && (
        <div>
          <h3 className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-slate-500">{t.waiting} ({option.unassigned.length})</h3>
          <ul className="space-y-1 text-sm">
            {option.unassigned.map((u) => (
              <li key={u.patient_key} className="flex items-start gap-2">
                <TriageChip level={u.triage} />
                <span><b>{u.patient}</b> <span className="text-slate-500">({u.requested_ward}): {lang === "hi" ? u.reason_hi : u.reason}</span></span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

function Decision({ plan, t }: { plan: Plan; t: (typeof T)["en"] }) {
  const ex = plan.execution;
  return (
    <div className={`rounded-xl p-3 text-sm ${plan.status === "rejected" ? "bg-red-50" : "bg-emerald-50"}`}>
      <p className="font-semibold">
        {t.decided}: {plan.status === "rejected" ? t.rejected : `${t.executed} (option ${plan.approved_option})`}
        {plan.decision_note && <span className="font-normal"> · “{plan.decision_note}”</span>}
      </p>
      {ex && (
        <div className="mt-2 space-y-2">
          {ex.mode === "advisory" && <p className="text-amber-800">{t.advisory}</p>}
          <details open>
            <summary className="cursor-pointer font-medium">{t.tasks}: {ex.tasks.length}</summary>
            <ul className="mt-1 max-h-40 list-disc overflow-y-auto pl-5 text-xs">
              {ex.tasks.map((task) => <li key={task.id}><b>{task.type}</b>: {task.description}</li>)}
            </ul>
          </details>
          <details>
            <summary className="cursor-pointer font-medium">{t.notifications}: {ex.notifications.length}</summary>
            <ul className="mt-1 list-disc pl-5 text-xs">
              {ex.notifications.map((n) => <li key={n.id}>{n.role.replace("_", " ")}: {n.title}</li>)}
            </ul>
          </details>
          {ex.skipped.length > 0 && (
            <details>
              <summary className="cursor-pointer font-medium">{t.skipped}: {ex.skipped.length}</summary>
              <ul className="mt-1 list-disc pl-5 text-xs">
                {ex.skipped.map((s, i) => <li key={i}>{s.patient}: {s.reason}</li>)}
              </ul>
            </details>
          )}
        </div>
      )}
    </div>
  );
}
