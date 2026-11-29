"""Tests for Step 6: discharge agent, event chain, and nurse handover."""

import asyncio
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.agents import event_chain
from backend.agents.handover_agent import Dose, Lab, PatientCare, handover_agent, news2, news2_risk
from backend.api.main import app
from backend.models import (
    Base,
    Bed,
    BedRequest,
    DischargeChecklist,
    Encounter,
    Notification,
    Task,
    User,
)
from backend.services.auth import create_access_token, hash_password
from backend.services.database import get_db
from backend.services.event_bus import event_bus
from backend.services.hospital_state import resolve_hospital
from backend.services.ward_seed import seed_ward_care
from backend.sim.config import SimConfig
from backend.sim.runner import run_simulation

NOW = datetime(2026, 8, 18, 8, 0, tzinfo=UTC)


def test_news2_matches_published_bands():
    normal = {"rr": 16, "spo2": 98, "sys_bp": 124, "hr": 76, "temp_c": 36.9, "avpu": "A"}
    assert news2(normal) == (0, False)
    sick = {"rr": 25, "spo2": 91, "on_oxygen": True, "sys_bp": 95, "hr": 125, "temp_c": 39.4, "avpu": "A"}
    score, three = news2(sick)
    assert score == 3 + 3 + 2 + 2 + 2 + 0 + 2 and three
    assert news2_risk(score, three)[0] == "high"
    assert news2_risk(*news2({**normal, "avpu": "V"}))[0] == "low-medium"  # single parameter scored 3


def test_handover_flags_trends_overdue_and_pending():
    vit = [(NOW - timedelta(hours=h), {"rr": rr, "spo2": s, "sys_bp": bp, "hr": hr, "temp_c": t, "avpu": "A"})
           for h, rr, s, bp, hr, t in [(10, 16, 97, 124, 80, 37.0), (6, 20, 95, 112, 96, 37.8), (2, 24, 92, 98, 114, 38.7)]]
    care = PatientCare(encounter_id=1, bed_number="MED-M-07", ward_name="Medicine", patient_name="Ramesh Kumar",
                       age=58, sex="male", admitted_at=NOW - timedelta(days=2), reason="fever (via Emergency)",
                       vitals=vit, active_medicines=["Ceftriaxone 1 g IV BD"],
                       doses=[Dose("Ceftriaxone", "1 g", "IV", "BD", NOW - timedelta(hours=2), "due")],
                       labs=[Lab("Complete blood count", "sample_collected", NOW - timedelta(hours=9), None, False, False),
                             Lab("Dengue NS1", "resulted", NOW - timedelta(hours=5), "Positive", True, False)],
                       notes=["Breathless since evening"])
    h = handover_agent.patient(care, NOW)
    kinds = [f.kind for f in h.flags]
    assert h.news2 >= 7 and h.flags[0].severity == "high"
    assert {"news2", "trend", "overdue_medicine", "pending_test", "abnormal_result"} <= set(kinds)
    assert any("SpO2 falling: 97% → 92%" in f.text for f in h.flags)
    assert "Give/chart Ceftriaxone 1 g IV due" in h.sbar["recommendation"] and "day 3" in h.sbar["situation"]
    assert sum(len(t.split()) for t in h.sbar.values()) < 80  # spec: under 80 words per patient
    assert any(f.kind == "missing_data" and "risk not assessed" in f.text for f in h.flags)
    care.risk_assessed, care.morse_fall_score, care.braden_score = True, 55, 11
    care.notes = ["Family worried that the patient is not eating"]
    kinds = {f.kind for f in handover_agent.patient(care, NOW).flags}
    assert {"fall_risk", "pressure_risk", "family"} <= kinds


@pytest.fixture(scope="module")
def ward_db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    result = run_simulation(SimConfig(policy="baseline", days=1.45, speed=0, seed=5,
                                      start_date=date(2026, 8, 17), quiet=True), session_factory=factory)
    with factory() as db:
        counts = seed_ward_care(db, resolve_hospital(db, result["hospital_id"]))
        for email, role in (("doc@t", "doctor"), ("n1@t", "nurse"), ("n2@t", "nurse"), ("bm@t", "bed_manager")):
            db.add(User(email=email, full_name=role, role=role, password_hash=hash_password("x-123456789")))
        db.commit()
    return factory, result, counts


@pytest.fixture
def client(ward_db, monkeypatch):
    factory, *_ = ward_db
    from backend.services.config import get_settings
    monkeypatch.setattr(get_settings(), "llm_mode", "off")
    asyncio.run(event_chain.install(event_bus, factory))

    def override():
        db = factory()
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


def test_seeded_ward_care_has_findings(ward_db):
    _, _, counts = ward_db
    assert counts["patients"] > 250 and counts["vitals"] > counts["patients"] * 3 and counts["labs"] > 0


def test_handover_workflow(client, ward_db):
    factory, *_ = ward_db
    n1, n2 = auth(factory, "n1@t"), auth(factory, "n2@t")
    wards = client.get("/api/v1/handover/wards", headers=n1).json()
    assert wards["shift"]["shift"] in ("morning", "evening", "night")
    ward_id = next(w["id"] for w in wards["wards"] if w["name"].startswith("Medicine Ward (Male)"))
    h = client.post("/api/v1/handover", json={"ward_id": ward_id}, headers=n1).json()
    assert h["status"] == "draft" and h["patients"] > 30
    assert all(set(i["sbar"]) == {"situation", "background", "assessment", "recommendation"} for i in h["items"])
    assert max(sum(len(t.split()) for t in i["sbar"].values()) for i in h["items"]) < 80
    assert h["patients_with_red_flags"] > 0
    first = h["items"][0]
    assert any(f["severity"] == "high" for f in first["flags"])  # sorted: red flags first

    h = client.put(f"/api/v1/handover/{h['id']}", json={"notes": {first["encounter_id"]: "Family at bedside"}},
                   headers=n1).json()
    assert h["items"][0]["outgoing_note"] == "Family at bedside"
    assert client.put(f"/api/v1/handover/{h['id']}", json={"notes": {}}, headers=n2).status_code == 409
    assert client.post(f"/api/v1/handover/{h['id']}/acknowledge", json={}, headers=n2).status_code == 409
    assert client.post(f"/api/v1/handover/{h['id']}/confirm", headers=n1).json()["status"] == "confirmed"
    assert client.post(f"/api/v1/handover/{h['id']}/acknowledge", json={}, headers=n1).status_code == 409
    r = client.post(f"/api/v1/handover/{h['id']}/acknowledge", json={"read_encounter_ids": []}, headers=n2)
    assert r.status_code == 422 and "red-flag" in r.json()["detail"]
    read = [i["encounter_id"] for i in h["items"]]
    done = client.post(f"/api/v1/handover/{h['id']}/acknowledge", json={"read_encounter_ids": read}, headers=n2).json()
    assert done["status"] == "acknowledged" and done["incoming"]["name"] == "nurse"


def test_discharge_forecast_and_full_event_chain(client, ward_db):
    factory, result, _ = ward_db
    doc, nurse, bm = auth(factory, "doc@t"), auth(factory, "n1@t"), auth(factory, "bm@t")
    fc = client.get("/api/v1/discharge/forecast", headers=doc).json()
    assert fc["total_expected"] > 5 and any(w["likely"] for w in fc["wards"])

    patients = client.get("/api/v1/discharge/inpatients", headers=doc).json()
    target = next(p for p in patients if p["status"] == "admitted" and p["ward"].startswith("Medicine Ward (Male)"))
    eid = target["encounter_id"]
    with factory() as db:  # a patient waits for this ward, so the final link has someone to notify
        enc = db.get(Encounter, eid)
        db.add(BedRequest(hospital_id=enc.hospital_id, patient_id=enc.patient_id, requested_ward_id=enc.ward_id,
                          source="ed", status="waiting", requested_at=datetime.now(UTC)))
        db.commit()

    assert client.post(f"/api/v1/discharge/{eid}/order", headers=nurse).status_code == 403
    r = client.post(f"/api/v1/discharge/{eid}/order", headers=doc).json()
    chain = [e["type"] for e in r["chain"]]
    assert chain[:2] == ["ipd.discharge_ordered", "discharge.checklist_started"]
    assert chain.count("task.created") == 3 and "bed.status_changed" in chain
    assert r["discharge"]["done"] == 0 and r["discharge"]["total"] == 4
    with factory() as db:
        assert db.get(Bed, db.get(Encounter, eid).bed_id).status == "freeing"
        assert db.scalar(select(func.count()).select_from(Task).where(Task.encounter_id == eid)) == 3

    assert client.post(f"/api/v1/discharge/{eid}/depart", headers=nurse).status_code == 409  # steps open
    assert client.post(f"/api/v1/discharge/{eid}/steps/summary", json={"text": "x"}, headers=nurse).status_code == 403
    draft = client.get(f"/api/v1/discharge/{eid}/summary-draft", headers=doc).json()["text"]
    assert "[Course in hospital]" in draft
    assert client.post(f"/api/v1/discharge/{eid}/steps/summary", json={"text": draft}, headers=doc).status_code == 422
    filled = draft.replace("[Diagnosis]", "Viral fever").replace("[Course in hospital]", "Improved").replace(
        "[Condition at discharge]", "Stable").replace("[Follow-up]", "Medicine OPD in 1 week").replace(
        "[Registration no.]", "MP-1").replace("[frequency]", "BD").replace("[duration]", "5 days")
    step = client.post(f"/api/v1/discharge/{eid}/steps/summary", json={"text": filled}, headers=doc).json()
    assert step["discharge"]["done"] == 1 and step["discharge"]["pct"] == 25
    for key, who in (("pharmacy", nurse), ("billing", bm), ("transport", nurse)):
        step = client.post(f"/api/v1/discharge/{eid}/steps/{key}", json={}, headers=who).json()
    assert step["discharge"]["ready"] and step["discharge"]["pct"] == 100

    chain = [e["type"] for e in client.post(f"/api/v1/discharge/{eid}/depart", headers=nurse).json()["chain"]]
    assert "discharge.ready" in chain and chain[-3:] == ["ipd.discharged", "bed.status_changed", "task.created"]
    with factory() as db:
        bed_id = db.get(Encounter, eid).bed_id
        assert db.get(Bed, bed_id).status == "cleaning"
        assert db.scalar(select(Task).where(Task.bed_id == bed_id, Task.type == "cleaning", Task.status == "open"))

    assert client.post(f"/api/v1/beds/{bed_id}/status", json={"status": "free"}, headers=bm).status_code == 200
    timeline = client.get(f"/api/v1/discharge/{eid}/chain", headers=bm).json()
    assert timeline[-1]["type"] == "bed.available" and timeline[-1]["detail"]["waiting_for_ward"] >= 1
    with factory() as db:
        assert db.scalar(select(Notification).where(Notification.recipient_role == "bed_manager",
                                                    Notification.title.like("Bed % is free")))
        checklist = db.scalar(select(DischargeChecklist).where(DischargeChecklist.encounter_id == eid,
                                                               DischargeChecklist.created_by_agent == "discharge_agent"))
        assert checklist.status == "completed"
