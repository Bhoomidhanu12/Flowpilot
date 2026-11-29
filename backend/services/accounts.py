"""Staff accounts: sign-in with lockout, first-login password change, administrator management.

Spec: docs/specs/12-accounts.md.
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.agents.bed_agent import as_utc
from backend.harness.approval import ApprovalDenied, authorize
from backend.models import Hospital, User, UserSecurity
from backend.models.user import USER_ROLES
from backend.services.audit import record_audit
from backend.services.auth import hash_password, verify_password
from backend.services.config import get_settings

STAFF_ROLES = tuple(r for r in USER_ROLES if r != "patient")
ROLE_LABELS = {"doctor": "Doctor", "nurse": "Nurse", "bed_manager": "Bed manager", "medical_superintendent": "Medical superintendent",
               "cmho": "CMHO (district)", "admin": "Administrator"}
COMMON = {"password1234", "123456789012", "qwertyuiop12", "flowpilot123", "flowpilot1234", "hospital1234", "password@123",
          "admin1234567", "welcome12345", "india1234567", "demo-password-123"}
_ALPHABET = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/l/I: easy to read out


class AccountError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def now() -> datetime:
    return datetime.now(UTC)


def temporary_password() -> str:
    """Readable random password, e.g. ``Kp7m-Xw3q-Hd9t`` (≈ 70 bits)."""
    return "-".join("".join(secrets.choice(_ALPHABET) for _ in range(4)) for _ in range(3))


def check_policy(password: str, email: str) -> None:
    local = email.split("@")[0].lower()
    if len(password) < 12:
        raise AccountError(422, "Use at least 12 characters")
    if password.lower() in COMMON or len(set(password)) < 5:
        raise AccountError(422, "This password is too easy to guess")
    if len(local) >= 4 and local in password.lower():
        raise AccountError(422, "Do not use your email name in the password")


def security(db: Session, user: User) -> UserSecurity:
    sec = db.get(UserSecurity, user.id)
    if sec is None:
        sec = UserSecurity(user_id=user.id, must_change_password=False, failed_attempts=0)
        db.add(sec)
        db.flush()
    return sec


def must_change(db: Session, user: User) -> bool:
    sec = db.get(UserSecurity, user.id)
    return bool(sec and sec.must_change_password)


# ------------------------------------------------------------------ sign-in
def authenticate(db: Session, email: str, password: str) -> User:
    settings = get_settings()
    user = db.scalar(select(User).where(User.email == email.strip().lower()))
    wrong = AccountError(401, "Incorrect email or password")
    if user is None or not user.is_active or user.role == "patient" or (is_dummy(user) and not dummy_accounts_allowed()):
        verify_password(password, hash_password("timing-equaliser"))  # same work whether or not the email exists
        raise wrong
    sec = security(db, user)
    if sec.locked_until and as_utc(sec.locked_until) > now():
        minutes = max(1, round((as_utc(sec.locked_until) - now()).total_seconds() / 60))
        raise AccountError(423, f"Too many wrong passwords. Try again in {minutes} min, or ask your administrator.")
    if not verify_password(password, user.password_hash):
        sec.failed_attempts += 1
        if sec.failed_attempts >= settings.login_max_attempts:
            sec.failed_attempts, sec.locked_until = 0, now() + timedelta(minutes=settings.login_lock_minutes)
            record_audit(db, actor_type="system", action="account.locked", entity_type="user", entity_id=user.id,
                         details={"minutes": settings.login_lock_minutes})
        db.commit()
        raise wrong
    sec.failed_attempts, sec.locked_until, sec.last_login_at = 0, None, now()
    record_audit(db, actor_type="human", actor_user_id=user.id, action="account.signed_in", entity_type="user", entity_id=user.id,
                 details={})
    db.commit()
    return user


def change_password(db: Session, user: User, current: str, new: str) -> None:
    if is_dummy(user):
        raise AccountError(403, "Dummy accounts keep their shared, published password")
    if not verify_password(current, user.password_hash):
        raise AccountError(403, "Your current password is not correct")
    if current == new:
        raise AccountError(422, "Choose a new password, different from the current one")
    check_policy(new, user.email)
    user.password_hash = hash_password(new)
    sec = security(db, user)
    sec.must_change_password, sec.password_changed_at = False, now()
    record_audit(db, actor_type="human", actor_user_id=user.id, action="account.password_changed", entity_type="user",
                 entity_id=user.id, details={})
    db.commit()


# --------------------------------------------------------- administration
def _guard_dummy_actor(actor: User, target: User) -> None:
    """Dummy accounts have a published password: they may never change real accounts or other dummies' passwords."""
    if is_dummy(target) and actor.id != target.id:
        raise AccountError(403, "Dummy accounts are managed by FlowPilot (their password is published)")
    if is_dummy(actor) and not is_dummy(target):
        raise AccountError(403, "A dummy administrator cannot change real staff accounts")


def _admin(user: User, action: str = "user.manage") -> None:
    try:
        authorize(action, user)
    except ApprovalDenied as exc:
        raise AccountError(403, str(exc)) from exc


def user_json(db: Session, u: User) -> dict[str, Any]:
    sec = db.get(UserSecurity, u.id)
    locked = bool(sec and sec.locked_until and as_utc(sec.locked_until) > now())
    return {"id": u.id, "email": u.email, "full_name": u.full_name, "role": u.role, "role_label": ROLE_LABELS.get(u.role, u.role),
            "is_active": u.is_active, "must_change_password": bool(sec and sec.must_change_password), "locked": locked,
            "last_login_at": as_utc(sec.last_login_at).isoformat() if sec and sec.last_login_at else None,
            "created_at": as_utc(u.created_at).isoformat() if u.created_at else None}


def list_users(db: Session, admin: User) -> list[dict[str, Any]]:
    _admin(admin)
    users = db.scalars(select(User).where(User.role != "patient").order_by(User.is_active.desc(), User.role, User.full_name))
    return [user_json(db, u) for u in users]


def create_user(db: Session, admin: User | None, full_name: str, email: str, role: str,
                password: str | None = None) -> tuple[User, str]:
    """Create a staff account. Returns the user and the temporary password (shown once)."""
    if admin is not None:
        _admin(admin)
        if is_dummy(admin) and role == "admin":
            raise AccountError(403, "A dummy administrator cannot create administrator accounts")
    email = email.strip().lower()
    if role not in STAFF_ROLES:
        raise AccountError(422, "Unknown role")
    if "@" not in email or len(email) > 320:
        raise AccountError(422, "Enter a valid email address")
    if not full_name.strip():
        raise AccountError(422, "Enter the person's name")
    if db.scalar(select(User).where(User.email == email)):
        raise AccountError(409, "An account with this email already exists")
    temp = password or temporary_password()
    if password:
        check_policy(password, email)
    user = User(email=email, full_name=full_name.strip(), role=role, password_hash=hash_password(temp), is_active=True)
    db.add(user)
    db.flush()
    db.add(UserSecurity(user_id=user.id, must_change_password=password is None, failed_attempts=0,
                        created_by_user_id=admin.id if admin else None, password_changed_at=now() if password else None))
    record_audit(db, actor_type="human" if admin else "system", actor_user_id=admin.id if admin else None,
                 action="account.created", entity_type="user", entity_id=user.id, details={"role": role})
    db.commit()
    return user, temp


def reset_password(db: Session, admin: User, user_id: int) -> str:
    _admin(admin)
    user = db.get(User, user_id)
    if user is None or user.role == "patient":
        raise AccountError(404, "Account not found")
    _guard_dummy_actor(admin, user)
    temp = temporary_password()
    user.password_hash = hash_password(temp)
    sec = security(db, user)
    sec.must_change_password, sec.failed_attempts, sec.locked_until = True, 0, None
    record_audit(db, actor_type="human", actor_user_id=admin.id, action="account.password_reset", entity_type="user",
                 entity_id=user.id, details={})
    db.commit()
    return temp


def set_active(db: Session, admin: User, user_id: int, active: bool) -> User:
    _admin(admin)
    user = db.get(User, user_id)
    if user is None or user.role == "patient":
        raise AccountError(404, "Account not found")
    _guard_dummy_actor(admin, user)
    if not active and user.id == admin.id:
        raise AccountError(409, "You cannot deactivate your own account")
    if not active and user.role == "admin":
        admins = db.scalar(select(func.count()).select_from(User).where(User.role == "admin", User.is_active.is_(True)))
        if (admins or 0) <= 1:
            raise AccountError(409, "This is the last active administrator")
    user.is_active = active
    record_audit(db, actor_type="human", actor_user_id=admin.id, action="account.activated" if active else "account.deactivated",
                 entity_type="user", entity_id=user.id, details={})
    db.commit()
    return user


def rename_hospital(db: Session, admin: User, hospital_id: int, name: str) -> Hospital:
    _admin(admin, "hospital.configure")
    h = db.get(Hospital, hospital_id)
    if h is None:
        raise AccountError(404, "Hospital not found")
    name = name.strip()
    if not 3 <= len(name) <= 120:
        raise AccountError(422, "Use 3–120 characters")
    suffix = h.name[h.name.index(" ["):] if " [" in h.name else ""  # keeps the simulation scope tag
    old = h.name
    h.name = name + suffix
    record_audit(db, actor_type="human", actor_user_id=admin.id, action="hospital.renamed", entity_type="hospital",
                 entity_id=h.id, details={"from": old, "to": h.name})
    db.commit()
    return h


# ------------------------------------------------ prototype quick sign-in
QUICK_ROLES = ["medical_superintendent", "doctor", "nurse", "bed_manager", "cmho", "admin"]
ROLE_HINTS = {"medical_superintendent": "Command centre, plans, staffing, reports",
              "doctor": "AI scribe, discharge orders",
              "nurse": "Shift handover, beds, discharge, OPD desk",
              "bed_manager": "Bed board, bed plans, discharge",
              "cmho": "District view, 108 routing, reports",
              "admin": "Staff accounts and settings"}


def quick_signin_allowed() -> bool:
    s = get_settings()
    return s.quick_signin_enabled and s.environment.casefold() != "production"


def quick_account(db: Session, role: str) -> User | None:
    """The role's first active staff account (development @demo.test accounts are never used)."""
    return db.scalar(select(User).where(User.role == role, User.is_active.is_(True), ~User.email.like("%@demo.test"))
                     .order_by(User.id).limit(1))


def quick_options(db: Session) -> list[dict[str, Any]]:
    if not quick_signin_allowed():
        return []
    out = []
    for role in QUICK_ROLES:
        u = quick_account(db, role)
        if u is not None:
            out.append({"role": role, "label": ROLE_LABELS[role], "name": u.full_name, "hint": ROLE_HINTS[role]})
    return out


def quick_signin(db: Session, role: str) -> User:
    if not quick_signin_allowed():
        raise AccountError(403, "Quick sign-in is turned off. Sign in with your email and password.")
    if role not in QUICK_ROLES:
        raise AccountError(422, "Unknown role")
    user = quick_account(db, role)
    if user is None:
        raise AccountError(404, f"No active {ROLE_LABELS[role].lower()} account. Ask the administrator to add one.")
    security(db, user).last_login_at = now()
    record_audit(db, actor_type="human", actor_user_id=user.id, action="account.quick_signin", entity_type="user",
                 entity_id=user.id, details={"role": role, "prototype": True})
    db.commit()
    return user


# ------------------------------------------------------- dummy accounts
DUMMY_DOMAIN = "dummy.flowpilot.local"
DUMMY_PASSWORD = "FlowPilot@2026"  # published on the sign-in screen on purpose: not a secret
DUMMY_ACCOUNTS = [  # (role, local part, name)
    ("medical_superintendent", "ms", "Dr Asha Verma (dummy)"),
    ("doctor", "doctor", "Dr Meena Rao (dummy)"),
    ("nurse", "nurse", "Sister Kavita Patel (dummy)"),
    ("bed_manager", "beds", "Imran Khan (dummy)"),
    ("cmho", "cmho", "Dr Sunil Jain (dummy)"),
    ("admin", "admin", "Hospital Administrator (dummy)"),
]


def is_dummy(user: User) -> bool:
    return user.email.endswith("@" + DUMMY_DOMAIN)


def dummy_accounts_allowed() -> bool:
    s = get_settings()
    return s.dummy_accounts_enabled and s.environment.casefold() != "production"


def ensure_dummy_accounts(db: Session) -> int:
    """Create (or restore) the dummy accounts with the published password. Returns how many were created."""
    if not dummy_accounts_allowed():
        return 0
    created = 0
    for role, local, name in DUMMY_ACCOUNTS:
        email = f"{local}@{DUMMY_DOMAIN}"
        user = db.scalar(select(User).where(User.email == email))
        if user is None:
            create_user(db, None, name, email, role, password=DUMMY_PASSWORD)
            created += 1
            continue
        sec = security(db, user)
        if not user.is_active or sec.must_change_password or not verify_password(DUMMY_PASSWORD, user.password_hash):
            user.is_active, user.password_hash = True, hash_password(DUMMY_PASSWORD)
            sec.must_change_password, sec.failed_attempts, sec.locked_until = False, 0, None
            db.commit()
    return created


def dummy_options() -> list[dict[str, Any]]:
    if not dummy_accounts_allowed():
        return []
    return [{"role": role, "label": ROLE_LABELS[role], "name": name, "hint": ROLE_HINTS[role],
             "email": f"{local}@{DUMMY_DOMAIN}", "password": DUMMY_PASSWORD} for role, local, name in DUMMY_ACCOUNTS]
