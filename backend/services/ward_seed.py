"""Synthetic ward-care data (vitals, medicines, labs, nursing notes) for inpatients.

The simulator models flow, not bedside care, so this fills in the last ~30
hours for every current inpatient of a hospital, relative to that hospital's
clock. Some patients deteriorate, some have an overdue dose or a pending test,
so the handover agent has something real to find. Synthetic data only.

    python -m backend.scripts.seed_ward_care --hospital-id 1
"""

from __future__ import annotations

import random
from datetime import UTC, datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.agents.bed_agent import IST, as_utc
from backend.models import (
    ClinicalNote,
    Encounter,
    LabOrder,
    MedicationAdministration,
    MedicationOrder,
    NursingRiskAssessment,
    Vital,
    Ward,
)
from backend.services.hospital_state import HospitalContext

SCHEDULES = {"OD": ["08:00"], "BD": ["08:00", "20:00"], "TDS": ["06:00", "14:00", "22:00"],
             "QID": ["06:00", "12:00", "18:00", "00:00"]}
MEDS = {
    "medicine": [("Paracetamol", "650 mg", "PO", "TDS"), ("Ceftriaxone", "1 g", "IV", "BD"),
                 ("Pantoprazole", "40 mg", "IV", "OD"), ("Ondansetron", "4 mg", "IV", "TDS")],
    "surgery": [("Ceftriaxone", "1 g", "IV", "BD"), ("Tramadol", "50 mg", "IV", "TDS"),
                ("Pantoprazole", "40 mg", "IV", "OD")],
    "orthopaedics": [("Diclofenac", "75 mg", "IM", "BD"), ("Cefuroxime", "500 mg", "PO", "BD"),
                     ("Calcium carbonate", "500 mg", "PO", "OD")],
    "paediatrics": [("Paracetamol syrup", "250 mg", "PO", "QID"), ("Amoxicillin", "250 mg", "PO", "TDS"),
                    ("Zinc", "20 mg", "PO", "OD")],
    "obstetrics": [("Iron and Folic Acid", "1 tab", "PO", "OD"), ("Calcium carbonate", "500 mg", "PO", "BD"),
                   ("Cefazolin", "1 g", "IV", "TDS")],
    "icu": [("Meropenem", "1 g", "IV", "TDS"), ("Heparin", "5000 IU", "SC", "BD"),
            ("Pantoprazole", "40 mg", "IV", "OD"), ("Insulin (regular)", "as per sliding scale", "SC", "QID")],
}
LABS = {
    "medicine": [("Complete blood count", "Platelets 68,000 /µL", True), ("Dengue NS1 antigen", "Positive", True),
                 ("Serum creatinine", "1.0 mg/dL", False)],
    "surgery": [("Haemoglobin", "9.8 g/dL", True), ("Serum electrolytes", "Na 136, K 4.1", False)],
    "orthopaedics": [("X-ray (post-reduction)", "Alignment satisfactory", False), ("Haemoglobin", "11.2 g/dL", False)],
    "paediatrics": [("Complete blood count", "TLC 14,800 /µL", True), ("Blood culture", None, False)],
    "obstetrics": [("Haemoglobin", "8.9 g/dL", True), ("Urine routine", "Normal", False)],
    "icu": [("Arterial blood gas", "pH 7.31, lactate 3.1", True), ("Blood culture", None, False)],
}
NOTES = ["Patient comfortable, tolerating oral diet. IV line patent.",
         "Slept well. Ambulating with support. No fresh complaints.",
         "Pain controlled. Family counselled about diet and medicines."]
FAMILY_NOTES = ["Family worried that the patient is not eating; daughter asked to speak to the doctor.",
                "Relative concerned about cost of medicines; counselled about free drugs scheme."]
WORSE_NOTE = "Patient reports increasing breathlessness and restlessness since last round; duty doctor informed."


def _baseline(rng: random.Random) -> dict:
    return {"temp_c": rng.uniform(36.6, 37.1), "hr": rng.randint(72, 88), "rr": rng.randint(14, 18),
            "sys_bp": rng.randint(114, 132), "dia_bp": rng.randint(70, 84), "spo2": rng.randint(97, 99)}


def _vitals(rng: random.Random, kind: str, k: int, n: int, base0: dict) -> dict:
    """k-th of n readings around a patient's own baseline; kind: stable | febrile | deteriorating."""
    base = {"temp_c": base0["temp_c"] + rng.uniform(-0.2, 0.2), "hr": base0["hr"] + rng.randint(-4, 4),
            "rr": base0["rr"] + rng.randint(-1, 1), "sys_bp": base0["sys_bp"] + rng.randint(-6, 6),
            "dia_bp": base0["dia_bp"] + rng.randint(-4, 4), "spo2": min(100, base0["spo2"] + rng.randint(-1, 1)),
            "avpu": "A", "on_oxygen": False}
    progress = max(0.0, (k - (n - 4)) / 3)  # deterioration over the last ~12 h
    if kind == "febrile":
        base["temp_c"] = rng.uniform(37.9, 38.8)
        base["hr"] += 10
    if kind == "deteriorating" and progress > 0:
        base["temp_c"] += 1.6 * progress
        base["hr"] += int(32 * progress)
        base["rr"] += int(9 * progress)
        base["sys_bp"] -= int(30 * progress)
        base["spo2"] -= int(6 * progress)
    base["temp_c"] = round(base["temp_c"], 1)
    return base


def seed_ward_care(db: Session, ctx: HospitalContext, seed: int = 7) -> dict[str, int]:
    rng = random.Random(f"{seed}:{ctx.hospital.id}")
    now = ctx.now
    wards = {w.id: w for w in db.scalars(select(Ward).where(Ward.hospital_id == ctx.hospital.id))}
    encounters = list(db.scalars(select(Encounter).where(
        Encounter.hospital_id == ctx.hospital.id, Encounter.type == "ipd", Encounter.ended_at.is_(None))
        .order_by(Encounter.id)))
    seeded_ids = set(db.scalars(select(Vital.encounter_id).where(
        Vital.encounter_id.in_([e.id for e in encounters]))))
    counts = {"patients": 0, "vitals": 0, "doses": 0, "labs": 0, "notes": 0}
    for enc in encounters:
        if enc.id in seeded_ids or enc.ward_id not in wards:
            continue
        ward_type = wards[enc.ward_id].ward_type
        admitted = as_utc(enc.started_at)
        start = max(admitted, now - timedelta(hours=30))
        r = rng.random()
        kind = "deteriorating" if r < 0.09 else "febrile" if r < 0.24 else "stable"
        counts["patients"] += 1

        # Vitals every 4 h (last one 1-4 h ago)
        last = now - timedelta(minutes=rng.randint(60, 240))
        if rng.random() < 0.05:
            last = now - timedelta(hours=9)  # missed observations
        times = []
        t = last
        while t >= start:
            times.append(t)
            t -= timedelta(hours=4)
        times.reverse()
        base0 = _baseline(rng)
        for k, at in enumerate(times):
            db.add(Vital(encounter_id=enc.id, observed_at=at, measurements=_vitals(rng, kind, k, len(times), base0)))
            counts["vitals"] += 1

        # Medicines and doses
        meds = MEDS.get(ward_type, MEDS["medicine"])
        overdue_patient = rng.random() < 0.07
        for drug, dose, route, freq in meds[: rng.randint(2, len(meds))]:
            order = MedicationOrder(encounter_id=enc.id, drug=drug, dose=dose, route=route, frequency=freq,
                                    schedule_times=SCHEDULES[freq], status="active", started_at=admitted)
            db.add(order)
            db.flush()
            day = (now - timedelta(days=1)).astimezone(IST).date()
            for d in range(3):
                for hhmm in SCHEDULES[freq]:
                    h, m = map(int, hhmm.split(":"))
                    # SQLite drops tz offsets: always store UTC
                    at = datetime.combine(day + timedelta(days=d), time(h, m), tzinfo=IST).astimezone(UTC)
                    if not (admitted <= at <= now + timedelta(hours=12)) or at < now - timedelta(hours=24):
                        continue
                    if at > now:
                        status, given = "due", None
                    elif overdue_patient and now - timedelta(hours=3) <= at <= now - timedelta(minutes=70):
                        status, given = "due", None  # overdue: not charted yet
                        overdue_patient = False
                    elif rng.random() < 0.03:
                        status, given = "missed", None
                    else:
                        status, given = "given", at + timedelta(minutes=rng.randint(0, 25))
                    db.add(MedicationAdministration(order_id=order.id, encounter_id=enc.id, scheduled_at=at,
                                                    status=status, given_at=given,
                                                    note="Patient was nil by mouth" if status == "missed" else None))
                    counts["doses"] += 1

        # Labs
        for test, result, abnormal in rng.sample(LABS.get(ward_type, LABS["medicine"]), k=rng.randint(1, 2)):
            ordered = now - timedelta(hours=rng.uniform(2, 20))
            pending = result is None or rng.random() < 0.35
            db.add(LabOrder(encounter_id=enc.id, test=test, ordered_at=ordered,
                            status="sample_collected" if pending else "resulted",
                            resulted_at=None if pending else ordered + timedelta(hours=rng.uniform(1, 4)),
                            result_text=None if pending else result, abnormal=bool(abnormal and not pending),
                            # most abnormal results are seen within the shift; ~15% are still waiting
                            acknowledged=not pending and (not abnormal or rng.random() < 0.85)))
            counts["labs"] += 1

        if rng.random() < 0.93:  # a few patients have no nursing note this shift
            content = (WORSE_NOTE if kind == "deteriorating"
                       else rng.choice(FAMILY_NOTES) if rng.random() < 0.08 else rng.choice(NOTES))
            db.add(ClinicalNote(encounter_id=enc.id, note_type="nursing", source="synthetic_seed",
                                approval_status="approved", content=content))
            counts["notes"] += 1
        if rng.random() < 0.85:  # some risk assessments are missing
            age_factor = 20 if (enc.patient_id % 3 == 0) else 0
            db.add(NursingRiskAssessment(
                encounter_id=enc.id, assessed_at=max(admitted, now - timedelta(hours=rng.uniform(2, 20))),
                morse_fall_score=min(125, rng.choice([0, 15, 25, 35, 45, 55, 65]) + age_factor),
                braden_score=rng.choice([11, 13, 15, 17, 18, 19, 20, 21, 22])))
    db.commit()
    return counts
