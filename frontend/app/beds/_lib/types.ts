export type BedStatus = "free" | "occupied" | "freeing" | "cleaning" | "reserved" | "blocked";

export interface HospitalInfo {
  id: number;
  name: string;
  district: string;
  is_simulation: boolean;
  simulation_live: boolean;
  policy: string | null;
  run_id: string | null;
  as_of: string;
}

export interface HospitalListItem {
  id: number;
  name: string;
  district: string;
  is_simulation: boolean;
  policy: string | null;
  run_status: string | null;
}

export interface PatientBrief {
  id: number;
  name: string;
  sex: string | null;
  age: number | null;
}

export interface BedTile {
  id: number;
  bed_number: string;
  status: BedStatus;
  expected_free_at: string | null;
  discharge_ordered: boolean;
  admitted_at: string | null;
  patient: PatientBrief | null;
  allowed_transitions: BedStatus[];
}

export interface WardBoard {
  id: number;
  name: string;
  ward_type: string;
  floor: string | null;
  counts: Record<BedStatus, number>;
  beds: BedTile[];
}

export interface BoardResponse {
  hospital: HospitalInfo;
  summary: { total: number; by_status: Record<BedStatus, number>; occupancy_pct: number | null };
  wards: WardBoard[];
}

export interface BedForecastItem {
  bed_id: number;
  bed_number: string;
  ward_id: number;
  ward_name: string;
  status: BedStatus;
  probabilities: Record<"2h" | "4h" | "8h", number>;
  expected_free_at: string | null;
  confidence: "confirmed" | "likely" | "possible" | "unlikely";
  basis: string;
}

export interface WardForecast {
  ward_id: number;
  ward_name: string;
  expected_2h: number;
  expected_4h: number;
  expected_8h: number;
  likely_2h: number;
  likely_4h: number;
  likely_8h: number;
}

export interface ForecastResponse {
  hospital: HospitalInfo;
  as_of: string;
  totals: { expected_2h: number; expected_4h: number; expected_8h: number };
  wards: WardForecast[];
  beds: BedForecastItem[];
  model: {
    agent: string;
    note: string;
    order_to_departure: { median_minutes: number; samples: number; source: string };
    cleaning_turnaround: { median_minutes: number; samples: number; source: string };
  };
}

export interface EdPatient {
  encounter_id: number;
  patient: PatientBrief | null;
  status: string;
  status_label: string;
  arrived_at: string;
  waited_minutes: number;
  triage_level: number | null;
  triage_assessed_by: string | null;
  bed_request: {
    requested_ward: string | null;
    status: string;
    waiting_minutes: number;
    assigned_bed: string | null;
  } | null;
}

export interface EdWaitingResponse {
  hospital: HospitalInfo;
  patients: EdPatient[];
  counts: { in_ed: number; awaiting_triage: number; boarding: number; elective_waiting_for_bed: number };
}

export interface CurrentUser {
  id: number;
  email: string;
  full_name: string;
  role: string;
  role_label?: string;
  must_change_password?: boolean;
  quick_signin?: boolean;
}

export interface LiveEvent {
  id: number;
  type: string;
  at: string;
  payload: Record<string, unknown>;
}

export type LiveMessage =
  | { type: "hello"; hospital: HospitalInfo }
  | { type: "events"; events: LiveEvent[] }
  | { type: "resync" };
