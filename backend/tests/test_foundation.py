"""Focused tests for Step 0 foundation services."""

import asyncio

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.api.main import app
from backend.models import Base, Bed, Hospital, Plan, User, Ward
from backend.models.user import USER_ROLES
from backend.services.audit import record_audit
from backend.services.auth import (
    create_access_token,
    hash_password,
    verify_password,
)
from backend.services.config import Settings
from backend.services.event_bus import DomainEvent, EventBus
from backend.services.llm import LLMClient


@pytest.fixture
def db():
    """Provide an isolated in-memory database for each test."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


def test_required_roles_are_available():
    assert set(USER_ROLES) == {
        "patient",
        "doctor",
        "nurse",
        "bed_manager",
        "medical_superintendent",
        "cmho",
        "admin",
    }


def test_health_endpoint():
    response = TestClient(app).get("/api/v1/health")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_production_settings_reject_development_jwt_secret():
    with pytest.raises(ValueError, match="Production requires"):
        Settings(_env_file=None, environment="production")
    with pytest.raises(ValueError, match="Production requires"):  # the .env.example placeholder
        Settings(_env_file=None, environment="production", jwt_secret="replace-with-a-long-random-secret")


def test_gemini_tool_schema_normalizes_openai_function_shape():
    declaration = LLMClient._gemini_function(
        {
            "type": "function",
            "function": {
                "name": "propose_bed",
                "description": "Propose a bed assignment",
                "parameters": {"type": "object", "properties": {}},
            },
        }
    )

    assert declaration["name"] == "propose_bed"
    assert declaration["parameters"]["type"] == "object"


def test_password_hash_and_signed_token(db: Session):
    user = User(
        email="doctor@example.test",
        full_name="Synthetic Doctor",
        role="doctor",
        password_hash=hash_password("safe-demo-password"),
    )
    db.add(user)
    db.flush()

    assert verify_password("safe-demo-password", user.password_hash)
    assert not verify_password("wrong-password", user.password_hash)
    assert create_access_token(user)


def test_operational_models_and_constraints(db: Session):
    hospital = Hospital(name="MY-style Government Hospital, Indore")
    db.add(hospital)
    db.flush()
    ward = Ward(hospital_id=hospital.id, name="Medicine", ward_type="Medicine")
    db.add(ward)
    db.flush()
    bed = Bed(ward_id=ward.id, bed_number="M-001", status="free")
    db.add(bed)
    db.commit()

    assert db.scalar(select(Bed).where(Bed.bed_number == "M-001")).status == "free"
    db.add(Plan(
        hospital_id=hospital.id,
        created_by_agent="planning",
        recommendation="Assign a suitable bed",
        reasons=["Bed is available"],
        alternatives=["Continue waiting"],
        status="invalid",
    ))
    with pytest.raises(IntegrityError):
        db.commit()


def test_audit_record_captures_actor_and_decision(db: Session):
    entry = record_audit(
        db,
        actor_type="human",
        actor_user_id=7,
        action="plan.approved",
        entity_type="plan",
        entity_id=12,
        details={"decision": "approved"},
    )
    db.commit()

    assert entry.actor_user_id == 7
    assert entry.entity_id == "12"
    assert entry.details["decision"] == "approved"


def test_event_bus_delivers_to_type_and_wildcard_subscribers():
    async def run():
        bus = EventBus()
        seen: list[str] = []

        async def handler(event: DomainEvent) -> None:
            seen.append(event.event_type)

        await bus.subscribe("patient_left", handler)
        await bus.subscribe("*", handler)
        await bus.publish(
            DomainEvent(
                event_type="patient_left",
                payload={"encounter_id": 1},
                source="test",
            )
        )
        assert seen == ["patient_left", "patient_left"]

    asyncio.run(run())
