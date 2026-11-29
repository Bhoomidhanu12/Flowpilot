"""Tests for Step 5: Smart OPD."""


import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.agents.opd_knowledge import parse_abha, parse_age, parse_phone, suggest_department
from backend.agents.queue_agent import QueueAgent
from backend.api.main import app
from backend.models import Base, Hospital, OpdChat, OpdRegistration, OpdToken, Patient, User
from backend.services.auth import create_access_token, hash_password
from backend.services.channels import twilio_signature
from backend.services.config import get_settings
from backend.services.database import get_db
from backend.services.hospital_state import context_for
from backend.services.opd import notify_all

ABHA = "91-2345-6789-0123"


def test_department_suggestions_and_red_flags():
    assert suggest_department("मेरे घुटने में दर्द है", 60, "female").code == "ORTHO"
    assert suggest_department("bachche ko bukhar hai", 4, "male").code == "PAED"
    assert suggest_department("khansi 3 hafte se", 45, "male").code == "CHEST"
    assert suggest_department("period late, pregnant?", 25, "female").code == "OBG"
    assert suggest_department("pregnant?", 25, "male").code == "MED"  # OBG only for female patients
    assert "chest pain" in suggest_department("seene mein dard ho raha hai", 50, "male").red_flags
    assert "self-harm" in suggest_department("मैं आत्महत्या करना चाहता हूँ", 30, "male").red_flags
    assert parse_age("३५ साल") == 35 and parse_phone("+91 98765 43210") == "9876543210"
    assert parse_phone("12345") is None and parse_abha("91 2345 6789 0123") == ABHA
    from backend.agents.opd_knowledge import parse_name
    assert parse_name("५८") is None and parse_name("सुनीता देवी") == "सुनीता देवी"


def test_milestones_fire_once_per_threshold():
    m = QueueAgent.milestone
    assert m(7, None) == 10 and m(7, 10) is None and m(5, 10) == 5 and m(4, 5) is None
    assert m(1, 3) == 1 and m(0, 1) == 0 and m(0, 0) is None


@pytest.fixture
def env(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as db:
        h = Hospital(name="Test District Hospital")
        db.add(h)
        db.flush()
        db.add(Patient(hospital_id=h.id, full_name="Sunita Sharma", date_of_birth="1970-05-02", sex="female",
                       abha_id=ABHA))
        for email, role in (("nurse@t", "nurse"), ("doc@t", "doctor"), ("pt@t", "patient")):
            db.add(User(email=email, full_name=f"Dr {role}", role=role, password_hash=hash_password("x-123456789")))
        db.commit()
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_mode", "off")

    def override():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override
    yield TestClient(app), factory
    app.dependency_overrides.pop(get_db, None)


def auth(factory, email):
    with factory() as db:
        return {"Authorization": f"Bearer {create_access_token(db.scalar(select(User).where(User.email == email)))}"}


def say(client, key, text):
    r = client.post(f"/api/v1/opd/chat/{key}/messages", json={"text": text})
    assert r.status_code == 200, r.text
    return r.json()["messages"]


def register(client, *, name, age, gender, symptoms, abha=None, otp=None, lang="1"):
    start = client.post("/api/v1/opd/chat", json={}).json()
    key = start["chat_key"]
    assert "स्वागत" in start["messages"][0]["text"]  # simple Hindi by default
    say(client, key, {"1": "English", "2": "हिंदी"}[lang])  # what the quick-reply chip sends
    say(client, key, name)
    say(client, key, age)
    say(client, key, gender)
    say(client, key, "98765 43210")
    if abha:
        msgs = say(client, key, abha)
        assert "Demo OTP" in msgs[0]["text"] or "डेमो OTP" in msgs[0]["text"]
        assert "S***** S*****" in msgs[0]["text"]  # masked, never the full name
        assert "OTP" in say(client, key, "000000")[0]["text"]
        say(client, key, otp)
    else:
        say(client, key, "skip")
    return key, say(client, key, symptoms)


def test_english_chat_registers_and_issues_token(env):
    client, factory = env
    key, msgs = register(client, name="sunita sharma", age="56", gender="2", symptoms="knee pain for a month",
                         abha=ABHA, otp="123456")
    assert "Orthopaedics" in msgs[0]["text"] and "not a diagnosis" in msgs[0]["text"]
    token_msg = say(client, key, "1")[0]
    assert token_msg["kind"] == "token" and token_msg["payload"]["token_number"] == "ORTHO-0001"
    assert token_msg["payload"]["ahead"] == 0
    with factory() as db:
        reg = db.scalar(select(OpdRegistration))
        assert reg.abha_status == "verified" and reg.suggested_department == "ORTHO"
        assert db.get(Patient, reg.patient_id).full_name == "Sunita Sharma"  # existing ABHA patient reused
        assert db.scalar(select(OpdToken)).status == "waiting"
    assert "you are next" in say(client, key, "status")[0]["text"]  # nobody ahead


def test_hindi_red_flag_goes_to_emergency_without_token(env):
    client, factory = env
    key, msgs = register(client, name="रमेश", age="60", gender="1", lang="2",
                         symptoms="सीने में दर्द और सांस फूल रही है")
    assert msgs[0]["kind"] == "emergency" and "इमरजेंसी" in msgs[0]["text"] and "108" in msgs[0]["text"]
    with factory() as db:
        assert db.scalar(select(OpdToken)) is None
        assert db.scalar(select(OpdRegistration)).status == "emergency_redirect"
    fd = client.get("/api/v1/opd/front-desk", headers=auth(factory, "nurse@t")).json()
    assert fd["emergency_redirects"][0]["red_flags"] == ["chest pain", "difficulty breathing"]


def test_queue_updates_override_display_and_doctor_handoff(env):
    client, factory = env
    nurse, doc = auth(factory, "nurse@t"), auth(factory, "doc@t")
    keys = []
    for i in range(7):
        key, _ = register(client, name=f"Patient {chr(65 + i)}", age="40", gender="1", symptoms="fever since 2 days")
        say(client, key, "1")
        keys.append(key)
    last = keys[-1]
    status = say(client, last, "status")[0]
    assert status["payload"]["ahead"] == 6

    for _ in range(2):
        assert client.post("/api/v1/opd/departments/MED/call-next", headers=nurse).status_code == 200
    texts = [m["text"] for m in client.get(f"/api/v1/opd/chat/{last}/messages").json()["messages"]]
    assert any("4 patients ahead" in t for t in texts[-2:]) or any("5 patients ahead" in t for t in texts)
    first = client.get(f"/api/v1/opd/chat/{keys[0]}/messages").json()["messages"]
    assert "your turn now" in first[-1]["text"]

    # TV display: numbers only
    tv = client.get("/api/v1/opd/display").json()
    med = next(b for b in tv["boards"] if b["code"] == "MED")
    assert med["now_serving"] == "MED-0002" and "Patient" not in str(tv)

    # Front desk override moves a waiting token and tells the patient
    fd = client.get("/api/v1/opd/front-desk", headers=nurse).json()
    tok = next(t for t in fd["tokens"] if t["token"] == "MED-0007")
    moved = client.post(f"/api/v1/opd/tokens/{tok['id']}/department", json={"department": "ENT"}, headers=nurse).json()
    assert moved["token"] == "ENT-0001" and moved["registration"]["department_set_by"] == "front_desk"
    assert "moved you to" in client.get(f"/api/v1/opd/chat/{last}/messages").json()["messages"][-1]["text"]
    assert client.get("/api/v1/opd/front-desk", headers=auth(factory, "pt@t")).status_code == 403

    # Doctor calls the next ENT patient; registration details are on /doctor; signing completes the token
    called = client.post("/api/v1/opd/departments/ENT/call-next", headers=doc).json()
    assert called["registration"]["symptoms"] == "fever since 2 days"
    sid = client.post("/api/v1/scribe/sessions", json={"consent": True, "encounter_id": called["encounter_id"]},
                      headers=doc).json()
    assert sid["encounter"]["registration"]["suggested_department"] == "MED"
    client.post(f"/api/v1/scribe/sessions/{sid['id']}/transcript",
                json={"text": "Patient has fever since 2 days. Tablet Paracetamol 500 mg twice a day for 3 days.",
                      "source": "typed"}, headers=doc)
    note = client.post(f"/api/v1/scribe/sessions/{sid['id']}/note", headers=doc).json()["note"]
    signed = client.post(f"/api/v1/scribe/sessions/{sid['id']}/sign", json={"note": note}, headers=doc)
    assert signed.status_code == 200, signed.text
    with factory() as db:
        assert db.get(OpdToken, called["id"]).status == "completed"


def test_background_notifier_catches_external_queue_changes(env):
    client, factory = env
    keys = []
    for i in range(4):
        key, _ = register(client, name=f"Person {chr(65 + i)}", age="30", gender="2", symptoms="skin itching")
        say(client, key, "1")
        keys.append(key)
    with factory() as db:  # e.g. the simulator or another screen changes token status directly
        for t in db.scalars(select(OpdToken).order_by(OpdToken.id).limit(3)):
            t.status = "completed"
        db.commit()
        import asyncio
        sent = asyncio.run(notify_all(db, context_for(db, db.scalar(select(Hospital)))))
        db.commit()
    assert sent >= 1
    assert "you are next" in client.get(f"/api/v1/opd/chat/{keys[-1]}/messages").json()["messages"][-1]["text"]


def test_twilio_webhook_validates_signature(env, monkeypatch):
    client, factory = env
    s = get_settings()
    monkeypatch.setattr(s, "twilio_account_sid", "ACtest")
    monkeypatch.setattr(s, "twilio_whatsapp_from", "whatsapp:+14155238886")
    from pydantic import SecretStr
    monkeypatch.setattr(s, "twilio_auth_token", SecretStr("secret-token"))
    monkeypatch.setattr(s, "public_base_url", "https://example.test")
    form = {"From": "whatsapp:+919876543210", "Body": "नमस्ते"}
    url = "https://example.test/api/v1/opd/whatsapp/webhook"
    r = client.post("/api/v1/opd/whatsapp/webhook", data=form,
                    headers={"X-Twilio-Signature": twilio_signature(url, form, "secret-token")})
    assert r.status_code == 200 and "<Response><Message>" in r.text and "स्वागत" in r.text
    forged = client.post("/api/v1/opd/whatsapp/webhook", data=form, headers={"X-Twilio-Signature": "bad"})
    assert forged.status_code == 403
    with factory() as db:
        chat = db.scalar(select(OpdChat).where(OpdChat.channel == "whatsapp"))
        assert chat.language == "hi" and chat.state == "name"


def test_hindi_default_english_switch_and_emergency_at_any_step(env):
    client, factory = env
    start = client.post("/api/v1/opd/chat", json={}).json()
    key = start["chat_key"]
    assert start["messages"][0]["options"] == [{"value": "en", "label": "English"}]
    reply = say(client, key, "My name is Rahul Verma and I have a question")
    assert reply[-1]["text"].startswith("Please type the name") or "age" in reply[-1]["text"]
    with factory() as db:
        assert db.scalar(select(OpdChat).where(OpdChat.chat_key == key)).language == "en"
    key2 = client.post("/api/v1/opd/chat", json={}).json()["chat_key"]
    say(client, key2, "सुरेश")
    stop = say(client, key2, "पापा को सीने में दर्द हो रहा है")  # typed at the age question
    assert stop[0]["kind"] == "emergency" and "108" in stop[0]["text"]
    with factory() as db:
        assert db.scalar(select(OpdToken)) is None
