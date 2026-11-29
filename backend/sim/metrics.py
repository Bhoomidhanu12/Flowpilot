"""Operational metrics recorded identically for every policy."""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from statistics import mean, median
from typing import Any


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))
    return ordered[index]


def summarize(values: list[float], unit: str = "min") -> dict[str, Any]:
    """Count, mean, median, p90 and max, rounded for display."""
    if not values:
        return {"n": 0, "unit": unit}
    return {
        "n": len(values),
        "unit": unit,
        "mean": round(mean(values), 1),
        "median": round(median(values), 1),
        "p90": round(_pct(values, 0.9), 1),
        "max": round(max(values), 1),
    }


@dataclass
class Metrics:
    ed_arrivals: int = 0
    ed_dengue_like: int = 0
    ed_lwbs: int = 0
    ed_referred: int = 0
    ed_admitted: int = 0
    ed_discharged_home: int = 0
    ed_door_to_doctor: list[float] = field(default_factory=list)
    ed_length_of_stay: list[float] = field(default_factory=list)
    ed_boarding: list[float] = field(default_factory=list)
    ed_boarding_high_priority: list[float] = field(default_factory=list)  # triage 1-2

    opd_visits: int = 0
    opd_unseen: int = 0
    opd_visits_by_day: Counter[int] = field(default_factory=Counter)
    opd_wait: dict[str, list[float]] = field(default_factory=lambda: defaultdict(list))
    opd_last_consult_minute: dict[int, float] = field(default_factory=dict)

    admissions: int = 0
    elective_admissions: int = 0
    overflow_placements: int = 0
    admit_wait_elective: list[float] = field(default_factory=list)
    discharges: int = 0
    length_of_stay_days: list[float] = field(default_factory=list)
    order_to_departure: list[float] = field(default_factory=list)
    fit_to_departure: list[float] = field(default_factory=list)
    departure_hours: list[float] = field(default_factory=list)
    overnight_discharge_delays: int = 0
    discharges_predicted: int = 0
    bed_turnaround: list[float] = field(default_factory=list)
    discharge_order_to_bed_ready: list[float] = field(default_factory=list)
    cleaning_report_lag: list[float] = field(default_factory=list)

    occupancy_samples: list[float] = field(default_factory=list)
    boarding_queue_samples: list[int] = field(default_factory=list)
    peak_boarding_queue: int = 0

    shifts_rostered: int = 0
    shifts_absent: int = 0
    covers_filled: int = 0
    surge_support_shifts: int = 0

    plans: Counter[str] = field(default_factory=Counter)

    def summary(self) -> dict[str, Any]:
        dep = self.departure_hours
        opd_all = [w for waits in self.opd_wait.values() for w in waits]
        return {
            "ed": {
                "arrivals": self.ed_arrivals,
                "dengue_like_surge_arrivals": self.ed_dengue_like,
                "left_without_being_seen": self.ed_lwbs,
                "lwbs_rate": round(self.ed_lwbs / self.ed_arrivals, 4)
                if self.ed_arrivals else None,
                "admitted": self.ed_admitted,
                "discharged_home": self.ed_discharged_home,
                "referred": self.ed_referred,
                "door_to_doctor": summarize(self.ed_door_to_doctor),
                "length_of_stay": summarize(self.ed_length_of_stay),
                "boarding_time": summarize(self.ed_boarding),
                "boarding_time_high_priority": summarize(self.ed_boarding_high_priority),
            },
            "opd": {
                "visits": self.opd_visits,
                "not_seen_by_close": self.opd_unseen,
                "visits_per_day": dict(sorted(self.opd_visits_by_day.items())),
                "wait_all": summarize(opd_all),
                "worst_department_p90": max(
                    (round(_pct(w, 0.9), 1) for w in self.opd_wait.values() if w), default=None),
                "wait_by_department": {
                    dept: summarize(waits) for dept, waits in sorted(self.opd_wait.items())
                },
                "last_consult_hour_by_day": {
                    day: round((m % 1440) / 60, 2)
                    for day, m in sorted(self.opd_last_consult_minute.items())
                },
            },
            "ipd": {
                "admissions": self.admissions,
                "elective_admissions": self.elective_admissions,
                "overflow_placements": self.overflow_placements,
                "elective_admit_wait": summarize(self.admit_wait_elective),
                "discharges": self.discharges,
                "length_of_stay": summarize(self.length_of_stay_days, "days"),
                "discharge_order_to_departure": summarize(self.order_to_departure),
                "medically_fit_to_departure": summarize(self.fit_to_departure),
                "discharges_before_noon_pct": _share(dep, lambda h: h < 12),
                "discharges_before_2pm_pct": _share(dep, lambda h: h < 14),
                "median_departure_hour": round(median(dep), 2) if dep else None,
                "overnight_discharge_delays": self.overnight_discharge_delays,
                "discharges_predicted": self.discharges_predicted,
                "bed_turnaround": summarize(self.bed_turnaround),
                "discharge_order_to_bed_ready": summarize(self.discharge_order_to_bed_ready),
                "cleaning_report_lag": summarize(self.cleaning_report_lag),
            },
            "capacity": {
                "mean_occupancy_pct": round(100 * mean(self.occupancy_samples), 1)
                if self.occupancy_samples else None,
                "peak_occupancy_pct": round(100 * max(self.occupancy_samples), 1)
                if self.occupancy_samples else None,
                "mean_boarding_queue": round(mean(self.boarding_queue_samples), 1)
                if self.boarding_queue_samples else None,
                "peak_boarding_queue": self.peak_boarding_queue,
            },
            "staff": {
                "shifts_rostered": self.shifts_rostered,
                "shifts_absent": self.shifts_absent,
                "absence_rate": round(self.shifts_absent / self.shifts_rostered, 4)
                if self.shifts_rostered else None,
                "covers_filled": self.covers_filled,
                "ed_surge_support_shifts": self.surge_support_shifts,
            },
            "plans": dict(sorted(self.plans.items())),
        }


def _share(values: list[float], predicate) -> float | None:
    if not values:
        return None
    return round(100 * sum(1 for v in values if predicate(v)) / len(values), 1)
