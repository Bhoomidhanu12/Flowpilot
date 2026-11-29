"""Password hashing, bearer tokens, and role-aware dependencies."""

from datetime import UTC, datetime, timedelta
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from pwdlib import PasswordHash
from sqlalchemy.orm import Session

from backend.models.user import USER_ROLES, User
from backend.services.config import get_settings
from backend.services.database import get_db

password_hasher = PasswordHash.recommended()
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/token")


def hash_password(password: str) -> str:
    """Hash a plaintext password using the recommended Argon2 parameters."""
    return password_hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Verify a password against its stored hash."""
    return password_hasher.verify(password, password_hash)


def create_access_token(user: User, via: str = "password") -> str:
    """Create a signed access token containing the user's identity, role and how they signed in."""
    settings = get_settings()
    expires_at = datetime.now(UTC) + timedelta(
        minutes=settings.access_token_expire_minutes
    )
    return jwt.encode(
        {"sub": str(user.id), "role": user.role, "exp": expires_at, "via": via},
        settings.jwt_secret.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )


def user_from_token(token: str, db: Session) -> User | None:
    """Return the active user a signed token belongs to, or None."""
    settings = get_settings()
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret.get_secret_value(),
            algorithms=[settings.jwt_algorithm],
        )
        user_id = int(payload["sub"])
    except (jwt.PyJWTError, KeyError, TypeError, ValueError):
        return None
    user = db.get(User, user_id)
    if user is None or not user.is_active:
        return None
    return user


PASSWORD_CHANGE_PATHS = ("/api/v1/auth/me", "/api/v1/auth/password")


def token_via(token: str) -> str:
    """How the token's session began: password | quick (prototype role picker)."""
    try:
        payload = jwt.decode(token, get_settings().jwt_secret.get_secret_value(), algorithms=[get_settings().jwt_algorithm])
    except jwt.PyJWTError:
        return "password"
    return str(payload.get("via", "password"))


def password_change_required(db: Session, user: User) -> bool:
    from backend.models.account import UserSecurity

    sec = db.get(UserSecurity, user.id)
    return bool(sec and sec.must_change_password)


def get_current_user(
    request: Request,
    token: Annotated[str, Depends(oauth2_scheme)],
    db: Session = Depends(get_db),
) -> User:
    """Resolve and validate the bearer token against the current user record.

    Until a temporary password is changed, only /auth/me and /auth/password are allowed.
    """
    user = user_from_token(token, db)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Could not validate credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )
    # A quick (prototype) session did not use a password, so the temporary-password rule does not apply to it.
    if (request.url.path not in PASSWORD_CHANGE_PATHS and token_via(token) != "quick"
            and password_change_required(db, user)):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Change your temporary password first")
    return user


def require_roles(*roles: str):
    """Return a dependency that requires one of the specified roles."""
    invalid_roles = set(roles) - set(USER_ROLES)
    if invalid_roles:
        raise ValueError(f"Unknown role(s): {', '.join(sorted(invalid_roles))}")

    def role_dependency(user: Annotated[User, Depends(get_current_user)]) -> User:
        if user.role not in roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient role permissions",
            )
        return user

    return role_dependency
