"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { ApiError, api, formatMinutes, tokenStore } from "../beds/_lib/api";
import type { CurrentUser } from "../beds/_lib/types";
import { LoginCard } from "../beds/_components/LoginCard";
import { DocumentsPanel } from "./_components/DocumentsPanel";
import { NoteEditor } from "./_components/NoteEditor";
import { OpdQueuePanel, RegistrationCard } from "./_components/OpdQueuePanel";
import {
  type DocumentKind, type EncounterInfo, type Note, type Sample, type ScribeConfig, type ScribeSession,
  type ScribeStats, placeholderCount, scribeApi,
} from "./_lib/api";
import { useRecorder } from "./_lib/useRecorder";

const REG_KEY = "flowpilot.registration_no";
const SOURCE_LABEL: Record<string, string> = {
  whisper_groq: "Whisper (Groq)", faster_whisper: "Whisper (on this server)", typed: "Typed by doctor",
  sample_reference: "Sample reference transcript", llm: "AI model", llm_recording: "AI model (recorded)",
  rules: "Built-in rules",
};

export default function DoctorPage() {
  const [token, setToken] = useState<string | null>(null);
  const [ready, setReady] = useState(false);
  useEffect(() => { setToken(tokenStore.get()); setReady(true); }, []);
  const logout = useCallback(() => { tokenStore.clear(); setToken(null); }, []);
  if (!ready) return null;
  if (!token) return <LoginCard title="AI scribe" onToken={(t) => { tokenStore.set(t); setToken(t); }} />;
  return <Scribe onLogout={logout} />;
}

function Scribe({ onLogout }: { onLogout: () => void }) {
  const [user, setUser] = useState<CurrentUser | null>(null);
  const [config, setConfig] = useState<ScribeConfig | null>(null);
  const [stats, setStats] = useState<ScribeStats | null>(null);
  const [session, setSession] = useState<ScribeSession | null>(null);
  const [encounter, setEncounter] = useState<EncounterInfo | null>(null);
  const [consent, setConsent] = useState(false);
  const [languageHint, setLanguageHint] = useState("auto");
  const [transcript, setTranscript] = useState("");
  const [note, setNote] = useState<Note | null>(null);
  const [docs, setDocs] = useState<Partial<Record<DocumentKind, string>>>({});
  const [included, setIncluded] = useState<Set<DocumentKind>>(new Set());
  const [registrationNo, setRegistrationNo] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [sttNotice, setSttNotice] = useState<string | null>(null);
  const recorder = useRecorder();
  const dirty = useRef(false);

  useEffect(() => {
    api.me().then(setUser).catch(onLogout);
    scribeApi.config().then(setConfig).catch((e) => setError(e instanceof ApiError && e.status === 403
      ? "The AI scribe is available to doctors only." : "Could not load the scribe."));
    scribeApi.stats().then(setStats).catch(() => undefined);
    setRegistrationNo(window.localStorage.getItem(REG_KEY) ?? "");
  }, [onLogout]);

  const adopt = useCallback((s: ScribeSession) => {
    setSession(s);
    if (s.transcript != null) setTranscript(s.transcript);
    if (s.encounter) setEncounter(s.encounter);
    setNote(s.note);
    const d: Partial<Record<DocumentKind, string>> = {};
    for (const [k, v] of Object.entries(s.documents)) if (v) d[k as DocumentKind] = v.text;
    setDocs(d);
    dirty.current = false;
  }, []);

  const run = useCallback(async <T,>(label: string, fn: () => Promise<T>): Promise<T | undefined> => {
    setBusy(label);
    setError(null);
    try {
      return await fn();
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) onLogout();
      else setError(err instanceof ApiError ? err.message : "Something went wrong");
      return undefined;
    } finally {
      setBusy(null);
    }
  }, [onLogout]);

  // Autosave edits so a reload does not lose the doctor's work.
  useEffect(() => {
    if (!session || session.status === "signed" || !dirty.current) return;
    const t = setTimeout(() => {
      scribeApi.save(session.id, { note: note ?? undefined, documents: docs }).catch(() => undefined);
      dirty.current = false;
    }, 1500);
    return () => clearTimeout(t);
  }, [note, docs, session]);

  async function startSession(sampleId: string | null) {
    return run("start", () => scribeApi.start({
      consent, consent_language: "en", encounter_id: encounter?.id ?? null, language_hint: languageHint, sample_id: sampleId,
    }));
  }

  async function startRecording() {
    const s = await startSession(null);
    if (!s) return;
    adopt(s);
    await recorder.start();
  }

  async function stopRecording() {
    if (!session) return;
    const blob = await recorder.stop();
    await transcribe(session.id, blob, blob.type.includes("mp4") ? "consultation.m4a" : "consultation.webm");
  }

  async function transcribe(id: number, blob: Blob, filename: string) {
    setSttNotice(null);
    setBusy("transcribe");
    setError(null);
    try {
      adopt(await scribeApi.uploadAudio(id, blob, filename));
    } catch (err) {
      if (err instanceof ApiError && err.status === 503) setSttNotice(err.message);
      else setError(err instanceof ApiError ? err.message : "Transcription failed");
    } finally {
      setBusy(null);
    }
  }

  async function startSample(sample: Sample) {
    const s = await startSession(sample.id);
    if (!s) return;
    adopt(s);
    const blob = await run("load", () => scribeApi.sampleAudio(sample.id));
    if (blob) await transcribe(s.id, blob, `${sample.id}.wav`);
  }

  async function makeNote() {
    if (!session) return;
    if (transcript.trim() !== (session.transcript ?? "").trim()) {
      const s = await run("transcript", () => scribeApi.transcript(session.id, transcript, "typed"));
      if (!s) return;
    }
    const s = await run("note", () => scribeApi.draftNote(session.id));
    if (s) { adopt(s); setIncluded(new Set()); }
  }

  async function draftDoc(kind: DocumentKind) {
    if (!session || !note) return;
    window.localStorage.setItem(REG_KEY, registrationNo);
    const saved = await run(`doc-${kind}`, async () => {
      await scribeApi.save(session.id, { note, documents: docs, encounter_id: encounter?.id });
      return scribeApi.document(session.id, kind, registrationNo || null);
    });
    if (saved) {
      setSession(saved);
      setDocs((d) => ({ ...d, [kind]: saved.documents[kind]?.text ?? "" }));
      setIncluded((s) => new Set(s).add(kind));
    }
  }

  async function sign() {
    if (!session || !note) return;
    const chosen: Partial<Record<DocumentKind, string>> = {};
    included.forEach((k) => { if (docs[k] !== undefined) chosen[k] = docs[k]!; });
    const s = await run("sign", () => scribeApi.sign(session.id, note, chosen, encounter?.id ?? null));
    if (s) { adopt(s); scribeApi.stats().then(setStats).catch(() => undefined); }
  }

  function reset() {
    setSession(null); setNote(null); setDocs({}); setIncluded(new Set()); setTranscript("");
    setConsent(false); setSttNotice(null); setError(null); setEncounter(null);
  }

  const signed = session?.status === "signed";
  const blanks = useMemo(() => Array.from(included).reduce((n, k) => n + placeholderCount(docs[k] ?? ""), 0), [included, docs]);
  const signBlocker = !encounter ? "Select the patient before signing." : blanks ? `Fill ${blanks} blank(s) in the included documents.` : null;

  return (
    <main className="min-h-screen pb-16">
      <header className="border-b border-slate-200 bg-white">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-3 px-6 py-3">
          <div className="flex items-center gap-3">
            <Link href="/" className="flex h-9 w-9 items-center justify-center rounded-xl bg-teal font-bold text-white" aria-label="FlowPilot home">F</Link>
            <div>
              <h1 className="font-bold leading-tight">AI scribe</h1>
              <p className="text-xs text-slate-500">Record · review · sign</p>
            </div>
          </div>
          <div className="flex items-center gap-3 text-xs text-slate-500">
            {stats && stats.signed_notes > 0 && (
              <span title={stats.estimate_basis} className="rounded-full bg-emerald-50 px-3 py-1 font-medium text-emerald-800">
                {stats.signed_notes} signed · median Start→Sign {stats.median_start_to_sign_minutes} min · ~{Math.round(stats.estimated_minutes_saved)} min saved (est.)
              </span>
            )}
            {user && <span className="hidden md:inline">{user.full_name}</span>}
            <button type="button" onClick={onLogout} className="rounded-lg border border-slate-200 px-3 py-1.5 font-medium hover:bg-slate-50">Sign out</button>
          </div>
        </div>
      </header>

      {session && !signed && (
        <div role="status" className="sticky top-0 z-10 border-b border-amber-300 bg-amber-100 px-6 py-2 text-center text-sm font-semibold text-amber-950">
          AI draft – review required · nothing is saved to the patient record until you sign
        </div>
      )}
      {signed && session && (
        <div role="status" className="border-b border-emerald-300 bg-emerald-50 px-6 py-2 text-center text-sm font-semibold text-emerald-900">
          Signed by {user?.full_name} · Start→Sign {formatMinutes(Math.round((session.start_to_sign_seconds ?? 0) / 60))}
          {" "}({Math.round(session.start_to_sign_seconds ?? 0)} s) · {session.edits_count} edits
          <button type="button" onClick={reset} className="ml-4 rounded-md bg-white px-3 py-0.5 text-xs font-medium text-emerald-900 ring-1 ring-emerald-300">New consultation</button>
        </div>
      )}

      <div className="mx-auto max-w-6xl space-y-5 px-6 py-5">
        {error && <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-800">{error}</p>}

        {!session && config && (
          <SetupPanel config={config} encounter={encounter} setEncounter={setEncounter} consent={consent} setConsent={setConsent}
            languageHint={languageHint} setLanguageHint={setLanguageHint} busy={busy} onStart={startRecording} onSample={startSample} />
        )}

        {session && (session.status === "started" || session.status === "transcribed") && (
          <section className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
            <PatientLine encounter={encounter} setEncounter={setEncounter} locked={false} />
            {recorder.state === "recording" ? (
              <div className="mt-4 flex items-center gap-4">
                <span className="flex items-center gap-2 font-semibold text-red-700">
                  <span className="h-3 w-3 animate-pulse rounded-full bg-red-600" /> Recording {formatClock(recorder.seconds)}
                </span>
                <span className="h-2 w-40 overflow-hidden rounded bg-slate-100" aria-label="Input level">
                  <span className="block h-full bg-teal transition-all" style={{ width: `${Math.min(100, recorder.level * 140)}%` }} />
                </span>
                <button type="button" onClick={stopRecording} className="rounded-lg bg-red-600 px-4 py-2 text-sm font-semibold text-white">Stop &amp; transcribe</button>
              </div>
            ) : busy === "transcribe" || busy === "load" ? (
              <p className="mt-4 text-sm text-slate-600">Transcribing with Whisper…</p>
            ) : (
              <div className="mt-4 space-y-2">
                {recorder.error && <p className="text-sm text-red-700">{recorder.error}</p>}
                {sttNotice && (
                  <div className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900">
                    <p className="font-medium">Speech-to-text is not available right now.</p>
                    <p className="text-xs">{sttNotice}</p>
                    <div className="mt-2 flex gap-2">
                      {session.sample_id && (
                        <button type="button" onClick={() => run("transcript", () => scribeApi.transcript(session.id, "", "sample_reference")).then((s) => s && adopt(s))}
                          className="rounded-md bg-white px-3 py-1 text-xs font-semibold ring-1 ring-amber-300">Use the sample&apos;s reference transcript</button>
                      )}
                      <span className="self-center text-xs">or type / paste the transcript below.</span>
                    </div>
                  </div>
                )}
                <label htmlFor="transcript" className="block text-xs font-semibold uppercase tracking-wide text-slate-500">
                  Transcript {session.transcript_source && <span className="normal-case text-slate-400">· {SOURCE_LABEL[session.transcript_source] ?? session.transcript_source}
                    {session.detected_language ? ` · detected ${session.detected_language}` : ""}</span>}
                </label>
                <textarea id="transcript" rows={10} value={transcript} onChange={(e) => setTranscript(e.target.value)}
                  placeholder="The transcript appears here. You can correct it before creating the note."
                  className="w-full rounded-lg border border-slate-300 p-3 text-sm leading-relaxed focus:border-teal focus:outline-none focus:ring-2 focus:ring-teal/30" />
                <div className="flex gap-2">
                  <button type="button" disabled={!transcript.trim() || !!busy} onClick={makeNote}
                    className="rounded-lg bg-teal px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">
                    {busy === "note" ? "Creating note…" : "Create note"}
                  </button>
                  <button type="button" onClick={() => run("discard", () => scribeApi.discard(session.id)).then(reset)}
                    className="rounded-lg border border-slate-300 px-4 py-2 text-sm">Discard</button>
                </div>
              </div>
            )}
          </section>
        )}

        {session && note && (session.status === "drafted" || signed) && (
          <>
            <section className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
              <div className="mb-3 flex flex-wrap items-start justify-between gap-2">
                <div>
                  <h2 className="font-semibold">Clinical note</h2>
                  <p className="text-xs text-slate-500">
                    Drafted by {SOURCE_LABEL[session.note_source ?? ""] ?? session.note_source} from the {SOURCE_LABEL[session.transcript_source ?? ""]?.toLowerCase() ?? "transcript"}.
                    Hover an item to see the words it came from.
                  </p>
                </div>
                <PatientLine encounter={encounter} setEncounter={(e) => { setEncounter(e); dirty.current = true; }} locked={signed} />
              </div>
              {encounter?.registration && <RegistrationCard reg={encounter.registration} token={encounter.token} />}
              {session.warnings.length > 0 && !signed && (
                <ul className="mb-3 space-y-1 rounded-lg bg-amber-50 p-3 text-xs text-amber-900">
                  {session.warnings.map((w, i) => <li key={i}>⚠ {w}</li>)}
                </ul>
              )}
              <NoteEditor note={note} readOnly={signed} onChange={(n) => { setNote(n); dirty.current = true; }} />
              <details className="mt-3 text-xs text-slate-500">
                <summary className="cursor-pointer">Transcript</summary>
                <p className="mt-1 whitespace-pre-wrap rounded-lg bg-slate-50 p-2">{session.transcript}</p>
              </details>
            </section>

            <DocumentsPanel docs={docs} included={included} readOnly={signed}
              busyKind={busy?.startsWith("doc-") ? (busy.slice(4) as DocumentKind) : null}
              registrationNo={registrationNo} onRegistrationNo={setRegistrationNo} onDraft={draftDoc}
              onChange={(k, t) => { setDocs((d) => ({ ...d, [k]: t })); dirty.current = true; }}
              onToggle={(k, on) => setIncluded((s) => { const n = new Set(s); if (on) n.add(k); else n.delete(k); return n; })} />

            {!signed && (
              <section className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-slate-300 bg-white p-4 shadow-sm">
                <p className="text-sm text-slate-600">
                  Signing saves the note{included.size ? ` and ${included.size} document(s)` : ""} to the patient record under your name.
                  {signBlocker && <span className="ml-1 font-medium text-amber-800">{signBlocker}</span>}
                </p>
                <button type="button" disabled={!!signBlocker || busy === "sign"} onClick={sign}
                  className="rounded-lg bg-ink px-5 py-2 text-sm font-semibold text-white disabled:opacity-50">
                  {busy === "sign" ? "Signing…" : "I have reviewed this – Sign"}
                </button>
              </section>
            )}
          </>
        )}
      </div>
    </main>
  );
}

function formatClock(s: number) {
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

function SetupPanel(props: {
  config: ScribeConfig; encounter: EncounterInfo | null; setEncounter: (e: EncounterInfo | null) => void;
  consent: boolean; setConsent: (v: boolean) => void; languageHint: string; setLanguageHint: (v: string) => void;
  busy: string | null; onStart: () => void; onSample: (s: Sample) => void;
}) {
  const { config, consent } = props;
  return (
    <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr),22rem]">
      <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
        <h2 className="text-lg font-semibold">New consultation</h2>
        <div className="mt-3"><PatientLine encounter={props.encounter} setEncounter={props.setEncounter} locked={false} /></div>
        {props.encounter?.registration && <RegistrationCard reg={props.encounter.registration} token={props.encounter.token} />}
        <label className="mt-4 block text-sm font-medium" htmlFor="lang">Language spoken</label>
        <select id="lang" value={props.languageHint} onChange={(e) => props.setLanguageHint(e.target.value)}
          className="mt-1 rounded-lg border border-slate-300 px-2 py-1.5 text-sm">
          <option value="auto">Detect automatically</option>
          <option value="hinglish">Hinglish (mixed)</option>
          <option value="hi">Hindi</option>
          <option value="en">English</option>
        </select>
        <label className="mt-4 flex items-start gap-3 rounded-xl border border-slate-200 bg-slate-50 p-3 text-sm">
          <input type="checkbox" className="mt-1 h-4 w-4" checked={consent} onChange={(e) => props.setConsent(e.target.checked)} />
          <span>
            <span className="font-semibold">Patient consent</span>
            <span className="mt-1 block">{config.consent_text.en}</span>
            <span className="mt-1 block text-slate-600">{config.consent_text.hi}</span>
          </span>
        </label>
        <button type="button" disabled={!consent || !!props.busy} onClick={props.onStart}
          className="mt-4 flex items-center gap-2 rounded-xl bg-red-600 px-5 py-3 text-base font-semibold text-white disabled:cursor-not-allowed disabled:opacity-40">
          <span className="h-3 w-3 rounded-full bg-white" /> Start recording
        </button>
        {!consent && <p className="mt-2 text-xs text-slate-500">Tick consent to enable recording.</p>}
        <p className="mt-3 text-xs text-slate-500">
          Speech-to-text: {config.transcription.available ? `${config.transcription.provider} · ${config.transcription.model}`
            : "not configured. You can still type the transcript or use a sample."}
        </p>
      </section>

      <div className="space-y-5">
      <OpdQueuePanel onPatient={props.setEncounter} />
      <section className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
        <h2 className="font-semibold">Demo samples</h2>
        <p className="text-xs text-slate-500">Synthetic mock consultations (text-to-speech voices). Consent is still required.</p>
        <ul className="mt-3 space-y-3">
          {config.samples.map((s) => <SampleCard key={s.id} sample={s} disabled={!consent || !!props.busy} onUse={() => props.onSample(s)} />)}
        </ul>
      </section>
      </div>
    </div>
  );
}

function SampleCard({ sample, disabled, onUse }: { sample: Sample; disabled: boolean; onUse: () => void }) {
  const [url, setUrl] = useState<string | null>(null);
  useEffect(() => {
    let revoke: string | null = null;
    scribeApi.sampleAudio(sample.id).then((b) => { revoke = URL.createObjectURL(b); setUrl(revoke); }).catch(() => undefined);
    return () => { if (revoke) URL.revokeObjectURL(revoke); };
  }, [sample.id]);
  return (
    <li className="rounded-xl border border-slate-200 p-3">
      <p className="text-sm font-semibold">{sample.title}</p>
      <p className="text-xs text-slate-500">{sample.patient.age}{sample.patient.sex[0].toUpperCase()} · {sample.language}</p>
      {url && <audio controls src={url} className="mt-2 h-8 w-full" />}
      <details className="mt-1 text-xs text-slate-500">
        <summary className="cursor-pointer">Reference transcript</summary>
        <p className="mt-1 whitespace-pre-wrap">{sample.transcript}</p>
      </details>
      <button type="button" disabled={disabled} onClick={onUse}
        className="mt-2 rounded-lg border border-teal px-3 py-1 text-xs font-semibold text-teal hover:bg-teal/5 disabled:opacity-40">
        Start with this sample
      </button>
    </li>
  );
}

function PatientLine({ encounter, setEncounter, locked }: { encounter: EncounterInfo | null; setEncounter: (e: EncounterInfo | null) => void; locked: boolean }) {
  const [q, setQ] = useState("");
  const [results, setResults] = useState<EncounterInfo[]>([]);
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (!open) return;
    const t = setTimeout(() => scribeApi.encounters(q).then(setResults).catch(() => setResults([])), 250);
    return () => clearTimeout(t);
  }, [q, open]);

  if (encounter && !open) {
    const p = encounter.patient;
    return (
      <p className="text-sm">
        <span className="text-slate-500">Patient: </span>
        <b>{p?.name}</b> {p?.age ?? "?"}{p?.sex?.[0]?.toUpperCase()} · {encounter.type.toUpperCase()}
        {encounter.token ? ` · token ${encounter.token}` : ` · #${encounter.id}`}
        {!locked && <button type="button" onClick={() => setOpen(true)} className="ml-2 text-xs text-teal hover:underline">change</button>}
      </p>
    );
  }
  return (
    <div className="relative max-w-md">
      <label htmlFor="patient-search" className="block text-sm font-medium">Patient {locked ? "" : "(needed before signing)"}</label>
      <input id="patient-search" value={q} onFocus={() => setOpen(true)} onChange={(e) => setQ(e.target.value)}
        placeholder="Search name or OPD token" className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm" />
      {open && results.length > 0 && (
        <ul className="absolute z-20 mt-1 max-h-64 w-full overflow-y-auto rounded-lg border border-slate-200 bg-white shadow-lg">
          {results.map((e) => (
            <li key={e.id}>
              <button type="button" onClick={() => { setEncounter(e); setOpen(false); }} className="w-full px-3 py-1.5 text-left text-sm hover:bg-slate-50">
                <b>{e.patient?.name}</b> <span className="text-xs text-slate-500">{e.patient?.age}{e.patient?.sex?.[0]?.toUpperCase()} · {e.type.toUpperCase()} {e.token ?? `#${e.id}`} · {e.status.replace(/_/g, " ")}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
