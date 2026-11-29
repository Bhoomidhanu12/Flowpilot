"""Queue agent: OPD wait predictions and "N patients ahead of you" updates.

Speed is learned from today's queue: the median gap between consecutive
"called" times in the department (this already reflects how many doctors are
seeing patients). With fewer than ``MIN_GAPS`` calls today it falls back to the
department's typical consult time divided by its doctors.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from statistics import median

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.agents.bed_agent import IST, as_utc
from backend.agents.opd_knowledge import DEFAULT_CONSULT_MINUTES, DEFAULT_DOCTORS, DEPARTMENTS
from backend.models import Encounter, OpdToken

MIN_GAPS = 4
MILESTONES = (10, 5, 3, 1, 0)


def day_bounds(now: datetime) -> tuple[datetime, datetime]:
    local = now.astimezone(IST)
    start = datetime.combine(local.date(), time(0), tzinfo=IST).astimezone(UTC)
    # UTC: these bounds go into SQLite queries, which compare naive UTC strings
    return start, start + timedelta(days=1)


def todays_tokens(db: Session, hospital_id: int, now: datetime, department_name: str | None = None):
    start, end = day_bounds(now)
    q = (select(OpdToken).join(Encounter, Encounter.id == OpdToken.encounter_id)
         .where(Encounter.hospital_id == hospital_id, OpdToken.issued_at >= start, OpdToken.issued_at < end))
    if department_name:
        q = q.where(OpdToken.department == department_name)
    return list(db.scalars(q.order_by(OpdToken.issued_at)))


@dataclass
class QueueStatus:
    token_number: str
    department_code: str
    status: str
    ahead: int
    minutes_per_patient: float
    speed_source: str  # observed | typical
    wait_low: int
    wait_high: int

    def to_json(self) -> dict:
        return self.__dict__.copy()


class QueueAgent:
    name = "queue_agent"

    def minutes_per_patient(self, db: Session, hospital_id: int, department_code: str,
                            now: datetime) -> tuple[float, str]:
        name = DEPARTMENTS[department_code]["en"]
        called = sorted(as_utc(t.called_at) for t in todays_tokens(db, hospital_id, now, name)
                        if t.called_at is not None and as_utc(t.called_at) <= now)
        gaps = [(b - a).total_seconds() / 60 for a, b in zip(called, called[1:])][-12:]
        gaps = [g for g in gaps if 0 < g < 60]
        if len(gaps) >= MIN_GAPS:
            return min(30.0, max(0.5, median(gaps))), "observed"
        typical = DEFAULT_CONSULT_MINUTES.get(department_code, 5.0) / max(1, DEFAULT_DOCTORS.get(department_code, 1))
        return max(0.5, typical), "typical"

    def status(self, db: Session, token: OpdToken, hospital_id: int, now: datetime) -> QueueStatus:
        from backend.agents.opd_knowledge import DEPT_NAME_TO_CODE

        code = DEPT_NAME_TO_CODE.get(token.department, "MED")
        ahead = 0
        if token.status == "waiting":
            issued = as_utc(token.issued_at)
            ahead = sum(1 for t in todays_tokens(db, hospital_id, now, token.department)
                        if t.status == "waiting" and as_utc(t.issued_at) < issued)
        mpp, source = self.minutes_per_patient(db, hospital_id, code, now)
        wait = ahead * mpp
        low = 5 * math.floor(wait * 0.75 / 5)
        high = max(5, 5 * math.ceil(wait * 1.3 / 5))
        return QueueStatus(token.token_number, code, token.status, ahead, round(mpp, 1), source,
                           low, high if ahead else 0)

    @staticmethod
    def milestone(ahead: int, last_notified: int | None) -> int | None:
        """The milestone crossed since the last update, if any."""
        for m in MILESTONES:
            if ahead <= m and (last_notified is None or last_notified > m):
                return m
        return None


queue_agent = QueueAgent()
