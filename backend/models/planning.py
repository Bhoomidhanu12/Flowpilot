"""Planning inputs (ward rules, bed capabilities, precautions) and outputs."""

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, CheckConstraint, DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.models.base import Base, TimestampMixin


class WardRule(TimestampMixin, Base):
    """Operational rules for a ward that the planner must respect."""

    __tablename__ = "ward_rules"
    __table_args__ = (
        CheckConstraint("sex_restriction IN ('male', 'female') OR sex_restriction IS NULL",
                        name="ck_ward_rules_sex"),
    )

    ward_id: Mapped[int] = mapped_column(ForeignKey("wards.id"), primary_key=True)
    sex_restriction: Mapped[str | None] = mapped_column(String(10), nullable=True)
    min_age: Mapped[int | None] = mapped_column(nullable=True)
    max_age: Mapped[int | None] = mapped_column(nullable=True)
    max_patients_per_nurse_day: Mapped[float]
    max_patients_per_nurse_night: Mapped[float]
    overflow_ward_ids: Mapped[list[int]] = mapped_column(JSON, default=list)


class BedCapability(TimestampMixin, Base):
    """Physical capabilities of a bed (e.g. an isolation room)."""

    __tablename__ = "bed_capabilities"

    bed_id: Mapped[int] = mapped_column(ForeignKey("beds.id"), primary_key=True)
    isolation: Mapped[bool] = mapped_column(default=False, nullable=False)


class PatientPrecaution(TimestampMixin, Base):
    """Infection-control precaution recorded by a clinician (never by AI)."""

    __tablename__ = "patient_precautions"
    __table_args__ = (
        CheckConstraint("precaution IN ('airborne', 'droplet', 'contact')",
                        name="ck_precaution_type"),
        CheckConstraint("set_by_role IN ('nurse', 'doctor')", name="ck_precaution_by"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    patient_id: Mapped[int] = mapped_column(ForeignKey("patients.id"), index=True)
    encounter_id: Mapped[int | None] = mapped_column(ForeignKey("encounters.id"), nullable=True)
    precaution: Mapped[str] = mapped_column(String(20))
    set_by_role: Mapped[str] = mapped_column(String(20))
    active: Mapped[bool] = mapped_column(default=True, nullable=False)


class PlanDetail(TimestampMixin, Base):
    """Structured content of a ``Plan``: options, scores, assignments, explanations."""

    __tablename__ = "plan_details"

    plan_id: Mapped[int] = mapped_column(ForeignKey("plans.id"), primary_key=True)
    hospital_id: Mapped[int] = mapped_column(ForeignKey("hospitals.id"), index=True)
    scenario: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    options: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    recommended_option: Mapped[str] = mapped_column(String(20))
    explanations: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    approved_option: Mapped[str | None] = mapped_column(String(20), nullable=True)
    edited: Mapped[bool] = mapped_column(default=False, nullable=False)
    decision_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    execution: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    proposed_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Notification(TimestampMixin, Base):
    """A message to a role (and optionally a ward) created by an approved plan."""

    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(primary_key=True)
    hospital_id: Mapped[int] = mapped_column(ForeignKey("hospitals.id"), index=True)
    recipient_role: Mapped[str] = mapped_column(String(40), index=True)
    ward_id: Mapped[int | None] = mapped_column(ForeignKey("wards.id"), nullable=True)
    plan_id: Mapped[int | None] = mapped_column(ForeignKey("plans.id"), nullable=True, index=True)
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
