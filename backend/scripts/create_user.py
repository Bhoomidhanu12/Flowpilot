"""Create a local FlowPilot user interactively."""

from getpass import getpass

from sqlalchemy import select

from backend.models import Base, User
from backend.models.user import USER_ROLES
from backend.services.auth import hash_password
from backend.services.database import SessionLocal, engine


def main() -> None:
    """Prompt for a user identity and persist it."""
    Base.metadata.create_all(bind=engine)
    email = input("Email: ").strip().lower()
    full_name = input("Full name: ").strip()
    print("Roles: " + ", ".join(USER_ROLES))
    role = input("Role: ").strip()
    if role not in USER_ROLES:
        raise SystemExit(f"Unknown role: {role}")
    password = getpass("Password (minimum 12 characters): ")
    if len(password) < 12:
        raise SystemExit("Password must contain at least 12 characters.")

    with SessionLocal() as db:
        if db.scalar(select(User).where(User.email == email)) is not None:
            raise SystemExit("A user with that email already exists.")
        db.add(
            User(
                email=email,
                full_name=full_name,
                role=role,
                password_hash=hash_password(password),
            )
        )
        db.commit()
    print(f"Created {role} account for {email}")


if __name__ == "__main__":
    main()
