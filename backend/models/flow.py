"""Patient-flow entities: nurse triage assessments and the bed queue."""

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from backend.models.base import Base, TimestampMixin


class TriageAssessment(TimestampMixin, Base):
    """A triage level assigned by a human nurse. AI never writes these."""

    __tablename__ = "triage_assessments"
    __table_args__ = (
        CheckConstraint("level BETWEEN 1 AND 5", name="ck_triage_level"),
        CheckConstraint("assessed_by_role = 'nurse'", name="ck_triage_by_nurse"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    encounter_id: Mapped[int] = mapped_column(ForeignKey("encounters.id"), index=True)
    level: Mapped[int]
    assessed_by_role: Mapped[str] = mapped_column(String(30), default="nurse")
    assessed_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id"), nullable=True
    )
    assessed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class BedRequest(TimestampMixin, Base):
    """A patient waiting for an inpatient bed (ED boarding or elective)."""

    __tablename__ = "bed_requests"
    __table_args__ = (
        CheckConstraint(
            "status IN ('waiting', 'assigned', 'admitted', 'cancelled')",
            name="ck_bed_requests_status",
        ),
        CheckConstraint("source IN ('ed', 'opd')", name="ck_bed_requests_source"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    hospital_id: Mapped[int] = mapped_column(ForeignKey("hospitals.id"), index=True)
    patient_id: Mapped[int] = mapped_column(ForeignKey("patients.id"), index=True)
    encounter_id: Mapped[int | None] = mapped_column(
        ForeignKey("encounters.id"), nullable=True, index=True
    )
    requested_ward_id: Mapped[int] = mapped_column(ForeignKey("wards.id"))
    source: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(20), default="waiting", index=True)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    assigned_bed_id: Mapped[int | None] = mapped_column(ForeignKey("beds.id"), nullable=True)
    assigned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
