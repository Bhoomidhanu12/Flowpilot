"""Read models for bed and patient flow, shared by the API and the bed agent."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.agents.bed_agent import BedContext, History, as_utc
from backend.models import (
    Bed,
    BedRequest,
    Encounter,
    Event,
    Hospital,
    Patient,
    SimRun,
    TriageAssessment,
    Ward,
)

BED_STATUSES = ("free", "occupied", "freeing", "cleaning", "reserved", "blocked")

# Human-recorded status changes the API accepts.
ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "free": {"reserved", "occupied", "blocked"},
    "reserved": {"occupied", "free"},
    "occupied": {"freeing", "cleaning"},
    "freeing": {"cleaning", "occupied"},
    "cleaning": {"free", "blocked"},
    "blocked": {"free", "cleaning"},
}
LIVE_SIM_WINDOW = timedelta(seconds=90)


@dataclass
class HospitalContext:
    hospital: Hospital
    sim_run: SimRun | None
    scope: str  # correlation id used for this hospital's events
    now: datetime
    simulation_live: bool

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.hospital.id,
            "name": self.hospital.name,
            "district": self.hospital.district,
            "is_simulation": self.sim_run is not None,
            "simulation_live": self.simulation_live,
            "policy": self.sim_run.policy if self.sim_run else None,
            "run_id": self.sim_run.run_id if self.sim_run else None,
            "as_of": self.now.isoformat(),
        }


class NotFound(LookupError):
    pass


def resolve_hospital(db: Session, hospital_id: int | None) -> HospitalContext:
    """Pick the requested hospital, else the latest (preferably running) simulation."""
    if hospital_id is not None:
        hospital = db.get(Hospital, hospital_id)
        if hospital is None:
            raise NotFound(f"Hospital {hospital_id} not found")
    else:
        run = (db.scalar(select(SimRun).where(SimRun.status == "running").order_by(SimRun.id.desc()))
               or db.scalar(select(SimRun).order_by(SimRun.id.desc())))
        hospital = db.get(Hospital, run.hospital_id) if run else db.scalar(
            select(Hospital).order_by(Hospital.id))
        if hospital is None:
            raise NotFound("No hospitals yet. Run the simulator: python -m sim.run")
    return context_for(db, hospital)


def context_for(db: Session, hospital: Hospital) -> HospitalContext:
    run = db.scalar(select(SimRun).where(SimRun.hospital_id == hospital.id))
    scope = run.run_id if run else f"hospital-{hospital.id}"
    now = datetime.now(UTC)
    live = False
    if run is not None:
        last = db.scalar(select(Event).where(Event.correlation_id == scope)
                         .order_by(Event.id.desc()).limit(1))
        if last is not None:
            now = as_utc(last.published_at)
            written = as_utc(last.created_at)
            live = run.status == "running" and written is not None and (
                datetime.now(UTC) - written < LIVE_SIM_WINDOW)
    return HospitalContext(hospital, run, scope, now, live)


def list_hospitals(db: Session) -> list[dict[str, Any]]:
    runs = {r.hospital_id: r for r in db.scalars(select(SimRun))}
    out = []
    for h in db.scalars(select(Hospital).order_by(Hospital.id.desc())):
        run = runs.get(h.id)
        out.append({"id": h.id, "name": h.name, "district": h.district,
                    "is_simulation": run is not None,
                    "policy": run.policy if run else None,
                    "run_status": run.status if run else None})
    return out


def _open_ipd_by_bed(db: Session, hospital_id: int) -> dict[int, Encounter]:
    rows = db.scalars(select(Encounter).where(
        Encounter.hospital_id == hospital_id, Encounter.type == "ipd",
        Encounter.ended_at.is_(None), Encounter.bed_id.is_not(None),
    ))
    return {e.bed_id: e for e in rows}


def _age(dob: str | None, on: date) -> int | None:
    if not dob:
        return None
    born = date.fromisoformat(dob)
    return on.year - born.year - ((on.month, on.day) < (born.month, born.day))


def bed_board(db: Session, ctx: HospitalContext) -> dict[str, Any]:
    hid = ctx.hospital.id
    wards = list(db.scalars(select(Ward).where(Ward.hospital_id == hid).order_by(Ward.id)))
    beds = list(db.scalars(select(Bed).where(Bed.ward_id.in_([w.id for w in wards]))
                           .order_by(Bed.ward_id, Bed.id)))
    encounters = _open_ipd_by_bed(db, hid)
    patient_ids = {b.current_patient_id for b in beds if b.current_patient_id}
    patients = {p.id: p for p in db.scalars(select(Patient).where(Patient.id.in_(patient_ids)))}
    today = ctx.now.date()

    by_ward: dict[int, list[dict[str, Any]]] = {w.id: [] for w in wards}
    totals = {s: 0 for s in BED_STATUSES}
    for bed in beds:
        totals[bed.status] = totals.get(bed.status, 0) + 1
        enc = encounters.get(bed.id)
        patient = patients.get(bed.current_patient_id) if bed.current_patient_id else None
        by_ward[bed.ward_id].append({
            "id": bed.id,
            "bed_number": bed.bed_number,
            "status": bed.status,
            "expected_free_at": _iso(bed.expected_free_at),
            "discharge_ordered": bool(enc and enc.status == "discharge_ordered"),
            "admitted_at": _iso(enc.started_at) if enc else None,
            "patient": {
                "id": patient.id, "name": patient.full_name, "sex": patient.sex,
                "age": _age(patient.date_of_birth, today),
            } if patient else None,
            "allowed_transitions": sorted(ALLOWED_TRANSITIONS.get(bed.status, ())),
        })
    ward_rows = []
    for w in wards:
        counts = {s: 0 for s in BED_STATUSES}
        for b in by_ward[w.id]:
            counts[b["status"]] += 1
        ward_rows.append({"id": w.id, "name": w.name, "ward_type": w.ward_type,
                          "floor": w.floor, "counts": counts, "beds": by_ward[w.id]})
    occupied = totals["occupied"] + totals["freeing"]
    return {
        "hospital": ctx.to_json(),
        "summary": {"total": len(beds), "by_status": totals,
                    "occupancy_pct": round(100 * occupied / len(beds), 1) if beds else None},
        "wards": ward_rows,
    }


def forecast_inputs(db: Session, ctx: HospitalContext) -> tuple[list[BedContext], History]:
    """Bed contexts plus durations learned from this hospital's recent events."""
    hid = ctx.hospital.id
    wards = {w.id: w for w in db.scalars(select(Ward).where(Ward.hospital_id == hid))}
    beds = list(db.scalars(select(Bed).where(Bed.ward_id.in_(list(wards)))))
    encounters = _open_ipd_by_bed(db, hid)

    order_times: dict[int, datetime] = {}
    for ev in db.scalars(select(Event).where(
            Event.correlation_id == ctx.scope, Event.event_type == "ipd.discharge_ordered",
            Event.published_at >= ctx.now - timedelta(days=3))):
        enc_id = ev.payload.get("encounter_id")
        if enc_id is not None:
            order_times[enc_id] = as_utc(ev.published_at)
    recent = [
        float(ev.payload["order_to_departure_minutes"])
        for ev in db.scalars(select(Event).where(
            Event.correlation_id == ctx.scope, Event.event_type == "ipd.discharged",
        ).order_by(Event.id.desc()).limit(100))
        if ev.payload.get("order_to_departure_minutes") is not None
    ]
    # Pair "-> cleaning" with the next "-> free" per bed to learn turnaround.
    cleaning_since: dict[int, datetime] = {}
    turnaround: list[float] = []
    for ev in db.scalars(select(Event).where(
            Event.correlation_id == ctx.scope, Event.event_type == "bed.status_changed",
            Event.published_at >= ctx.now - timedelta(days=3)).order_by(Event.id)):
        bed_id, new = ev.payload.get("bed_id"), ev.payload.get("new")
        at = as_utc(ev.published_at)
        if new == "cleaning":
            cleaning_since[bed_id] = at
        elif new == "free" and bed_id in cleaning_since:
            turnaround.append((at - cleaning_since.pop(bed_id)).total_seconds() / 60)

    contexts = []
    for bed in beds:
        ward = wards[bed.ward_id]
        enc = encounters.get(bed.id)
        contexts.append(BedContext(
            bed_id=bed.id, bed_number=bed.bed_number, ward_id=ward.id, ward_name=ward.name,
            ward_type=ward.ward_type, status=bed.status,
            admitted_at=as_utc(enc.started_at) if enc else None,
            discharge_ordered=bool(enc and enc.status == "discharge_ordered"),
            discharge_ordered_at=order_times.get(enc.id) if enc else None,
            expected_free_at=as_utc(bed.expected_free_at),
            cleaning_since=cleaning_since.get(bed.id) if bed.status == "cleaning" else None,
        ))
    return contexts, History(order_to_departure=recent, turnaround=turnaround[-200:])


ED_STATUS_LABELS = {
    "waiting_triage": "Awaiting triage",
    "waiting_doctor": "Waiting for doctor",
    "with_doctor": "With doctor",
    "workup": "Investigations",
    "boarding": "Admitted, waiting for bed",
}


def ed_waiting_list(db: Session, ctx: HospitalContext) -> dict[str, Any]:
    hid = ctx.hospital.id
    encounters = list(db.scalars(select(Encounter).where(
        Encounter.hospital_id == hid, Encounter.type == "ed", Encounter.ended_at.is_(None))))
    enc_ids = [e.id for e in encounters]
    triage: dict[int, TriageAssessment] = {}
    for t in db.scalars(select(TriageAssessment).where(TriageAssessment.encounter_id.in_(enc_ids))
                        .order_by(TriageAssessment.assessed_at)):
        triage[t.encounter_id] = t  # latest wins
    requests = {r.encounter_id: r for r in db.scalars(select(BedRequest).where(
        BedRequest.encounter_id.in_(enc_ids), BedRequest.status.in_(("waiting", "assigned"))))}
    patients = {p.id: p for p in db.scalars(select(Patient).where(
        Patient.id.in_({e.patient_id for e in encounters})))}
    wards = {w.id: w.name for w in db.scalars(select(Ward).where(Ward.hospital_id == hid))}
    bed_numbers = {b.id: b.bed_number for b in db.scalars(select(Bed).where(
        Bed.id.in_({r.assigned_bed_id for r in requests.values() if r.assigned_bed_id})))}
    today = ctx.now.date()

    rows = []
    for e in encounters:
        p, t, r = patients.get(e.patient_id), triage.get(e.id), requests.get(e.id)
        arrived = as_utc(e.started_at)
        rows.append({
            "encounter_id": e.id,
            "patient": {"id": p.id, "name": p.full_name, "sex": p.sex,
                        "age": _age(p.date_of_birth, today)} if p else None,
            "status": e.status,
            "status_label": ED_STATUS_LABELS.get(e.status, e.status.replace("_", " ")),
            "arrived_at": arrived.isoformat(),
            "waited_minutes": round(max(0.0, (ctx.now - arrived).total_seconds() / 60)),
            "triage_level": t.level if t else None,
            "triage_assessed_by": t.assessed_by_role if t else None,
            "bed_request": {
                "requested_ward": wards.get(r.requested_ward_id),
                "status": r.status,
                "waiting_minutes": round(max(0.0, (ctx.now - as_utc(r.requested_at)).total_seconds() / 60)),
                "assigned_bed": bed_numbers.get(r.assigned_bed_id),
            } if r else None,
        })
    # Untriaged first (they need a nurse), then by triage level, then longest wait.
    rows.sort(key=lambda x: (x["triage_level"] is not None, x["triage_level"] or 0,
                             -x["waited_minutes"]))
    electives = db.scalar(select(func.count()).select_from(BedRequest).where(
        BedRequest.hospital_id == hid, BedRequest.source == "opd",
        BedRequest.status == "waiting")) or 0
    return {
        "hospital": ctx.to_json(),
        "patients": rows,
        "counts": {
            "in_ed": len(rows),
            "awaiting_triage": sum(r["triage_level"] is None for r in rows),
            "boarding": sum(r["status"] == "boarding" for r in rows),
            "elective_waiting_for_bed": electives,
        },
    }


def _iso(dt: datetime | None) -> str | None:
    dt = as_utc(dt)
    return dt.isoformat() if dt else None
