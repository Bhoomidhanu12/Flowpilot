"""Bed agent: bed-status tracking, freeing forecasts, and cleaning tasks.

The agent never assigns patients to beds or changes a bed's status on its
own. It (1) forecasts which beds are likely to free up in the next 2/4/8 hours
and (2) raises a housekeeping task when a human records that a patient left.

Forecast model
--------------
It learns two durations from this hospital's own recent history (events):

* ``D``: discharge order signed -> patient leaves the bed
* ``C``: patient leaves -> bed is clean and free (turnaround)

and then, per bed:

* ``cleaning`` for ``c`` minutes so far:  P(C <= c + h | C > c)
* discharge ordered ``e`` minutes ago:   P(D + C <= e + h | D > e)
  Conditioning on "not gone yet" matters: at 22:00 a patient whose order was
  signed this morning is almost certainly one of the overnight holds, and the
  history says those leave the next morning.
* occupied, no order yet: the patient must become medically fit, get an order
  on a ward round (09:00-12:30 IST) and then go through D and C. We average,
  over sampled (D, C) pairs, P(fit by the latest useful round time | still in
  hospital after the days already spent), using a per-ward lognormal
  length-of-stay prior.

With too little history (fewer than ``MIN_SAMPLES``) it falls back to fixed
priors (40 min cleaning, 4 h order-to-departure, no departures 20:00-08:00).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta, timezone
from statistics import NormalDist, median
from typing import Any, overload

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models import Bed, Task
from backend.services.audit import record_audit

IST = timezone(timedelta(hours=5, minutes=30), name="IST")
HORIZONS_HOURS = (2, 4, 8)
ROUND_START, ROUND_END = time(9, 0), time(12, 30)
DEPARTURES_FROM, DEPARTURES_UNTIL, MORNING_DEPARTURE = time(8, 0), time(20, 0), time(8, 30)
MIN_SAMPLES = 10
MAX_PAIRS = 400
PRIOR_CLEANING_MINUTES = 40.0
PRIOR_ORDER_TO_DEPARTURE_MINUTES = 240.0
PRIOR_SIGMA = 0.5

# Median length of stay (days) and lognormal sigma, by ward type.
LOS_PRIORS: dict[str, tuple[float, float]] = {
    "medicine": (3.0, 0.55),
    "surgery": (3.5, 0.6),
    "orthopaedics": (5.0, 0.6),
    "paediatrics": (2.5, 0.5),
    "obstetrics": (2.0, 0.45),
    "icu": (3.0, 0.6),
}
DEFAULT_LOS_PRIOR = (4.0, 0.6)

_N = NormalDist()


# ----------------------------------------------------------------- helpers
@overload
def as_utc(dt: datetime) -> datetime: ...
@overload
def as_utc(dt: None) -> None: ...
def as_utc(dt: datetime | None) -> datetime | None:
    """SQLite returns naive datetimes; everything is stored in UTC."""
    if dt is None:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def lognormal_cdf(x: float, median_value: float, sigma: float) -> float:
    if x <= 0:
        return 0.0
    return _N.cdf(math.log(x / median_value) / sigma)


def latest_round_time(start: datetime, deadline: datetime) -> datetime | None:
    """Latest moment in [start, deadline] that falls inside a ward round (IST)."""
    if deadline <= start:
        return None
    s, d = start.astimezone(IST), deadline.astimezone(IST)
    day = d.date()
    while day >= s.date():
        window_start = datetime.combine(day, ROUND_START, tzinfo=IST)
        window_end = datetime.combine(day, ROUND_END, tzinfo=IST)
        lo, hi = max(window_start, s), min(window_end, d)
        if lo <= hi:
            return hi
        day -= timedelta(days=1)
    return None


def next_departure_time(t: datetime) -> datetime:
    """Move a departure that would fall overnight to the next morning (prior model)."""
    local = t.astimezone(IST)
    if local.time() >= DEPARTURES_UNTIL:
        return datetime.combine(local.date() + timedelta(days=1), MORNING_DEPARTURE, tzinfo=IST)
    if local.time() < DEPARTURES_FROM:
        return datetime.combine(local.date(), MORNING_DEPARTURE, tzinfo=IST)
    return t


def known_unfit_since(now: datetime) -> datetime:
    """Latest time at which an unordered patient can be presumed not yet fit.

    Normally the end of the last ward round. From an hour into today's round
    the team has reached most fit patients, so "no order yet" means "not fit
    as of now".
    """
    local = now.astimezone(IST)
    round_start = datetime.combine(local.date(), ROUND_START, tzinfo=IST)
    round_end = datetime.combine(local.date(), ROUND_END, tzinfo=IST)
    if round_start + timedelta(hours=1) <= local < round_end:
        return now
    return round_end if local >= round_end else round_end - timedelta(days=1)


def p_fit_by(known_unfit_days: float, fit_by_days: float, ward_type: str) -> float:
    """P(time-to-fit <= fit_by | time-to-fit > known_unfit), lognormal ward prior.

    ``known_unfit_days`` is the stay length at ``known_unfit_since``: anyone who
    became fit after the last round is still waiting for the next one, so we
    must not condition on "not fit now".
    """
    med, sigma = LOS_PRIORS.get(ward_type.lower(), DEFAULT_LOS_PRIOR)
    f_known = lognormal_cdf(known_unfit_days, med, sigma)
    f_then = lognormal_cdf(fit_by_days, med, sigma)
    survival = max(1.0 - f_known, 0.05)  # long stayers: avoid a 0/0 blow-up
    return min(1.0, max(0.0, (f_then - f_known) / survival))


def conditional_within(samples: list[float], elapsed: float, horizon: float) -> tuple[float, float]:
    """Empirical P(X <= elapsed + horizon | X > elapsed) and median remaining time."""
    alive = [x for x in samples if x > elapsed]
    if not alive:  # longer than anything seen: assume it is close
        return 1.0 - math.exp(-horizon / 60.0), 60.0
    p = sum(x <= elapsed + horizon for x in alive) / len(alive)
    return p, median(alive) - elapsed


def _thin(values: list[float], n: int) -> list[float]:
    if len(values) <= n:
        return list(values)
    step = len(values) / n
    return [values[int(i * step)] for i in range(n)]


# -------------------------------------------------------------- data types
@dataclass
class BedContext:
    """What the agent needs to know about one bed."""

    bed_id: int
    bed_number: str
    ward_id: int
    ward_name: str
    ward_type: str
    status: str
    admitted_at: datetime | None = None
    discharge_ordered_at: datetime | None = None
    discharge_ordered: bool = False
    expected_free_at: datetime | None = None
    cleaning_since: datetime | None = None


@dataclass
class BedForecast:
    bed_id: int
    bed_number: str
    ward_id: int
    ward_name: str
    status: str
    probabilities: dict[int, float]
    expected_free_at: datetime | None
    confidence: str  # confirmed | likely | possible | unlikely
    basis: str

    def to_json(self) -> dict[str, Any]:
        return {
            "bed_id": self.bed_id,
            "bed_number": self.bed_number,
            "ward_id": self.ward_id,
            "ward_name": self.ward_name,
            "status": self.status,
            "probabilities": {f"{h}h": round(p, 2) for h, p in self.probabilities.items()},
            "expected_free_at": self.expected_free_at.isoformat() if self.expected_free_at else None,
            "confidence": self.confidence,
            "basis": self.basis,
        }


@dataclass
class History:
    """Recent durations (minutes) learned from this hospital's events."""

    order_to_departure: list[float] = field(default_factory=list)
    turnaround: list[float] = field(default_factory=list)

    @property
    def uses_history(self) -> bool:
        return len(self.order_to_departure) >= MIN_SAMPLES and len(self.turnaround) >= MIN_SAMPLES

    def describe(self) -> dict[str, Any]:
        def stat(values: list[float], prior: float) -> dict[str, Any]:
            return {"median_minutes": round(median(values), 1) if values else prior,
                    "samples": len(values), "source": "history" if len(values) >= MIN_SAMPLES else "prior"}
        return {"order_to_departure": stat(self.order_to_departure, PRIOR_ORDER_TO_DEPARTURE_MINUTES),
                "cleaning_turnaround": stat(self.turnaround, PRIOR_CLEANING_MINUTES)}


@dataclass
class ForecastResult:
    as_of: datetime
    history: History
    beds: list[BedForecast] = field(default_factory=list)

    def ward_summary(self) -> list[dict[str, Any]]:
        wards: dict[int, dict[str, Any]] = {}
        for f in self.beds:
            w = wards.setdefault(f.ward_id, {
                "ward_id": f.ward_id, "ward_name": f.ward_name,
                **{f"expected_{h}h": 0.0 for h in HORIZONS_HOURS},
                **{f"likely_{h}h": 0 for h in HORIZONS_HOURS},
            })
            for h, p in f.probabilities.items():
                w[f"expected_{h}h"] += p
                w[f"likely_{h}h"] += p >= 0.5
        for w in wards.values():
            for h in HORIZONS_HOURS:
                w[f"expected_{h}h"] = round(w[f"expected_{h}h"], 1)
        return sorted(wards.values(), key=lambda w: w["ward_name"])


# -------------------------------------------------------------------- agent
class BedAgent:
    """Forecasts bed availability and raises cleaning tasks."""

    name = "bed_agent"

    def forecast(self, beds: list[BedContext], now: datetime, history: History | None = None) -> ForecastResult:
        history = history or History()
        result = ForecastResult(now, history)
        d_samples = sorted(history.order_to_departure)
        c_samples = sorted(history.turnaround)
        empirical_d = len(d_samples) >= MIN_SAMPLES
        empirical_c = len(c_samples) >= MIN_SAMPLES
        if empirical_d and empirical_c:
            d_thin, c_thin = _thin(d_samples, 40), _thin(c_samples, 10)
            pairs = [(d, d + c) for d in d_thin for c in c_thin][:MAX_PAIRS]
        else:
            pairs = []
        for bed in beds:
            fc = self._forecast_bed(bed, now, d_samples, c_samples, pairs, empirical_c)
            if fc is not None:
                result.beds.append(fc)
        result.beds.sort(key=lambda f: (-f.probabilities[HORIZONS_HOURS[0]],
                                        -f.probabilities[HORIZONS_HOURS[1]],
                                        -f.probabilities[HORIZONS_HOURS[-1]], f.bed_number))
        return result

    def _forecast_bed(self, bed, now, d_samples, c_samples, pairs, empirical_c) -> BedForecast | None:
        minutes = {h: h * 60.0 for h in HORIZONS_HOURS}

        if bed.status == "cleaning":
            since = bed.cleaning_since or now
            c = max(0.0, (now - since).total_seconds() / 60)
            if empirical_c:
                probs = {h: conditional_within(c_samples, c, m)[0] for h, m in minutes.items()}
                remaining = conditional_within(c_samples, c, 0)[1]
            else:
                remaining = max(5.0, PRIOR_CLEANING_MINUTES - c)
                probs = {h: lognormal_cdf(m, remaining, PRIOR_SIGMA) for h, m in minutes.items()}
            return self._make(bed, probs, now + timedelta(minutes=remaining),
                              f"Patient left {c:.0f} min ago; awaiting/under cleaning")

        if bed.status == "freeing" or bed.discharge_ordered:
            if bed.expected_free_at is not None:
                remaining = max(30.0, (bed.expected_free_at - now).total_seconds() / 60)
                probs = {h: lognormal_cdf(m, remaining, PRIOR_SIGMA) for h, m in minutes.items()}
                return self._make(bed, probs, now + timedelta(minutes=remaining),
                                  "Discharge ordered; staff estimate entered")
            ordered = bed.discharge_ordered_at or now
            label = f"Discharge ordered {ordered.astimezone(IST):%d %b %H:%M}"
            if pairs:
                # Replay each historical (D, C) from this bed's order time, with
                # no departures overnight, keeping outcomes still in the future.
                remainders = []
                for d, total in pairs:
                    departure = next_departure_time(ordered + timedelta(minutes=d))
                    if departure > now:
                        free_at = departure + timedelta(minutes=total - d)
                        remainders.append((free_at - now).total_seconds() / 60)
                if not remainders:  # longer than anything seen: leaves at the next opportunity
                    departure = next_departure_time(now + timedelta(minutes=30))
                    base = (departure - now).total_seconds() / 60
                    remainders = [base + (total - d) for d, total in pairs]
                probs = {h: sum(r <= m for r in remainders) / len(remainders)
                         for h, m in minutes.items()}
                remaining = max(5.0, median(remainders))
                basis = f"{label}; based on {len(d_samples)} recent discharges here"
            else:
                departure = next_departure_time(max(
                    ordered + timedelta(minutes=PRIOR_ORDER_TO_DEPARTURE_MINUTES),
                    now + timedelta(minutes=30)))
                remaining = (departure - now).total_seconds() / 60 + PRIOR_CLEANING_MINUTES
                probs = {h: lognormal_cdf(m, remaining, PRIOR_SIGMA) for h, m in minutes.items()}
                basis = f"{label}; typical 4 h to leave + cleaning (little history yet)"
            return self._make(bed, probs, now + timedelta(minutes=remaining), basis)

        if bed.status != "occupied" or bed.admitted_at is None:
            return None  # free, reserved, blocked: nothing to forecast

        def days_since_admission(t: datetime) -> float:
            return max(0.0, (t - bed.admitted_at).total_seconds() / 86400)

        elapsed_days = days_since_admission(now)
        known_unfit = days_since_admission(max(known_unfit_since(now), bed.admitted_at))
        process = [total for _, total in pairs] or [PRIOR_ORDER_TO_DEPARTURE_MINUTES + PRIOR_CLEANING_MINUTES]
        process = _thin(sorted(process), 25)
        probs = {}
        for h, m in minutes.items():
            total = 0.0
            for proc in process:
                order_by = latest_round_time(now, now + timedelta(minutes=m - proc))
                if order_by is not None:
                    total += p_fit_by(known_unfit, days_since_admission(order_by), bed.ward_type)
            probs[h] = total / len(process)
        med, _ = LOS_PRIORS.get(bed.ward_type.lower(), DEFAULT_LOS_PRIOR)
        basis = (f"No discharge order yet; day {int(elapsed_days) + 1} of stay "
                 f"(typical {bed.ward_type} stay ~{med:g} days)")
        return self._make(bed, probs, None, basis)

    @staticmethod
    def _make(bed: BedContext, probabilities: dict[int, float], expected: datetime | None,
              basis: str) -> BedForecast:
        mid, last = probabilities[HORIZONS_HOURS[1]], probabilities[HORIZONS_HOURS[-1]]
        if bed.status == "cleaning" and probabilities[HORIZONS_HOURS[0]] >= 0.8:
            confidence = "confirmed"
        elif mid >= 0.5:
            confidence = "likely"
        elif last >= 0.2:
            confidence = "possible"
        else:
            confidence = "unlikely"
        return BedForecast(bed.bed_id, bed.bed_number, bed.ward_id, bed.ward_name, bed.status,
                           probabilities, expected, confidence, basis)

    # ------------------------------------------------------ cleaning tasks
    def on_status_changed(
        self, db: Session, bed: Bed, *, hospital_id: int, old: str, new: str,
        now: datetime | None = None, correlation_id: str | None = None,
    ) -> list[Task]:
        """React to a human-recorded bed status change. Returns tasks touched.

        ``now`` is the hospital's clock (simulated time for simulated hospitals).
        """
        now = now or datetime.now(UTC)
        open_tasks = list(db.scalars(select(Task).where(
            Task.bed_id == bed.id, Task.type == "cleaning",
            Task.status.in_(("open", "in_progress")),
        )))
        if new == "cleaning" and not open_tasks:
            task = Task(
                hospital_id=hospital_id, bed_id=bed.id, type="cleaning", status="open",
                description=f"Terminal clean of bed {bed.bed_number} (patient left)",
                due_at=now + timedelta(minutes=45),
            )
            db.add(task)
            db.flush()
            record_audit(db, actor_type="agent", action="task.created", entity_type="task",
                         entity_id=task.id, correlation_id=correlation_id,
                         details={"agent": self.name, "bed_id": bed.id, "reason": "patient_left"})
            return [task]
        if new == "free" and old == "cleaning":
            for task in open_tasks:
                task.status = "done"
            return open_tasks
        return []


bed_agent = BedAgent()
