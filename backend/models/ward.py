"""Inpatient ward care: medicine orders and doses, lab orders, nurse handovers."""

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, CheckConstraint, DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.models.base import Base, TimestampMixin


class MedicationOrder(TimestampMixin, Base):
    __tablename__ = "medication_orders"
    __table_args__ = (CheckConstraint("status IN ('active', 'stopped')", name="ck_med_order_status"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    encounter_id: Mapped[int] = mapped_column(ForeignKey("encounters.id"), index=True)
    drug: Mapped[str] = mapped_column(String(120))
    dose: Mapped[str] = mapped_column(String(60))
    route: Mapped[str] = mapped_column(String(20))  # PO | IV | IM | SC
    frequency: Mapped[str] = mapped_column(String(20))  # OD | BD | TDS | QID | SOS
    schedule_times: Mapped[list[str]] = mapped_column(JSON, default=list)  # ["08:00", "20:00"] IST
    status: Mapped[str] = mapped_column(String(20), default="active")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ordered_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)


class MedicationAdministration(TimestampMixin, Base):
    __tablename__ = "medication_administrations"
    __table_args__ = (
        CheckConstraint("status IN ('due', 'given', 'missed', 'held')", name="ck_med_admin_status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("medication_orders.id"), index=True)
    encounter_id: Mapped[int] = mapped_column(ForeignKey("encounters.id"), index=True)
    scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    status: Mapped[str] = mapped_column(String(20), default="due")
    given_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    given_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)


class LabOrder(TimestampMixin, Base):
    __tablename__ = "lab_orders"
    __table_args__ = (
        CheckConstraint("status IN ('ordered', 'sample_collected', 'resulted')", name="ck_lab_status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    encounter_id: Mapped[int] = mapped_column(ForeignKey("encounters.id"), index=True)
    test: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(20), default="ordered")
    ordered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    resulted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    result_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    abnormal: Mapped[bool] = mapped_column(default=False)
    acknowledged: Mapped[bool] = mapped_column(default=False)


class Handover(TimestampMixin, Base):
    """A ward's nurse-to-nurse handover at shift change (SBAR per patient)."""

    __tablename__ = "handovers"
    __table_args__ = (
        CheckConstraint("status IN ('draft', 'confirmed', 'acknowledged')", name="ck_handover_status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    hospital_id: Mapped[int] = mapped_column(ForeignKey("hospitals.id"), index=True)
    ward_id: Mapped[int] = mapped_column(ForeignKey("wards.id"), index=True)
    shift_from: Mapped[str] = mapped_column(String(20))
    shift_to: Mapped[str] = mapped_column(String(20))
    shift_end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20), default="draft", index=True)
    outgoing_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    incoming_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    items: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)


class NursingRiskAssessment(TimestampMixin, Base):
    """Bedside risk scores recorded by a nurse (Morse fall scale, Braden pressure-sore scale)."""

    __tablename__ = "nursing_risk_assessments"

    id: Mapped[int] = mapped_column(primary_key=True)
    encounter_id: Mapped[int] = mapped_column(ForeignKey("encounters.id"), index=True)
    morse_fall_score: Mapped[int | None] = mapped_column(nullable=True)  # 0-125; >=45 high risk
    braden_score: Mapped[int | None] = mapped_column(nullable=True)  # 6-23; <=12 high, 13-14 moderate
    assessed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
