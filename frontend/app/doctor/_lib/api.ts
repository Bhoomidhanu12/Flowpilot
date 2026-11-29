import { API_URL, ApiError, request, tokenStore } from "../../beds/_lib/api";

export interface NoteItem {
  text: string;
  evidence: string;
}

export interface Medicine {
  name: string;
  form: string | null;
  dose: string | null;
  frequency: string | null;
  duration: string | null;
  instructions: string | null;
  evidence: string;
  needs_check: boolean;
}

export interface Note {
  chief_complaints: NoteItem[];
  history: NoteItem[];
  examination: NoteItem[];
  assessment: NoteItem[];
  plan: NoteItem[];
  investigations: NoteItem[];
  advice: NoteItem[];
  follow_up: NoteItem[];
  medicines: Medicine[];
  referral: { to: string | null; reason: string | null; evidence: string } | null;
  rest_days: { days: number; evidence: string } | null;
}

export type DocumentKind = "prescription" | "referral_letter" | "medical_certificate" | "discharge_summary";

export interface DocumentDraft {
  text: string;
  generated_text?: string;
  edited?: boolean;
  title?: string;
  signed?: boolean;
}

export interface OpdRegistrationInfo {
  symptoms: string;
  language: string;
  channel: string;
  suggested_department: string | null;
  suggestion_reasons: string[];
  department: string | null;
  department_set_by: string;
  red_flags: string[];
  abha_status: string;
  registered_at: string;
}

export interface QueueToken {
  id: number;
  token: string;
  department: string;
  status: string;
  issued_at: string;
  encounter_id: number;
  self_registered: boolean;
  waited_minutes: number;
  patient: { name: string; sex: string | null; age: number | null } | null;
  registration: OpdRegistrationInfo | null;
}

export interface EncounterInfo {
  id: number;
  type: "opd" | "ed" | "ipd";
  status: string;
  started_at: string;
  token: string | null;
  token_status?: string | null;
  registration?: OpdRegistrationInfo | null;
  patient: { id: number; name: string; sex: string | null; age: number | null; abha_id: string | null } | null;
}

export interface ScribeSession {
  id: number;
  status: "started" | "transcribed" | "drafted" | "signed" | "discarded";
  encounter: EncounterInfo | null;
  language_hint: string;
  sample_id: string | null;
  started_at: string;
  transcript: string | null;
  transcript_source: string | null;
  detected_language: string | null;
  audio_seconds: number | null;
  note: Note | null;
  note_source: "llm" | "llm_recording" | "rules" | null;
  warnings: string[];
  documents: Partial<Record<DocumentKind, DocumentDraft>>;
  signed_at: string | null;
  start_to_sign_seconds: number | null;
  edits_count: number;
  review_required: boolean;
}

export interface Sample {
  id: string;
  title: string;
  language: string;
  patient: { name: string; age: number; sex: string };
  has_audio: boolean;
  transcript: string;
}

export interface ScribeConfig {
  consent_text: { en: string; hi: string };
  transcription: { provider: string; available: boolean; model: string; help: string | null };
  llm: { mode: string; provider: string; model: string };
  samples: Sample[];
  max_audio_mb: number;
}

export interface ScribeStats {
  signed_notes: number;
  signed_last_7_days: number;
  median_start_to_sign_minutes: number | null;
  estimated_minutes_saved: number;
  estimate_basis: string;
  average_edits_per_note: number | null;
}

const json = (method: string, body: unknown): RequestInit => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});
const base = "/scribe/sessions";

export const scribeApi = {
  config: () => request<ScribeConfig>("/scribe/config"),
  stats: () => request<ScribeStats>("/scribe/stats"),
  encounters: (q: string) => request<EncounterInfo[]>(`/scribe/encounters?q=${encodeURIComponent(q)}`),
  encounter: (id: number) => request<EncounterInfo>(`/scribe/encounters/${id}`),
  opdQueue: (code: string) => request<{ department: string; name: string; tokens: QueueToken[] }>(`/opd/queue/${code}`),
  callNext: (code: string) => request<QueueToken>(`/opd/departments/${code}/call-next`, { method: "POST" }),
  callToken: (id: number) => request<QueueToken>(`/opd/tokens/${id}/call`, { method: "POST" }),
  start: (body: { consent: boolean; consent_language: "en" | "hi"; encounter_id: number | null;
                  language_hint: string; sample_id: string | null }) =>
    request<ScribeSession>(base, json("POST", body)),
  transcript: (id: number, text: string, source: "typed" | "sample_reference") =>
    request<ScribeSession>(`${base}/${id}/transcript`, json("POST", { text, source })),
  draftNote: (id: number) => request<ScribeSession>(`${base}/${id}/note`, { method: "POST" }),
  save: (id: number, body: { note?: Note; documents?: Partial<Record<DocumentKind, string | null>>; encounter_id?: number }) =>
    request<ScribeSession>(`${base}/${id}/draft`, json("PUT", body)),
  document: (id: number, kind: DocumentKind, registration_no: string | null) =>
    request<ScribeSession>(`${base}/${id}/documents/${kind}`, json("POST", { registration_no })),
  sign: (id: number, note: Note, documents: Partial<Record<DocumentKind, string>>, encounter_id: number | null) =>
    request<ScribeSession>(`${base}/${id}/sign`, json("POST", { note, documents, encounter_id })),
  discard: (id: number) => request<ScribeSession>(`${base}/${id}/discard`, { method: "POST" }),

  async uploadAudio(id: number, blob: Blob, filename: string): Promise<ScribeSession> {
    const form = new FormData();
    form.append("audio", blob, filename);
    const response = await fetch(`${API_URL}/api/v1${base}/${id}/audio`, {
      method: "POST", body: form, headers: { Authorization: `Bearer ${tokenStore.get() ?? ""}` },
    });
    if (!response.ok) {
      let detail = response.statusText;
      try { detail = (await response.json()).detail; } catch { /* keep */ }
      throw new ApiError(response.status, detail);
    }
    return response.json();
  },

  async sampleAudio(sampleId: string): Promise<Blob> {
    const response = await fetch(`${API_URL}/api/v1/scribe/samples/${sampleId}/audio`, {
      headers: { Authorization: `Bearer ${tokenStore.get() ?? ""}` },
    });
    if (!response.ok) throw new ApiError(response.status, "Sample audio unavailable");
    return response.blob();
  },
};

export const DOC_LABELS: Record<DocumentKind, string> = {
  prescription: "Prescription",
  referral_letter: "Referral letter",
  medical_certificate: "Medical certificate",
  discharge_summary: "Discharge summary",
};

export const SECTION_LABELS: [keyof Note, string][] = [
  ["chief_complaints", "Chief complaints"],
  ["history", "History"],
  ["examination", "Examination findings"],
  ["assessment", "Assessment (only as said by you)"],
  ["investigations", "Investigations"],
  ["plan", "Plan"],
  ["advice", "Advice"],
  ["follow_up", "Follow-up"],
];

export const placeholderCount = (text: string) => (text.match(/\[[^\]\n]{1,80}\]/g) ?? []).length;
