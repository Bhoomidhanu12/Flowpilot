"""Tests for Step 2: bed agent, bed API, ED waiting list, and live feed."""

from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.websockets import WebSocketDisconnect

from backend.agents.bed_agent import (
    IST,
    BedAgent,
    BedContext,
    History,
    conditional_within,
    latest_round_time,
    next_departure_time,
    p_fit_by,
)
from backend.api.main import app
from backend.models import AuditLog, Base, Bed, Event, Task, User
from backend.services.auth import create_access_token, hash_password
from backend.services.database import get_db
from backend.services.live_feed import LiveFeed
from backend.sim.config import SimConfig
from backend.sim.runner import run_simulation


def ist(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 8, day, hour, minute, tzinfo=IST)


# ------------------------------------------------------------ forecast maths
def test_round_and_departure_windows():
    assert latest_round_time(ist(18, 7), ist(18, 8)) is None  # no round before 09:00
    assert latest_round_time(ist(18, 7), ist(18, 11)) == ist(18, 11)
    assert latest_round_time(ist(18, 14), ist(19, 2)) is None
    assert latest_round_time(ist(18, 14), ist(19, 15)) == ist(19, 12, 30)
    assert next_departure_time(ist(18, 21)) == ist(19, 8, 30)
    assert next_departure_time(ist(18, 5)) == ist(18, 8, 30)
    assert next_departure_time(ist(18, 15)) == ist(18, 15)


def test_conditional_probabilities():
    samples = [30, 60, 90, 120, 150, 180]
    p, remaining = conditional_within(samples, elapsed=100, horizon=60)
    assert p == pytest.approx(2 / 3)  # of 120/150/180, two finish by 160
    assert remaining == pytest.approx(50)
    assert p_fit_by(0, 3.0, "medicine") == pytest.approx(0.5)  # median medicine stay ~3 days
    assert p_fit_by(0, 1.0, "medicine") < p_fit_by(0, 2.0, "medicine") < p_fit_by(0, 4.0, "medicine")
    assert 0 <= p_fit_by(20, 20.5, "obstetrics") <= 1  # far beyond typical stay stays bounded


def _bed(status, **kw):
    return BedContext(bed_id=kw.pop("bed_id", 1), bed_number="MED-M-01", ward_id=1,
                      ward_name="Medicine", ward_type="medicine", status=status, **kw)


def test_forecast_uses_history_and_respects_no_night_departures():
    agent = BedAgent()
    history = History(order_to_departure=[240.0 + i for i in range(30)],
                      turnaround=[60.0 + i for i in range(30)])
    evening = ist(18, 21).astimezone(UTC)
    ordered = _bed("occupied", discharge_ordered=True,
                   discharge_ordered_at=ist(18, 16).astimezone(UTC),
                   admitted_at=ist(15, 12).astimezone(UTC))
    cleaning = _bed("cleaning", bed_id=2, cleaning_since=evening - timedelta(minutes=30))
    free = _bed("free", bed_id=3)
    result = agent.forecast([ordered, cleaning, free], evening, history)
    by_id = {f.bed_id: f for f in result.beds}

    assert 3 not in by_id  # free beds are not "freeing"
    # Ordered at 16:00, ~4 h process -> would leave ~20:00, i.e. tomorrow morning.
    assert by_id[1].probabilities[2] == 0 and by_id[1].probabilities[4] == 0
    assert by_id[1].expected_free_at.astimezone(IST).date() == date(2026, 8, 19)
    # Cleaning for 30 min with a 60-89 min turnaround history: done within 2 h.
    assert by_id[2].probabilities[2] == 1.0 and by_id[2].confidence == "confirmed"


def test_forecast_occupied_without_order_needs_a_ward_round():
    agent = BedAgent()
    long_stay = _bed("occupied", admitted_at=ist(10, 10).astimezone(UTC))
    night = agent.forecast([long_stay], ist(18, 23).astimezone(UTC)).beds[0]
    morning = agent.forecast([long_stay], ist(18, 8).astimezone(UTC)).beds[0]
    assert night.probabilities[2] == 0 and night.probabilities[8] == 0
    assert morning.probabilities[8] > 0.2  # day 9 of a ~3-day stay, round at 09:00


# ----------------------------------------------------------------- API setup
@pytest.fixture(scope="module")
def sim_db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    result = run_simulation(
        SimConfig(policy="baseline", days=1.45, speed=0, seed=5,
                  start_date=date(2026, 8, 17), quiet=True),
        session_factory=factory)
    with factory() as db:
        for email, role in (("bm@test", "bed_manager"), ("doc@test", "doctor"),
                            ("pt@test", "patient")):
            db.add(User(email=email, full_name=role, role=role,
                        password_hash=hash_password("not-used-123")))
        db.commit()
    return factory, result


@pytest.fixture
def client(sim_db):
    factory, _ = sim_db

    def override():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override
    yield TestClient(app)
    app.dependency_overrides.pop(get_db, None)


def token_for(factory, email):
    with factory() as db:
        return create_access_token(db.scalar(select(User).where(User.email == email)))


def auth(factory, email):
    return {"Authorization": f"Bearer {token_for(factory, email)}"}


# ------------------------------------------------------------------ API tests
def test_bed_board_forecast_and_ed_list(client, sim_db):
    factory, result = sim_db
    h = auth(factory, "doc@test")
    board = client.get("/api/v1/beds", headers=h).json()
    assert board["hospital"]["id"] == result["hospital_id"]
    assert board["hospital"]["is_simulation"] and not board["hospital"]["simulation_live"]
    assert board["summary"]["total"] == sum(len(w["beds"]) for w in board["wards"]) > 300
    assert {w["name"] for w in board["wards"]} >= {"Medical ICU", "Paediatrics Ward"}

    fc = client.get("/api/v1/beds/forecast", headers=h).json()
    assert fc["horizons_hours"] == [2, 4, 8]
    assert fc["totals"]["expected_2h"] <= fc["totals"]["expected_4h"] <= fc["totals"]["expected_8h"]
    assert fc["model"]["order_to_departure"]["source"] == "history"
    assert all(0 <= b["probabilities"]["8h"] <= 1 for b in fc["beds"])

    ed = client.get("/api/v1/beds/ed-waiting", headers=h).json()
    assert ed["counts"]["in_ed"] == len(ed["patients"]) > 0
    triaged = [p for p in ed["patients"] if p["triage_level"] is not None]
    assert triaged and all(p["triage_assessed_by"] == "nurse" for p in triaged)
    assert all(p["waited_minutes"] >= 0 for p in ed["patients"])


def test_roles_are_enforced(client, sim_db):
    factory, _ = sim_db
    assert client.get("/api/v1/beds").status_code == 401
    assert client.get("/api/v1/beds", headers=auth(factory, "pt@test")).status_code == 403
    with factory() as db:
        bed_id = db.scalar(select(Bed.id).where(Bed.status == "occupied"))
    r = client.post(f"/api/v1/beds/{bed_id}/status", json={"status": "cleaning"},
                    headers=auth(factory, "doc@test"))
    assert r.status_code == 403  # doctors view; nurses and bed managers update


def test_patient_left_creates_cleaning_task_then_clean_closes_it(client, sim_db):
    factory, result = sim_db
    h = auth(factory, "bm@test")
    with factory() as db:
        bed = db.scalar(select(Bed).where(Bed.status == "occupied"))
        bed_id = bed.id
    sim_clock = client.get("/api/v1/beds", headers=h).json()["hospital"]["as_of"]

    bad = client.post(f"/api/v1/beds/{bed_id}/status", json={"status": "free"}, headers=h)
    assert bad.status_code == 409 and "Allowed" in bad.json()["detail"]

    left = client.post(f"/api/v1/beds/{bed_id}/status", json={"status": "cleaning"}, headers=h)
    assert left.status_code == 200
    tasks = left.json()["tasks"]
    assert len(tasks) == 1 and tasks[0]["type"] == "cleaning" and tasks[0]["status"] == "open"

    clean = client.post(f"/api/v1/beds/{bed_id}/status", json={"status": "free"}, headers=h)
    assert clean.json()["tasks"][0]["status"] == "done"

    with factory() as db:
        assert db.get(Task, tasks[0]["id"]).status == "done"
        actors = {a.actor_type for a in db.scalars(select(AuditLog).where(
            AuditLog.correlation_id == result["run_id"]))}
        assert {"human", "agent"} <= actors
        last = db.scalar(select(Event).where(Event.correlation_id == result["run_id"])
                         .order_by(Event.id.desc()))
        assert last.payload["hospital_id"] == result["hospital_id"]
    # Manual changes on a simulated hospital stay on its simulated clock.
    assert client.get("/api/v1/beds", headers=h).json()["hospital"]["as_of"] == sim_clock


def test_websocket_requires_token_and_says_hello(client, sim_db):
    factory, result = sim_db
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect("/api/v1/beds/live?token=nope") as ws:
            ws.receive_json()
    assert exc.value.code == 4401
    with client.websocket_connect(f"/api/v1/beds/live?token={token_for(factory, 'doc@test')}") as ws:
        hello = ws.receive_json()
        assert hello["type"] == "hello" and hello["hospital"]["run_id"] == result["run_id"]


def test_live_feed_groups_new_events_by_scope(sim_db):
    factory, result = sim_db
    feed = LiveFeed()
    queue = feed.subscribe(result["run_id"])
    assert feed.poll_once(factory) == {}  # first poll starts from "now"
    with factory() as db:
        for event_type in ("bed.status_changed", "opd.token_issued"):
            db.add(Event(event_type=event_type, payload={"bed_id": 1, "new": "free"},
                         source="test", correlation_id=result["run_id"],
                         published_at=datetime.now(UTC)))
        db.commit()
    feed.dispatch(feed.poll_once(factory))
    message = queue.get_nowait()
    assert [e["type"] for e in message["events"]] == ["bed.status_changed"]  # OPD noise filtered
