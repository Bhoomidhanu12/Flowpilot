"""Staffing agent: replacements for an absent staff member.

Rules (in order):
* same skill: same role; ICU slots need ICU staff (home department ICU);
* redeploy first: someone on the same shift in another ward, taken from the
  ward with the most slack, and only if that ward stays within its nurse ratio;
* otherwise call in an off-duty colleague, only if this shift keeps them under
  the weekly hours cap and they have had an 8-hour rest since their last shift.

Every suggestion shows the patient-to-nurse ratio before and after for the
ward that is short and (for a redeploy) the ward giving someone up. Nothing
changes until a manager approves.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

MIN_REST_HOURS = 8
MAX_SUGGESTIONS = 3


@dataclass
class WardLoad:
    ward_id: int
    name: str
    code: str  # department code used on Staff rows, e.g. "MED-M"
    ward_type: str
    patients: int
    nurses: int
    ratio_limit: float

    @property
    def capacity(self) -> int:
        return math.floor(self.nurses * self.ratio_limit)

    def snapshot(self, nurses: int | None = None) -> dict[str, Any]:
        n = self.nurses if nurses is None else nurses
        per = round(self.patients / n, 1) if n else None
        return {"ward": self.name, "patients": self.patients, "nurses": n,
                "patients_per_nurse": per, "limit": self.ratio_limit,
                "load_pct": round(100 * self.patients / (n * self.ratio_limit)) if n else None}


@dataclass
class Candidate:
    staff_id: int
    name: str
    role: str
    home_department: str | None
    on_shift_ward_id: int | None  # ward they work this shift (None = off duty)
    hours_this_week: float
    hours_since_last_shift: float | None


@dataclass
class Suggestion:
    kind: str  # redeploy | call_in
    staff_id: int
    name: str
    from_ward: str | None
    hours_this_week: float
    hours_after: float
    before: dict[str, Any]
    after: dict[str, Any]
    reasons: list[str] = field(default_factory=list)
    score: float = 0.0

    def to_json(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if k != "score"}


class StaffingAgent:
    name = "staffing_agent"

    def suggest(self, *, target: WardLoad, role: str, shift_hours: float, wards: dict[int, WardLoad],
                candidates: list[Candidate], weekly_cap: float) -> list[Suggestion]:
        icu = target.ward_type == "icu"
        out: list[Suggestion] = []
        for c in candidates:
            if c.role != role:
                continue
            if icu and (c.home_department or "") != "ICU":
                continue  # same skill: ICU needs ICU-trained staff
            if c.on_shift_ward_id is not None:
                if c.on_shift_ward_id == target.ward_id or c.on_shift_ward_id not in wards:
                    continue
                donor = wards[c.on_shift_ward_id]
                if donor.nurses <= 1 or donor.patients > math.floor((donor.nurses - 1) * donor.ratio_limit):
                    continue  # the donor ward would go over its own ratio
                after_load = donor.snapshot(donor.nurses - 1)["load_pct"]
                out.append(Suggestion(
                    "redeploy", c.staff_id, c.name, donor.name, c.hours_this_week, c.hours_this_week,
                    before={"target": target.snapshot(), "donor": donor.snapshot()},
                    after={"target": target.snapshot(target.nurses + 1), "donor": donor.snapshot(donor.nurses - 1)},
                    reasons=[f"Same role ({role}), already on this shift: no extra hours",
                             f"{donor.name} stays within its ratio ({after_load}% load after the move)"],
                    score=after_load))
            else:
                if c.hours_this_week + shift_hours > weekly_cap:
                    continue
                if c.hours_since_last_shift is not None and c.hours_since_last_shift < MIN_REST_HOURS:
                    continue
                out.append(Suggestion(
                    "call_in", c.staff_id, c.name, None, c.hours_this_week, c.hours_this_week + shift_hours,
                    before={"target": target.snapshot()},
                    after={"target": target.snapshot(target.nurses + 1)},
                    reasons=[f"Off duty; {c.hours_this_week:g} h this week → {c.hours_this_week + shift_hours:g} h "
                             f"(cap {weekly_cap:g} h)",
                             "Rested: " + ("no recent shift" if c.hours_since_last_shift is None
                                           else f"{c.hours_since_last_shift:.0f} h since last shift")],
                    score=200 + c.hours_this_week))  # redeploys from a slack ward rank first
        out.sort(key=lambda s: s.score)
        return out[:MAX_SUGGESTIONS]


staffing_agent = StaffingAgent()
