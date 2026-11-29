"""Build a ``PlanningSnapshot`` from the database, with optional what-if overrides."""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.agents.bed_agent import IST, as_utc, bed_agent
from backend.agents.planning_agent import BedSlot, PlanningSnapshot, WaitingPatient, WardState
from backend.models import (
    Bed,
    BedCapability,
    BedRequest,
    Encounter,
    Patient,
    PatientPrecaution,
    Shift,
    Staff,
    TriageAssessment,
    Ward,
    WardRule,
)
from backend.services.hospital_state import HospitalContext, forecast_inputs

DEFAULT_RATIOS = {"icu": (2, 3), "paediatrics": (10, 14), "obstetrics": (10, 14)}
DEFAULT_RATIO = (12, 16)
MIN_DISCHARGE_PROBABILITY = 0.5  # forecast beds used as slots must be likely within 8 h
HYPOTHETICAL_TRIAGE_MIX = ((1, .05), (2, .25), (3, .45), (4, .20), (5, .05))
HYPOTHETICAL_WARD_MIX = {"medicine": .44, "surgery": .14, "orthopaedics": .09,
                         "paediatrics": .08, "obstetrics": .17, "icu": .08}


@dataclass
class Scenario:
    """What-if overrides from the manager ("30 waiting, 5 beds free, 2 doctors off")."""

    waiting_patients: int | None = None
    free_beds: int | None = None
    doctors_unavailable: int | None = None
    nurses_unavailable: int | None = None

    def active(self) -> dict[str, int]:
        return {k: v for k, v in self.__dict__.items() if v is not None}


def note(en: str, hi: str) -> dict[str, str]:
    """Snapshot notes are shown to managers in English or Hindi."""
    return {"en": en, "hi": hi}


def current_shift(now: datetime) -> str:
    t = now.astimezone(IST).time()
    if time(8) <= t < time(14):
        return "morning"
    if time(14) <= t < time(20):
        return "evening"
    return "night"


def _age(dob: str | None, on: date) -> int | None:
    if not dob:
        return None
    born = date.fromisoformat(dob)
    return on.year - born.year - ((on.month, on.day) < (born.month, born.day))


def _default_rule(ward: Ward) -> dict[str, Any]:
    name = ward.name.lower()
    sex = "male" if "(male)" in name else "female" if "(female)" in name or ward.ward_type == "obstetrics" else None
    day, night = DEFAULT_RATIOS.get(ward.ward_type, DEFAULT_RATIO)
    return {"sex_restriction": sex, "min_age": None,
            "max_age": 13 if ward.ward_type == "paediatrics" else None,
            "max_patients_per_nurse_day": day, "max_patients_per_nurse_night": night,
            "overflow_ward_ids": []}


def build_snapshot(db: Session, ctx: HospitalContext, scenario: Scenario | None = None) -> PlanningSnapshot:
    scenario = scenario or Scenario()
    hid, now = ctx.hospital.id, ctx.now
    shift = current_shift(now)
    night = shift == "night"
    notes: list[dict[str, str]] = []

    wards = list(db.scalars(select(Ward).where(Ward.hospital_id == hid).order_by(Ward.id)))
    ward_ids = [w.id for w in wards]
    rules = {r.ward_id: r for r in db.scalars(select(WardRule).where(WardRule.ward_id.in_(ward_ids)))}
    beds = list(db.scalars(select(Bed).where(Bed.ward_id.in_(ward_ids))))
    isolation_beds = set(db.scalars(select(BedCapability.bed_id).where(
        BedCapability.bed_id.in_([b.id for b in beds]), BedCapability.isolation.is_(True))))
    pre_assigned = set(db.scalars(select(BedRequest.assigned_bed_id).where(
        BedRequest.hospital_id == hid, BedRequest.status == "assigned",
        BedRequest.assigned_bed_id.is_not(None))))

    # -- staff on shift (from Shift rows that cover "now")
    shifts = db.execute(select(Shift, Staff).join(Staff, Shift.staff_id == Staff.id).where(
        Staff.hospital_id == hid, Shift.starts_at <= now, Shift.ends_at > now)).all()
    nurses_present: dict[int, int] = {}
    nurses_rostered: dict[int, int] = {}
    ed_present = ed_rostered = 0
    for sh, staff in shifts:
        if staff.role == "nurse" and sh.ward_id is not None:
            nurses_rostered[sh.ward_id] = nurses_rostered.get(sh.ward_id, 0) + 1
            if sh.status == "present":
                nurses_present[sh.ward_id] = nurses_present.get(sh.ward_id, 0) + 1
        elif staff.role == "doctor" and staff.department == "Emergency":
            ed_rostered += 1
            ed_present += sh.status == "present"
    staffing_known = bool(shifts)
    if not staffing_known:
        notes.append(note("No shift data for now: nurse-ratio limits and ED doctor numbers are unknown.",
                          "इस समय की शिफ़्ट जानकारी नहीं है: नर्स-अनुपात सीमा और ED डॉक्टरों की संख्या अज्ञात है।"))

    states: dict[int, WardState] = {}
    for w in wards:
        rule = rules.get(w.id)
        r = ({c: getattr(rule, c) for c in _default_rule(w)} if rule else _default_rule(w))
        ward_beds = [b for b in beds if b.ward_id == w.id]
        states[w.id] = WardState(
            ward_id=w.id, name=w.name, ward_type=w.ward_type, beds_total=len(ward_beds),
            occupied=sum(b.status in ("occupied", "freeing", "reserved") for b in ward_beds),
            ratio=r["max_patients_per_nurse_night"] if night else r["max_patients_per_nurse_day"],
            nurses_on_shift=nurses_present.get(w.id, 0) if staffing_known else None,
            nurses_rostered=nurses_rostered.get(w.id, 0) if staffing_known else None,
            sex_restriction=r["sex_restriction"], min_age=r["min_age"], max_age=r["max_age"],
            overflow_ward_ids=list(r["overflow_ward_ids"] or []),
        )

    # -- bed slots: free now, being cleaned, or likely to free within 8 h
    contexts, history = forecast_inputs(db, ctx)
    forecast = {f.bed_id: f for f in bed_agent.forecast(contexts, now, history).beds}
    discharge_encounters = {e.bed_id: e.id for e in db.scalars(select(Encounter).where(
        Encounter.hospital_id == hid, Encounter.type == "ipd", Encounter.ended_at.is_(None),
        Encounter.status == "discharge_ordered"))}
    slots: list[BedSlot] = []
    for b in beds:
        if b.id in pre_assigned:
            continue
        iso = b.id in isolation_beds
        if b.status == "free":
            slots.append(BedSlot(f"bed-{b.id}", b.bed_number, b.ward_id, "free", 0.0, 1.0, iso, b.id))
            continue
        f = forecast.get(b.id)
        if f is None or f.expected_free_at is None:
            continue
        ready = max(0.0, (f.expected_free_at - now).total_seconds() / 60)
        if b.status == "cleaning":
            slots.append(BedSlot(f"bed-{b.id}", b.bed_number, b.ward_id, "cleaning", ready,
                                 max(f.probabilities[2], 0.8), iso, b.id))
        elif f.probabilities[8] >= MIN_DISCHARGE_PROBABILITY and b.status in ("occupied", "freeing"):
            slots.append(BedSlot(f"bed-{b.id}", b.bed_number, b.ward_id, "discharge", ready,
                                 f.probabilities[8], iso, b.id,
                                 discharge_encounter_id=discharge_encounters.get(b.id)))

    # -- patients waiting for a bed
    requests = list(db.scalars(select(BedRequest).where(
        BedRequest.hospital_id == hid, BedRequest.status == "waiting")))
    patients = {p.id: p for p in db.scalars(select(Patient).where(
        Patient.id.in_({r.patient_id for r in requests})))}
    triage = {}
    for t in db.scalars(select(TriageAssessment).where(TriageAssessment.encounter_id.in_(
            [r.encounter_id for r in requests if r.encounter_id])).order_by(TriageAssessment.assessed_at)):
        triage[t.encounter_id] = t.level
    precautions = {pp.patient_id: pp.precaution for pp in db.scalars(select(PatientPrecaution).where(
        PatientPrecaution.patient_id.in_(list(patients)), PatientPrecaution.active.is_(True)))}
    waiting = []
    for r in requests:
        p = patients.get(r.patient_id)
        waiting.append(WaitingPatient(
            key=f"req-{r.id}", label=p.full_name if p else f"Patient {r.patient_id}",
            sex=p.sex if p else None, age=_age(p.date_of_birth, now.date()) if p else None,
            requested_ward_id=r.requested_ward_id, source=r.source,
            triage=triage.get(r.encounter_id) if r.encounter_id else None,
            waited_minutes=max(0.0, (now - as_utc(r.requested_at)).total_seconds() / 60),
            isolation=r.patient_id in precautions, precaution=precautions.get(r.patient_id),
            request_id=r.id, patient_id=r.patient_id, encounter_id=r.encounter_id,
        ))

    ed_open = list(db.scalars(select(Encounter.status).where(
        Encounter.hospital_id == hid, Encounter.type == "ed", Encounter.ended_at.is_(None))))
    snap = PlanningSnapshot(
        hospital_id=hid, hospital_name=ctx.hospital.name, as_of=now, shift=shift,
        patients=waiting, slots=slots, wards=states,
        ed_doctors_on_shift=ed_present if staffing_known else None,
        ed_doctors_rostered=ed_rostered if staffing_known else None,
        ed_waiting_for_doctor=sum(s in ("waiting_triage", "waiting_doctor") for s in ed_open),
        ed_census=len(ed_open), scenario=scenario.active(), notes=notes,
    )
    apply_scenario(snap, scenario)
    return snap


def apply_scenario(snap: PlanningSnapshot, scenario: Scenario) -> None:
    """Apply what-if overrides; anything invented is flagged ``hypothetical``."""
    rng = random.Random(f"{snap.hospital_id}:{scenario.active()}")
    by_type: dict[str, list[WardState]] = {}
    for w in snap.wards.values():
        by_type.setdefault(w.ward_type, []).append(w)

    if scenario.waiting_patients is not None:
        real = len(snap.patients)
        target = scenario.waiting_patients
        if target < real:
            snap.notes.append(note(
                f"{real} patients are actually waiting for a bed; all are included "
                f"(more than the {target} in the question).",
                f"असल में {real} मरीज़ बेड का इंतज़ार कर रहे हैं; सभी शामिल किए गए "
                f"(सवाल में बताए {target} से ज़्यादा)।"))
        for i in range(max(0, target - real)):
            ward = _pick_ward(rng, by_type)
            sex = ward.sex_restriction or rng.choice(("male", "female"))
            age = rng.randint(1, 13) if ward.max_age is not None and ward.max_age <= 13 else rng.randint(18, 80)
            snap.patients.append(WaitingPatient(
                key=f"hyp-{i + 1}", label=f"Hypothetical patient {i + 1}", sex=sex, age=age,
                requested_ward_id=ward.ward_id, source="ed", triage=_pick_triage(rng),
                waited_minutes=rng.randint(20, 300), isolation=rng.random() < 0.04,
                hypothetical=True))
        if target > real:
            snap.notes.append(note(
                f"Added {target - real} hypothetical patients to match the question "
                f"({real} real patients are waiting).",
                f"सवाल से मिलान के लिए {target - real} काल्पनिक मरीज़ जोड़े गए "
                f"({real} असली मरीज़ इंतज़ार में हैं)।"))

    if scenario.free_beds is not None:
        free = [s for s in snap.slots if s.kind == "free"]
        target = scenario.free_beds
        if target < len(free):
            demand = _ward_demand(snap)
            free.sort(key=lambda s: (-demand.get(s.ward_id, 0), s.isolation, s.key))
            keep = {s.key for s in free[:target]}
            snap.slots = [s for s in snap.slots if s.kind != "free" or s.key in keep]
            snap.notes.append(note(f"Using {target} of the {len(free)} free beds, as in the question.",
                                   f"सवाल के अनुसार {len(free)} खाली बेड में से {target} ही गिने गए।"))
        elif target > len(free):
            demand = _ward_demand(snap) or {w: 1 for w in snap.wards}
            wards = [w for w, n in sorted(demand.items(), key=lambda kv: -kv[1]) for _ in range(n)]
            for i in range(target - len(free)):
                ward_id = wards[i % len(wards)]
                snap.slots.append(BedSlot(f"vbed-{i + 1}", f"Virtual bed {i + 1}", ward_id, "free",
                                          0.0, 1.0, hypothetical=True))
            snap.notes.append(note(
                f"Added {target - len(free)} hypothetical free beds to match the "
                f"question ({len(free)} are actually free).",
                f"सवाल से मिलान के लिए {target - len(free)} काल्पनिक खाली बेड जोड़े गए "
                f"(असल में {len(free)} खाली हैं)।"))

    if scenario.doctors_unavailable:
        if snap.ed_doctors_on_shift is None:
            snap.ed_doctors_rostered = None
        else:
            before = snap.ed_doctors_on_shift
            snap.ed_doctors_on_shift = max(0, before - scenario.doctors_unavailable)
            snap.notes.append(note(
                f"ED doctors on shift reduced from {before} to "
                f"{snap.ed_doctors_on_shift} ({scenario.doctors_unavailable} unavailable).",
                f"ड्यूटी पर ED डॉक्टर {before} से घटाकर {snap.ed_doctors_on_shift} माने गए "
                f"({scenario.doctors_unavailable} उपलब्ध नहीं)।"))

    if scenario.nurses_unavailable:
        staffed = sorted((w for w in snap.wards.values() if w.nurses_on_shift),
                         key=lambda w: -(w.nurses_on_shift or 0))
        for i in range(scenario.nurses_unavailable):
            if not staffed:
                break
            w = staffed[i % len(staffed)]
            w.nurses_on_shift = max(0, (w.nurses_on_shift or 0) - 1)
        snap.notes.append(note(f"{scenario.nurses_unavailable} nurse(s) removed from the largest wards.",
                               f"सबसे बड़े वार्डों से {scenario.nurses_unavailable} नर्स कम मानी गईं।"))


def _ward_demand(snap: PlanningSnapshot) -> dict[int, int]:
    demand: dict[int, int] = {}
    for p in snap.patients:
        demand[p.requested_ward_id] = demand.get(p.requested_ward_id, 0) + 1
    return demand


def _pick_triage(rng: random.Random) -> int:
    r, acc = rng.random(), 0.0
    for level, p in HYPOTHETICAL_TRIAGE_MIX:
        acc += p
        if r < acc:
            return level
    return 3


def _pick_ward(rng: random.Random, by_type: dict[str, list[WardState]]) -> WardState:
    types = [t for t in HYPOTHETICAL_WARD_MIX if t in by_type] or list(by_type)
    weights = [HYPOTHETICAL_WARD_MIX.get(t, 1) for t in types]
    ward_type = rng.choices(types, weights)[0]
    return rng.choice(by_type[ward_type])
