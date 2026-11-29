"""Planning agent: optimise bed assignments and compare operational plans.

Given a ``PlanningSnapshot`` (waiting patients, bed slots, ward rules, staff on
shift) the agent:

1. assigns patients to bed slots with OR-Tools CP-SAT, respecting
   * ward: the requested ward, or a configured overflow partner (penalised),
   * sex and age restrictions of the ward,
   * isolation: precaution patients only in isolation rooms,
   * nurse ratio: new admissions cannot push a ward past nurses x ratio,
   * priority: objective weights grow with triage acuity and time waited;
2. builds alternative plans by changing the inputs (levers) and re-solving:
   fast-track discharges, open the discharge lounge, move a nurse, call in
   on-call staff;
3. scores every plan with the same deterministic function (expected wait,
   high-priority wait, staff load) and recommends the lowest composite score.

All numbers come from here. The explainer may describe them, never change them.
"""

from __future__ import annotations

import copy
import math
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from ortools.sat.python import cp_model

PREP_MINUTES = 20  # approval, handover and transfer once a bed is ready
UNPLACED_WAIT = 600  # "beyond the 8 h horizon" for scoring
HORIZON_MINUTES = 480
OVERFLOW_PENALTY = 60
ISOLATION_BED_PENALTY = 30  # keep isolation rooms for patients who need them
UNCERTAINTY_MINUTES = 120  # expected extra wait if a forecast bed is late
TRIAGE_WEIGHT = {1: 50, 2: 20, 3: 6, 4: 2, 5: 1, None: 1}
LOUNGE_CAPACITY = 8
CALL_IN_DELAY = 60


# --------------------------------------------------------------- snapshot
@dataclass
class WaitingPatient:
    key: str
    label: str
    sex: str | None
    age: int | None
    requested_ward_id: int
    source: str
    triage: int | None
    waited_minutes: float
    isolation: bool = False
    precaution: str | None = None
    request_id: int | None = None
    patient_id: int | None = None
    encounter_id: int | None = None
    hypothetical: bool = False

    @property
    def high_priority(self) -> bool:
        return self.triage is not None and self.triage <= 2


@dataclass
class BedSlot:
    key: str
    bed_number: str
    ward_id: int
    kind: str  # free | cleaning | discharge
    available_in: float
    probability: float
    isolation: bool = False
    bed_id: int | None = None
    discharge_encounter_id: int | None = None
    hypothetical: bool = False

    @property
    def adds_patient(self) -> bool:
        """Free/cleaning beds add a patient to the ward; discharge slots swap one."""
        return self.kind in ("free", "cleaning")


@dataclass
class WardState:
    ward_id: int
    name: str
    ward_type: str
    beds_total: int
    occupied: int
    ratio: float
    nurses_on_shift: int | None
    nurses_rostered: int | None
    sex_restriction: str | None = None
    min_age: int | None = None
    max_age: int | None = None
    overflow_ward_ids: list[int] = field(default_factory=list)

    @property
    def capacity(self) -> int | None:
        if self.nurses_on_shift is None:
            return None
        return math.floor(self.nurses_on_shift * self.ratio)


@dataclass
class PlanningSnapshot:
    hospital_id: int
    hospital_name: str
    as_of: datetime
    shift: str
    patients: list[WaitingPatient]
    slots: list[BedSlot]
    wards: dict[int, WardState]
    ed_doctors_on_shift: int | None
    ed_doctors_rostered: int | None
    ed_waiting_for_doctor: int
    ed_census: int
    scenario: dict[str, Any] = field(default_factory=dict)
    notes: list[dict[str, str]] = field(default_factory=list)  # {"en": ..., "hi": ...}
    ward_delays: dict[int, float] = field(default_factory=dict)  # minutes before new admissions

    def summary(self) -> dict[str, Any]:
        real = [p for p in self.patients if not p.hypothetical]
        return {
            "as_of": self.as_of.isoformat(),
            "shift": self.shift,
            "patients_waiting_for_bed": len(self.patients),
            "hypothetical_patients": len(self.patients) - len(real),
            "high_priority_waiting": sum(p.high_priority for p in self.patients),
            "isolation_needed": sum(p.isolation for p in self.patients),
            "free_beds": sum(s.kind == "free" for s in self.slots),
            "beds_being_cleaned": sum(s.kind == "cleaning" for s in self.slots),
            "beds_with_discharge_expected": sum(s.kind == "discharge" for s in self.slots),
            "ed_doctors_on_shift": self.ed_doctors_on_shift,
            "ed_doctors_rostered": self.ed_doctors_rostered,
            "ed_waiting_for_doctor": self.ed_waiting_for_doctor,
            "ed_census": self.ed_census,
            "wards_at_nurse_limit": sum(
                1 for w in self.wards.values()
                if w.capacity is not None and w.occupied >= w.capacity),
            "wards_over_nurse_ratio": [
                {"ward": w.name, "load_pct": round(100 * w.occupied / w.capacity),
                 "nurses_on_shift": w.nurses_on_shift, "nurses_rostered": w.nurses_rostered}
                for w in self.wards.values() if w.capacity and w.occupied > w.capacity],
            "scenario": self.scenario,
            "notes": self.notes,
        }


# ------------------------------------------------------------------ levers
@dataclass
class Lever:
    kind: str  # fast_track | discharge_lounge | move_nurse | call_in
    description: str
    details: dict[str, Any] = field(default_factory=dict)
    staff_actions: int = 0


LEVER_TITLES = {
    "fast_track": "Fast-track today's discharges",
    "discharge_lounge": "Open the discharge lounge",
    "move_nurse": "Move a nurse to the busiest ward",
    "call_in": "Call in on-call staff",
}


# ------------------------------------------------------------------ helpers
def compatible(p: WaitingPatient, s: BedSlot, wards: dict[int, WardState]) -> tuple[bool, bool]:
    """(allowed, is_overflow) for patient ``p`` in slot ``s``."""
    ward = wards[s.ward_id]
    requested = wards.get(p.requested_ward_id)
    if s.ward_id == p.requested_ward_id:
        overflow = False
    elif requested is not None and s.ward_id in requested.overflow_ward_ids:
        overflow = True
    else:
        return False, False
    if ward.sex_restriction and p.sex and p.sex != ward.sex_restriction:
        return False, False
    if p.age is not None:
        if ward.min_age is not None and p.age < ward.min_age:
            return False, False
        if ward.max_age is not None and p.age > ward.max_age:
            return False, False
    if p.isolation and not s.isolation:
        return False, False
    return True, overflow


def slot_wait(s: BedSlot, extra_delay: float = 0.0) -> float:
    """Expected minutes until the patient is in this bed."""
    return s.available_in + PREP_MINUTES + extra_delay + (1 - s.probability) * UNCERTAINTY_MINUTES


AGEING_MAX = 0.9  # up to +90% after 12 h waited; see priority_weight


def priority_weight(p: WaitingPatient) -> float:
    """Triage weight with waiting-time ageing that never crosses into the next acuity band.

    The cap keeps every level below the next one (e.g. triage 2 at most 20 × 1.9 = 38 < 50 for triage 1),
    so a long wait never lets a lower-acuity patient overtake a higher-acuity one (eval: top_priority_first).
    """
    return TRIAGE_WEIGHT.get(p.triage, 1) * (1 + AGEING_MAX * min(p.waited_minutes, 720) / 720)


# ---------------------------------------------------------------- the agent
class PlanningAgent:
    name = "planning_agent"

    def __init__(self, time_limit_seconds: float = 3.0) -> None:
        self.time_limit = time_limit_seconds

    # -- public
    def plan(self, snap: PlanningSnapshot) -> dict[str, Any]:
        base = self._build_option(snap, "A", "Assign available beds now", [])
        candidates = self._candidate_levers(snap, base)
        alternatives = []
        for levers in candidates:
            title = " + ".join(LEVER_TITLES[l.kind] for l in levers)
            alternatives.append(self._build_option(snap, "?", title, levers))
        alternatives.sort(key=lambda o: o["scores"]["composite"])
        chosen, seen = [], set()
        for opt in alternatives:
            sig = tuple(sorted(l["kind"] for l in opt["levers"]))
            if sig in seen:
                continue
            seen.add(sig)
            chosen.append(opt)
            if len(chosen) == 2:
                break
        options = [base] + chosen
        for i, opt in enumerate(options):
            opt["id"] = "ABC"[i]
        recommended = min(options, key=lambda o: o["scores"]["composite"])
        return {
            "situation": snap.summary(),
            "options": options,
            "recommended_option": recommended["id"],
            "scoring": {
                "composite": "expected wait + 2 x high-priority wait + 3 x each % over nurse ratio "
                             "+ 20 per on-call call-in + 10 per nurse move (lower is better)",
                "unplaced_wait_minutes": UNPLACED_WAIT,
                "horizon_minutes": HORIZON_MINUTES,
            },
        }

    def rescore(self, snap: PlanningSnapshot, option: dict[str, Any],
                assignments: list[dict[str, Any]]) -> dict[str, Any]:
        """Validate a human-edited assignment list and recompute its scores."""
        levers = [Lever(**{k: v for k, v in l.items() if k != "title"}) for l in option["levers"]]
        adj = self._apply_levers(snap, levers)
        patients = {p.key: p for p in adj.patients}
        slots = {s.key: s for s in adj.slots}
        chosen: dict[str, str] = {}
        used: set[str] = set()
        for a in assignments:
            pk, sk = a["patient_key"], a.get("slot_key")
            if pk not in patients:
                raise ValueError(f"Unknown patient {pk}")
            if sk is None:
                continue
            if sk not in slots:
                raise ValueError(f"Unknown bed slot {sk}")
            if sk in used:
                raise ValueError(f"Bed {slots[sk].bed_number} is assigned twice")
            ok, _ = compatible(patients[pk], slots[sk], adj.wards)
            if not ok:
                raise ValueError(f"{patients[pk].label} cannot go to bed {slots[sk].bed_number} "
                                 "(ward, sex, age or isolation rule)")
            used.add(sk)
            chosen[pk] = sk
        for ward in adj.wards.values():
            if ward.capacity is None:
                continue
            added = sum(1 for sk in chosen.values()
                        if slots[sk].ward_id == ward.ward_id and slots[sk].adds_patient)
            if added and ward.occupied + added > ward.capacity:
                raise ValueError(f"{ward.name}: {added} admissions would exceed the nurse ratio "
                                 f"(capacity {ward.capacity}, occupied {ward.occupied})")
        edited = self._package(adj, option["id"], option["title"], levers, chosen)
        edited["edited"] = True
        return edited

    # -- option construction
    def _build_option(self, snap, option_id, title, levers) -> dict[str, Any]:
        adj = self._apply_levers(snap, levers)
        chosen = self._solve(adj)
        return self._package(adj, option_id, title, levers, chosen)

    def _apply_levers(self, snap: PlanningSnapshot, levers: list[Lever]) -> PlanningSnapshot:
        adj = copy.deepcopy(snap)
        adj.notes = list(snap.notes)
        for lever in levers:
            d = lever.details
            if lever.kind == "fast_track":
                factor = d["speedup_factor"]
                for s in adj.slots:
                    if s.kind == "discharge":
                        s.available_in = max(30.0, s.available_in * factor)
                        s.probability = max(s.probability, 0.85)
            elif lever.kind == "discharge_lounge":
                moved = set(d["bed_slot_keys"])
                for s in adj.slots:
                    if s.key in moved:
                        s.available_in, s.probability = 45.0, 0.9
                if d.get("from_ward_id") is not None:
                    w = adj.wards[d["from_ward_id"]]
                    w.nurses_on_shift = max(0, (w.nurses_on_shift or 0) - 1)
            elif lever.kind == "move_nurse":
                adj.wards[d["from_ward_id"]].nurses_on_shift -= 1
                adj.wards[d["to_ward_id"]].nurses_on_shift += 1
            elif lever.kind == "call_in":
                if d.get("nurse_ward_id") is not None:
                    w = adj.wards[d["nurse_ward_id"]]
                    if w.capacity is not None and w.occupied >= w.capacity:
                        # New admissions there wait for the on-call nurse to arrive.
                        adj.ward_delays[w.ward_id] = CALL_IN_DELAY
                    w.nurses_on_shift = (w.nurses_on_shift or 0) + 1
                if d.get("doctors"):
                    adj.ed_doctors_on_shift = (adj.ed_doctors_on_shift or 0) + d["doctors"]
        return adj

    def _solve(self, snap: PlanningSnapshot) -> dict[str, str]:
        pairs = {}
        for p in snap.patients:
            for s in snap.slots:
                ok, overflow = compatible(p, s, snap.wards)
                if ok:
                    pairs[(p.key, s.key)] = (p, s, overflow)
        if not pairs:
            return {}
        model = cp_model.CpModel()
        x = {k: model.NewBoolVar(f"x_{k[0]}_{k[1]}") for k in pairs}
        by_patient: dict[str, list] = {}
        by_slot: dict[str, list] = {}
        for (pk, sk), var in x.items():
            by_patient.setdefault(pk, []).append(var)
            by_slot.setdefault(sk, []).append(var)
        for vars_ in by_patient.values():
            model.Add(sum(vars_) <= 1)
        for vars_ in by_slot.values():
            model.Add(sum(vars_) <= 1)
        slots = {s.key: s for s in snap.slots}
        for ward in snap.wards.values():
            if ward.capacity is None:
                continue
            adds = [var for (pk, sk), var in x.items()
                    if slots[sk].ward_id == ward.ward_id and slots[sk].adds_patient]
            if adds:
                model.Add(sum(adds) <= max(0, ward.capacity - ward.occupied))
        delay = snap.ward_delays
        terms = []
        for (pk, sk), var in x.items():
            p, s, overflow = pairs[(pk, sk)]
            wait = slot_wait(s, delay.get(s.ward_id, 0) if s.adds_patient else 0)
            penalty = (OVERFLOW_PENALTY if overflow else 0) + (
                ISOLATION_BED_PENALTY if s.isolation and not p.isolation else 0)
            benefit = UNPLACED_WAIT - wait - penalty
            terms.append(round(priority_weight(p) * benefit * 10) * var)
        model.Maximize(sum(terms))  # = minimise weighted wait incl. the unplaced
        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = self.time_limit
        solver.parameters.num_workers = 4
        solver.parameters.random_seed = 7
        status = solver.Solve(model)
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            return {}
        return {pk: sk for (pk, sk), var in x.items() if solver.Value(var)}

    # -- alternatives
    def _candidate_levers(self, snap: PlanningSnapshot, base: dict[str, Any]) -> list[list[Lever]]:
        candidates: list[list[Lever]] = []
        discharge_slots = [s for s in snap.slots if s.kind == "discharge"]
        doctors_short = 0
        if snap.ed_doctors_rostered is not None and snap.ed_doctors_on_shift is not None:
            doctors_short = max(0, snap.ed_doctors_rostered - snap.ed_doctors_on_shift)

        if discharge_slots:
            factor = min(0.8, 0.5 + 0.1 * doctors_short)
            candidates.append([Lever(
                "fast_track",
                f"Prioritise pharmacy, billing and summaries for {len(discharge_slots)} patients "
                "with a discharge order so their beds free sooner",
                {"bed_slot_keys": [s.key for s in discharge_slots], "speedup_factor": factor,
                 "doctor_minutes_needed": 10 * len(discharge_slots)})])

        donor = self._slack_ward(snap, base)
        lounge = sorted((s for s in discharge_slots if s.available_in > 60),
                        key=lambda s: -s.available_in)[:LOUNGE_CAPACITY]
        if lounge:
            candidates.append([Lever(
                "discharge_lounge",
                f"Move {len(lounge)} discharged patients to the lounge to wait for transport; "
                "their beds are cleaned straight away",
                {"bed_slot_keys": [s.key for s in lounge],
                 "from_ward_id": donor.ward_id if donor else None,
                 "staffed_by": f"one nurse from {donor.name}" if donor else "one on-call nurse"},
                staff_actions=0 if donor else 1)])

        # Staffing levers target the ward blocking admissions and/or the ward
        # most over its nurse ratio; the scorer keeps the better variant.
        targets: list[WardState] = []
        for ward in (self._binding_ward(snap, base), self._most_overloaded_ward(snap, base)):
            if ward is not None and ward not in targets:
                targets.append(ward)
        for target in targets:
            if donor is not None and donor.ward_id != target.ward_id:
                candidates.append([Lever(
                    "move_nurse", f"Move one nurse from {donor.name} to {target.name} for this shift",
                    {"from_ward_id": donor.ward_id, "to_ward_id": target.ward_id,
                     "from_ward": donor.name, "to_ward": target.name})])
        for target in targets or [None]:
            call_in = {"nurse_ward_id": target.ward_id if target else None,
                       "nurse_ward": target.name if target else None,
                       "doctors": min(2, doctors_short)}
            if call_in["nurse_ward_id"] is None and not call_in["doctors"]:
                continue
            parts = []
            if target:
                parts.append(f"one on-call nurse for {target.name}")
            if call_in["doctors"]:
                parts.append(f"{call_in['doctors']} on-call ED doctor(s)")
            lever = Lever("call_in", "Call in " + " and ".join(parts) + " (about 60 min to arrive)",
                          call_in, staff_actions=(1 if target else 0) + call_in["doctors"])
            candidates.append([lever])
            if discharge_slots:
                candidates.append([candidates[0][0], lever])
        return candidates

    def _most_overloaded_ward(self, snap, base) -> WardState | None:
        added = self._ward_loads(snap, base)
        over = [(100 * (w.occupied + added.get(w.ward_id, 0)) / w.capacity, w)
                for w in snap.wards.values() if w.capacity]
        over = [(load, w) for load, w in over if load > 100]
        return max(over, key=lambda lw: lw[0])[1] if over else None

    def _ward_loads(self, snap, option) -> dict[int, int]:
        added: dict[int, int] = {}
        for a in option["assignments"]:
            if a["slot_kind"] in ("free", "cleaning"):
                added[a["ward_id"]] = added.get(a["ward_id"], 0) + 1
        return added

    def _slack_ward(self, snap, base) -> WardState | None:
        added = self._ward_loads(snap, base)
        best, best_slack = None, 0
        for w in snap.wards.values():
            if w.capacity is None or not w.nurses_on_shift or w.nurses_on_shift < 2:
                continue
            spare_nurses = (w.capacity - w.occupied - added.get(w.ward_id, 0)) / w.ratio
            if spare_nurses >= 1 and spare_nurses > best_slack:
                best, best_slack = w, spare_nurses
        return best

    def _binding_ward(self, snap, base) -> WardState | None:
        """Ward where unplaced patients are blocked by the nurse ratio, not by beds."""
        unplaced = {u["patient_key"] for u in base["unassigned"]}
        added = self._ward_loads(snap, base)
        used = {a["slot_key"] for a in base["assignments"]}
        demand: dict[int, int] = {}
        for p in snap.patients:
            if p.key not in unplaced:
                continue
            for s in snap.slots:
                if s.key in used or not s.adds_patient:
                    continue
                ok, _ = compatible(p, s, snap.wards)
                w = snap.wards[s.ward_id]
                if ok and w.capacity is not None and w.occupied + added.get(w.ward_id, 0) >= w.capacity:
                    demand[w.ward_id] = demand.get(w.ward_id, 0) + 1
                    break
        if demand:
            return snap.wards[max(demand, key=demand.get)]
        loaded = [w for w in snap.wards.values() if w.capacity]
        if not loaded:
            return None
        busiest = max(loaded, key=lambda w: (w.occupied + added.get(w.ward_id, 0)) / w.capacity)
        return busiest if (busiest.occupied + added.get(busiest.ward_id, 0)) >= busiest.capacity else None

    # -- packaging and scoring
    def _package(self, snap, option_id, title, levers, chosen) -> dict[str, Any]:
        patients = {p.key: p for p in snap.patients}
        slots = {s.key: s for s in snap.slots}
        delay = snap.ward_delays
        assignments, waits = [], {}
        for pk, sk in sorted(chosen.items(), key=lambda kv: (patients[kv[0]].triage or 9, kv[0])):
            p, s = patients[pk], slots[sk]
            _, overflow = compatible(p, s, snap.wards)
            wait = slot_wait(s, delay.get(s.ward_id, 0) if s.adds_patient else 0)
            waits[pk] = wait
            assignments.append({
                "patient_key": pk, "patient": p.label, "request_id": p.request_id,
                "patient_id": p.patient_id, "encounter_id": p.encounter_id,
                "triage": p.triage, "source": p.source, "sex": p.sex, "age": p.age,
                "waited_minutes": round(p.waited_minutes),
                "requested_ward": snap.wards[p.requested_ward_id].name,
                "slot_key": sk, "bed_id": s.bed_id, "bed_number": s.bed_number,
                "ward_id": s.ward_id, "ward": snap.wards[s.ward_id].name,
                "slot_kind": s.kind, "bed_ready_in_minutes": round(s.available_in),
                "bed_probability": round(s.probability, 2),
                "expected_wait_minutes": round(wait), "overflow": overflow,
                "isolation": p.isolation, "hypothetical": p.hypothetical or s.hypothetical,
            })
        unassigned = []
        for p in sorted(snap.patients, key=lambda p: (p.triage or 9, -p.waited_minutes)):
            if p.key in chosen:
                continue
            waits[p.key] = UNPLACED_WAIT
            unassigned.append({
                "patient_key": p.key, "patient": p.label, "triage": p.triage,
                "requested_ward": snap.wards[p.requested_ward_id].name,
                "waited_minutes": round(p.waited_minutes), "isolation": p.isolation,
                "hypothetical": p.hypothetical, "reason": self._why_unplaced(snap, p, chosen),
            })
        option = {
            "id": option_id, "title": title,
            "levers": [{**asdict(l), "title": LEVER_TITLES[l.kind]} for l in levers],
            "assignments": assignments, "unassigned": unassigned,
            "candidate_slots": self._candidate_slots(snap),
        }
        option["scores"] = self._score(snap, option, waits, levers)
        return option

    def _why_unplaced(self, snap, p, chosen) -> str:
        used = set(chosen.values())
        compatible_slots = [s for s in snap.slots if compatible(p, s, snap.wards)[0]]
        if not compatible_slots:
            return ("no isolation bed in a suitable ward" if p.isolation
                    else "no suitable bed free or expected within 8 h")
        open_slots = [s for s in compatible_slots if s.key not in used]
        if not open_slots:
            return "suitable beds went to higher-priority patients"
        return "ward is at its nurse-to-patient limit"

    @staticmethod
    def _candidate_slots(snap) -> list[dict[str, Any]]:
        return [{"slot_key": s.key, "bed_number": s.bed_number, "ward_id": s.ward_id,
                 "ward": snap.wards[s.ward_id].name, "kind": s.kind,
                 "ready_in_minutes": round(s.available_in), "isolation": s.isolation,
                 "hypothetical": s.hypothetical} for s in snap.slots]

    def _score(self, snap, option, waits, levers) -> dict[str, Any]:
        values = list(waits.values())
        hp = [waits[p.key] for p in snap.patients if p.high_priority]
        added = self._ward_loads(snap, option)
        loads = []
        for w in snap.wards.values():
            if w.capacity:
                loads.append(100 * (w.occupied + added.get(w.ward_id, 0)) / w.capacity)
        max_load = max(loads) if loads else None
        over = sum(1 for x in loads if x > 100.0001)
        doctors = snap.ed_doctors_on_shift
        per_doctor = (snap.ed_waiting_for_doctor / doctors) if doctors else None
        staff_actions = sum(l.staff_actions for l in levers)
        moves = sum(1 for l in levers if l.kind == "move_nurse") + sum(
            1 for l in levers if l.kind == "discharge_lounge" and l.details.get("from_ward_id"))
        expected = sum(values) / len(values) if values else 0.0
        hp_wait = sum(hp) / len(hp) if hp else 0.0
        composite = (expected + 2 * hp_wait + 3 * max(0.0, (max_load or 0) - 100)
                     + 20 * staff_actions + 10 * moves)
        priority_inversions = self._priority_inversions(snap, option)
        return {
            "expected_wait_minutes": round(expected),
            "high_priority_wait_minutes": round(hp_wait),
            "high_priority_max_wait_minutes": round(max(hp)) if hp else 0,
            "high_priority_patients": len(hp),
            "placed": len(option["assignments"]),
            "placed_within_1h": sum(1 for a in option["assignments"] if a["expected_wait_minutes"] <= 60),
            "unplaced": len(option["unassigned"]),
            "overflow_placements": sum(a["overflow"] for a in option["assignments"]),
            "max_ward_load_pct": round(max_load) if max_load is not None else None,
            "wards_over_nurse_ratio": over,
            "ed_patients_per_doctor": round(per_doctor, 1) if per_doctor is not None else None,
            "ed_doctors_on_shift": doctors,
            "extra_staff_called": staff_actions,
            "nurse_moves": moves,
            "priority_inversions": priority_inversions,
            "composite": round(composite, 1),
        }

    def _priority_inversions(self, snap, option) -> int:
        """Lower-acuity patients given a bed a waiting higher-acuity patient could use sooner."""
        patients = {p.key: p for p in snap.patients}
        slots = {s.key: s for s in snap.slots}
        got = {a["patient_key"]: a for a in option["assignments"]}
        count = 0
        for hp in (p for p in snap.patients if p.high_priority):
            hp_wait = got[hp.key]["expected_wait_minutes"] if hp.key in got else UNPLACED_WAIT
            for a in option["assignments"]:
                other = patients[a["patient_key"]]
                if other.triage is not None and other.triage <= 2 or other.key == hp.key:
                    continue
                s = slots[a["slot_key"]]
                if compatible(hp, s, snap.wards)[0] and a["expected_wait_minutes"] < hp_wait:
                    count += 1
        return count
