"""Medical superintendent's command centre: KPIs, chart series and alerts."""

from __future__ import annotations

from collections import Counter
from statistics import median
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.agents.bed_agent import IST, as_utc, bed_agent
from backend.agents.queue_agent import todays_tokens
from backend.models import (
    BedRequest,
    Encounter,
    Event,
    Handover,
    OpdRegistration,
    Plan,
    Report,
    ReportReview,
    Shift,
    Staff,
)
from backend.services.hospital_state import HospitalContext, bed_board, forecast_inputs
from backend.services.planning_inputs import build_snapshot


def overview(db: Session, ctx: HospitalContext) -> dict[str, Any]:
    hid, now = ctx.hospital.id, ctx.now
    board = bed_board(db, ctx)
    beds, history = forecast_inputs(db, ctx)
    fc = bed_agent.forecast(beds, now, history)
    freeing = {h: round(sum(f.probabilities[h] for f in fc.beds), 1) for h in (2, 4, 8)}

    tokens = todays_tokens(db, hid, now)
    waits = [(as_utc(t.called_at) - as_utc(t.issued_at)).total_seconds() / 60 for t in tokens if t.called_at]
    opd_waiting = [t for t in tokens if t.status == "waiting"]
    by_dept: dict[str, dict[str, int]] = {}
    for t in tokens:
        d = by_dept.setdefault(t.department, {"waiting": 0, "seen": 0})
        d["waiting" if t.status == "waiting" else "seen"] += 1

    start = now.astimezone(IST).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(now.tzinfo)
    ed_events = list(db.scalars(select(Event).where(Event.correlation_id == ctx.scope, Event.published_at >= start,
                                                   Event.event_type.in_(("ed.arrival", "ed.seen_by_doctor",
                                                                         "ed.left_without_being_seen")))))
    arrivals_by_hour = Counter(as_utc(e.published_at).astimezone(IST).hour for e in ed_events if e.event_type == "ed.arrival")
    d2d = [e.payload["door_to_doctor_minutes"] for e in ed_events if e.event_type == "ed.seen_by_doctor"
           and e.payload.get("door_to_doctor_minutes") is not None]
    lwbs = sum(e.event_type == "ed.left_without_being_seen" for e in ed_events)
    arrivals = sum(e.event_type == "ed.arrival" for e in ed_events)
    open_ed = list(db.scalars(select(Encounter.status).where(Encounter.hospital_id == hid, Encounter.type == "ed",
                                                              Encounter.ended_at.is_(None))))
    boarding = list(db.scalars(select(BedRequest).where(BedRequest.hospital_id == hid, BedRequest.status == "waiting",
                                                         BedRequest.source == "ed")))
    longest_boarding = max(((now - as_utc(r.requested_at)).total_seconds() / 60 for r in boarding), default=0)

    snap = build_snapshot(db, ctx)
    over_ratio = [w for w in snap.wards.values() if w.capacity is not None and w.occupied > w.capacity]
    absent_now = db.scalar(select(func.count()).select_from(Shift).join(Staff, Staff.id == Shift.staff_id).where(
        Staff.hospital_id == hid, Shift.status == "absent", Shift.starts_at <= now, Shift.ends_at > now)) or 0
    plans_pending = db.scalar(select(func.count()).select_from(Plan).where(Plan.hospital_id == hid,
                                                                           Plan.status == "proposed")) or 0
    reports_pending = db.scalar(select(func.count()).select_from(ReportReview).join(Report, Report.id == ReportReview.report_id)
                                .where(Report.hospital_id == hid, ReportReview.status == "draft")) or 0
    handovers_pending = db.scalar(select(func.count()).select_from(Handover).where(
        Handover.hospital_id == hid, Handover.status == "confirmed")) or 0
    emergency = db.scalar(select(func.count()).select_from(OpdRegistration).where(
        OpdRegistration.hospital_id == hid, OpdRegistration.status == "emergency_redirect",
        OpdRegistration.registered_at >= start)) or 0

    kpis = {
        "opd_wait_median_minutes": round(median(waits), 1) if waits else None, "opd_waiting_now": len(opd_waiting),
        "ed_door_to_doctor_median_minutes": round(median(d2d), 1) if d2d else None,
        "ed_in_department": len(open_ed),
        "ed_waiting_for_doctor": sum(s in ("waiting_triage", "waiting_doctor") for s in open_ed),
        "ed_waiting_for_bed": len(boarding), "ed_longest_bed_wait_minutes": round(longest_boarding),
        "occupancy_pct": board["summary"]["occupancy_pct"], "free_beds": board["summary"]["by_status"].get("free", 0),
        "beds_freeing_next_4h": freeing[4], "staff_absent_now": absent_now, "wards_over_nurse_ratio": len(over_ratio),
        "pending_approvals": plans_pending + reports_pending + handovers_pending,
        "pending_breakdown": {"plans": plans_pending, "reports": reports_pending, "handovers": handovers_pending},
        "ed_arrivals_today": arrivals, "ed_lwbs_today": lwbs,
    }
    alerts = []
    for w in over_ratio:
        alerts.append({"severity": "high", "text": f"{w.name} is over its nurse ratio "
                       f"({w.occupied} patients, {w.nurses_on_shift} nurses)", "link": "/staffing"})
    if longest_boarding >= 240:
        alerts.append({"severity": "high", "text": f"An admitted ED patient has waited {round(longest_boarding / 60, 1)} h for a bed",
                       "link": "/command"})
    if arrivals and lwbs / arrivals >= 0.05:
        alerts.append({"severity": "medium", "text": f"{lwbs} ED patients left without being seen today", "link": "/beds"})
    if (board["summary"]["occupancy_pct"] or 0) >= 92:
        alerts.append({"severity": "medium", "text": f"Bed occupancy {board['summary']['occupancy_pct']}%: plan discharges early",
                       "link": "/discharge"})
    if emergency:
        alerts.append({"severity": "medium", "text": f"{emergency} patients sent to Emergency by the OPD chat today", "link": "/front-desk"})
    if plans_pending:
        alerts.append({"severity": "info", "text": f"{plans_pending} plan(s) waiting for approval", "link": "/command"})
    if reports_pending:
        alerts.append({"severity": "info", "text": f"{reports_pending} report(s) waiting for review", "link": "/reports"})
    order = {"high": 0, "medium": 1, "info": 2}
    alerts.sort(key=lambda a: order[a["severity"]])
    return {
        "hospital": ctx.to_json(), "kpis": kpis, "alerts": alerts,
        "charts": {
            "occupancy_by_ward": [{"ward": w["name"], "pct": round(100 * (w["counts"]["occupied"] + w["counts"]["freeing"])
                                                                 / max(1, len(w["beds"]))), "beds": len(w["beds"])}
                                  for w in board["wards"]],
            "ed_arrivals_by_hour": [{"hour": h, "count": arrivals_by_hour.get(h, 0)}
                                    for h in range(0, now.astimezone(IST).hour + 1)],
            "opd_by_department": sorted(({"department": k, **v} for k, v in by_dept.items()), key=lambda d: -(d["waiting"] + d["seen"])),
            "beds_freeing": [{"hours": h, "beds": v} for h, v in freeing.items()],
        },
    }
