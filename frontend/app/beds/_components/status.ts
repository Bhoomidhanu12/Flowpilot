import type { BedStatus } from "../_lib/types";

export const STATUS_ORDER: BedStatus[] = ["free", "cleaning", "freeing", "reserved", "occupied", "blocked"];

export const STATUS_META: Record<BedStatus, { label: string; letter: string; tile: string; dot: string }> = {
  free: { label: "Free", letter: "F", tile: "bg-emerald-500 text-white", dot: "bg-emerald-500" },
  cleaning: { label: "Cleaning", letter: "C", tile: "bg-amber-400 text-amber-950", dot: "bg-amber-400" },
  freeing: { label: "Discharge ordered", letter: "D", tile: "bg-violet-500 text-white", dot: "bg-violet-500" },
  reserved: { label: "Reserved", letter: "R", tile: "bg-sky-500 text-white", dot: "bg-sky-500" },
  occupied: { label: "Occupied", letter: "O", tile: "bg-slate-600 text-white", dot: "bg-slate-600" },
  blocked: {
    label: "Blocked",
    letter: "B",
    tile: "bg-zinc-200 text-zinc-600 bg-[repeating-linear-gradient(45deg,transparent,transparent_4px,rgba(0,0,0,0.08)_4px,rgba(0,0,0,0.08)_8px)]",
    dot: "bg-zinc-400",
  },
};

export const TRIAGE_META: Record<number, { label: string; chip: string }> = {
  1: { label: "Resuscitation", chip: "bg-red-600 text-white" },
  2: { label: "Emergent", chip: "bg-orange-500 text-white" },
  3: { label: "Urgent", chip: "bg-yellow-300 text-yellow-950" },
  4: { label: "Less urgent", chip: "bg-green-600 text-white" },
  5: { label: "Non-urgent", chip: "bg-blue-600 text-white" },
};

export const TRANSITION_LABELS: Partial<Record<BedStatus, string>> = {
  cleaning: "Patient left → cleaning",
  free: "Mark clean & free",
  freeing: "Discharge ordered",
  occupied: "Mark occupied",
  reserved: "Reserve",
  blocked: "Block bed",
};
