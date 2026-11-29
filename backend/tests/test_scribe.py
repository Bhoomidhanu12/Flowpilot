"""Tests for Step 4: AI scribe."""

import asyncio
import json
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.agents.scribe_agent import ScribeAgent, placeholders, validate_note
from backend.agents.scribe_rules import extract_note
from backend.api.main import app
from backend.models import AuditLog, Base, ClinicalNote, Encounter, Hospital, Patient, ScribeSession, User
from backend.services import scribe as scribe_service
from backend.services.auth import create_access_token, hash_password
from backend.services.config import get_settings
from backend.services.database import get_db
from backend.services.llm import LLMResponse
from backend.services.transcription import Transcriber, Transcript

SAMPLES = {s["id"]: s["transcript"] for s in scribe_service.samples()}


def meds(note):
    return {m["name"]: m for m in note["medicines"]}


# -------------------------------------------------------------- rules
def test_rules_extract_all_three_samples():
    en = extract_note(SAMPLES["english-fever"])
    m = meds(en)
    assert m["Paracetamol"]["dose"] == "650 mg" and m["Paracetamol"]["frequency"] == "Three times a day (TDS)"
    assert m["Paracetamol"]["duration"] == "5 days" and m["Paracetamol"]["instructions"] == "after food"
    assert "Ibuprofen" not in m and "Aspirin" not in m  # "do not take" is advice
    assert [a["text"] for a in en["assessment"]] == ["My impression is acute febrile illness, suspected dengue fever."]
    assert en["rest_days"]["days"] == 3 and "district hospital" in en["referral"]["to"]

    hi = meds(extract_note(SAMPLES["hindi-diabetes"]))
    assert hi["Metformin"]["dose"] == "500 mg" and hi["Metformin"]["frequency"] == "Twice a day (BD)"
    assert hi["Glimepiride"]["instructions"] == "before breakfast" and hi["Glimepiride"]["duration"] == "1 month"

    hg = meds(extract_note(SAMPLES["hinglish-cough"]))
    assert hg["Cetirizine"]["frequency"] == "Once at night (HS)"
    assert hg["Ascoril"]["dose"] == "10 ml" and hg["Paracetamol"]["frequency"] == "When needed (SOS)"
    assert all(not x["needs_check"] for x in hg.values())


# --------------------------------------------------------- llm guard
TRANSCRIPT = SAMPLES["hindi-diabetes"]


def llm_note(**overrides):
    base = {
        "chief_complaints": [{"text": "Excessive thirst for one month",
                              "evidence": "पिछले एक महीने से बहुत प्यास लगती है"}],
        "assessment": [{"text": "Diabetes not under control", "evidence": "डायबिटीज़ कंट्रोल में नहीं है"}],
        "medicines": [{"name": "Metformin", "form": "Tab", "dose": "500 mg", "frequency": "Twice a day",
                       "duration": "1 month", "instructions": "after food",
                       "evidence": "मेटफॉर्मिन 500 मिलीग्राम दिन में दो बार खाने के बाद, एक महीने तक जारी रखें"}],
        "referral": None, "rest_days": None,
    }
    base.update(overrides)
    return base


def test_validation_removes_invented_diagnosis_and_flags_doses():
    raw = llm_note()
    raw["assessment"].append({"text": "Diabetic nephropathy", "evidence": "किडनी खराब हो गई है"})
    raw["medicines"].append({"name": "Insulin", "dose": "10 units", "frequency": "OD", "duration": "",
                             "evidence": "इंसुलिन रात को लें"})
    raw["medicines"][0]["dose"] = "1000 mg"
    note, warnings = validate_note(raw, TRANSCRIPT)
    assert [a["text"] for a in note["assessment"]] == ["Diabetes not under control"]
    assert {m["name"] for m in note["medicines"]} == {"Metformin"}
    assert note["medicines"][0]["needs_check"]
    joined = " ".join(warnings)
    assert "Diabetic nephropathy" in joined and "Insulin" in joined and "dose number not in the quote" in joined


class FakeLLM:
    enabled = True
    last_source = "live"

    def __init__(self, text):
        self.text = text

    async def complete(self, messages, *, tools=None, temperature=None):
        return LLMResponse(self.text, [], "fake", "fake")


def test_agent_uses_llm_when_valid_and_rules_otherwise():
    note, source, warnings = asyncio.run(ScribeAgent(FakeLLM(json.dumps(llm_note()))).structure(TRANSCRIPT))
    assert source == "llm" and meds(note)["Metformin"]["dose"] == "500 mg"
    assert any("Glimepiride" in w for w in warnings)  # the rules safety net noticed a missed medicine

    class Off:
        enabled = False
    note, source, _ = asyncio.run(ScribeAgent(Off()).structure(TRANSCRIPT))
    assert source == "rules" and "Glimepiride" in meds(note)


def test_document_drafts_and_placeholders():
    note = extract_note(SAMPLES["english-fever"])
    ctx = {"hospital": "Test District Hospital", "patient": {"name": "Asha Verma", "age": 34, "sex": "female"},
           "doctor": "Meena Rao", "registration_no": "MP-12345", "date": "28 Nov 2026", "iso_date": "2026-11-28"}
    agent = ScribeAgent()
    rx = agent.draft("prescription", note, ctx)
    assert "Tab Paracetamol 650 mg: Three times a day (TDS), 5 days, after food" in rx
    assert "दिन में तीन बार, 5 दिन, खाने के बाद" in rx and not placeholders(rx)
    cert = agent.draft("medical_certificate", note, ctx)
    assert "3 days, from 28 Nov 2026 to 30 Nov 2026" in cert
    referral = agent.draft("referral_letter", note, ctx)
    assert "the medicine department at the district hospital" in referral
    assert "[Course in hospital]" in placeholders(agent.draft("discharge_summary", note, ctx))


# ---------------------------------------------------------------- API
@pytest.fixture
def setup(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as db:
        h = Hospital(name="Test District Hospital")
        db.add(h)
        db.flush()
        p = Patient(hospital_id=h.id, full_name="Asha Verma", date_of_birth="1992-03-01", sex="female")
        db.add(p)
        db.flush()
        db.add(Encounter(patient_id=p.id, hospital_id=h.id, type="opd", status="waiting",
                         started_at=datetime.now(UTC)))
        for email, role in (("doc@t", "doctor"), ("doc2@t", "doctor"), ("nurse@t", "nurse")):
            db.add(User(email=email, full_name=f"Dr {role}", role=role, password_hash=hash_password("x-123456789")))
        db.commit()
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_mode", "off")
    monkeypatch.setattr(settings, "stt_provider", "none")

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


def test_full_scribe_flow(setup):
    client, factory = setup
    h = auth(factory, "doc@t")
    cfg = client.get("/api/v1/scribe/config", headers=h).json()
    assert len(cfg["samples"]) == 3 and not cfg["transcription"]["available"]
    assert client.get("/api/v1/scribe/samples/english-fever/audio", headers=h).headers["content-type"] == "audio/wav"

    assert client.post("/api/v1/scribe/sessions", json={"consent": False}, headers=h).status_code == 422
    s = client.post("/api/v1/scribe/sessions", json={"consent": True, "sample_id": "english-fever"},
                    headers=h).json()
    sid = s["id"]
    assert s["review_required"]

    r = client.post(f"/api/v1/scribe/sessions/{sid}/audio", files={"audio": ("a.webm", b"xx", "audio/webm")},
                    headers=h)
    assert r.status_code == 503  # no Whisper configured: honest error, UI offers alternatives
    s = client.post(f"/api/v1/scribe/sessions/{sid}/transcript", json={"source": "sample_reference"},
                    headers=h).json()
    assert s["transcript_source"] == "sample_reference"

    s = client.post(f"/api/v1/scribe/sessions/{sid}/note", headers=h).json()
    assert s["note_source"] == "rules" and s["status"] == "drafted"
    s = client.post(f"/api/v1/scribe/sessions/{sid}/documents/prescription",
                    json={"registration_no": "MP-1"}, headers=h).json()
    rx = s["documents"]["prescription"]["text"]
    assert "Paracetamol" in rx and "[Patient name]" in rx  # no encounter chosen yet

    other = auth(factory, "doc2@t")
    assert client.get(f"/api/v1/scribe/sessions/{sid}", headers=other).status_code == 403
    assert client.get("/api/v1/scribe/config", headers=auth(factory, "nurse@t")).status_code == 403

    note = s["note"]
    r = client.post(f"/api/v1/scribe/sessions/{sid}/sign", json={"note": note}, headers=h)
    assert r.status_code == 422 and "encounter" in r.json()["detail"]
    enc = client.get("/api/v1/scribe/encounters?q=asha", headers=h).json()[0]
    s = client.post(f"/api/v1/scribe/sessions/{sid}/documents/prescription",
                    json={"registration_no": "MP-1"}, headers=h).json()
    s = client.put(f"/api/v1/scribe/sessions/{sid}/draft", json={"encounter_id": enc["id"]}, headers=h).json()
    s = client.post(f"/api/v1/scribe/sessions/{sid}/documents/prescription",
                    json={"registration_no": "MP-1"}, headers=h).json()
    rx = s["documents"]["prescription"]["text"]
    assert "Asha Verma" in rx and not placeholders(rx)
    r = client.post(f"/api/v1/scribe/sessions/{sid}/sign",
                    json={"note": note, "documents": {"prescription": rx, "discharge_summary": "[Course]"}},
                    headers=h)
    assert r.status_code == 422 and "blanks" in r.json()["detail"]

    note["follow_up"] = [{"text": "Review in 2 days with reports", "evidence": "edited by doctor"}]
    signed = client.post(f"/api/v1/scribe/sessions/{sid}/sign",
                         json={"note": note, "documents": {"prescription": rx + "\nEdited."}}, headers=h).json()
    assert signed["status"] == "signed" and not signed["review_required"]
    assert signed["start_to_sign_seconds"] is not None and signed["edits_count"] >= 2
    assert client.post(f"/api/v1/scribe/sessions/{sid}/note", headers=h).status_code == 409

    with factory() as db:
        notes = list(db.scalars(select(ClinicalNote).where(ClinicalNote.encounter_id == enc["id"])))
        assert {n.note_type for n in notes} == {"consultation", "prescription"}
        assert all(n.source == "ai_scribe" and n.approval_status == "signed" for n in notes)
        actions = set(db.scalars(select(AuditLog.action).where(AuditLog.entity_type == "scribe_session")))
        assert {"scribe.consent_recorded", "scribe.note_drafted", "scribe.signed"} <= actions

    stats = client.get("/api/v1/scribe/stats", headers=h).json()
    assert stats["signed_notes"] == 1 and stats["estimated_minutes_saved"] > 0


def test_uploaded_audio_is_transcribed_and_not_stored(setup, monkeypatch):
    client, factory = setup
    h = auth(factory, "doc@t")

    async def fake(self, audio, filename, content_type, language_hint="auto"):
        assert audio == b"fake-webm-bytes" and language_hint == "hinglish"
        return Transcript(SAMPLES["hinglish-cough"], "whisper_groq", "hi", 58.6)

    monkeypatch.setattr(Transcriber, "transcribe", fake)
    sid = client.post("/api/v1/scribe/sessions", json={"consent": True, "language_hint": "hinglish"},
                      headers=h).json()["id"]
    s = client.post(f"/api/v1/scribe/sessions/{sid}/audio",
                    files={"audio": ("rec.webm", b"fake-webm-bytes", "audio/webm")}, headers=h).json()
    assert s["transcript_source"] == "whisper_groq" and s["audio_seconds"] == 58.6
    with factory() as db:
        row = db.get(ScribeSession, sid)
        stored = json.dumps({c.name: str(getattr(row, c.name)) for c in row.__table__.columns})
        assert "fake-webm-bytes" not in stored
        assert db.scalar(select(func.count()).select_from(ScribeSession)) == 1
