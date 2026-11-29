"""Tests for Steps 7-10: staffing, auto-reports, command/district views, impact and demo mode."""

import asyncio
import io
from datetime import date

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.agents import event_chain
from backend.agents.reporting_agent import structure_incident_rules, surveillance_flags
from backend.agents.staffing_agent import Candidate, WardLoad, staffing_agent
from backend.api.main import app
from backend.models import AuditLog, Base, Notification, Shift, User
from backend.services import district as district_svc
from backend.services.auth import create_access_token, hash_password
from backend.services.database import get_db
from backend.services.evaluation import run_evaluation
from backend.services.event_bus import event_bus
from backend.services.hospital_state import resolve_hospital
from backend.services.ward_seed import seed_ward_care
from backend.sim.config import SimConfig
from backend.sim.runner import run_simulation


# ------------------------------------------------------------------ unit
def test_staffing_agent_same_skill_cap_and_donor_ratio():
    icu = WardLoad(1, "ICU", "ICU", "icu", patients=10, nurses=3, ratio_limit=2)
    med = WardLoad(2, "Medicine", "MED-M", "general", patients=20, nurses=4, ratio_limit=8)  # slack: 4->3 holds 24
    surg = WardLoad(3, "Surgery", "SURG", "general", patients=30, nurses=4, ratio_limit=8)  # tight: 3 nurses hold 24
    wards = {w.ward_id: w for w in (icu, med, surg)}
    cands = [
        Candidate(10, "Med nurse", "nurse", "MED-M", 2, 30, 12),
        Candidate(11, "Surg nurse", "nurse", "SURG", 3, 30, 12),
        Candidate(12, "Tired nurse", "nurse", "MED-M", None, 44, 30),   # would exceed the 48 h cap
        Candidate(13, "Just off", "nurse", "SURG", None, 20, 4),        # under the rest gap
        Candidate(14, "Rested", "nurse", "MED-M", None, 24, 40),
        Candidate(15, "ICU spare", "nurse", "ICU", None, 16, 48),
        Candidate(16, "A doctor", "doctor", "MED-M", 2, 20, 20),
    ]
    out = staffing_agent.suggest(target=surg, role="nurse", shift_hours=8, wards=wards, candidates=cands, weekly_cap=48)
    ids = [s.staff_id for s in out]
    assert ids[0] == 10 and out[0].kind == "redeploy" and out[0].from_ward == "Medicine"
    assert 11 not in ids and 12 not in ids and 13 not in ids and 16 not in ids
    assert out[0].after["target"]["nurses"] == surg.nurses + 1
    icu_out = staffing_agent.suggest(target=icu, role="nurse", shift_hours=8, wards=wards, candidates=cands, weekly_cap=48)
    assert [s.staff_id for s in icu_out] == [15]  # ICU only takes ICU-trained staff


def test_surveillance_flags_and_bilingual_summary():
    rows = [{"key": "dengue", "count": 18, "avg_previous_7_days": 4.0},
            {"key": "diarrhoea", "count": 6, "avg_previous_7_days": 5.0}]
    assert surveillance_flags(rows) == ["dengue"]
    inc = structure_incident_rules("Patient slipped near bed 12 in the medicine ward, minor bruise, nurse helped")
    assert inc["category"] == "fall" and "patient" in inc["people_involved"]


def test_road_distance_helper():
    assert district_svc.haversine_km((22.99, 75.84), (22.72, 75.86)) == pytest.approx(30, abs=1.5)


# ------------------------------------------------------------ integration
@pytest.fixture(scope="module")
def ops_db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    result = run_simulation(SimConfig(policy="baseline", days=1.45, speed=0, seed=5, dengue_surge=True,
                                      start_date=date(2026, 8, 17), quiet=True), session_factory=factory)
    with factory() as db:
        seed_ward_care(db, resolve_hospital(db, result["hospital_id"]))
        for email, role in (("ms@t", "medical_superintendent"), ("doc@t", "doctor"), ("n1@t", "nurse"),
                            ("cmho@t", "cmho")):
            db.add(User(email=email, full_name=f"Test {role}", role=role, password_hash=hash_password("x-123456789")))
        db.commit()
    return factory


@pytest.fixture
def client(ops_db, monkeypatch):
    from backend.services.config import get_settings
    monkeypatch.setattr(get_settings(), "llm_mode", "off")
    asyncio.run(event_chain.install(event_bus, ops_db))

    def override():
        db = ops_db()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override
    yield TestClient(app)
    app.dependency_overrides.pop(get_db, None)
    asyncio.run(event_chain.uninstall(event_bus))


def auth(factory, email):
    with factory() as db:
        return {"Authorization": f"Bearer {create_access_token(db.scalar(select(User).where(User.email == email)))}"}


def test_staffing_absence_suggestion_and_approval(client, ops_db):
    ms, nurse = auth(ops_db, "ms@t"), auth(ops_db, "n1@t")
    roster = client.get("/api/v1/staffing/roster", headers=ms).json()
    ward = next(w for w in roster["wards"] if w["ward_type"] != "icu" and any(s["status"] != "absent" for s in w["staff"]))
    shift = next(s for s in ward["staff"] if s["status"] != "absent")
    r = client.post(f"/api/v1/staffing/shifts/{shift['shift_id']}/absent", json={"reason": "fever"}, headers=nurse)
    assert r.status_code == 200, r.text
    sugg = client.get(f"/api/v1/staffing/shifts/{shift['shift_id']}/suggestions", headers=ms).json()
    assert sugg["suggestions"], sugg
    choice = sugg["suggestions"][0]
    assert choice["after"]["target"]["nurses"] == choice["before"]["target"]["nurses"] + 1
    assert all(s["hours_after"] <= roster["weekly_hours_cap"] for s in sugg["suggestions"])
    assert client.post(f"/api/v1/staffing/shifts/{shift['shift_id']}/approve", json={"staff_id": choice["staff_id"]},
                       headers=nurse).status_code == 403  # only the MS/admin approves
    r = client.post(f"/api/v1/staffing/shifts/{shift['shift_id']}/approve", json={"staff_id": choice["staff_id"]}, headers=ms)
    assert r.status_code == 200, r.text
    with ops_db() as db:
        assert db.scalar(select(func.count()).select_from(Notification)) > 0
        assert db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.action.like("staffing.%"))) >= 2
        assert db.scalar(select(func.count()).select_from(Shift)) > 0


def test_reports_generate_review_submit_and_export(client, ops_db):
    ms, nurse = auth(ops_db, "ms@t"), auth(ops_db, "n1@t")
    inc = client.post("/api/v1/reports/incidents", json={"text": "Patient fell near bed 7 in the surgical ward at night, no injury"},
                      headers=nurse).json()
    assert inc["category"] == "fall"
    rep = client.post("/api/v1/reports/generate", headers=ms).json()
    c = rep["content"]
    assert rep["status"] == "draft"
    assert {"census", "opd", "waits", "surveillance", "quality", "incidents", "executive_summary"} <= set(c)
    summary = c["executive_summary"]
    assert 5 <= len(summary["en"]) <= 7 and len(summary["hi"]) == len(summary["en"])
    assert any(r["key"] == "dengue" for r in c["surveillance"]["rows"])
    assert client.post(f"/api/v1/reports/{rep['id']}/submit", headers=ms).status_code == 409  # review first
    assert client.post(f"/api/v1/reports/{rep['id']}/review", json={"note": "ok"}, headers=nurse).status_code == 403
    assert client.post(f"/api/v1/reports/{rep['id']}/review", json={"note": "ok"}, headers=ms).json()["status"] == "reviewed"
    # IHIP_MODE=manual (default): uploaded on the IHIP portal by hand, so the portal's acknowledgement is required
    assert client.post(f"/api/v1/reports/{rep['id']}/submit", json={}, headers=ms).status_code == 422
    sub = client.post(f"/api/v1/reports/{rep['id']}/submit", json={"ack_number": "IHIP/2026/IND/04217"}, headers=ms).json()
    assert sub["status"] == "submitted" and sub["submission_ref"] == "IHIP/2026/IND/04217"
    pdf = client.get(f"/api/v1/reports/{rep['id']}/pdf", headers=ms)
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"
    xl = client.get(f"/api/v1/reports/{rep['id']}/xlsx", headers=ms)
    assert len(load_workbook(io.BytesIO(xl.content)).sheetnames) >= 4


def test_command_overview_and_district(client, ops_db):
    ms, cmho, nurse = auth(ops_db, "ms@t"), auth(ops_db, "cmho@t"), auth(ops_db, "n1@t")
    ov = client.get("/api/v1/command/overview", headers=ms).json()
    assert {"opd_wait_median_minutes", "ed_door_to_doctor_median_minutes", "occupancy_pct", "beds_freeing_next_4h",
            "staff_absent_now", "pending_approvals"} <= set(ov["kpis"])
    assert ov["charts"]["occupancy_by_ward"]
    assert client.get("/api/v1/district/overview", headers=nurse).status_code == 403
    d = client.get("/api/v1/district/overview", headers=cmho).json()
    assert 7 <= len(d["facilities"]) <= 9 and sum(1 for f in d["facilities"] if not f["synthetic"]) == 1
    amb = client.post("/api/v1/district/ambulance", json={"lat": 22.99, "lon": 75.84, "need": "icu"}, headers=cmho).json()
    assert amb["recommended"]["icu_free"] > 0
    assert all(a["eta_minutes"] >= amb["recommended"]["eta_minutes"] for a in amb["alternatives"])
    assert client.post("/api/v1/district/ambulance", json={"lat": 10, "lon": 75.8}, headers=cmho).status_code == 422


def test_evaluation_uses_common_random_numbers():
    result = run_evaluation(days=1, seed=3)
    rows = {r["key"]: r for r in result["rows"]}
    v = result["volumes"]
    assert v["baseline"]["ed_arrivals"] == v["flowpilot"]["ed_arrivals"]
    assert v["baseline"]["opd_visits"] == v["flowpilot"]["opd_visits"]
    assert rows["ed_to_bed_mean"]["flowpilot"] < rows["ed_to_bed_mean"]["baseline"]
    assert rows["documentation"]["flowpilot"] is None  # nothing signed: never invented


def test_impact_and_demo_scenes(client, ops_db, monkeypatch):
    from backend.services.config import get_settings

    ms, nurse = auth(ops_db, "ms@t"), auth(ops_db, "n1@t")
    assert client.get("/api/v1/impact", headers=nurse).json() == {"evaluation": None}
    assert client.post("/api/v1/impact/run", json={"days": 1, "seed": 3}, headers=nurse).status_code == 403
    ev = client.post("/api/v1/impact/run", json={"days": 1, "seed": 3}, headers=ms).json()["evaluation"]
    assert ev["rows"] and ev["seed"] == 3
    assert client.post("/api/v1/demo/scenes/intro", headers=ms).status_code == 403  # off unless enabled
    monkeypatch.setattr(get_settings(), "demo_mode_enabled", True)
    scenes = client.get("/api/v1/demo/scenes", headers=ms).json()
    assert scenes["enabled"] and 170 <= scenes["total_seconds"] <= 190
    assert client.post("/api/v1/demo/scenes/scribe", headers=ms).status_code == 409  # WhatsApp scene first
    for s in scenes["scenes"]:
        r = client.post(f"/api/v1/demo/scenes/{s['key']}", headers=ms)
        assert r.status_code == 200, (s["key"], r.text)
        assert r.json()["lines"]
    with ops_db() as db:
        actions = set(db.scalars(select(AuditLog.action)))
    assert {"scribe.note_signed", "plan.approved", "ipd.discharge_ordered", "report.generated"} & actions
    # scripted sign-offs do not count as measured documentation time
    assert client.get("/api/v1/impact", headers=ms).json()["evaluation"]["rows"][-1]["flowpilot"] is None
