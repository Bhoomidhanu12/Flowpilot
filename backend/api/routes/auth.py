"""Authentication: sign-in (with lockout), current user, password change."""

from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.models.user import User
from backend.services import accounts
from backend.services.auth import create_access_token, get_current_user, oauth2_scheme, password_change_required, token_via
from backend.services.database import get_db

router = APIRouter(prefix="/auth", tags=["authentication"])


class TokenResponse(BaseModel):
    """OAuth2 bearer-token response."""

    access_token: str
    token_type: str = "bearer"
    must_change_password: bool = False


class CurrentUserResponse(BaseModel):
    """Safe authenticated-user representation."""

    id: int
    email: str
    full_name: str
    role: str
    role_label: str
    must_change_password: bool
    quick_signin: bool = False


@router.post("/token", response_model=TokenResponse)
def issue_token(form: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)) -> TokenResponse:
    """Check the email and password and issue a signed access token (5 wrong tries lock the account for 15 min)."""
    try:
        user = accounts.authenticate(db, form.username, form.password)
    except accounts.AccountError as exc:
        raise HTTPException(exc.status, str(exc), headers={"WWW-Authenticate": "Bearer"}) from exc
    return TokenResponse(access_token=create_access_token(user), must_change_password=password_change_required(db, user))


@router.get("/me", response_model=CurrentUserResponse)
def read_current_user(user: User = Depends(get_current_user), db: Session = Depends(get_db),
                      token: str = Depends(oauth2_scheme)) -> CurrentUserResponse:
    quick = token_via(token) == "quick"
    return CurrentUserResponse(id=user.id, email=user.email, full_name=user.full_name, role=user.role,
                               role_label=accounts.ROLE_LABELS.get(user.role, user.role),
                               must_change_password=not quick and password_change_required(db, user), quick_signin=quick)


@router.get("/options")
def sign_in_options(db: Session = Depends(get_db)) -> dict:
    """Public: which sign-in methods the sign-in screen offers (role picker only in prototype mode)."""
    roles = accounts.quick_options(db)
    return {"quick_signin": bool(roles), "roles": roles, "dummy_accounts": accounts.dummy_options()}


class QuickBody(BaseModel):
    role: str = Field(max_length=40)


@router.post("/quick", response_model=TokenResponse)
def quick_signin(body: QuickBody, db: Session = Depends(get_db)) -> TokenResponse:
    """Prototype: sign in directly as the chosen role (QUICK_SIGNIN_ENABLED=true, never in production)."""
    try:
        user = accounts.quick_signin(db, body.role)
    except accounts.AccountError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    return TokenResponse(access_token=create_access_token(user, via="quick"), must_change_password=False)


class PasswordBody(BaseModel):
    current_password: str = Field(min_length=1, max_length=200)
    new_password: str = Field(min_length=1, max_length=200)


@router.post("/password")
def change_password(body: PasswordBody, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    try:
        accounts.change_password(db, user, body.current_password, body.new_password)
    except accounts.AccountError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    return {"ok": True, "access_token": create_access_token(user)}
