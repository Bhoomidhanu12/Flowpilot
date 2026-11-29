"""Operational policies compared by the simulator.

``BaselinePolicy`` models today's manual process: first-come-first-served
queues, a bed manager who checks for beds on a timer, discharge steps done one
after another once the order is signed, and housekeeping told about a vacated
bed by phone some time later.

``FlowPilotPolicy`` delegates the same decisions to agents (see
``backend.sim.agents``). Every state-changing proposal becomes a ``Plan`` that a
simulated authorised human approves before it is executed.
"""

from __future__ import annotations

from collections.abc import Callable, Generator
from typing import TYPE_CHECKING, Any

from backend.models import Plan
from backend.sim.agents import AgentSuite, HeuristicAgents
from backend.sim.config import MINUTES_PER_DAY, SimConfig
from backend.sim.hospital import lognormal_from_u

if TYPE_CHECKING:
    from backend.sim.hospital import AdmitRequest, BedRec, SimHospital, Stay

TRIAGE_HEAD_START_MINUTES = {1: 10_000, 2: 60, 3: 20, 4: 0, 5: -10}
BASELINE_SUMMARY_MIN, BASELINE_SUMMARY_SPREAD = 30, 75
FAMILY_MEDIAN_UNINFORMED = 75  # minutes for family to arrive after being called


class Policy:
    """Hooks the hospital calls; defaults implement nothing special."""

    name = "base"
    cleaning_task_creator = "ward_staff"  # who raises the cleaning task after departure

    def start(self, h: SimHospital) -> None: ...
    def ed_priority(self, triage: int, arrived: float) -> float: return 0.0
    def assign_floating_mos(self, h: SimHospital, n: int) -> None:
        h.floats.clear()
        h.floats["MED"] = n
    def on_absences(self, h: SimHospital, pool: str, shift: str, n: int) -> None: ...
    def on_admit_request(self, h: SimHospital, req: AdmitRequest) -> None: ...
    def on_bed_ready(self, h: SimHospital, bed: BedRec) -> None: ...
    def on_discharge_ordered(self, h: SimHospital, stay: Stay) -> None: ...
    def round_offset(self, h: SimHospital, stay: Stay) -> float: return 210 * stay.u["round"]
    def cleaning_report_lag(self, h: SimHospital, u: float) -> float: raise NotImplementedError
    def cleaning_priority(self, h: SimHospital, bed: BedRec) -> float: return 0.0
    def transfer_minutes(self, h: SimHospital, req: AdmitRequest) -> float: raise NotImplementedError
    def discharge_workflow(self, h: SimHospital, stay: Stay) -> Generator: raise NotImplementedError


# --------------------------------------------------------------------- baseline
class BaselinePolicy(Policy):
    name = "baseline"

    def __init__(self, config: SimConfig) -> None:
        self.config = config

    def start(self, h):
        h.env.process(self._bed_manager_rounds(h))

    def ed_priority(self, triage, arrived):
        # First come, first served; only resuscitation cases jump the queue.
        return -10.0 if triage == 1 else 0.0

    def _bed_manager_rounds(self, h):
        while True:
            for req in sorted(h.waiting, key=lambda r: r.requested_at):
                beds = h.free_beds(req.ward)
                if beds:
                    h.assign_bed(req, beds[0], by="bed_manager_round")
            minute = h.now % MINUTES_PER_DAY
            day_time = 8 * 60 <= minute < 20 * 60
            yield h.env.timeout(
                self.config.baseline_bed_round_day_minutes if day_time
                else self.config.baseline_bed_round_night_minutes
            )

    def cleaning_report_lag(self, h, u):
        return 20 + 70 * u  # ward staff phone housekeeping when they get to it

    def transfer_minutes(self, h, req):
        return 20 + 40 * req.u["transfer"]  # porter found manually

    def discharge_workflow(self, h, stay):
        env, u = h.env, stay.u
        # 1. Resident types the discharge summary after the round.
        yield env.timeout(BASELINE_SUMMARY_MIN + BASELINE_SUMMARY_SPREAD * u["summary"])
        h.mark_checklist(stay, "discharge_summary")
        # 2. File goes to pharmacy with the next ward-attendant run (every 2 h).
        yield env.timeout(_until_next_multiple(h.now, 120))
        task = h.create_task("pharmacy", "Discharge medicines (TTO)", encounter=stay.encounter)
        yield env.process(h.use_pool("pharmacist", 8 + 7 * u["pharm"]))
        h.complete_task(task)
        h.mark_checklist(stay, "pharmacy_tto")
        # 3. File walks to billing / records for clearance.
        yield env.timeout(15 + 30 * u["file"])
        task = h.create_task("billing", "Billing & clearance", encounter=stay.encounter)
        yield env.process(h.use_pool("billing_clerk", 8 + 10 * u["bill"]))
        h.complete_task(task)
        h.mark_checklist(stay, "billing_clearance")
        # 4. Only now is the family told to come; they travel from home.
        h.mark_checklist(stay, "family_informed")
        yield env.timeout(lognormal_from_u(u["family"], FAMILY_MEDIAN_UNINFORMED, 0.6))


# -------------------------------------------------------------------- flowpilot
class FlowPilotPolicy(Policy):
    name = "flowpilot"
    cleaning_task_creator = "bed_agent"

    def __init__(self, config: SimConfig, agents: AgentSuite | None = None) -> None:
        self.config = config
        self.agents: AgentSuite = agents or HeuristicAgents(
            overflow_after_minutes=config.flowpilot_overflow_after_minutes,
            discharge_recall=config.flowpilot_discharge_recall,
        )
        self._matching = False
        self._float_plan_pending = False

    # -- lifecycle
    def start(self, h):
        h.env.process(self._discharge_predictor(h))
        h.env.process(self._opd_rebalancer(h))
        h.env.process(self._matcher_tick(h))
        h.env.process(self._ed_surge_watch(h))

    def ed_priority(self, triage, arrived):
        # Acuity-weighted queue with ageing: arrival time minus a head start
        # for the nurse-assigned triage level, so sicker patients go first but
        # low-acuity patients are not starved indefinitely.
        return arrived - TRIAGE_HEAD_START_MINUTES[triage]

    # -- plans and simulated human approval
    def propose(
        self,
        h: SimHospital,
        *,
        kind: str,
        agent: str,
        recommendation: str,
        reasons: list[str],
        alternatives: list[str],
        approver: str,
        delay: tuple[float, float],
        approve_p: float,
        execute: Callable[[], bool],
        on_reject: Callable[[], None] | None = None,
        details: dict[str, Any] | None = None,
    ) -> Plan:
        plan = h.writer.create(Plan(
            hospital_id=h.hospital_row.id, created_by_agent=agent,
            recommendation=recommendation, reasons=reasons, alternatives=alternatives,
            status="proposed",
        ))
        h.metrics.plans[f"{kind}:proposed"] += 1
        h.writer.event("plan.proposed", h.now, plan_id=plan.id, kind=kind, agent=agent,
                       recommendation=recommendation, approver_role=approver, **(details or {}))
        h.writer.audit(actor_type="agent", action="plan.proposed", entity_type="plan",
                       entity_id=plan.id, details={"agent": agent, "kind": kind,
                                                   "recommendation": recommendation})
        h.env.process(self._decide(h, plan, kind, approver, delay, approve_p, execute, on_reject))
        return plan

    def _decide(self, h, plan, kind, approver, delay, approve_p, execute, on_reject):
        rng = h.rng_policy
        yield h.env.timeout(delay[0] + (delay[1] - delay[0]) * rng.random())
        approved = rng.random() < approve_p
        plan.status = "approved" if approved else "rejected"
        plan.decision_at = h.writer.at_utc(h.now)
        h.writer.audit(actor_type="human", action=f"plan.{plan.status}", entity_type="plan",
                       entity_id=plan.id, details={"role": approver, "kind": kind})
        h.writer.event(f"plan.{plan.status}", h.now, plan_id=plan.id, kind=kind,
                       decided_by_role=approver)
        h.metrics.plans[f"{kind}:{plan.status}"] += 1
        if not approved:
            if on_reject:
                on_reject()
            return
        if execute():
            plan.status = "executed"
            h.metrics.plans[f"{kind}:executed"] += 1
            h.writer.event("plan.executed", h.now, plan_id=plan.id, kind=kind)
        else:
            h.metrics.plans[f"{kind}:stale"] += 1
            h.writer.event("plan.stale", h.now, plan_id=plan.id, kind=kind)

    # -- bed flow
    def on_admit_request(self, h, req):
        self.match(h)

    def on_bed_ready(self, h, bed):
        self.match(h)

    def _matcher_tick(self, h):
        while True:
            yield h.env.timeout(15)
            self.match(h)

    def match(self, h):
        if self._matching:
            return
        self._matching = True
        try:
            for req in self.agents.bed_queue_order(h, list(h.waiting)):
                if (not req.waiting or req.pending_plan or req.reserved_bed is not None
                        or h.now < req.retry_after):
                    continue
                proposal = self.agents.propose_bed(h, req)
                if proposal is not None:
                    self._propose_bed(h, req, proposal)
        finally:
            self._matching = False

    def _propose_bed(self, h, req, p):
        bed = p.bed
        req.pending_plan = True
        bed.pending_plan = True
        overflow = p.overflow

        def release():
            req.pending_plan = False
            bed.pending_plan = False

        def execute() -> bool:
            release()
            try:
                if not req.waiting:
                    return False
                if bed.row.status == "free":  # also covers a reserved bed that freed meanwhile
                    return h.assign_bed(req, bed, by="flowpilot", overflow=overflow)
                if (p.action == "reserve" and bed.reserved_for is None
                        and bed.row.status in ("freeing", "cleaning")):
                    h.reserve_upcoming(req, bed)
                    return True
                return False
            finally:
                self.match(h)

        def reject():
            release()
            req.retry_after = h.now + 30
            self.match(h)

        verb = "Overflow" if overflow else ("Pre-assign" if p.action == "reserve" else "Assign")
        self.propose(
            h, kind=f"bed_{'overflow' if overflow else p.action}", agent="bed_allocation",
            recommendation=f"{verb} bed {bed.row.bed_number} for request #{req.seq} "
                           f"({req.source.upper()}, wants {req.ward})",
            reasons=p.reasons, alternatives=p.alternatives,
            approver="bed_manager",
            delay=(8, 20) if overflow else (2, 6),
            approve_p=0.85 if overflow else 0.97,
            execute=execute, on_reject=reject,
            details={"request": req.seq, "bed_id": bed.row.id},
        )

    def transfer_minutes(self, h, req):
        return 10 + 20 * req.u["transfer"]  # transport task dispatched with the bed

    # -- discharge
    def _discharge_predictor(self, h):
        """Every evening at 18:00, flag tomorrow's likely discharges and start prep."""
        first = 18 * 60
        yield h.env.timeout(first)
        while True:
            horizon = (h.day_of(h.now) + 1) * MINUTES_PER_DAY + 12 * 60 + 30
            for stay in self.agents.predict_discharges(h, horizon):
                self._prepare_discharge(h, stay)
            yield h.env.timeout(MINUTES_PER_DAY)

    def _prepare_discharge(self, h, stay):
        from backend.models import DischargeChecklist

        stay.predicted = True
        h.metrics.discharges_predicted += 1
        stay.checklist = h.writer.create(DischargeChecklist(
            encounter_id=stay.encounter.id, created_by_agent="discharge",
            items=[{"item": i, "done": False} for i in
                   ("discharge_summary", "pharmacy_tto", "billing_clearance", "family_informed")],
        ))
        h.writer.event("ipd.discharge_predicted", h.now, encounter_id=stay.encounter.id,
                       ward=stay.ward, expected="tomorrow_morning", agent="discharge",
                       note="Prediction only; discharge decision remains with the treating doctor")
        stay.pharmacy_prepped = h.env.event()
        h.env.process(self._prep_pharmacy(h, stay))
        task = h.create_task("transport", "Inform family of expected discharge tomorrow",
                             encounter=stay.encounter)
        h.complete_task(task)

    def _prep_pharmacy(self, h, stay):
        task = h.create_task("pharmacy", "Pre-pack discharge medicines (provisional)",
                             encounter=stay.encounter)
        yield h.env.process(h.use_pool("pharmacist", 8 + 7 * stay.u["pharm"], priority=1))
        h.complete_task(task)
        stay.pharmacy_prepped.succeed()

    def round_offset(self, h, stay):
        # The agent's round list puts predicted discharges first.
        return (90 if stay.predicted else 210) * stay.u["round"]

    def on_discharge_ordered(self, h, stay):
        expected = h.now + self.agents.expected_departure_minutes(h, stay)
        h.set_bed_status(stay.bed, "freeing", expected_free_at=expected + 45)
        self.match(h)

    def discharge_workflow(self, h, stay):
        env, u = h.env, stay.u
        if stay.predicted:
            summary_min = 10 + 15 * u["summary"]  # doctor reviews and signs the AI draft
            family_median = 45  # family was told yesterday evening
        else:
            # AI-assisted draft, still typed up and signed by the resident.
            summary_min = 0.6 * (BASELINE_SUMMARY_MIN + BASELINE_SUMMARY_SPREAD * u["summary"])
            family_median = FAMILY_MEDIAN_UNINFORMED
            h.mark_checklist(stay, "family_informed")

        def summary_and_medicines():
            yield env.timeout(summary_min)
            h.mark_checklist(stay, "discharge_summary")
            if stay.pharmacy_prepped is not None:
                yield stay.pharmacy_prepped
                yield env.timeout(5)
            else:
                task = h.create_task("pharmacy", "Discharge medicines (TTO)", encounter=stay.encounter)
                yield env.process(h.use_pool("pharmacist", 8 + 7 * u["pharm"]))
                h.complete_task(task)
            h.mark_checklist(stay, "pharmacy_tto")

        def billing():
            task = h.create_task("billing", "Billing & clearance", encounter=stay.encounter)
            yield env.process(h.use_pool("billing_clerk", 8 + 10 * u["bill"]))
            h.complete_task(task)
            h.mark_checklist(stay, "billing_clearance")

        def family():
            yield env.timeout(lognormal_from_u(u["family"], family_median, 0.6))
            if stay.predicted:
                h.mark_checklist(stay, "family_informed")

        yield env.all_of([env.process(summary_and_medicines()), env.process(billing()),
                          env.process(family())])

    def cleaning_report_lag(self, h, u):
        return 2 + 6 * u  # cleaning task dispatched automatically at departure

    def cleaning_priority(self, h, bed):
        return self.agents.cleaning_priority(h, bed)

    # -- staffing
    def on_absences(self, h, pool, shift, n):
        state = h.pools[pool]
        token = state.shift_token

        def execute() -> bool:
            h.env.process(self._call_in(h, pool, n, token))
            return True

        self.propose(
            h, kind="staff_cover", agent="staffing",
            recommendation=f"Call in on-call cover for {n} absent {pool.replace('_', ' ')}(s), {shift} shift",
            reasons=[f"{n} of {state.present + n} rostered {pool} absent",
                     "Projected queue growth without cover"],
            alternatives=["Run short-staffed", "Redeploy from another unit"],
            approver="medical_superintendent", delay=(10, 25), approve_p=0.9,
            execute=execute, details={"pool": pool, "shift": shift, "absent": n},
        )

    def _call_in(self, h, pool, n, token):
        rng = h.rng_policy
        yield h.env.timeout(45 + 45 * rng.random())
        filled = sum(rng.random() < self.agents.cover_fill_probability(pool) for _ in range(n))
        added = h.add_cover(pool, filled, token)
        h.writer.event("staff.cover_arrived", h.now, pool=pool, requested=n, filled=added)

    def _ed_surge_watch(self, h):
        """Propose a 4-hour on-call ED doctor when the doctor queue keeps building."""
        active_until = -1.0
        day_count: dict[int, int] = {}
        while True:
            yield h.env.timeout(30)
            queue = h.pools["ed_doctor"].pool.queue_length
            day = h.day_of(h.now)
            if (queue < self.config.flowpilot_ed_queue_trigger or h.now < active_until
                    or day_count.get(day, 0) >= 2):
                continue
            day_count[day] = day_count.get(day, 0) + 1
            active_until = h.now + 6 * 60

            def execute() -> bool:
                def arrive():
                    yield h.env.timeout(30 + 30 * h.rng_policy.random())
                    h.metrics.surge_support_shifts += 1
                    h.writer.event("staff.surge_support_started", h.now, pool="ed_doctor",
                                   added=1, minutes=240)
                    yield from h.add_temporary_staff("ed_doctor", 1, 240)
                h.env.process(arrive())
                return True

            self.propose(
                h, kind="ed_surge_support", agent="staffing",
                recommendation="Call in the on-call ED medical officer for 4 hours",
                reasons=[f"{queue} triaged patients waiting for an ED doctor",
                         "Low-acuity patients at risk of leaving without being seen"],
                alternatives=["Redeploy a ward resident temporarily", "No action"],
                approver="medical_superintendent", delay=(10, 20), approve_p=0.9,
                execute=execute, details={"queue": queue},
            )

    def _opd_rebalancer(self, h):
        while True:
            minute = h.now % MINUTES_PER_DAY
            if 8 * 60 + 20 <= minute <= 13 * 60 + 30 and not self._float_plan_pending:
                move = self.agents.propose_float_move(h)
                if move is not None:
                    self._propose_float(h, move)
            yield h.env.timeout(20)

    def _propose_float(self, h, move):
        self._float_plan_pending = True
        day = h.day_of(h.now)

        def done():
            self._float_plan_pending = False

        def execute() -> bool:
            done()
            if h.day_of(h.now) != day or h.floats.get(move.donor, 0) <= 0:
                return False
            h.floats[move.donor] -= 1
            h.floats[move.target] = h.floats.get(move.target, 0) + 1
            h.apply_opd_capacity()
            h.writer.event("staff.reassigned", h.now, role="floating_mo",
                           from_department=move.donor, to_department=move.target)
            return True

        self.propose(
            h, kind="opd_reassign", agent="staffing",
            recommendation=f"Move a floating medical officer from {move.donor} OPD to {move.target} OPD",
            reasons=move.reasons, alternatives=["Keep current allocation"],
            approver="medical_superintendent", delay=(5, 15), approve_p=0.9,
            execute=execute, on_reject=done,
        )


def _until_next_multiple(t: float, step: float) -> float:
    return step - (t % step) if t % step else 0.0


def make_policy(config: SimConfig, agents: AgentSuite | None = None) -> Policy:
    if config.policy == "baseline":
        return BaselinePolicy(config)
    return FlowPilotPolicy(config, agents)
