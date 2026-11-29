"""Simulation run bookkeeping."""

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, CheckConstraint, DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from backend.models.base import Base, TimestampMixin


class SimRun(TimestampMixin, Base):
    """One execution of the synthetic hospital simulator.

    Every run seeds its own synthetic hospital, so all patients, wards, beds,
    encounters, and tasks of a run are scoped by ``hospital_id``. Events carry
    the ``run_id`` as their correlation id.
    """

    __tablename__ = "sim_runs"
    __table_args__ = (
        CheckConstraint(
            "policy IN ('baseline', 'flowpilot')", name="ck_sim_runs_policy"
        ),
        CheckConstraint(
            "status IN ('running', 'completed', 'interrupted', 'failed')",
            name="ck_sim_runs_status",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    hospital_id: Mapped[int] = mapped_column(ForeignKey("hospitals.id"), index=True)
    policy: Mapped[str] = mapped_column(String(20), index=True)
    status: Mapped[str] = mapped_column(String(20), default="running", index=True)
    seed: Mapped[int]
    config: Mapped[dict[str, Any]] = mapped_column(JSON)
    sim_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    sim_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    metrics: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
