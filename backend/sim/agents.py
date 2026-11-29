"""Agent interface used by the FlowPilot policy, with rule-based stand-ins.

The simulator never lets an agent change hospital state directly. Agents
return *proposals*; the FlowPilot policy turns each into a ``Plan`` row that a
simulated authorised human (bed manager, medical superintendent) approves or
rejects after a realistic delay, and only then executes it.

``HeuristicAgents`` is a deterministic stand-in so the simulator runs before
the real agents in ``backend/agents`` exist (and so a 2,000-patient day does
not need thousands of LLM calls). Any object implementing ``AgentSuite`` can
be passed to ``FlowPilotPolicy`` instead.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

from backend.sim.config import DEPT_BY_CODE, MINUTES_PER_DAY, WARD_BY_CODE

if TYPE_CHECKING:
    from backend.sim.hospital import AdmitRequest, BedRec, SimHospital, Stay


@dataclass(frozen=True)
class BedProposal:
    action: str  # "assign" | "reserve"
    bed: BedRec
    overflow: bool
    reasons: list[str]
    alternatives: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class FloatMove:
    donor: str
    target: str
    reasons: list[str]


class AgentSuite(Protocol):
    """What the FlowPilot policy needs from the agent layer."""

    def bed_queue_order(self, hospital: SimHospital, waiting: list[AdmitRequest]) -> list[AdmitRequest]: ...

    def propose_bed(self, hospital: SimHospital, req: AdmitRequest) -> BedProposal | None: ...

    def expected_departure_minutes(self, hospital: SimHospital, stay: Stay) -> float: ...

    def predict_discharges(self, hospital: SimHospital, horizon_end: float) -> list[Stay]: ...

    def propose_float_move(self, hospital: SimHospital) -> FloatMove | None: ...

    def cover_fill_probability(self, pool: str) -> float: ...

    def cleaning_priority(self, hospital: SimHospital, bed: BedRec) -> float: ...


class HeuristicAgents:
    """Rule-based stand-ins for the bed, discharge, and staffing agents."""

    def __init__(self, *, overflow_after_minutes: float, discharge_recall: float) -> None:
        self.overflow_after = overflow_after_minutes
        self.recall = discharge_recall

    # ---------------------------------------------------------- bed agent
    def bed_queue_order(self, hospital, waiting):
        """Critical ED patients first, then other ED patients, then electives; FIFO within."""
        def key(req):
            if req.source == "ed":
                band = 0 if (req.triage or 5) <= 2 else 1
            else:
                band = 2
            return (band, req.requested_at)
        return sorted(waiting, key=key)

    def propose_bed(self, hospital, req):
        now = hospital.now
        free = hospital.free_beds(req.ward)
        if free:
            return BedProposal("assign", free[0], False,
                               [f"Bed {free[0].row.bed_number} is clean and free in {req.ward}"])
        upcoming = sorted(hospital.freeing_beds(req.ward), key=lambda b: _expected_free(hospital, b))
        soon = [b for b in upcoming if _expected_free(hospital, b) - now <= 240]
        if soon:
            bed = soon[0]
            eta = round(_expected_free(hospital, bed) - now)
            return BedProposal(
                "reserve", bed, False,
                [f"Bed {bed.row.bed_number} expected free in ~{eta} min ({bed.row.status})"],
                ["Wait for next free bed", "Overflow to partner ward"],
            )
        if now - req.requested_at >= self.overflow_after:
            for ward in WARD_BY_CODE[req.ward].overflow_to:
                if ward == "OBG" and req.patient.sex != "female":
                    continue
                beds = hospital.free_beds(ward)
                if beds:
                    waited = round(now - req.requested_at)
                    return BedProposal(
                        "assign", beds[0], True,
                        [f"Patient waiting {waited} min; no {req.ward} bed expected within 4 h",
                         f"{ward} has {len(beds)} free bed(s); home team continues care"],
                        [f"Keep boarding until a {req.ward} bed frees"],
                    )
        return None

    def expected_departure_minutes(self, hospital, stay):
        return 90.0 if stay.predicted else 210.0

    # ---------------------------------------------------- discharge agent
    def predict_discharges(self, hospital, horizon_end):
        """Flag patients likely to be fit for discharge by tomorrow's round.

        The stand-in peeks at the simulator's hidden fitness time and then
        misses ``1 - recall`` of them, approximating an imperfect model.
        """
        flagged = []
        for stay in hospital.census:
            if stay.predicted or stay.order_at is not None:
                continue
            if stay.fit_at <= horizon_end and hospital.rng_policy.random() < self.recall:
                flagged.append(stay)
        return flagged

    # ----------------------------------------------------- staffing agent
    def propose_float_move(self, hospital):
        """Move a floating MO only if it shortens the worst projected wait.

        Projected wait = (current queue + arrivals expected in the next hour)
        x consult time / doctors. The move must leave the donor better off
        than the target would be, so it does not just relocate the queue.
        """
        now = hospital.now
        total_rate = sum(hospital.arrivals.opd_rate(now + m) for m in range(0, 60, 10)) * 10

        def projected(code: str, delta: int = 0) -> float:
            state, dept = hospital.opd_pools[code], DEPT_BY_CODE[code]
            doctors = state.pool.capacity + delta
            load = state.pool.queue_length + total_rate * dept.share
            if doctors <= 0:  # nobody to see them: treat as a long, urgent wait
                return 120.0 + load * dept.consult_minutes
            return max(0.0, load * dept.consult_minutes / doctors - 60)

        waits = {code: projected(code) for code in hospital.opd_pools}
        target = max(waits, key=waits.get)
        if waits[target] < 20:
            return None
        donors = [c for c, n in hospital.floats.items() if n > 0 and c != target]
        best = None
        for donor in donors:
            donor_after, target_after = projected(donor, -1), projected(target, +1)
            if donor_after < waits[target] - 10 and donor_after <= target_after + 10:
                if best is None or donor_after < best[1]:
                    best = (donor, donor_after, target_after)
        if best is None:
            return None
        donor, donor_after, target_after = best
        return FloatMove(donor, target, [
            f"Projected wait next hour: {target} ~{round(waits[target])} min, "
            f"{donor} ~{round(waits[donor])} min",
            f"After moving one floating MO: {target} ~{round(target_after)} min, "
            f"{donor} ~{round(donor_after)} min",
        ])

    def cleaning_priority(self, hospital, bed) -> float:
        """Clean first the beds that a waiting patient needs."""
        if bed.reserved_for is not None or any(r.ward == bed.ward for r in hospital.waiting):
            return 0.0
        return 1.0

    def cover_fill_probability(self, pool):
        return 0.6


def _expected_free(hospital, bed) -> float:
    if bed.row.status == "cleaning":
        return hospital.now + 30
    if bed.stay is not None and bed.stay.order_at is not None:
        return bed.stay.order_at + hospital.policy.agents.expected_departure_minutes(hospital, bed.stay) + 45
    return hospital.now + MINUTES_PER_DAY
