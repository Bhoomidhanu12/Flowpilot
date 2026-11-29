"""Tests for Step 3: planning agent, explainer, copilot, and plan approval."""

import asyncio
import json
from datetime import UTC, date, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.agents.copilot import Copilot, parse_scenario
from backend.agents.plan_explainer import PlanExplainer
from backend.agents.planning_agent import (
    BedSlot,
    PlanningAgent,
    PlanningSnapshot,
    WaitingPatient,
    WardState,
)
from backend.api.main import app
from backend.harness.guardrails import allowed_numbers, unknown_numbers
from backend.models import AuditLog, Base, Bed, BedRequest, Notification, Task, User
from backend.services.auth import create_access_token, hash_password
from backend.services.config import get_settings
from backend.services.database import get_db
from backend.services.llm import LLMResponse, ToolCall
from backend.sim.config import SimConfig
from backend.sim.runner import run_simulation

NOW = datetime(2026, 8, 18, 5, 0, tzinfo=UTC)


# ------------------------------------------------------------ fixtures
def ward(ward_id, name, *, sex=None, nurses=4, ratio=10, occupied=10, overflow=(), max_age=None):
    return WardState(ward_id=ward_id, name=name, ward_type="medicine", beds_total=40,
                     occupied=occupied, ratio=ratio, nurses_on_shift=nurses, nurses_rostered=nurses,
                     sex_restriction=sex, max_age=max_age, overflow_ward_ids=list(overflow))


def patient(key, ward_id, *, sex="male", triage=3, waited=60, isolation=False, age=40):
    return WaitingPatient(key=key, label=key, sex=sex, age=age, requested_ward_id=ward_id,
                          source="ed", triage=triage, waited_minutes=waited, isolation=isolation,
                          request_id=None)


def slot(key, ward_id, *, kind="free", ready=0.0, p=1.0, isolation=False):
    return BedSlot(key=key, bed_number=key, ward_id=ward_id, kind=kind, available_in=ready,
                   probability=p, isolation=isolation)


def snapshot(patients, slots, wards, **kw):
    return PlanningSnapshot(hospital_id=1, hospital_name="Test", as_of=NOW, shift="morning",
                            patients=patients, slots=slots, wards={w.ward_id: w for w in wards},
                            ed_doctors_on_shift=kw.get("doctors", 3), ed_doctors_rostered=kw.get("rostered", 4),
                            ed_waiting_for_doctor=6, ed_census=20)


def assigned(option):
    return {a["patient_key"]: a["slot_key"] for a in option["assignments"]}


# ------------------------------------------------------------ optimiser
def test_respects_sex_isolation_and_priority():
    wards = [ward(1, "Medicine (Male)", sex="male"), ward(2, "Medicine (Female)", sex="female")]
    snap = snapshot(
        [patient("woman", 2, sex="female"), patient("tb", 1, isolation=True),
         patient("t1", 1, triage=1), patient("t4", 1, triage=4, waited=300)],
        [slot("f1", 2), slot("m1", 1), slot("iso", 1, isolation=True)], wards)
    base = PlanningAgent().plan(snap)["options"][0]
    got = assigned(base)
    assert got["woman"] == "f1"            # only the female ward
    assert got["tb"] == "iso"              # isolation room only
    assert got["t1"] == "m1"               # triage 1 beats a long-waiting triage 4
    assert "t4" not in got
    assert base["scores"]["priority_inversions"] == 0


def test_nurse_ratio_blocks_new_admissions_but_not_bed_swaps():
    full = ward(1, "Medicine", nurses=2, ratio=10, occupied=20)  # capacity 20, full
    snap = snapshot([patient("a", 1), patient("b", 1)],
                    [slot("free", 1), slot("dc", 1, kind="discharge", ready=90, p=0.9)], [full])
    option = PlanningAgent().plan(snap)["options"][0]
    got = assigned(option)
    assert list(got.values()) == ["dc"]  # the discharge swap keeps the census unchanged
    assert option["unassigned"][0]["reason"] == "ward is at its nurse-to-patient limit"


def test_overflow_only_to_configured_partner_and_alternatives_are_scored():
    wards = [ward(1, "Medicine", nurses=1, ratio=10, occupied=10, overflow=[2]),
             ward(2, "Surgery", nurses=4, ratio=10, occupied=10), ward(3, "ICU", nurses=4)]
    snap = snapshot([patient("p1", 1, triage=2), patient("p2", 1)],
                    [slot("s1", 2), slot("icu", 3), slot("dc", 1, kind="discharge", ready=200, p=0.7)],
                    wards, doctors=1, rostered=3)
    plan = PlanningAgent().plan(snap)
    base = plan["options"][0]
    assert assigned(base).get("p1") == "s1" and base["assignments"][0]["overflow"]
    assert "icu" not in assigned(base).values()
    assert 2 <= len(plan["options"]) <= 3
    assert plan["recommended_option"] in {o["id"] for o in plan["options"]}
    kinds = {l["kind"] for o in plan["options"] for l in o["levers"]}
    assert kinds & {"fast_track", "discharge_lounge", "move_nurse", "call_in"}
    for o in plan["options"]:
        assert {"expected_wait_minutes", "high_priority_wait_minutes", "max_ward_load_pct",
                "extra_staff_called", "composite"} <= set(o["scores"])


def test_rescore_validates_edits():
    wards = [ward(1, "Medicine (Male)", sex="male"), ward(2, "Medicine (Female)", sex="female")]
    snap = snapshot([patient("m", 1), patient("w", 2, sex="female")],
                    [slot("m1", 1), slot("f1", 2)], wards)
    agent = PlanningAgent()
    base = agent.plan(snap)["options"][0]
    with pytest.raises(ValueError, match="cannot go"):
        agent.rescore(snap, base, [{"patient_key": "m", "slot_key": "f1"}])
    edited = agent.rescore(snap, base, [{"patient_key": "m", "slot_key": None},
                                        {"patient_key": "w", "slot_key": "f1"}])
    assert edited["edited"] and edited["scores"]["unplaced"] == 1
    assert edited["scores"]["expected_wait_minutes"] > base["scores"]["expected_wait_minutes"]


def test_scenario_parser_handles_english_and_hindi():
    q = "We have 30 patients waiting, 5 beds free, 2 doctors unavailable. What should we do?"
    assert parse_scenario(q).active() == {"waiting_patients": 30, "free_beds": 5, "doctors_unavailable": 2}
    hi = "30 मरीज़ इंतज़ार कर रहे हैं, 5 बेड खाली हैं, दो डॉक्टर उपलब्ध नहीं हैं। क्या करें?"
    assert parse_scenario(hi).active() == {"waiting_patients": 30, "free_beds": 5, "doctors_unavailable": 2}


# ----------------------------------------------------------- explainer
class FakeLLM:
    enabled = True
    last_source = "live"

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    async def complete(self, messages, *, tools=None, temperature=None):
        self.calls.append(messages)
        reply = self.replies.pop(0)
        return reply if isinstance(reply, LLMResponse) else LLMResponse(reply, [], "fake", "fake")


def sample_plan():
    wards = [ward(1, "Medicine", overflow=[]), ward(2, "Surgery")]
    snap = snapshot([patient("p1", 1, triage=2), patient("p2", 1), patient("p3", 2)],
                    [slot("a", 1), slot("dc", 2, kind="discharge", ready=120, p=0.8)], wards)
    return PlanningAgent().plan(snap)


def test_explainer_accepts_faithful_llm_and_rejects_invented_numbers():
    plan = sample_plan()
    rec = plan["recommended_option"]
    o = next(x for x in plan["options"] if x["id"] == rec)
    good = json.dumps({"situation": f"{plan['situation']['patients_waiting_for_bed']} patients wait.",
                       "recommendation": f"Option {rec}: average wait {o['scores']['expected_wait_minutes']} minutes.",
                       "tradeoffs": "Other options are slower.", "risks": "Beds may free late.",
                       "actions": "Transfer tasks and notifications are created."})
    result = asyncio.run(PlanExplainer(FakeLLM([good])).explain(plan, rec, "en"))
    assert result["source"] == "llm"

    invented = good.replace("Other options are slower.", "This saves 37 minutes.")
    result = asyncio.run(PlanExplainer(FakeLLM([invented])).explain(plan, rec, "en"))
    assert result["source"] == "template" and "37" in result["llm_note"]

    hindi = asyncio.run(PlanExplainer(FakeLLM(["not json", "still not json"])).explain(plan, rec, "hi"))
    assert hindi["source"] == "template" and "मरीज़" in hindi["situation"]


def test_number_guard_understands_devanagari_digits_and_hours():
    allowed = allowed_numbers({"expected_wait_minutes": 120, "free_beds": 5})
    assert unknown_numbers("५ बेड, लगभग 2 घंटे", allowed) == []
    assert unknown_numbers("about 9 beds", allowed) == ["9"]


# -------------------------------------------------------------- API e2e
@pytest.fixture(scope="module")
def sim_db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    result = run_simulation(SimConfig(policy="baseline", days=1.45, speed=0, seed=5,
                                      start_date=date(2026, 8, 17), quiet=True), session_factory=factory)
    with factory() as db:
        for email, role in (("bm@t", "bed_manager"), ("ms@t", "medical_superintendent"), ("doc@t", "doctor")):
            db.add(User(email=email, full_name=role, role=role, password_hash=hash_password("x-123456789")))
        db.commit()
    return factory, result


@pytest.fixture
def client(sim_db, monkeypatch):
    factory, _ = sim_db
    monkeypatch.setattr(get_settings(), "llm_mode", "off")  # never call a real provider in tests

    def override():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override
    yield TestClient(app)
    app.dependency_overrides.pop(get_db, None)


def auth(factory, email):
    with factory() as db:
        return {"Authorization": f"Bearer {create_access_token(db.scalar(select(User).where(User.email == email)))}"}


QUESTION = "We have 30 patients waiting, 5 beds free, 2 doctors unavailable. What should we do?"


def test_copilot_answers_the_scenario_question_with_a_plan(client, sim_db):
    factory, _ = sim_db
    r = client.post("/api/v1/copilot/chat", json={"message": QUESTION}, headers=auth(factory, "bm@t"))
    assert r.status_code == 200
    body = r.json()
    assert body["mode"] == "rules"
    assert [c["name"] for c in body["tool_calls"]][-1] == "propose_plan"
    assert body["tool_calls"][-1]["arguments"] == {"waiting_patients": 30, "free_beds": 5, "doctors_unavailable": 2}
    plan = body["plan"]
    assert plan["situation"]["patients_waiting_for_bed"] >= 30
    assert plan["situation"]["free_beds"] == 5
    assert 2 <= len(plan["options"]) <= 3
    assert "Recommendation, option" in body["reply"]
    assert client.post("/api/v1/copilot/chat", json={"message": QUESTION},
                       headers=auth(factory, "doc@t")).status_code == 403


def test_approve_edit_reject_flow(client, sim_db):
    factory, result = sim_db
    bm, ms = auth(factory, "bm@t"), auth(factory, "ms@t")
    plan = client.post("/api/v1/plans", json={"language": "hi"}, headers=bm).json()
    assert plan["explanations"][plan["recommended_option"]]["hi"]["source"] == "template"
    base = plan["options"][0]
    assert base["id"] == "A" and base["assignments"]

    # Edit: leave the first patient waiting; numbers are recomputed by the optimiser.
    first = base["assignments"][0]
    edits = [{"patient_key": a["patient_key"], "slot_key": None if a is first else a["slot_key"]}
             for a in base["assignments"]]
    edited = client.post(f"/api/v1/plans/{plan['id']}/edit", json={"option_id": "A", "assignments": edits},
                         headers=bm).json()
    assert edited["edited"] and edited["options"][0]["scores"]["unplaced"] == base["scores"]["unplaced"] + 1

    staffing = next((o for o in plan["options"] if "medical_superintendent" in o["requires_role"]
                     and "bed_manager" not in o["requires_role"]), None)
    if staffing:
        r = client.post(f"/api/v1/plans/{plan['id']}/approve", json={"option_id": staffing["id"]}, headers=bm)
        assert r.status_code == 403

    approved = client.post(f"/api/v1/plans/{plan['id']}/approve",
                           json={"option_id": "A", "note": "ok"}, headers=ms).json()
    assert approved["status"] == "executed"
    execution = approved["execution"]
    assert execution["mode"] == "applied" and execution["tasks"] and execution["notifications"]

    with factory() as db:
        placed = [a for a in edited["options"][0]["assignments"] if not a["hypothetical"]]
        req = db.get(BedRequest, placed[0]["request_id"])
        assert req.status == "assigned" and req.assigned_bed_id == placed[0]["bed_id"]
        if placed[0]["slot_kind"] == "free":
            assert db.get(Bed, placed[0]["bed_id"]).status == "reserved"
        assert db.scalar(select(func.count()).select_from(Task).where(Task.type == "transport")) >= len(placed)
        assert db.scalar(select(func.count()).select_from(Notification).where(
            Notification.plan_id == plan["id"])) >= 1
        actions = set(db.scalars(select(AuditLog.action).where(AuditLog.entity_id == str(plan["id"]))))
        assert {"plan.proposed", "plan.edited", "plan.approved", "plan.executed"} <= actions

    assert client.post(f"/api/v1/plans/{plan['id']}/reject", json={}, headers=bm).status_code == 409
    other = client.post("/api/v1/plans", json={}, headers=bm).json()
    rejected = client.post(f"/api/v1/plans/{other['id']}/reject", json={"reason": "not now"}, headers=bm).json()
    assert rejected["status"] == "rejected" and rejected["decision_note"] == "not now"
    notes = client.get("/api/v1/notifications", headers=bm).json()
    assert any(n["plan_id"] == plan["id"] for n in notes)


def test_copilot_llm_tool_loop_and_number_guard(sim_db):
    factory, result = sim_db
    from backend.services.hospital_state import resolve_hospital

    script = [
        LLMResponse("", [ToolCall("c1", "get_queue", {}),
                         ToolCall("c2", "propose_plan", {"waiting_patients": 30, "free_beds": 5,
                                                         "doctors_unavailable": 2})], "fake", "fake"),
        "PLACEHOLDER",
    ]
    llm = FakeLLM(script)

    async def run(final_text_fn):
        with factory() as db:
            ctx = resolve_hospital(db, result["hospital_id"])
            copilot = Copilot(llm)
            original = llm.complete

            async def complete(messages, *, tools=None, temperature=None):
                if llm.replies and llm.replies[0] == "PLACEHOLDER":
                    tool_msgs = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
                    llm.replies[0] = final_text_fn(tool_msgs[-1])
                return await original(messages, tools=tools, temperature=temperature)

            llm.complete = complete
            return await copilot.chat(db, ctx, None, QUESTION)

    good = asyncio.run(run(lambda plan: f"Option {plan['recommended_option']} is recommended for plan "
                                        f"#{plan['plan_id']}. Please approve, edit or reject it."))
    assert good.mode == "llm" and good.plan is not None
    assert [c["name"] for c in good.tool_calls] == ["get_queue", "propose_plan"]

    llm.replies = list(script)
    llm.complete = FakeLLM.complete.__get__(llm)
    bad = asyncio.run(run(lambda plan: "This will cut waits by 73 percent."))
    assert bad.mode == "rules" and "73" in bad.note
