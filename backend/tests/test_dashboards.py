"""Home dashboards (docs/specs/13-dashboards.md)."""

import json
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.api.main import app
from backend.models import AuditLog, Base, Patient, Plan, ScribeSession, Task, User
from backend.services import accounts
from backend.services.auth import create_access_token
from backend.services.database import get_db
from backend.services.hospital_state import resolve_hospital
from backend.services.ward_seed import seed_ward_care
from backend.sim.config import SimConfig
from backend.sim.runner import run_simulation

ROLES = ["doctor", "nurse", "bed_manager", "medical_superintendent", "cmho", "admin"]
EXPECTED_TITLE = {"doctor": "My patients and notes", "nurse": "Ward work this shift", "bed_manager": "Beds and flow",
                  "medical_superintendent": "Hospital management", "cmho": "District overview", "admin": "Administration"}


def make_users(factory):
    with factory() as db:
        for role in ROLES:
            accounts.create_user(db, None, f"Test {role}", f"{role}@t.test", role, password="Harbour-lamp-2026-xyz")
        accounts.create_user(db, None, "Other doctor", "doc2@t.test", "doctor", password="Harbour-lamp-2026-xyz")


def client_for(factory):
    def override():
        db = factory()
        try:
            yield db
        finally:
            db.close()
    app.dependency_overrides[get_db] = override
    return TestClient(app)


@pytest.fixture(scope="module")
def world():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    r = run_simulation(SimConfig(policy="baseline", days=1.45, speed=0, seed=5, dengue_surge=True,
                                 start_date=date(2026, 8, 17), quiet=True), session_factory=factory)
    with factory() as db:
        seed_ward_care(db, resolve_hospital(db, r["hospital_id"]))
    make_users(factory)
    with factory() as db:  # an unsigned draft that belongs to the other doctor only
        other = db.scalar(select(User).where(User.email == "doc2@t.test"))
        from backend.services.scribe import now
        db.add(ScribeSession(doctor_user_id=other.id, status="drafted", consent_given=True, consent_text="x",
                             consent_at=now(), started_at=now(), language_hint="auto", warnings=[], documents={}))
        db.commit()
    yield factory
    app.dependency_overrides.pop(get_db, None)


def headers(factory, email):
    with factory() as db:
        return {"Authorization": f"Bearer {create_access_token(db.scalar(select(User).where(User.email == email)))}"}


def test_every_role_gets_common_and_own_dashboard(world):
    client = client_for(world)
    for role in ROLES:
        d = client.get("/api/v1/dashboard", headers=headers(world, f"{role}@t.test")).json()
        assert d["role"]["role"] == role and d["role"]["title"] == EXPECTED_TITLE[role], role
        assert len(d["common"]["kpis"]) == 4 and len(d["role"]["kpis"]) == 4, role
        assert {k["status"] for k in d["role"]["kpis"]} <= {"ok", "warn", "alert"}
        assert all(k["link"].startswith("/") for k in d["role"]["kpis"] + d["common"]["kpis"])
        assert all(t["count"] > 0 for t in d["role"]["todo"])  # only real to-dos


def test_role_dashboards_do_not_leak_other_roles_data(world):
    client = client_for(world)
    nurse = json.dumps(client.get("/api/v1/dashboard", headers=headers(world, "nurse@t.test")).json())
    assert "@t.test" not in nurse and "Active accounts" not in nurse  # account data is the administrator's
    doc = client.get("/api/v1/dashboard", headers=headers(world, "doctor@t.test")).json()
    assert doc["role"]["kpis"][0]["label"] == "Notes to sign" and doc["role"]["kpis"][0]["value"] == 0  # not doc2's draft
    doc2 = client.get("/api/v1/dashboard", headers=headers(world, "doc2@t.test")).json()
    assert doc2["role"]["kpis"][0]["value"] == 1
    admin = client.get("/api/v1/dashboard", headers=headers(world, "admin@t.test")).json()
    assert admin["role"]["kpis"][0]["label"] == "Active accounts"


def test_common_view_has_no_patient_names(world):
    client = client_for(world)
    with world() as db:
        names = [p.full_name for p in db.scalars(select(Patient).limit(300))]
    for role in ROLES:
        common = json.dumps(client.get("/api/v1/dashboard", headers=headers(world, f"{role}@t.test")).json()["common"])
        assert not [n for n in names if n in common], role


def test_dashboard_is_read_only_and_works_on_an_empty_hospital(world):
    client = client_for(world)

    def counts(factory):
        with factory() as db:
            return [db.scalar(select(func.count()).select_from(m)) for m in (Plan, Task, AuditLog)]
    before = counts(world)
    for role in ROLES:
        client.get("/api/v1/dashboard", headers=headers(world, f"{role}@t.test"))
    assert counts(world) == before

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    empty = sessionmaker(bind=engine, expire_on_commit=False)
    make_users(empty)
    client = client_for(empty)
    for role in ROLES:
        r = client.get("/api/v1/dashboard", headers=headers(empty, f"{role}@t.test"))
        assert r.status_code == 200, (role, r.text)
        assert r.json()["common"]["empty"]
    app.dependency_overrides.pop(get_db, None)
