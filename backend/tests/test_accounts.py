"""Accounts and administration (docs/specs/12-accounts.md)."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.api.main import app
from backend.models import AuditLog, Base, User
from backend.services import accounts
from backend.services.database import get_db

ADMIN_PW = "Harbour-lamp-2026-xyz"


@pytest.fixture
def env():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as db:
        accounts.create_user(db, None, "Hospital Admin", "admin@h.test", "admin", password=ADMIN_PW)

    def override():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override
    yield TestClient(app), factory
    app.dependency_overrides.pop(get_db, None)


def login(client, email, password):
    return client.post("/api/v1/auth/token", data={"username": email, "password": password})


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def admin_headers(client):
    return bearer(login(client, "admin@h.test", ADMIN_PW).json()["access_token"])


def test_admin_manages_staff_accounts(env):
    client, factory = env
    h = admin_headers(client)
    r = client.post("/api/v1/admin/users", json={"full_name": "Sister Asha", "email": "Asha@H.test", "role": "nurse"}, headers=h)
    assert r.status_code == 200, r.text
    temp, uid = r.json()["temporary_password"], r.json()["user"]["id"]
    assert r.json()["user"]["email"] == "asha@h.test" and r.json()["user"]["must_change_password"]
    assert client.post("/api/v1/admin/users", json={"full_name": "x", "email": "asha@h.test", "role": "nurse"}, headers=h).status_code == 409
    nurse = bearer(login(client, "asha@h.test", temp).json()["access_token"])
    assert client.get("/api/v1/admin/users", headers=nurse).status_code == 403  # admin only
    new_temp = client.post(f"/api/v1/admin/users/{uid}/reset-password", headers=h).json()["temporary_password"]
    assert new_temp != temp and login(client, "asha@h.test", temp).status_code == 401
    assert client.post(f"/api/v1/admin/users/{uid}/active", json={"active": False}, headers=h).status_code == 200
    assert login(client, "asha@h.test", new_temp).status_code == 401  # deactivated
    with factory() as db:
        actions = set(db.scalars(select(AuditLog.action)))
        assert {"account.created", "account.password_reset", "account.deactivated"} <= actions
        assert all(temp not in str(a.details) for a in db.scalars(select(AuditLog)))  # never log passwords


def test_first_login_requires_password_change(env):
    client, _ = env
    h = admin_headers(client)
    temp = client.post("/api/v1/admin/users", json={"full_name": "Dr Rao", "email": "rao@h.test", "role": "doctor"},
                       headers=h).json()["temporary_password"]
    r = login(client, "rao@h.test", temp)
    assert r.json()["must_change_password"]
    doc = bearer(r.json()["access_token"])
    assert client.get("/api/v1/auth/me", headers=doc).json()["must_change_password"]
    assert client.get("/api/v1/scribe/config", headers=doc).status_code == 403  # blocked until changed
    bad = client.post("/api/v1/auth/password", json={"current_password": temp, "new_password": "short"}, headers=doc)
    assert bad.status_code == 422
    ok = client.post("/api/v1/auth/password", json={"current_password": temp, "new_password": "Monsoon-ward-7-night"}, headers=doc)
    assert ok.status_code == 200
    assert client.get("/api/v1/scribe/config", headers=doc).status_code == 200
    assert login(client, "rao@h.test", "Monsoon-ward-7-night").json()["must_change_password"] is False


def test_lockout_after_failed_attempts(env):
    client, _ = env
    for _ in range(5):
        assert login(client, "admin@h.test", "wrong-password-123").status_code == 401
    r = login(client, "admin@h.test", ADMIN_PW)
    assert r.status_code == 423 and "Try again" in r.json()["detail"]
    assert login(client, "nobody@h.test", "whatever-password").status_code == 401  # same answer for unknown emails


def test_password_policy():
    for weak in ("short", "password1234", "aaaaaaaaaaaaaaa", "rao.doctor-2026"):
        with pytest.raises(accounts.AccountError):
            accounts.check_policy(weak, "rao.doctor@h.test")
    accounts.check_policy("Monsoon-ward-7-night", "rao@h.test")
    temp = accounts.temporary_password()
    assert len(temp) == 14 and temp.count("-") == 2


def test_last_admin_cannot_be_deactivated(env):
    """The acting admin is always active, so the hospital can never be left without one:
    you cannot deactivate yourself, and a second admin can be deactivated by the first."""
    client, factory = env
    h = admin_headers(client)
    with factory() as db:
        admin = db.scalar(select(User).where(User.email == "admin@h.test"))
    r = client.post(f"/api/v1/admin/users/{admin.id}/active", json={"active": False}, headers=h)
    assert r.status_code == 409 and "your own" in r.json()["detail"]
    second = client.post("/api/v1/admin/users", json={"full_name": "Admin Two", "email": "admin2@h.test", "role": "admin"},
                         headers=h).json()["user"]
    assert client.post(f"/api/v1/admin/users/{second['id']}/active", json={"active": False}, headers=h).status_code == 200
    with factory() as db:  # defensive rule in the service itself
        with pytest.raises(accounts.AccountError):
            accounts.set_active(db, db.get(User, admin.id), admin.id, False)


def test_quick_signin_by_role(env, monkeypatch):
    from backend.services.config import get_settings

    client, factory = env
    monkeypatch.setattr(get_settings(), "quick_signin_enabled", True)
    h = admin_headers(client)
    client.post("/api/v1/admin/users", json={"full_name": "Dr Rao", "email": "rao@h.test", "role": "doctor"}, headers=h)
    opts = client.get("/api/v1/auth/options").json()
    assert opts["quick_signin"] and {r["role"] for r in opts["roles"]} == {"doctor", "admin"}  # only roles with accounts
    r = client.post("/api/v1/auth/quick", json={"role": "doctor"})
    assert r.status_code == 200
    doc = bearer(r.json()["access_token"])
    me = client.get("/api/v1/auth/me", headers=doc).json()
    assert me["role"] == "doctor" and me["quick_signin"] and not me["must_change_password"]
    assert client.get("/api/v1/scribe/config", headers=doc).status_code == 200  # works without a password change
    assert client.post("/api/v1/auth/quick", json={"role": "nurse"}).status_code == 404  # no nurse account yet
    assert client.post("/api/v1/auth/quick", json={"role": "patient"}).status_code == 422
    with factory() as db:
        assert db.scalar(select(AuditLog).where(AuditLog.action == "account.quick_signin")) is not None


def test_quick_signin_refused_when_disabled_or_production(env, monkeypatch):
    from backend.services.config import Settings, get_settings

    client, _ = env
    assert Settings(_env_file=None).quick_signin_enabled is False  # off unless switched on in .env
    monkeypatch.setattr(get_settings(), "quick_signin_enabled", False)
    opts = client.get("/api/v1/auth/options").json()
    assert opts["quick_signin"] is False and opts["roles"] == []
    assert client.post("/api/v1/auth/quick", json={"role": "admin"}).status_code == 403
    monkeypatch.setattr(get_settings(), "quick_signin_enabled", True)
    monkeypatch.setattr(get_settings(), "environment", "production")
    assert client.post("/api/v1/auth/quick", json={"role": "admin"}).status_code == 403


def test_dummy_accounts_sign_in_with_published_password(env, monkeypatch):
    from backend.services.config import get_settings

    client, factory = env
    monkeypatch.setattr(get_settings(), "dummy_accounts_enabled", True)
    with factory() as db:
        assert accounts.ensure_dummy_accounts(db) == 6
        assert accounts.ensure_dummy_accounts(db) == 0  # idempotent
    listed = client.get("/api/v1/auth/options").json()["dummy_accounts"]
    assert {d["role"] for d in listed} == {"medical_superintendent", "doctor", "nurse", "bed_manager", "cmho", "admin"}
    nurse = next(d for d in listed if d["role"] == "nurse")
    assert login(client, nurse["email"], "wrong-password-123").status_code == 401  # a real password check
    r = login(client, nurse["email"], nurse["password"])
    assert r.status_code == 200 and r.json()["must_change_password"] is False
    me = client.get("/api/v1/auth/me", headers=bearer(r.json()["access_token"])).json()
    assert me["role"] == "nurse"
    with factory() as db:
        assert db.scalar(select(AuditLog).where(AuditLog.action == "account.signed_in", AuditLog.entity_id == me["id"]))


def test_dummy_accounts_are_contained(env, monkeypatch):
    from backend.services.config import Settings, get_settings

    client, factory = env
    assert Settings(_env_file=None).dummy_accounts_enabled is False
    monkeypatch.setattr(get_settings(), "dummy_accounts_enabled", True)
    with factory() as db:
        accounts.ensure_dummy_accounts(db)
    pw = accounts.DUMMY_PASSWORD
    dummy_admin = bearer(login(client, "admin@dummy.flowpilot.local", pw).json()["access_token"])
    # cannot change its own published password
    r = client.post("/api/v1/auth/password", json={"current_password": pw, "new_password": "Something-else-2026"}, headers=dummy_admin)
    assert r.status_code == 403
    # cannot touch real accounts or create administrators
    with factory() as db:
        real_admin = db.scalar(select(User).where(User.email == "admin@h.test"))
    assert client.post(f"/api/v1/admin/users/{real_admin.id}/reset-password", headers=dummy_admin).status_code == 403
    assert client.post(f"/api/v1/admin/users/{real_admin.id}/active", json={"active": False}, headers=dummy_admin).status_code == 403
    assert client.post("/api/v1/admin/users", json={"full_name": "X", "email": "x@h.test", "role": "admin"},
                       headers=dummy_admin).status_code == 403
    # a real admin cannot reset a dummy account's published password either
    with factory() as db:
        dummy_doc = db.scalar(select(User).where(User.email == "doctor@dummy.flowpilot.local"))
    assert client.post(f"/api/v1/admin/users/{dummy_doc.id}/reset-password", headers=admin_headers(client)).status_code == 403
    # switched off → listed nowhere and refused; production → refused
    monkeypatch.setattr(get_settings(), "dummy_accounts_enabled", False)
    assert client.get("/api/v1/auth/options").json()["dummy_accounts"] == []
    assert login(client, "doctor@dummy.flowpilot.local", pw).status_code == 401
    monkeypatch.setattr(get_settings(), "dummy_accounts_enabled", True)
    monkeypatch.setattr(get_settings(), "environment", "production")
    assert login(client, "doctor@dummy.flowpilot.local", pw).status_code == 401
