import { request } from "../../beds/_lib/api";

export type Lang = "en" | "hi";

export interface Lever {
  kind: "fast_track" | "discharge_lounge" | "move_nurse" | "call_in";
  title: string;
  title_hi: string;
  description: string;
  description_hi: string;
  details: Record<string, unknown>;
  staff_actions: number;
}

export interface Assignment {
  patient_key: string;
  patient: string;
  request_id: number | null;
  triage: number | null;
  source: string;
  sex: string | null;
  age: number | null;
  waited_minutes: number;
  requested_ward: string;
  slot_key: string;
  bed_number: string;
  ward: string;
  slot_kind: "free" | "cleaning" | "discharge";
  bed_ready_in_minutes: number;
  bed_probability: number;
  expected_wait_minutes: number;
  overflow: boolean;
  isolation: boolean;
  hypothetical: boolean;
}

export interface Unassigned {
  patient_key: string;
  patient: string;
  triage: number | null;
  requested_ward: string;
  waited_minutes: number;
  isolation: boolean;
  hypothetical: boolean;
  reason: string;
  reason_hi: string;
}

export interface CandidateSlot {
  slot_key: string;
  bed_number: string;
  ward: string;
  kind: string;
  ready_in_minutes: number;
  isolation: boolean;
  hypothetical: boolean;
}

export interface Scores {
  expected_wait_minutes: number;
  high_priority_wait_minutes: number;
  high_priority_max_wait_minutes: number;
  high_priority_patients: number;
  placed: number;
  placed_within_1h: number;
  unplaced: number;
  overflow_placements: number;
  max_ward_load_pct: number | null;
  wards_over_nurse_ratio: number;
  ed_patients_per_doctor: number | null;
  ed_doctors_on_shift: number | null;
  extra_staff_called: number;
  nurse_moves: number;
  priority_inversions: number;
  composite: number;
}

export interface PlanOption {
  id: string;
  title: string;
  title_hi: string;
  levers: Lever[];
  assignments: Assignment[];
  unassigned: Unassigned[];
  candidate_slots: CandidateSlot[];
  scores: Scores;
  requires_role: string[];
  edited?: boolean;
}

export interface Explanation {
  situation: string;
  recommendation: string;
  tradeoffs: string;
  risks: string;
  actions?: string;
  source: "llm" | "llm_recording" | "template";
  llm_note?: string;
}

export interface Note {
  en: string;
  hi: string;
}

export interface Plan {
  id: number;
  status: "proposed" | "approved" | "rejected" | "executed";
  recommendation: string;
  as_of: string;
  scenario: Record<string, number>;
  situation: {
    patients_waiting_for_bed: number;
    hypothetical_patients: number;
    high_priority_waiting: number;
    free_beds: number;
    beds_being_cleaned: number;
    beds_with_discharge_expected: number;
    ed_doctors_on_shift: number | null;
    ed_doctors_rostered: number | null;
    wards_over_nurse_ratio: { ward: string; load_pct: number }[];
    notes: Note[];
  };
  recommended_option: string;
  options: PlanOption[];
  explanations: Record<string, Partial<Record<Lang, Explanation>>>;
  approved_option: string | null;
  edited: boolean;
  decision_note: string | null;
  execution: {
    mode: "applied" | "advisory";
    tasks: { id: number; type: string; description: string }[];
    notifications: { id: number; role: string; title: string }[];
    skipped: { patient: string; reason: string }[];
  } | null;
  scoring: { composite: string } | null;
}

export interface ToolCallInfo {
  name: string;
  arguments: Record<string, unknown>;
}

export interface ChatReply {
  reply: string;
  language: Lang;
  mode: "llm" | "llm_recording" | "rules";
  tool_calls: ToolCallInfo[];
  plan: Plan | null;
  note: string | null;
}

export interface NotificationItem {
  id: number;
  role: string;
  plan_id: number | null;
  title: string;
  body: string;
  created_at: string;
}

const json = (body: unknown): RequestInit => ({
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

export const planApi = {
  chat: (message: string, history: { role: "user" | "assistant"; content: string }[], language: Lang | null) =>
    request<ChatReply>("/copilot/chat", json({ message, history, language })),
  propose: (language: Lang) => request<Plan>("/plans", json({ language })),
  get: (id: number) => request<Plan>(`/plans/${id}`),
  explanation: (id: number, option: string, language: Lang) =>
    request<Explanation>(`/plans/${id}/explanation?option=${option}&language=${language}`),
  edit: (id: number, option_id: string, assignments: { patient_key: string; slot_key: string | null }[]) =>
    request<Plan>(`/plans/${id}/edit`, json({ option_id, assignments })),
  approve: (id: number, option_id: string, note: string) =>
    request<Plan>(`/plans/${id}/approve`, json({ option_id, note: note || null })),
  reject: (id: number, reason: string) => request<Plan>(`/plans/${id}/reject`, json({ reason: reason || null })),
  notifications: () => request<NotificationItem[]>("/notifications"),
};

export const TOOL_LABELS: Record<string, { en: string; hi: string }> = {
  get_beds: { en: "Checked beds", hi: "बेड देखे" },
  get_queue: { en: "Checked ED queue", hi: "ED कतार देखी" },
  get_staff: { en: "Checked staff", hi: "स्टाफ़ देखा" },
  get_forecast: { en: "Checked forecast", hi: "पूर्वानुमान देखा" },
  propose_plan: { en: "Ran optimiser", hi: "योजना बनाई" },
};
