"""The simulated hospital: ED, OPD, inpatient wards, beds, discharge, turnover.

Design notes
------------
* Sim time unit is one minute; t=0 is local midnight (IST) of the start date.
* **Common random numbers.** Everything intrinsic to a patient (complaint,
  triage level, service times, length of stay, the uniforms that later drive
  discharge steps) is drawn once, at arrival, from policy-independent RNG
  streams. Baseline and FlowPilot runs with the same seed therefore see the
  same patients with the same needs; only operational decisions differ.
* Clinical decisions are made by simulated humans in both policies: a nurse
  assigns the triage level, a doctor decides admission and signs the discharge
  order. Policies only change operations (queues, beds, tasks, staffing).
"""

from __future__ import annotations

import math
import random
from collections import defaultdict
from dataclasses import dataclass
from statistics import NormalDist
from typing import TYPE_CHECKING, Any

import simpy

from backend.models import (
    Bed,
    BedCapability,
    BedRequest,
    DischargeChecklist,
    Encounter,
    OpdToken,
    Patient,
    PatientPrecaution,
    Shift,
    Staff,
    Task,
    TriageAssessment,
    Ward,
    WardRule,
)
from backend.models import (
    Hospital as HospitalRow,
)
from backend.sim.arrivals import ArrivalModel, next_arrival
from backend.sim.config import (
    DEFAULT_NURSE_RATIO,
    ISOLATION_BEDS,
    MINUTES_PER_DAY,
    NURSE_RATIOS,
    OPD_DEPARTMENTS,
    SHIFTS,
    STAFFING,
    WARD_AGE,
    WARD_BY_CODE,
    WARD_SEX,
    WARDS,
    DepartmentSpec,
    SimConfig,
    ward_nurses,
)
from backend.sim.metrics import Metrics
from backend.sim.staff import Roster, RosterEntry, ShiftedPool
from backend.sim.synthetic import PersonFactory
from backend.sim.writer import SimWriter

if TYPE_CHECKING:
    from backend.sim.policies import Policy

_NORMAL = NormalDist()

# Uniform draws stored per patient, always generated in this order.
DRAW_KEYS = (
    "transfer", "round", "afternoon", "summary", "pharm", "file", "bill",
    "family", "leave", "clean_lag", "clean", "triage", "admit", "refer",
    "icu", "los", "patience", "doctor", "workup", "triage_time", "precaution",
)

# Share of ED presentations a triage nurse places on infection-control precautions.
PRECAUTION_RATES: dict[str, tuple[str, float]] = {
    "breathlessness": ("airborne", 0.10),  # e.g. suspected TB
    "fever": ("droplet", 0.04),
    "febrile_dengue_like": ("droplet", 0.01),
    "minor": ("contact", 0.01),
    "trauma": ("contact", 0.02),
}

# ED presenting complaints (operational categories, not diagnoses).
# weight, triage distribution P(level 1..5), base admit prob, ward rule, P(ICU | triage<=2)
ED_COMPLAINTS: dict[str, dict[str, Any]] = {
    "fever": dict(w=0.16, triage=(0, .05, .35, .45, .15), admit=.25, ward="MED", icu=0.05),
    "chest_pain": dict(w=0.06, triage=(.10, .35, .40, .15, 0), admit=.45, ward="MED", icu=.22),
    "breathlessness": dict(w=0.08, triage=(.10, .30, .40, .20, 0), admit=.45, ward="MED", icu=.18),
    "abdominal_pain": dict(w=0.11, triage=(0, .10, .40, .40, .10), admit=.30, ward="SURG", icu=.05),
    "trauma": dict(w=0.15, triage=(.05, .20, .35, .30, .10), admit=.30, ward="TRAUMA", icu=.10),
    "labour_pregnancy": dict(w=0.08, triage=(.05, .25, .50, .20, 0), admit=.75, ward="OBG", icu=0),
    "poisoning_bite": dict(w=0.04, triage=(.20, .40, .30, .10, 0), admit=.70, ward="MED", icu=.25),
    "neuro_seizure": dict(w=0.05, triage=(.15, .35, .35, .15, 0), admit=.55, ward="MED", icu=.20),
    "minor": dict(w=0.27, triage=(0, 0, .15, .50, .35), admit=.06, ward="MED", icu=0),
}
DENGUE_LIKE = dict(triage=(0, .08, .40, .42, .10), admit=.22, ward="MED", icu=.03)
OPD_SEEN_BY_MINUTE = 17 * 60  # patients not seen by 17:00 are asked to return tomorrow


def lognormal_from_u(u: float, median: float, sigma: float) -> float:
    """Inverse-CDF lognormal sample from a uniform, so draws stay aligned."""
    u = min(max(u, 1e-6), 1 - 1e-6)
    return median * math.exp(sigma * _NORMAL.inv_cdf(u))


@dataclass(eq=False)
class PatientRec:
    row: Patient
    sex: str
    age: int


@dataclass(eq=False)
class BedRec:
    row: Bed
    ward: str
    stay: Stay | None = None
    reserved_for: AdmitRequest | None = None
    vacated_at: float | None = None
    order_at: float | None = None  # discharge order time of the last occupant (for order -> bed ready)
    pending_plan: bool = False

    @property
    def status(self) -> str:
        return self.row.status


@dataclass(eq=False)
class AdmitRequest:
    seq: int
    patient: PatientRec
    ward: str
    source: str  # "ed" or "opd"
    triage: int | None
    requested_at: float
    los_minutes: float
    u: dict[str, float]
    assigned: simpy.Event
    ed_encounter: Encounter | None = None
    bed: BedRec | None = None
    overflow: bool = False
    pending_plan: bool = False
    retry_after: float = 0.0
    reserved_bed: BedRec | None = None
    row: BedRequest | None = None

    @property
    def waiting(self) -> bool:
        return self.bed is None


@dataclass(eq=False)
class Stay:
    patient: PatientRec
    encounter: Encounter
    bed: BedRec
    ward: str
    admitted_at: float
    fit_at: float
    u: dict[str, float]
    predicted: bool = False
    pharmacy_prepped: simpy.Event | None = None
    order_at: float | None = None
    checklist: DischargeChecklist | None = None
    departed: bool = False


@dataclass
class PoolState:
    pool: ShiftedPool
    present: int = 0
    cover: int = 0  # call-in cover for absences; resets at shift change
    temporary: int = 0  # time-boxed surge support; survives shift change
    shift_token: int = 0

    def apply(self, extra: int = 0) -> None:
        self.pool.set_capacity(self.present + self.cover + self.temporary + extra)


class SimHospital:
    """Owns the SimPy processes, in-memory state, and DB rows of one run."""

    def __init__(
        self,
        env: simpy.Environment,
        config: SimConfig,
        writer: SimWriter,
        policy: Policy,
        *,
        run_id: str,
    ) -> None:
        self.env = env
        self.config = config
        self.writer = writer
        self.policy = policy
        self.run_id = run_id
        self.metrics = Metrics()
        self.arrivals = ArrivalModel(config)

        seed = config.seed
        self.rng_ed_arrivals = random.Random(f"{seed}:ed-arrivals")
        self.rng_opd_arrivals = random.Random(f"{seed}:opd-arrivals")
        self.rng_ed = random.Random(f"{seed}:ed-patients")
        self.rng_opd = random.Random(f"{seed}:opd-patients")
        self.rng_init = random.Random(f"{seed}:initial-census")
        self.rng_staff = random.Random(f"{seed}:staff")
        # Policy decisions (approvals, prediction misses) use their own stream.
        self.rng_policy = random.Random(f"{seed}:policy:{config.policy}")
        abha_rng = random.Random(f"{run_id}:abha")
        self.people_ed = PersonFactory(self.rng_ed, abha_rate=config.abha_rate, abha_rng=abha_rng)
        self.people_opd = PersonFactory(self.rng_opd, abha_rate=config.abha_rate, abha_rng=abha_rng)
        self.people_init = PersonFactory(self.rng_init, abha_rate=config.abha_rate, abha_rng=abha_rng)

        self.hospital_row: HospitalRow | None = None
        self.ward_rows: dict[str, Ward] = {}
        self.beds: dict[str, list[BedRec]] = defaultdict(list)
        self.patients: list[PatientRec] = []
        self.waiting: list[AdmitRequest] = []
        self.census: list[Stay] = []
        self.roster = Roster()
        self.pools: dict[str, PoolState] = {}
        self.opd_pools: dict[str, PoolState] = {}
        self.floats: dict[str, int] = defaultdict(int)
        self.opd_token_counters: dict[tuple[int, str], int] = defaultdict(int)
        self.ed_census = 0
        self._req_seq = 0

    # ------------------------------------------------------------------ setup
    def setup(self) -> HospitalRow:
        w = self.writer
        self.hospital_row = w.create(
            HospitalRow(
                name=f"FlowPilot Synthetic District Hospital, Indore [{self.config.policy}]",
                district="Indore",
                state="Madhya Pradesh",
                facility_code=f"SIM-{self.run_id}",
            )
        )
        hid = self.hospital_row.id
        for spec in WARDS:
            ward = w.create(
                Ward(hospital_id=hid, name=spec.name, ward_type=spec.ward_type, floor=spec.floor)
            )
            self.ward_rows[spec.code] = ward
            for n in range(1, spec.beds + 1):
                bed = Bed(ward_id=ward.id, bed_number=f"{spec.code}-{n:02d}", status="free")
                self.beds[spec.code].append(BedRec(row=w.add(bed), ward=spec.code))
        w.session.flush()
        self._seed_planning_rules()
        self._create_staff()
        self._initial_census()
        w.event(
            "sim.hospital_seeded", 0,
            hospital_id=hid,
            beds={code: len(b) for code, b in self.beds.items()},
            staff=len(self.roster.entries),
            initial_inpatients=len(self.census),
        )
        w.commit()
        return self.hospital_row

    def _seed_planning_rules(self) -> None:
        """Ward rules and isolation rooms the planning agent must respect."""
        for spec in WARDS:
            day, night = NURSE_RATIOS.get(spec.ward_type, DEFAULT_NURSE_RATIO)
            min_age, max_age = WARD_AGE.get(spec.code, (None, None))
            self.writer.add(WardRule(
                ward_id=self.ward_rows[spec.code].id, sex_restriction=WARD_SEX.get(spec.code),
                min_age=min_age, max_age=max_age,
                max_patients_per_nurse_day=day, max_patients_per_nurse_night=night,
                overflow_ward_ids=[self.ward_rows[c].id for c in spec.overflow_to],
            ))
            n_isolation = ISOLATION_BEDS.get(spec.code, 0)
            for bed in self.beds[spec.code][len(self.beds[spec.code]) - n_isolation:]:
                self.writer.add(BedCapability(bed_id=bed.row.id, isolation=True))

    def _create_staff(self) -> None:
        w = self.writer
        hid = self.hospital_row.id
        roles = {
            "ed_doctor": ("doctor", "Emergency"),
            "ed_triage_nurse": ("nurse", "Emergency"),
            "housekeeping": ("housekeeping", "Housekeeping"),
            "pharmacist": ("pharmacist", "Pharmacy"),
            "billing_clerk": ("billing_clerk", "Billing & Records"),
            "bed_manager": ("bed_manager", "Bed Management"),
            "floating_mo": ("doctor", "OPD (floating MO)"),
        }

        def add(pool: str, shift: str, role: str, dept: str) -> None:
            staff = w.create(
                Staff(hospital_id=hid, full_name=self.people_init.staff_name(),
                      role=role, department=dept)
            )
            self.roster.entries.append(RosterEntry(staff.id, pool, shift, dept))

        for pool, by_shift in STAFFING.items():
            for shift, count in by_shift.items():
                if pool == "ward_nurse":
                    for spec in WARDS:
                        for _ in range(ward_nurses(spec, shift)):
                            add(pool, shift, "nurse", spec.code)
                else:
                    role, dept = roles[pool]
                    for _ in range(count):
                        add(pool, shift, role, dept)
        for dept in OPD_DEPARTMENTS:
            for _ in range(dept.doctors):
                add(f"opd:{dept.code}", "morning", "doctor", dept.name)

        for pool in ("ed_doctor", "ed_triage_nurse", "housekeeping", "pharmacist", "billing_clerk"):
            peak = max(STAFFING[pool].values())
            self.pools[pool] = PoolState(ShiftedPool(self.env, pool, peak * 2))
        n_float = STAFFING["floating_mo"]["morning"]
        for dept in OPD_DEPARTMENTS:
            self.opd_pools[dept.code] = PoolState(
                ShiftedPool(self.env, f"opd:{dept.code}", dept.doctors + n_float)
            )

    def _initial_census(self) -> None:
        """Start the run with wards realistically full (no empty-hospital warm-up)."""
        rng = self.rng_init
        for spec in WARDS:
            for bed in self.beds[spec.code][: round(spec.beds * spec.initial_occupancy)]:
                sex, ages = self._ward_demographics(spec.code)
                person = self.people_init.person(
                    on_date=self.config.start_date, sex=sex, age_range=ages
                )
                patient = self._persist_person(person)
                u = {k: rng.random() for k in DRAW_KEYS}
                los = lognormal_from_u(u["los"], spec.los_median_days, spec.los_sigma) * MINUTES_PER_DAY
                elapsed = rng.random() * los
                remaining = max(30.0, los - elapsed)
                encounter = self.writer.create(
                    Encounter(
                        patient_id=patient.row.id, hospital_id=self.hospital_row.id,
                        type="ipd", ward_id=self.ward_rows[spec.code].id,
                        bed_id=bed.row.id, status="admitted",
                        started_at=self.writer.at_utc(-elapsed),
                    )
                )
                self._occupy(bed, patient, encounter, -elapsed, remaining, u, log=False)

    # --------------------------------------------------------------- helpers
    @property
    def now(self) -> float:
        return self.env.now

    def day_of(self, t: float) -> int:
        return int(t // MINUTES_PER_DAY)

    def _ward_demographics(self, code: str) -> tuple[str | None, tuple[int, int] | None]:
        return {
            "MED-M": ("male", None), "MED-F": ("female", None),
            "OBG": ("female", (18, 40)), "PAED": (None, (0, 13)),
        }.get(code, (None, None))

    def _persist_person(self, person) -> PatientRec:
        row = self.writer.create(
            Patient(
                hospital_id=self.hospital_row.id, abha_id=person.abha_id,
                full_name=person.full_name, date_of_birth=person.date_of_birth,
                sex=person.sex, address=person.address, is_synthetic=True,
            )
        )
        rec = PatientRec(row=row, sex=person.sex, age=person.age_years)
        self.patients.append(rec)
        return rec

    def _new_or_returning(self, rng: random.Random, factory: PersonFactory, *, sex=None,
                          age_range=None, adult=False) -> tuple[PatientRec, bool]:
        """Pick a returning patient (unconstrained visits only) or create one."""
        returning = rng.random() < self.config.returning_patient_rate
        pick = rng.random()
        if returning and sex is None and age_range is None and self.patients:
            rec = self.patients[int(pick * len(self.patients))]
            if not adult or rec.age >= 14:
                return rec, True
        person = factory.person(on_date=self.config.start_date, sex=sex, age_range=age_range)
        if adult and person.age_years < 14:
            person = factory.person(on_date=self.config.start_date, sex=sex, age_range=(14, 75))
        return self._persist_person(person), False

    def resolve_ward(self, rule: str, patient: PatientRec, u_icu: float, icu_p: float,
                     triage: int | None) -> str:
        if triage is not None and triage <= 2 and u_icu < icu_p:
            return "ICU"
        if rule in ("MED", "MED-*"):
            if patient.age < 14:
                return "PAED"
            return "MED-F" if patient.sex == "female" else "MED-M"
        if rule == "TRAUMA":
            return "ORTHO" if u_icu > 0.4 else "SURG"
        return rule

    def set_bed_status(self, bed: BedRec, status: str, *, expected_free_at: float | None = None) -> None:
        old = bed.row.status
        bed.row.status = status
        bed.row.expected_free_at = (
            self.writer.at_utc(expected_free_at) if expected_free_at is not None else None
        )
        if status in ("free", "cleaning"):
            bed.row.current_patient_id = None
        self.writer.event(
            "bed.status_changed", self.now, bed_id=bed.row.id, bed_number=bed.row.bed_number,
            ward=bed.ward, old=old, new=status,
            expected_free_at=self.writer.at(expected_free_at).isoformat(timespec="minutes")
            if expected_free_at is not None else None,
        )

    def free_beds(self, ward: str) -> list[BedRec]:
        return [b for b in self.beds[ward]
                if b.row.status == "free" and b.reserved_for is None and not b.pending_plan]

    def freeing_beds(self, ward: str) -> list[BedRec]:
        """Beds whose occupant has a discharge order or that are being cleaned."""
        return [b for b in self.beds[ward]
                if b.row.status in ("freeing", "cleaning") and b.reserved_for is None
                and not b.pending_plan]

    def create_task(self, task_type: str, description: str, *, encounter=None, bed=None,
                    created_by: str = "ward_staff") -> Task:
        task = self.writer.create(
            Task(hospital_id=self.hospital_row.id, type=task_type, status="open",
                 description=description,
                 encounter_id=encounter.id if encounter is not None else None,
                 bed_id=bed.row.id if bed is not None else None,
                 due_at=self.writer.at_utc(self.now + 60))
        )
        self.writer.event("task.created", self.now, task_id=task.id, type=task_type,
                          bed_id=task.bed_id, encounter_id=task.encounter_id,
                          created_by=created_by)
        return task

    def complete_task(self, task: Task) -> None:
        task.status = "done"
        self.writer.event("task.completed", self.now, task_id=task.id, type=task.type)

    def use_pool(self, name: str, minutes: float, priority: float = 0.0):
        """Generator: queue for a staff pool, hold it for ``minutes``."""
        with self.pools[name].pool.request(priority) as req:
            yield req
            yield self.env.timeout(minutes)

    # --------------------------------------------------------------- start
    def start(self) -> None:
        env = self.env
        env.process(self._shift_manager())
        env.process(self._ed_arrivals())
        env.process(self._opd_arrivals())
        env.process(self._snapshots())
        env.process(self._commit_loop())
        for stay in list(self.census):
            env.process(self._ipd_stay(stay))
        self.policy.start(self)

    def _commit_loop(self):
        while True:
            yield self.env.timeout(self.config.commit_every_minutes)
            self.writer.commit()

    # -------------------------------------------------------------- staffing
    def _shift_manager(self):
        # Night shift that began at 20:00 the evening before t=0.
        self._start_shift("night", 0, starts_offset=-4 * 60)
        boundaries = sorted((start, name) for name, (start, _) in SHIFTS.items())
        day = 0
        while True:
            for start, name in boundaries:
                t = day * MINUTES_PER_DAY + start
                if t > self.now:
                    yield self.env.timeout(t - self.now)
                if t >= self.now:
                    self._start_shift(name, day)
            day += 1

    def _start_shift(self, shift: str, day: int, starts_offset: float | None = None) -> None:
        start_min, end_min = SHIFTS[shift]
        start_t = day * MINUTES_PER_DAY + start_min if starts_offset is None else starts_offset
        end_t = start_t + (end_min - start_min)
        absent_by_pool: dict[str, int] = defaultdict(int)
        rostered_by_pool: dict[str, int] = defaultdict(int)
        for entry in self.roster.entries:
            if entry.shift != shift:
                continue
            absent = self.rng_staff.random() < self.config.staff_absence_rate
            rostered_by_pool[entry.pool] += 1
            absent_by_pool[entry.pool] += absent
            ward = self.ward_rows.get(entry.department or "")
            self.writer.add(Shift(
                staff_id=entry.staff_id, ward_id=ward.id if ward else None,
                starts_at=self.writer.at_utc(start_t), ends_at=self.writer.at_utc(end_t),
                status="absent" if absent else "present",
            ))
            if absent:
                self.writer.event("staff.absent", self.now, staff_id=entry.staff_id,
                                  pool=entry.pool, shift=shift)
        self.metrics.shifts_rostered += sum(rostered_by_pool.values())
        self.metrics.shifts_absent += sum(absent_by_pool.values())

        for name, state in self.pools.items():
            state.present = rostered_by_pool[name] - absent_by_pool[name]
            state.cover = 0
            state.shift_token += 1
            state.apply()
        if shift == "morning":
            floats_present = rostered_by_pool["floating_mo"] - absent_by_pool["floating_mo"]
            self.floats.clear()
            self.policy.assign_floating_mos(self, floats_present)
            # OPD consultants trickle in between 08:10 and 09:00.
            for dept in OPD_DEPARTMENTS:
                self.opd_pools[dept.code].present = 0
                present = rostered_by_pool[f"opd:{dept.code}"] - absent_by_pool[f"opd:{dept.code}"]
                for _ in range(present):
                    self.env.process(self._opd_doctor_arrives(dept.code, 10 + 50 * self.rng_staff.random()))
            self.apply_opd_capacity()
        elif shift == "night":
            # OPD has long closed by 20:00; doctors who were still clearing
            # their queue finish the patient in front of them, then leave.
            for state in self.opd_pools.values():
                state.present = 0
            self.floats.clear()
            self.apply_opd_capacity()

        self.writer.event(
            "staff.shift_started", self.now, shift=shift,
            on_duty={p: rostered_by_pool[p] - absent_by_pool[p] for p in sorted(rostered_by_pool)},
            absent={p: n for p, n in sorted(absent_by_pool.items()) if n},
        )
        for name in self.pools:
            if absent_by_pool[name]:
                self.policy.on_absences(self, name, shift, absent_by_pool[name])

    def _opd_doctor_arrives(self, dept: str, delay: float):
        yield self.env.timeout(delay)
        self.opd_pools[dept].present += 1
        self.apply_opd_capacity()

    def apply_opd_capacity(self) -> None:
        for code, state in self.opd_pools.items():
            state.apply(self.floats.get(code, 0))

    def add_cover(self, pool: str, n: int, shift_token: int) -> int:
        state = self.pools[pool]
        if state.shift_token != shift_token or n <= 0:
            return 0
        state.cover += n
        state.apply()
        self.metrics.covers_filled += n
        return n

    def add_temporary_staff(self, pool: str, n: int, minutes: float):
        """Generator: add ``n`` staff to a pool for ``minutes``."""
        state = self.pools[pool]
        state.temporary += n
        state.apply()
        yield self.env.timeout(minutes)
        state.temporary -= n
        state.apply()

    # -------------------------------------------------------------------- ED
    def _ed_arrivals(self):
        rate, rate_max = self.arrivals.ed_rate, self.arrivals.ed_rate_max()
        while True:
            t = next_arrival(self.rng_ed_arrivals, self.now, rate, rate_max)
            yield self.env.timeout(t - self.now)
            self.env.process(self._ed_patient())

    def _ed_patient(self):
        env, rng, m = self.env, self.rng_ed, self.metrics
        arrived = self.now
        # ---- intrinsic draws (fixed order, policy independent)
        dengue = rng.random() < self.arrivals.dengue_share(arrived)
        complaint_u = rng.random()
        u = {k: rng.random() for k in DRAW_KEYS}
        if dengue:
            complaint, spec = "febrile_dengue_like", DENGUE_LIKE
        else:
            acc = 0.0
            complaint, spec = "minor", ED_COMPLAINTS["minor"]
            for name, s in ED_COMPLAINTS.items():
                acc += s["w"]
                if complaint_u < acc:
                    complaint, spec = name, s
                    break
        if complaint == "labour_pregnancy":
            patient, returning = self._new_or_returning(rng, self.people_ed, sex="female", age_range=(18, 38))
        else:
            patient, returning = self._new_or_returning(rng, self.people_ed)
        triage = 1 + _choose(spec["triage"], u["triage"])
        admit_p = spec["admit"] + {1: .40, 2: .20, 3: 0, 4: -.10, 5: -.15}[triage]
        if triage <= 2 and u["refer"] < 0.18 and u["admit"] >= min(0.95, admit_p):
            disposition = "referred"
        elif u["admit"] < min(0.95, max(0.02, admit_p)):
            disposition = "admit"
        else:
            disposition = "home"
        ward = self.resolve_ward(spec["ward"], patient, u["icu"], spec["icu"], triage)
        ward_spec = WARD_BY_CODE[ward]
        los = min(30 * MINUTES_PER_DAY, lognormal_from_u(
            u["los"], ward_spec.los_median_days, ward_spec.los_sigma) * MINUTES_PER_DAY)
        patience = (
            lognormal_from_u(u["patience"], 180 if triage >= 4 else 360, 0.6)
            if triage >= 3 else math.inf
        )
        if triage <= 2:
            doctor_min = 30 + 30 * u["doctor"]
        elif dengue:
            doctor_min = 6 + 8 * u["doctor"]  # fever-desk assessment during the surge
        else:
            doctor_min = 8 + 22 * u["doctor"]
        workup_min = 30 + 150 * u["workup"]

        # ---- arrival
        m.ed_arrivals += 1
        m.ed_dengue_like += dengue
        self.ed_census += 1
        enc = self.writer.create(Encounter(
            patient_id=patient.row.id, hospital_id=self.hospital_row.id, type="ed",
            status="waiting_triage", started_at=self.writer.at_utc(arrived),
        ))
        self.writer.event("ed.arrival", arrived, encounter_id=enc.id, patient_id=patient.row.id,
                          returning=returning, presenting_complaint=complaint,
                          surge_related=dengue)

        # ---- triage by a nurse (FCFS in every policy)
        yield env.process(self.use_pool("ed_triage_nurse", 3 + 5 * u["triage_time"]))
        enc.status = "waiting_doctor"
        self.writer.add(TriageAssessment(
            encounter_id=enc.id, level=triage, assessed_by_role="nurse",
            assessed_at=self.writer.at_utc(self.now),
        ))
        precaution, rate = PRECAUTION_RATES.get(complaint, (None, 0.0))
        if precaution and u["precaution"] < rate:
            self.writer.add(PatientPrecaution(
                patient_id=patient.row.id, encounter_id=enc.id, precaution=precaution,
                set_by_role="nurse",
            ))
        self.writer.event("ed.triaged", self.now, encounter_id=enc.id, triage_level=triage,
                          triaged_by="nurse")

        # ---- wait for an ED doctor; low-acuity patients may give up
        req = self.pools["ed_doctor"].pool.request(self.policy.ed_priority(triage, arrived))
        yield req | env.timeout(patience)
        if not req.triggered:
            req.cancel()
            m.ed_lwbs += 1
            self.ed_census -= 1
            enc.status, enc.ended_at = "left_without_being_seen", self.writer.at_utc(self.now)
            self.writer.event("ed.left_without_being_seen", self.now, encounter_id=enc.id,
                              waited_minutes=round(self.now - arrived, 1), triage_level=triage)
            return
        m.ed_door_to_doctor.append(self.now - arrived)
        enc.status = "with_doctor"
        self.writer.event("ed.seen_by_doctor", self.now, encounter_id=enc.id,
                          door_to_doctor_minutes=round(self.now - arrived, 1))
        yield env.timeout(doctor_min)
        self.pools["ed_doctor"].pool.resource.release(req)
        enc.status = "workup"
        yield env.timeout(workup_min)

        self.writer.event("ed.disposition", self.now, encounter_id=enc.id,
                          disposition=disposition, decided_by="doctor",
                          target_ward=ward if disposition == "admit" else None)
        if disposition != "admit":
            if disposition == "home":
                m.ed_discharged_home += 1
            else:
                m.ed_referred += 1
            self._close_ed(enc, arrived, "discharged" if disposition == "home" else "referred")
            return

        m.ed_admitted += 1
        enc.status = "boarding"
        decided = self.now
        request = self.request_bed(patient, ward, "ed", triage, los, u, ed_encounter=enc)
        yield request.assigned
        yield from self._transfer_and_admit(request)
        m.ed_boarding.append(self.now - decided)
        if triage <= 2:
            m.ed_boarding_high_priority.append(self.now - decided)
        self._close_ed(enc, arrived, "admitted")

    def _close_ed(self, enc: Encounter, arrived: float, status: str) -> None:
        self.ed_census -= 1
        self.metrics.ed_length_of_stay.append(self.now - arrived)
        enc.status, enc.ended_at = status, self.writer.at_utc(self.now)

    # ------------------------------------------------------------------- OPD
    def _opd_arrivals(self):
        rate, rate_max = self.arrivals.opd_rate, self.arrivals.opd_rate_max()
        while True:
            t = next_arrival(self.rng_opd_arrivals, self.now, rate, rate_max)
            yield self.env.timeout(t - self.now)
            self.env.process(self._opd_patient())

    def _pick_department(self, u: float) -> DepartmentSpec:
        acc = 0.0
        for dept in OPD_DEPARTMENTS:
            acc += dept.share
            if u < acc:
                return dept
        return OPD_DEPARTMENTS[0]

    def _opd_patient(self):
        rng, m = self.rng_opd, self.metrics
        arrived = self.now
        dept = self._pick_department(rng.random())
        consult_min = rng.gammavariate(2.0, dept.consult_minutes / 2.0)
        admit_rate = dept.admit_rate
        if dept.code in ("MED", "PAED"):
            admit_rate += self.config.surge_opd_extra_admit_rate * self.arrivals.surge_level(arrived)
        admit = rng.random() < admit_rate
        u = {k: rng.random() for k in DRAW_KEYS}
        if dept.code == "PAED":
            patient, returning = self._new_or_returning(rng, self.people_opd, age_range=(0, 13))
        elif dept.code == "OBG":
            patient, returning = self._new_or_returning(rng, self.people_opd, sex="female", age_range=(16, 45))
        else:
            patient, returning = self._new_or_returning(
                rng, self.people_opd, adult=dept.code in ("MED", "SURG", "ORTHO", "PSY", "CHEST"))

        day = self.day_of(arrived)
        self.opd_token_counters[(day, dept.code)] += 1
        token_no = f"{dept.code}-{self.opd_token_counters[(day, dept.code)]:04d}"
        enc = self.writer.create(Encounter(
            patient_id=patient.row.id, hospital_id=self.hospital_row.id, type="opd",
            status="waiting", started_at=self.writer.at_utc(arrived),
        ))
        token = self.writer.add(OpdToken(
            encounter_id=enc.id, token_number=token_no, department=dept.name,
            status="waiting", issued_at=self.writer.at_utc(arrived),
        ))
        m.opd_visits += 1
        m.opd_visits_by_day[day] += 1
        self.writer.event("opd.token_issued", arrived, encounter_id=enc.id,
                          patient_id=patient.row.id, token=token_no, department=dept.code,
                          returning=returning)

        give_up_at = day * MINUTES_PER_DAY + OPD_SEEN_BY_MINUTE
        with self.opd_pools[dept.code].pool.request(0) as req:
            yield req | self.env.timeout(max(0.0, give_up_at - arrived))
            if not req.triggered:
                m.opd_unseen += 1
                token.status = "not_seen"
                enc.status, enc.ended_at = "not_seen", self.writer.at_utc(self.now)
                self.writer.event("opd.not_seen", self.now, encounter_id=enc.id, token=token_no,
                                  department=dept.code, waited_minutes=round(self.now - arrived, 1),
                                  reason="no doctor available before OPD close")
                return
            token.status, token.called_at = "called", self.writer.at_utc(self.now)
            enc.status = "in_consultation"
            m.opd_wait[dept.code].append(self.now - arrived)
            self.writer.event("opd.consult_started", self.now, encounter_id=enc.id,
                              token=token_no, department=dept.code,
                              wait_minutes=round(self.now - arrived, 1))
            yield self.env.timeout(consult_min)
        token.status = "completed"
        enc.status, enc.ended_at = "completed", self.writer.at_utc(self.now)
        m.opd_last_consult_minute[day] = max(m.opd_last_consult_minute.get(day, 0), self.now)
        self.writer.event("opd.consult_completed", self.now, encounter_id=enc.id,
                          token=token_no, department=dept.code,
                          admission_advised=admit)
        if admit and dept.admit_ward:
            ward = self.resolve_ward(dept.admit_ward, patient, 1.0, 0.0, None)
            spec = WARD_BY_CODE[ward]
            los = lognormal_from_u(u["los"], spec.los_median_days, spec.los_sigma) * MINUTES_PER_DAY
            request = self.request_bed(patient, ward, "opd", None, los, u)
            yield request.assigned
            yield from self._transfer_and_admit(request)
            m.admit_wait_elective.append(self.now - request.requested_at)

    # ------------------------------------------------------------------ beds
    def request_bed(self, patient: PatientRec, ward: str, source: str, triage: int | None,
                    los: float, u: dict[str, float], ed_encounter: Encounter | None = None) -> AdmitRequest:
        self._req_seq += 1
        req = AdmitRequest(
            seq=self._req_seq, patient=patient, ward=ward, source=source, triage=triage,
            requested_at=self.now, los_minutes=los, u=u, assigned=self.env.event(),
            ed_encounter=ed_encounter,
        )
        req.row = self.writer.create(BedRequest(
            hospital_id=self.hospital_row.id, patient_id=patient.row.id,
            encounter_id=ed_encounter.id if ed_encounter is not None else None,
            requested_ward_id=self.ward_rows[ward].id, source=source, status="waiting",
            requested_at=self.writer.at_utc(self.now),
        ))
        self.waiting.append(req)
        self.metrics.peak_boarding_queue = max(self.metrics.peak_boarding_queue, len(self.waiting))
        self.writer.event("bed.requested", self.now, request=req.seq, patient_id=patient.row.id,
                          ward=ward, source=source, triage_level=triage)
        self.policy.on_admit_request(self, req)
        return req

    def assign_bed(self, req: AdmitRequest, bed: BedRec, *, by: str, overflow: bool = False) -> bool:
        """Allocate a free bed to a waiting request. Returns False if stale."""
        if not req.waiting or bed.row.status != "free" or bed.stay is not None:
            return False
        if bed.reserved_for is not None and bed.reserved_for is not req:
            return False
        bed.reserved_for = None
        if req.reserved_bed is not None and req.reserved_bed is not bed:
            req.reserved_bed.reserved_for = None
        req.reserved_bed = None
        req.bed = bed
        req.overflow = overflow
        self.waiting.remove(req)
        if req.row is not None:
            req.row.status, req.row.assigned_bed_id = "assigned", bed.row.id
            req.row.assigned_at = self.writer.at_utc(self.now)
        self.set_bed_status(bed, "reserved")
        bed.row.current_patient_id = req.patient.row.id
        self.writer.event("bed.assigned", self.now, request=req.seq, bed_id=bed.row.id,
                          bed_number=bed.row.bed_number, ward=bed.ward,
                          requested_ward=req.ward, overflow=overflow, assigned_by=by,
                          waited_minutes=round(self.now - req.requested_at, 1))
        if overflow:
            self.metrics.overflow_placements += 1
        req.assigned.succeed()
        return True

    def reserve_upcoming(self, req: AdmitRequest, bed: BedRec) -> None:
        """Hold a bed that is about to free up for a specific waiting patient."""
        bed.reserved_for = req
        req.reserved_bed = bed
        self.writer.event("bed.pre_assigned", self.now, request=req.seq, bed_id=bed.row.id,
                          bed_number=bed.row.bed_number, ward=bed.ward)

    def _transfer_and_admit(self, req: AdmitRequest):
        yield self.env.timeout(self.policy.transfer_minutes(self, req))
        bed = req.bed
        enc = self.writer.create(Encounter(
            patient_id=req.patient.row.id, hospital_id=self.hospital_row.id, type="ipd",
            ward_id=self.ward_rows[bed.ward].id, bed_id=bed.row.id, status="admitted",
            started_at=self.writer.at_utc(self.now),
        ))
        self.metrics.admissions += 1
        if req.row is not None:
            req.row.status = "admitted"
        if req.source == "opd":
            self.metrics.elective_admissions += 1
        stay = self._occupy(bed, req.patient, enc, self.now, req.los_minutes, req.u, log=True)
        self.env.process(self._ipd_stay(stay))

    def _occupy(self, bed: BedRec, patient: PatientRec, enc: Encounter, admitted_at: float,
                remaining: float, u: dict[str, float], *, log: bool) -> Stay:
        stay = Stay(patient=patient, encounter=enc, bed=bed, ward=bed.ward,
                    admitted_at=admitted_at, fit_at=self.now + remaining, u=u)
        bed.stay = stay
        bed.row.current_patient_id = patient.row.id
        if log:
            self.set_bed_status(bed, "occupied")
            self.writer.event("ipd.admitted", self.now, encounter_id=enc.id,
                              patient_id=patient.row.id, ward=bed.ward, bed_id=bed.row.id)
        else:
            bed.row.status = "occupied"
        self.census.append(stay)
        return stay

    def bed_ready(self, bed: BedRec) -> None:
        self.set_bed_status(bed, "free")
        if bed.vacated_at is not None:
            self.metrics.bed_turnaround.append(self.now - bed.vacated_at)
            bed.vacated_at = None
        if bed.order_at is not None:
            self.metrics.discharge_order_to_bed_ready.append(self.now - bed.order_at)
            bed.order_at = None
        reserved = bed.reserved_for
        if reserved is not None:
            if reserved.waiting:
                self.assign_bed(reserved, bed, by="pre_assignment",
                                overflow=bed.ward != reserved.ward)
                return
            bed.reserved_for = None
        self.policy.on_bed_ready(self, bed)

    # ------------------------------------------------------------- discharge
    def discharge_order_time(self, stay: Stay) -> float:
        """When the treating doctor signs the order, given clinical fitness."""
        fit = max(stay.fit_at, self.now)
        day, minute = self.day_of(fit), fit % MINUTES_PER_DAY
        round_start, round_end = 9 * 60, 12 * 60 + 30
        offset = self.policy.round_offset(self, stay)
        if minute < round_end:
            return max(fit, day * MINUTES_PER_DAY + round_start + offset)
        if minute < 16 * 60 and stay.u["afternoon"] < 0.25:
            return fit + 30 + 60 * stay.u["round"]  # occasional afternoon order
        return (day + 1) * MINUTES_PER_DAY + round_start + offset

    def _ipd_stay(self, stay: Stay):
        env = self.env
        yield env.timeout(max(0.0, self.discharge_order_time(stay) - self.now))
        stay.order_at = self.now
        if stay.checklist is None:
            stay.checklist = self.writer.create(DischargeChecklist(
                encounter_id=stay.encounter.id, created_by_agent="ward_staff",
                items=[{"item": i, "done": False} for i in
                       ("discharge_summary", "pharmacy_tto", "billing_clearance", "family_informed")],
            ))
        stay.encounter.status = "discharge_ordered"
        self.writer.event("ipd.discharge_ordered", self.now, encounter_id=stay.encounter.id,
                          ward=stay.ward, bed_id=stay.bed.row.id, signed_by="doctor",
                          predicted=stay.predicted)
        self.policy.on_discharge_ordered(self, stay)
        yield env.process(self.policy.discharge_workflow(self, stay))

        ready = self.now
        minute = ready % MINUTES_PER_DAY
        if minute >= 20 * 60 or minute < 7 * 60:
            # Families do not travel at night: the patient leaves next morning.
            next_day = self.day_of(ready) + (1 if minute >= 20 * 60 else 0)
            leave = next_day * MINUTES_PER_DAY + 8 * 60 + 90 * stay.u["leave"]
            self.metrics.overnight_discharge_delays += 1
            self.writer.event("ipd.discharge_delayed_overnight", self.now,
                              encounter_id=stay.encounter.id, ward=stay.ward)
            yield env.timeout(leave - self.now)
        self._depart(stay)

    def mark_checklist(self, stay: Stay, item: str) -> None:
        if stay.checklist is None:
            return
        stay.checklist.items = [
            {**i, "done": True, "at": self.writer.at(self.now).isoformat(timespec="minutes")}
            if i["item"] == item else i for i in stay.checklist.items
        ]
        self.writer.event("discharge.step_completed", self.now,
                          encounter_id=stay.encounter.id, step=item)

    def _depart(self, stay: Stay) -> None:
        m = self.metrics
        stay.departed = True
        self.census.remove(stay)
        m.discharges += 1
        m.length_of_stay_days.append((self.now - stay.admitted_at) / MINUTES_PER_DAY)
        m.order_to_departure.append(self.now - stay.order_at)
        m.fit_to_departure.append(self.now - stay.fit_at)
        m.departure_hours.append((self.now % MINUTES_PER_DAY) / 60)
        if stay.checklist is not None:
            stay.checklist.status = "completed"
        stay.encounter.status, stay.encounter.ended_at = "discharged", self.writer.at_utc(self.now)
        self.writer.event("ipd.discharged", self.now, encounter_id=stay.encounter.id,
                          ward=stay.ward, bed_id=stay.bed.row.id,
                          order_to_departure_minutes=round(self.now - stay.order_at, 1))
        bed = stay.bed
        bed.stay = None
        bed.vacated_at = self.now
        bed.order_at = stay.order_at
        self.set_bed_status(bed, "cleaning")
        self.env.process(self._turnover(bed, stay.u))

    def _turnover(self, bed: BedRec, u: dict[str, float]):
        lag = self.policy.cleaning_report_lag(self, u["clean_lag"])
        yield self.env.timeout(lag)
        self.metrics.cleaning_report_lag.append(lag)
        task = self.create_task("cleaning", f"Terminal clean of bed {bed.row.bed_number}", bed=bed,
                                created_by=self.policy.cleaning_task_creator)
        with self.pools["housekeeping"].pool.request(self.policy.cleaning_priority(self, bed)) as req:
            yield req
            task.status = "in_progress"
            yield self.env.timeout(25 + 20 * u["clean"])
        self.complete_task(task)
        self.bed_ready(bed)

    # ------------------------------------------------------------- snapshots
    def occupancy(self) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {}
        for code, beds in self.beds.items():
            counts: dict[str, int] = defaultdict(int)
            for b in beds:
                counts[b.row.status] += 1
            out[code] = dict(counts)
        return out

    def _snapshots(self):
        total_beds = sum(len(b) for b in self.beds.values())
        while True:
            occ = self.occupancy()
            occupied = sum(c.get("occupied", 0) + c.get("freeing", 0) for c in occ.values())
            self.metrics.occupancy_samples.append(occupied / total_beds)
            self.metrics.boarding_queue_samples.append(len(self.waiting))
            self.writer.event(
                "sim.metrics_snapshot", self.now,
                bed_status_by_ward=occ,
                occupancy_pct=round(100 * occupied / total_beds, 1),
                waiting_for_bed=len(self.waiting),
                ed_census=self.ed_census,
                ed_doctor_queue=self.pools["ed_doctor"].pool.queue_length,
                opd_queue={c: s.pool.queue_length for c, s in self.opd_pools.items()},
                staff_on_duty={n: s.pool.capacity for n, s in self.pools.items()},
                surge_level=round(self.arrivals.surge_level(self.now), 2),
            )
            yield self.env.timeout(self.config.snapshot_every_minutes)


def _choose(probs, u: float) -> int:
    acc = 0.0
    total = sum(probs)
    for i, p in enumerate(probs):
        acc += p / total
        if u < acc:
            return i
    return len(probs) - 1
