"""External integrations (docs/specs/14-integrations.md)."""

import asyncio
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.api.main import app
from backend.models import AuditLog, Base, Facility, FacilityStatus, User
from backend.services import accounts
from backend.services.auth import create_access_token
from backend.services.database import get_db
from backend.sim.config import SimConfig
from backend.sim.runner import run_simulation

CSV = """code,name,kind,block,lat,lon,hfr_id,beds_total,icu_total,ed_capacity
SANWER-CHC,Sanwer Community Health Centre,Community health centre,Sanwer,22.9746,75.8273,,40,2,6
VIJAY-UH,Vijay Nagar Urban Hospital,Urban hospital,Indore,22.7533,75.8937,IN2310000123,80,8,12
BAD-ROW,Swapped Coordinates PHC,Primary health centre,Betma,75.61,22.68,,20,0,4
"""


@pytest.fixture(scope="module")
def world():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    run_simulation(SimConfig(policy="baseline", days=1.2, speed=0, seed=9, start_date=date(2026, 8, 17), quiet=True),
                   session_factory=factory)
    with factory() as db:
        for role in ("cmho", "admin", "nurse", "medical_superintendent"):
            accounts.create_user(db, None, f"T {role}", f"{role}@i.test", role, password="Harbour-lamp-2026-xyz")

    def override():
        db = factory()
        try:
            yield db
        finally:
            db.close()
    app.dependency_overrides[get_db] = override
    yield factory
    app.dependency_overrides.pop(get_db, None)


def h(factory, role):
    with factory() as db:
        return {"Authorization": f"Bearer {create_access_token(db.scalar(select(User).where(User.email == f'{role}@i.test')))}"}


def test_facility_register_import_and_update_link(world):
    client = TestClient(app)
    assert client.post("/api/v1/district/facilities/import", json={"csv": CSV}, headers=h(world, "nurse")).status_code == 403
    r = client.post("/api/v1/district/facilities/import", json={"csv": CSV}, headers=h(world, "cmho")).json()
    assert r["created"] == 2 and r["updated"] == 0 and len(r["errors"]) == 1 and "swapped" in r["errors"][0]
    rows = client.get("/api/v1/district/facilities", headers=h(world, "cmho")).json()["facilities"]
    sanwer = next(f for f in rows if f["code"] == "SANWER-CHC")
    assert sanwer["data_status"] == "missing" and sanwer["has_update_link"] is False
    token = client.post(f"/api/v1/district/facilities/{sanwer['facility_id']}/update-link", headers=h(world, "cmho")).json()["token"]
    with world() as db:
        assert db.get(Facility, sanwer["facility_id"]).update_token_hash != token  # only the hash is stored
    form = client.get(f"/api/v1/integrations/facility-link/{token}").json()
    assert form["facility"]["code"] == "SANWER-CHC" and form["last"] is None
    assert client.post(f"/api/v1/integrations/facility-link/{token}", json={"beds_free": 99}).status_code == 422  # > 40 beds
    ok = client.post(f"/api/v1/integrations/facility-link/{token}",
                     json={"beds_free": 12, "icu_free": 1, "ed_waiting": 3, "fever_cases": 9, "reported_by": "Staff nurse"})
    assert ok.status_code == 200
    rows = client.get("/api/v1/district/facilities", headers=h(world, "cmho")).json()["facilities"]
    sanwer = next(f for f in rows if f["code"] == "SANWER-CHC")
    assert sanwer["data_status"] == "fresh" and sanwer["beds_free"] == 12 and sanwer["disease_days"][-1]["fever"] == 9
    assert client.get("/api/v1/integrations/facility-link/not-a-real-token").status_code == 404


def test_district_uses_real_register_and_never_routes_on_stale_data(world):
    client = TestClient(app)
    d = client.get("/api/v1/district/overview", headers=h(world, "cmho")).json()
    assert d["source"] == "register" and not any(f["synthetic"] for f in d["facilities"])  # no made-up facilities
    with world() as db:  # Vijay Nagar's only report is 2 days old → stale
        v = db.scalar(select(Facility).where(Facility.code == "VIJAY-UH"))
        db.add(FacilityStatus(facility_id=v.id, reported_at=datetime.now(UTC) - timedelta(days=2), beds_free=30,
                              icu_free=8, ed_waiting=0, source="admin"))
        db.commit()
    amb = client.post("/api/v1/district/ambulance", json={"lat": 22.76, "lon": 75.90, "need": "icu"}, headers=h(world, "cmho")).json()
    assert amb["mock"] is False and amb["ambulance"] is None  # a recommendation, never a dispatch
    rec = amb["recommended"]
    assert rec is None or rec["facility"] != "Vijay Nagar Urban Hospital"  # stale ICU beds are never used
    assert any(u["facility"] == "Vijay Nagar Urban Hospital" and u["data_status"] == "stale" for u in amb["capacity_unknown"])


def test_108_api_requires_a_valid_key(world):
    client = TestClient(app)
    url = "/api/v1/integrations/108/nearest?lat=22.97&lon=75.83&need=bed"
    assert client.get(url).status_code == 401
    assert client.get(url, headers={"X-API-Key": "fp_wrong"}).status_code == 401
    assert client.post("/api/v1/admin/api-keys", json={"name": "108", "purpose": "108"}, headers=h(world, "cmho")).status_code == 403
    made = client.post("/api/v1/admin/api-keys", json={"name": "108 MP control room", "purpose": "108"}, headers=h(world, "admin")).json()
    secret = made["secret"]
    feed = client.post("/api/v1/admin/api-keys", json={"name": "Sanwer HMIS", "purpose": "facility_feed"},
                       headers=h(world, "admin")).json()["secret"]
    assert client.get(url, headers={"X-API-Key": feed}).status_code == 403  # wrong purpose
    r = client.get(url, headers={"X-API-Key": secret})
    assert r.status_code == 200 and r.json()["recommended"] is not None
    fed = client.post("/api/v1/integrations/facilities/SANWER-CHC/status", json={"beds_free": 10, "icu_free": 0},
                      headers={"X-API-Key": feed})
    assert fed.status_code == 200
    client.post(f"/api/v1/admin/api-keys/{made['key']['id']}/revoke", headers=h(world, "admin"))
    assert client.get(url, headers={"X-API-Key": secret}).status_code == 401
    with world() as db:
        logs = list(db.scalars(select(AuditLog).where(AuditLog.action == "integration.108_query")))
        assert logs and all(secret not in str(a.details) for a in db.scalars(select(AuditLog)))


def test_ihip_manual_submission_needs_the_portal_acknowledgement(world, monkeypatch):
    from backend.services.config import get_settings

    client = TestClient(app)
    ms = h(world, "medical_superintendent")
    rep = client.post("/api/v1/reports/generate", headers=ms).json()
    sheet = client.get(f"/api/v1/reports/{rep['id']}/ihip.csv", headers=ms)
    assert sheet.status_code == 200 and sheet.text.startswith("Reporting date,Health facility")
    assert "Form (S/P/L)" in sheet.text and len(sheet.text.splitlines()) > 3
    client.post(f"/api/v1/reports/{rep['id']}/review", json={}, headers=ms)
    assert client.post(f"/api/v1/reports/{rep['id']}/submit", json={"ack_number": "x"}, headers=ms).status_code == 422
    ok = client.post(f"/api/v1/reports/{rep['id']}/submit", json={"ack_number": "IHIP-ACK-88213"}, headers=ms).json()
    assert ok["submission_ref"] == "IHIP-ACK-88213"
    monkeypatch.setattr(get_settings(), "ihip_mode", "mock")
    rep2 = client.post("/api/v1/reports/generate", headers=ms).json()
    client.post(f"/api/v1/reports/{rep2['id']}/review", json={}, headers=ms)
    assert client.post(f"/api/v1/reports/{rep2['id']}/submit", headers=ms).json()["submission_ref"].startswith("MOCK-IHIP-")


def test_abdm_sandbox_connection_check(world, monkeypatch):
    import httpx

    from backend.services.config import get_settings

    client = TestClient(app)
    status = client.get("/api/v1/admin/integrations", headers=h(world, "admin")).json()
    assert status["abdm"]["mode"] == "mock" and status["district"]["source"] == "register"
    assert client.post("/api/v1/admin/integrations/abdm/check", headers=h(world, "admin")).json()["ok"] is False
    seen = {}

    class Resp:
        status_code = 200
        headers = {"content-type": "application/json"}

        def json(self):
            return {"accessToken": "tok", "expiresIn": 1200}

    async def fake_post(self, url, json=None, **kw):
        seen["url"], seen["body"] = url, json
        return Resp()
    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    s = get_settings()
    monkeypatch.setattr(s, "abdm_mode", "sandbox")
    monkeypatch.setattr(s, "abdm_client_id", "SBX_123")
    monkeypatch.setattr(s, "abdm_client_secret", type(s.abdm_client_secret)("very-secret"))
    r = client.post("/api/v1/admin/integrations/abdm/check", headers=h(world, "admin")).json()
    assert r["ok"] is True and seen["url"].endswith("/v0.5/sessions") and seen["body"]["clientId"] == "SBX_123"
    assert "very-secret" not in str(r) and "very-secret" not in str(client.get("/api/v1/admin/integrations", headers=h(world, "admin")).json())
    assert client.post("/api/v1/admin/integrations/abdm/check", headers=h(world, "cmho")).status_code == 403
    asyncio.run(asyncio.sleep(0))


def test_facility_with_unknown_totals_sets_them_in_its_first_report(world):
    client = TestClient(app)
    csv_text = "code,name,kind,block,lat,lon,hfr_id,beds_total,icu_total,ed_capacity\nNEW-CHC,New CHC,Community health centre,Hatod,22.79,75.74,,,,\n"
    client.post("/api/v1/district/facilities/import", json={"csv": csv_text}, headers=h(world, "cmho"))
    with world() as db:
        f = db.scalar(select(Facility).where(Facility.code == "NEW-CHC"))
        assert f.beds_total == 0 and f.icu_total == 0  # unknown
    token = client.post(f"/api/v1/district/facilities/{f.id}/update-link", headers=h(world, "cmho")).json()["token"]
    r = client.post(f"/api/v1/integrations/facility-link/{token}", json={"beds_total": 30, "icu_total": 2, "beds_free": 9, "icu_free": 1})
    assert r.status_code == 200
    with world() as db:
        f = db.get(Facility, f.id)
        assert (f.beds_total, f.icu_total) == (30, 2)
    assert client.post(f"/api/v1/integrations/facility-link/{token}", json={"beds_free": 31}).status_code == 422  # now capped
