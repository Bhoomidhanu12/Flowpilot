"""User identities and hospital roles."""

from sqlalchemy import Boolean, CheckConstraint, String
from sqlalchemy.orm import Mapped, mapped_column

from backend.models.base import Base, TimestampMixin

USER_ROLES = (
    "patient",
    "doctor",
    "nurse",
    "bed_manager",
    "medical_superintendent",
    "cmho",
    "admin",
)


class User(TimestampMixin, Base):
    """An authenticated operator or patient account."""

    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(
            "role IN ('patient', 'doctor', 'nurse', 'bed_manager', "
            "'medical_superintendent', 'cmho', 'admin')",
            name="ck_users_role",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(160))
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(40), index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
