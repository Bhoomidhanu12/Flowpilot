"""Tests for the Step 1 hospital simulator."""

import random
import re
from datetime import date

import pytest
import simpy
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.models import AuditLog, Base, Event, OpdToken, Patient, Plan, Shift, SimRun
from backend.sim.arrivals import ArrivalModel, next_arrival
from backend.sim.config import SimConfig
from backend.sim.runner import run_simulation
from backend.sim.staff import ShiftedPool
from backend.sim.synthetic import LOCALITIES, PersonFactory


@pytest.fixture
def session_factory():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


def _run(session_factory, **overrides):
    config = SimConfig(
        days=1, speed=0, seed=7, start_date=date(2026, 8, 17), quiet=True, **overrides
    )
    return run_simulation(config, session_factory=session_factory)


def test_synthetic_people_are_local_and_well_formed():
    factory = PersonFactory(random.Random(1), abha_rate=0.5, abha_rng=random.Random(2))
    people = [factory.person(on_date=date(2026, 8, 1)) for _ in range(400)]
    cities = {p.city for p in people}
    assert cities == {"Indore", "Dewas", "Ujjain"}
    for p in people:
        assert re.search(r", (Indore|Dewas|Ujjain), Madhya Pradesh \d{6}$", p.address)
        assert any(loc in p.address for loc, _ in LOCALITIES[p.city])
        if p.abha_id is not None:
            assert re.fullmatch(r"\d{2}-\d{4}-\d{4}-\d{4}", p.abha_id)
    with_abha = sum(p.abha_id is not None for p in people)
    assert 120 < with_abha < 280
    kids = factory.person(on_date=date(2026, 8, 1), age_range=(0, 13))
    assert kids.age_years <= 13


def test_ed_arrivals_peak_late_morning_and_evening_and_surge_adds_load():
    model = ArrivalModel(SimConfig(start_date=date(2026, 8, 17)))
    assert model.ed_rate(11 * 60) > 2 * model.ed_rate(4 * 60)
    assert model.ed_rate(19 * 60) > 2 * model.ed_rate(4 * 60)
    assert model.opd_rate(15 * 60) == 0

    surge = ArrivalModel(SimConfig(start_date=date(2026, 8, 17), dengue_surge=True,
                                   surge_start_day=0))
    t = 4 * 1440 + 11 * 60
    assert surge.ed_rate(t) == pytest.approx(model.ed_rate(t) * 1.4)
    assert surge.dengue_share(t) > 0.25

    rng, count, now = random.Random(3), 0, 0.0
    while True:
        now = next_arrival(rng, now, model.ed_rate, model.ed_rate_max())
        if now >= 1440:
            break
        count += 1
    assert 120 < count < 220


def test_shifted_pool_tracks_capacity_without_interrupting_work():
    env = simpy.Environment()
    pool = ShiftedPool(env, "test", 4)
    pool.set_capacity(2)
    done = []

    def job(name, minutes):
        with pool.request() as req:
            yield req
            yield env.timeout(minutes)
            done.append((name, env.now))

    for i in range(3):
        env.process(job(i, 10))
    env.run(until=1)
    assert pool.busy == 2 and pool.queue_length == 1
    pool.set_capacity(1)  # one goes off shift after finishing their patient
    env.run()
    assert [t for _, t in done] == [10, 10, 20]


def test_baseline_day_writes_patients_events_and_metrics(session_factory):
    result = _run(session_factory, policy="baseline")
    metrics = result["metrics"]
    assert result["status"] == "completed"
    assert metrics["opd"]["visits"] >= 2000
    assert metrics["ed"]["arrivals"] > 100
    assert metrics["plans"] == {}

    with session_factory() as db:
        run = db.scalar(select(SimRun).where(SimRun.run_id == result["run_id"]))
        assert run.status == "completed" and run.metrics["opd"]["visits"] >= 2000
        events = db.scalar(select(func.count()).select_from(Event)
                           .where(Event.correlation_id == result["run_id"]))
        assert events > 5000
        assert db.scalar(select(func.count()).select_from(OpdToken)) >= 2000
        assert db.scalar(select(func.count()).select_from(Patient)
                         .where(Patient.is_synthetic.is_(False))) == 0
        statuses = set(db.scalars(select(Shift.status)))
        assert statuses <= {"present", "absent"}
        assert db.scalar(select(func.count()).select_from(Plan)) == 0


def test_policies_share_arrivals_and_flowpilot_plans_are_human_approved(session_factory):
    baseline = _run(session_factory, policy="baseline")
    flowpilot = _run(session_factory, policy="flowpilot")
    b, f = baseline["metrics"], flowpilot["metrics"]
    # Common random numbers: both policies face the same demand.
    assert b["ed"]["arrivals"] == f["ed"]["arrivals"]
    assert b["opd"]["visits"] == f["opd"]["visits"]
    assert b["staff"]["shifts_absent"] == f["staff"]["shifts_absent"]
    # FlowPilot moves discharges earlier than the sequential manual process.
    assert (f["ipd"]["discharge_order_to_departure"]["median"]
            < b["ipd"]["discharge_order_to_departure"]["median"])

    with session_factory() as db:
        plans = db.scalars(select(Plan).where(Plan.hospital_id == flowpilot["hospital_id"])).all()
        assert plans
        executed = [p for p in plans if p.status == "executed"]
        assert executed and all(p.decision_at is not None for p in executed)
        human_decisions = db.scalar(select(func.count()).select_from(AuditLog)
                                    .where(AuditLog.actor_type == "human"))
        decided = sum(p.status != "proposed" for p in plans)
        assert human_decisions == decided


def test_dengue_surge_raises_ed_load(session_factory):
    calm = _run(session_factory, policy="baseline")
    surge = _run(session_factory, policy="baseline", dengue_surge=True, surge_start_day=0)
    assert surge["metrics"]["ed"]["dengue_like_surge_arrivals"] > 0
    assert surge["metrics"]["ed"]["arrivals"] > calm["metrics"]["ed"]["arrivals"]


def test_config_rejects_unknown_policy():
    with pytest.raises(ValueError):
        SimConfig(policy="magic")
