"""Home dashboards (docs/specs/13-dashboards.md)."""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from backend.models import User
from backend.services import dashboard as svc
from backend.services.auth import require_roles
from backend.services.database import get_db

router = APIRouter(prefix="/dashboard", tags=["dashboard"])
Staff = Annotated[User, Depends(require_roles("doctor", "nurse", "bed_manager", "medical_superintendent", "cmho", "admin"))]


@router.get("")
def my_dashboard(user: Staff, db: Annotated[Session, Depends(get_db)]) -> dict:
    """The common "Hospital today" view plus the signed-in user's role dashboard. Read-only."""
    return svc.dashboard(db, user)
