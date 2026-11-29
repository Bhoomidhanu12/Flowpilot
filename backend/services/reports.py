"""Daily operations reports: compute, generate, review/submit (mock), incidents, nightly job."""

from __future__ import annotations

import asyncio
import logging
import re
from collections import Counter
from datetime import UTC, date, datetime, time, timedelta
from statistics import mean, median
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.agents.bed_agent import IST, as_utc
from backend.agents.reporting_agent import (
    SYNDROMES,
    ReportingAgent,
    structure_incident,
    surveillance_flags,
)
from backend.harness.approval import ApprovalDenied, authorize
from backend.models import (
    Bed,
    BedRequest,
    Encounter,
    Event,
    Handover,
    Incident,
    LabOrder,
    MedicationAdministration,
    NursingRiskAssessment,
    OpdRegistration,
    OpdToken,
    Report,
    ReportReview,
    User,
    Ward,
)
from backend.services.audit import record_audit
from backend.services.config import get_settings
from backend.services.hospital_state import HospitalContext, resolve_hospital
from backend.sim.config import WARD_BY_CODE

log = logging.getLogger(__name__)
REPORT_TYPE = "daily_operations"


class ReportError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def _bounds(day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time(0), tzinfo=IST).astimezone(UTC)
    return start, start + timedelta(days=1)


def _stats(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"n": 0, "mean": None, "median": None}
    return {"n": len(values), "mean": round(mean(values), 1), "median": round(median(values), 1)}


def _events(db: Session, ctx: HospitalContext, types: tuple[str, ...], start: datetime, end: datetime):
    return [e.payload for e in db.scalars(select(Event).where(
        Event.correlation_id == ctx.scope, Event.event_type.in_(types),
        Event.published_at >= start, Event.published_at < end))]


def _ward_name(code_or_name: str | None) -> str:
    if code_or_name in WARD_BY_CODE:
        return WARD_BY_CODE[code_or_name].name
    return code_or_name or "—"


def _syndrome_counts(db, ctx, start, end) -> dict[str, int]:
    counts = Counter()
    for p in _events(db, ctx, ("ed.arrival",), start, end):
        c = p.get("presenting_complaint")
        for key, (_, _, _, _, complaints) in SYNDROMES.items():
            if c in complaints:
                counts[key] += 1
    for reg in db.scalars(select(OpdRegistration).where(OpdRegistration.hospital_id == ctx.hospital.id,
                                                        OpdRegistration.registered_at >= start,
                                                        OpdRegistration.registered_at < end)):
        text = reg.symptoms.lower()
        for key, (_, _, _, pattern, _) in SYNDROMES.items():
            if pattern and re.search(pattern, text):
                counts[key] += 1
    return counts


def compute(db: Session, ctx: HospitalContext, day: date, *, with_yesterday: bool = True,
            cutoff: timedelta | None = None) -> dict[str, Any]:
    hid = ctx.hospital.id
    start, end = _bounds(day)
    end = min(end, ctx.now + timedelta(seconds=1))  # include records stamped "now" on the hospital clock
    if cutoff is not None:
        end = min(end, start + cutoff)  # same hours of the comparison day
    elapsed = end - start
    wards = {w.id: w for w in db.scalars(select(Ward).where(Ward.hospital_id == hid))}
    beds = list(db.scalars(select(Bed).where(Bed.ward_id.in_(list(wards)))))
    adm = Counter(_ward_name(p.get("ward")) for p in _events(db, ctx, ("ipd.admitted",), start, end))
    dis_events = _events(db, ctx, ("ipd.discharged",), start, end)
    dis = Counter(_ward_name(p.get("ward")) for p in dis_events)

    census_rows = []
    for w in sorted(wards.values(), key=lambda w: w.name):
        wb = [b for b in beds if b.ward_id == w.id]
        occ = sum(b.status in ("occupied", "freeing") for b in wb)
        census_rows.append({"ward": w.name, "beds": len(wb), "occupied": occ,
                            "free": sum(b.status == "free" for b in wb),
                            "occupancy_pct": round(100 * occ / len(wb), 1) if wb else None,
                            "admissions": adm.get(w.name, 0), "discharges": dis.get(w.name, 0)})
    total_beds = len(beds)
    inpatients = sum(r["occupied"] for r in census_rows)
    census = {"rows": census_rows, "inpatients": inpatients, "total_beds": total_beds,
              "free_beds": sum(r["free"] for r in census_rows),
              "occupancy_pct": round(100 * inpatients / total_beds, 1) if total_beds else None,
              "admissions_today": sum(adm.values()), "discharges_today": len(dis_events)}

    tokens = list(db.scalars(select(OpdToken).join(Encounter, Encounter.id == OpdToken.encounter_id).where(
        Encounter.hospital_id == hid, OpdToken.issued_at >= start, OpdToken.issued_at < end)))
    by_dept: dict[str, dict[str, Any]] = {}
    waits = []
    for t in tokens:
        d = by_dept.setdefault(t.department, {"department": t.department, "visits": 0, "seen": 0, "not_seen": 0, "waits": []})
        d["visits"] += 1
        d["seen"] += t.status in ("called", "completed")
        d["not_seen"] += t.status == "not_seen"
        if t.called_at:
            w = (as_utc(t.called_at) - as_utc(t.issued_at)).total_seconds() / 60
            d["waits"].append(w)
            waits.append(w)
    opd_rows = []
    for d in sorted(by_dept.values(), key=lambda d: -d["visits"]):
        opd_rows.append({**{k: v for k, v in d.items() if k != "waits"},
                         "median_wait_minutes": round(median(d["waits"]), 1) if d["waits"] else None})
    opd = {"rows": opd_rows, "total": len(tokens), "busiest": opd_rows[0]["department"] if opd_rows else None}

    arrivals = _events(db, ctx, ("ed.arrival",), start, end)
    lwbs = len(_events(db, ctx, ("ed.left_without_being_seen",), start, end))
    d2d = [p["door_to_doctor_minutes"] for p in _events(db, ctx, ("ed.seen_by_doctor",), start, end)
           if p.get("door_to_doctor_minutes") is not None]
    boarding = [(as_utc(r.assigned_at) - as_utc(r.requested_at)).total_seconds() / 60 for r in db.scalars(
        select(BedRequest).where(BedRequest.hospital_id == hid, BedRequest.source == "ed",
                                 BedRequest.assigned_at >= start, BedRequest.assigned_at < end))]
    o2d = [p["order_to_departure_minutes"] for p in dis_events if p.get("order_to_departure_minutes") is not None]
    waits_section = {"opd_wait": _stats(waits), "ed_door_to_doctor": _stats(d2d), "ed_to_bed": _stats(boarding),
                     "discharge_order_to_departure": _stats(o2d), "ed_arrivals": len(arrivals), "ed_lwbs": lwbs,
                     "ed_lwbs_pct": round(100 * lwbs / len(arrivals), 1) if arrivals else None}

    today_counts = _syndrome_counts(db, ctx, start, end)
    history = []
    for k in range(1, 8):
        s0, _ = _bounds(day - timedelta(days=k))
        e0 = s0 + elapsed  # same hours of the day, so a partial day is compared fairly
        if db.scalar(select(Event.id).where(Event.correlation_id == ctx.scope, Event.published_at >= s0,
                                            Event.published_at < e0).limit(1)):
            history.append(_syndrome_counts(db, ctx, s0, e0))
    ns1 = 0
    for lab in db.scalars(select(LabOrder).join(Encounter, Encounter.id == LabOrder.encounter_id).where(
            Encounter.hospital_id == hid, LabOrder.status == "resulted", LabOrder.resulted_at >= start,
            LabOrder.resulted_at < end)):
        if "ns1" in lab.test.lower() and (lab.result_text or "").lower().startswith("positive"):
            ns1 += 1
    rows = []
    for key, (label, label_hi, form, _, _) in SYNDROMES.items():
        avg = round(mean(h.get(key, 0) for h in history), 1) if history else None
        rows.append({"key": key, "label": label, "label_hi": label_hi, "form": form, "count": today_counts.get(key, 0),
                     "avg_previous_7_days": avg})
    rows.append({"key": "dengue_lab", "label": "Lab-confirmed dengue (NS1 positive)", "label_hi": "प्रयोगशाला-पुष्ट डेंगू (NS1 पॉज़िटिव)",
                 "form": "L", "count": ns1, "avg_previous_7_days": None})
    surveillance = {"rows": rows, "flags": surveillance_flags(rows), "days_of_history": len(history),
                    "baseline": "average of the previous 7 days over the same hours",
                    "note": "Draft in the style of IDSP S/P/L forms, from presenting complaints, OPD self-registration "
                            "and lab results. To be verified by the surveillance officer; not sent to IHIP."}

    due = list(db.scalars(select(MedicationAdministration).join(Encounter, Encounter.id == MedicationAdministration.encounter_id)
                          .where(Encounter.hospital_id == hid, MedicationAdministration.scheduled_at >= start,
                                 MedicationAdministration.scheduled_at <= end - timedelta(minutes=60))))
    on_time = sum(1 for a in due if a.status == "given" and a.given_at and
                  (as_utc(a.given_at) - as_utc(a.scheduled_at)) <= timedelta(minutes=60))
    overdue = sum(1 for a in due if a.status in ("due", "missed"))
    hand = list(db.scalars(select(Handover).where(Handover.hospital_id == hid, Handover.generated_at >= start,
                                                  Handover.generated_at < end)))
    open_ipd = list(db.scalars(select(Encounter.id).where(Encounter.hospital_id == hid, Encounter.type == "ipd",
                                                          Encounter.ended_at.is_(None))))
    assessed = set(db.scalars(select(NursingRiskAssessment.encounter_id).where(
        NursingRiskAssessment.encounter_id.in_(open_ipd))))
    ended = list(db.scalars(select(Encounter).where(Encounter.hospital_id == hid, Encounter.type == "ipd",
                                                    Encounter.ended_at >= start, Encounter.ended_at < end)))
    alos = [(as_utc(e.ended_at) - as_utc(e.started_at)).total_seconds() / 86400 for e in ended]
    incidents = list(db.scalars(select(Incident).where(Incident.hospital_id == hid, Incident.reported_at >= start,
                                                       Incident.reported_at < end)))
    quality = [
        ("Bed occupancy rate", census["occupancy_pct"], "%", "Occupied beds / total beds at report time"),
        ("Average length of stay", round(mean(alos), 1) if alos else None, "days", "Discharged inpatients, admission to discharge"),
        ("Bed turnover rate", round(len(ended) / total_beds, 2) if total_beds else None, "per bed per day", "Discharges / beds"),
        ("ED door-to-doctor time (median)", waits_section["ed_door_to_doctor"]["median"], "min", "ED arrival to first doctor assessment"),
        ("ED left without being seen", waits_section["ed_lwbs_pct"], "%", "LWBS / ED arrivals"),
        ("OPD waiting time (median)", waits_section["opd_wait"]["median"], "min", "Token issued to called by doctor"),
        ("Time taken for discharge (median)", waits_section["discharge_order_to_departure"]["median"], "min", "Discharge order to patient leaving"),
        ("Medicines given on time", round(100 * on_time / len(due), 1) if due else None, "%", "Doses given within 60 min of schedule"),
        ("Overdue or missed doses", overdue if due else None, "doses", "Scheduled doses not given within 60 min"),
        ("Handovers acknowledged", round(100 * sum(h.status == "acknowledged" for h in hand) / len(hand), 1) if hand else None, "%",
         "Shift handovers acknowledged by the incoming nurse"),
        ("Fall-risk assessment completion", round(100 * len(assessed) / len(open_ipd), 1) if open_ipd else None, "%",
         "Inpatients with a Morse/Braden assessment"),
        ("Incidents reported", len(incidents), "count", "Safety incidents filed by staff"),
    ]
    inc_rows = [{"id": i.id, "reported_at": as_utc(i.reported_at).isoformat(), "category": i.category,
                 "severity": i.severity, "location": i.structured.get("location"), "summary": i.structured.get("summary"),
                 "status": i.status, "source": i.transcript_source} for i in incidents]
    out = {
        "day": day.isoformat(), "generated_at": ctx.now.isoformat(),
        "hospital": ctx.hospital.name.split(" [")[0], "census": census, "opd": opd, "waits": waits_section,
        "surveillance": surveillance,
        "quality": [{"indicator": n, "value": v, "unit": u, "definition": d} for n, v, u, d in quality],
        "quality_note": "NABH-style operational indicators for internal review; not an accreditation return.",
        "incidents": {"rows": inc_rows, "total": len(inc_rows),
                      "moderate_or_severe": sum(r["severity"] in ("moderate", "severe") for r in inc_rows)},
    }
    if with_yesterday:
        # Compare like with like: yesterday up to the same time of day. Occupancy is a live
        # bed snapshot (no history per day), so it is not compared.
        y = compute(db, ctx, day - timedelta(days=1), with_yesterday=False, cutoff=elapsed)
        has = y["opd"]["total"] or y["waits"]["ed_arrivals"]
        out["yesterday"] = {"occupancy_pct": None, "until": (start - timedelta(days=1) + elapsed).isoformat(),
                            "opd_total": y["opd"]["total"] if has else None,
                            "ed_arrivals": y["waits"]["ed_arrivals"] if has else None,
                            "discharges": y["census"]["discharges_today"] if has else None} if has else None
    return out


def serialize(db: Session, r: Report, review: ReportReview) -> dict[str, Any]:
    names = {u.id: u.full_name for u in db.scalars(select(User).where(
        User.id.in_([x for x in (review.reviewed_by_user_id, review.submitted_by_user_id, r.generated_by_user_id) if x])))}
    return {"id": r.id, "type": r.report_type, "status": review.status, "trigger": review.trigger,
            "period_start": as_utc(r.period_start).isoformat(), "period_end": as_utc(r.period_end).isoformat(),
            "generated_by": names.get(r.generated_by_user_id), "reviewed_by": names.get(review.reviewed_by_user_id),
            "reviewed_at": as_utc(review.reviewed_at).isoformat() if review.reviewed_at else None,
            "submitted_by": names.get(review.submitted_by_user_id),
            "submitted_at": as_utc(review.submitted_at).isoformat() if review.submitted_at else None,
            "submission_ref": review.submission_ref, "content": r.content}


async def generate(db: Session, ctx: HospitalContext, user: User | None, trigger: str = "manual",
                   agent: ReportingAgent | None = None) -> tuple[Report, ReportReview]:
    day = ctx.now.astimezone(IST).date()
    content = compute(db, ctx, day)
    content["executive_summary"] = await (agent or ReportingAgent()).executive_summary(content)
    start, end = _bounds(day)
    report = Report(hospital_id=ctx.hospital.id, report_type=REPORT_TYPE, period_start=start,
                    period_end=min(end, ctx.now), content=content, generated_by_user_id=user.id if user else None)
    db.add(report)
    db.flush()
    review = ReportReview(report_id=report.id, status="draft", trigger=trigger)
    db.add(review)
    record_audit(db, actor_type="agent", action="report.generated", entity_type="report", entity_id=report.id,
                 correlation_id=ctx.scope, details={"trigger": trigger, "day": day.isoformat(),
                                                    "summary_source": content["executive_summary"]["source"],
                                                    "requested_by_user_id": user.id if user else None})
    db.commit()
    return report, review


def _load(db: Session, report_id: int) -> tuple[Report, ReportReview]:
    r, rv = db.get(Report, report_id), db.get(ReportReview, report_id)
    if r is None or rv is None:
        raise ReportError(404, "Report not found")
    return r, rv


def _authorize(action: str, user: User, report_id: int) -> None:
    try:
        authorize(action, user, entity=f"report:{report_id}")
    except ApprovalDenied as exc:
        raise ReportError(403, str(exc)) from exc


def mark_reviewed(db: Session, report_id: int, user: User, note: str | None) -> tuple[Report, ReportReview]:
    r, rv = _load(db, report_id)
    _authorize("report.review", user, report_id)
    if rv.status != "draft":
        raise ReportError(409, f"Report is already {rv.status}")
    rv.status, rv.reviewed_by_user_id, rv.reviewed_at, rv.review_note = "reviewed", user.id, datetime.now(UTC), note
    record_audit(db, actor_type="human", actor_user_id=user.id, action="report.reviewed", entity_type="report",
                 entity_id=r.id, details={"note": note, "role": user.role})
    db.commit()
    return r, rv


def submit(db: Session, report_id: int, user: User, ack_number: str | None = None) -> tuple[Report, ReportReview]:
    """Record the IHIP submission.

    IHIP_MODE=manual (default): the report was uploaded on the IHIP portal by hand; ``ack_number`` is the
    acknowledgement the portal gave, and is required. IHIP_MODE=mock: a MOCK reference for presentations.
    """
    r, rv = _load(db, report_id)
    _authorize("report.submit", user, report_id)
    if rv.status != "reviewed":
        raise ReportError(409, "A report must be reviewed before it is submitted")
    manual = get_settings().ihip_mode == "manual"
    if manual:
        ack = re.sub(r"\s+", "", ack_number or "")
        if not re.fullmatch(r"[A-Za-z0-9/_-]{4,60}", ack):
            raise ReportError(422, "Enter the acknowledgement number the IHIP portal showed after your upload")
        ref = ack
    else:
        ref = f"MOCK-IHIP-{as_utc(r.period_start).astimezone(IST):%Y%m%d}-{r.id:05d}"
    rv.status, rv.submitted_by_user_id, rv.submitted_at, rv.submission_ref = "submitted", user.id, datetime.now(UTC), ref
    record_audit(db, actor_type="human", actor_user_id=user.id,
                 action="report.submitted_ihip" if manual else "report.submitted_mock", entity_type="report",
                 entity_id=r.id, details={"ref": ref, "mock": not manual})
    db.commit()
    return r, rv


def recent(db: Session, hospital_id: int, limit: int = 20):
    return db.execute(select(Report, ReportReview).join(ReportReview, ReportReview.report_id == Report.id)
                      .where(Report.hospital_id == hospital_id).order_by(Report.id.desc()).limit(limit)).all()


# --------------------------------------------------------------- incidents
async def file_incident(db: Session, ctx: HospitalContext, user: User, text: str, source: str) -> Incident:
    if len(text.strip()) < 5:
        raise ReportError(422, "Describe what happened")
    structured, how = await structure_incident(text)
    inc = Incident(hospital_id=ctx.hospital.id, reported_by_user_id=user.id, reported_at=ctx.now,
                   transcript=text.strip(), transcript_source=source, structured=structured,
                   structuring_source=how, category=structured["category"], severity=structured["severity"],
                   status="open")
    db.add(inc)
    db.flush()
    record_audit(db, actor_type="human", actor_user_id=user.id, action="incident.filed", entity_type="incident",
                 entity_id=inc.id, correlation_id=ctx.scope,
                 details={"category": inc.category, "severity": inc.severity, "structured_by": how, "source": source})
    db.commit()
    return inc


def incident_json(i: Incident) -> dict[str, Any]:
    return {"id": i.id, "reported_at": as_utc(i.reported_at).isoformat(), "transcript": i.transcript,
            "transcript_source": i.transcript_source, "structured": i.structured,
            "structuring_source": i.structuring_source, "category": i.category, "severity": i.severity,
            "status": i.status}


# --------------------------------------------------------------- nightly
async def nightly_loop(session_factory, interval: float = 300.0) -> None:
    """At REPORTS_NIGHTLY_AT (IST wall clock) generate today's report for the default hospital once."""
    last_run: date | None = None
    while True:
        try:
            at = get_settings().reports_nightly_at
            now = datetime.now(IST)
            if at and now.strftime("%H:%M") >= at and last_run != now.date():
                with session_factory() as db:
                    ctx = resolve_hospital(db, None)
                    await generate(db, ctx, None, trigger="nightly")
                last_run = now.date()
                log.info("nightly report generated for %s", ctx.hospital.name)
        except Exception:
            log.exception("nightly report failed")
        await asyncio.sleep(interval)

