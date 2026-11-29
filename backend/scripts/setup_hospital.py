"""First-run setup: the administrator account, optional starter staff accounts, hospital data.

    python -m backend.scripts.setup_hospital --admin-email admin@hospital.local --admin-name "Hospital Admin"
    python -m backend.scripts.setup_hospital --staff          # also create starter staff accounts
    python -m backend.scripts.setup_hospital --retire-demo    # deactivate old @demo.test accounts

The administrator's password comes from ADMIN_PASSWORD or is asked for; with --temporary the
administrator also gets a one-time password that must be changed at first sign-in. Staff accounts always
get one-time passwords, printed once here. Hospital data is the simulator's synthetic hospital: FlowPilot
is not connected to a real hospital information system.
"""

import argparse
import os
from datetime import date
from getpass import getpass

from sqlalchemy import func, select

from backend.models import Base, Hospital, User
from backend.services import accounts
from backend.services.config import get_settings
from backend.services.database import SessionLocal, engine

STARTER_STAFF = [
    ("Dr Asha Verma", "ms", "medical_superintendent"),
    ("Dr Meena Rao", "doctor", "doctor"),
    ("Sister Kavita Patel", "nurse", "nurse"),
    ("Nurse Rahul Yadav", "nurse2", "nurse"),
    ("Imran Khan", "beds", "bed_manager"),
    ("Dr Sunil Jain", "cmho", "cmho"),
]


def load_hospital_data(seed: int = 42) -> None:
    from backend.services.evaluation import run_evaluation, save
    from backend.services.hospital_state import resolve_hospital
    from backend.services.ward_seed import seed_ward_care
    from backend.sim.config import SimConfig
    from backend.sim.runner import run_simulation

    print("Loading hospital data (simulated patients, about 40 seconds)…")
    r = run_simulation(SimConfig(policy="baseline", days=2.45, speed=0, seed=seed, dengue_surge=True,
                                 start_date=date(2026, 8, 17), quiet=True), session_factory=SessionLocal)
    with SessionLocal() as db:
        seed_ward_care(db, resolve_hospital(db, r["hospital_id"]))
        save(db, run_evaluation(7, seed, False, db))


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--admin-email")
    p.add_argument("--admin-name", default="Hospital Administrator")
    p.add_argument("--temporary", action="store_true", help="give the administrator a one-time password too")
    p.add_argument("--staff", action="store_true", help="create starter staff accounts (one-time passwords)")
    p.add_argument("--domain", help="email domain for staff accounts (default: the administrator's)")
    p.add_argument("--retire-demo", action="store_true", help="deactivate @demo.test accounts")
    p.add_argument("--hospital-name", help="name shown across the app")
    p.add_argument("--no-data", action="store_true", help="do not load hospital data")
    a = p.parse_args()
    if get_settings().environment.casefold() == "production" and not a.no_data:
        raise SystemExit("Production: real hospital data needs a HIS connection; run with --no-data.")
    Base.metadata.create_all(bind=engine)
    created: list[tuple[str, str, str, str]] = []

    with SessionLocal() as db:
        admin = db.scalar(select(User).where(User.role == "admin", User.is_active.is_(True),
                                             ~User.email.like("%@demo.test")).order_by(User.id).limit(1))
        if admin is None:
            if not a.admin_email:
                raise SystemExit("No administrator yet: pass --admin-email")
            if a.temporary:
                admin, temp = accounts.create_user(db, None, a.admin_name, a.admin_email, "admin")
                created.append((admin.full_name, "Administrator", admin.email, temp))
            else:
                pw = os.environ.get("ADMIN_PASSWORD") or getpass("Administrator password (12+ characters): ")
                admin, _ = accounts.create_user(db, None, a.admin_name, a.admin_email, "admin", password=pw)
                created.append((admin.full_name, "Administrator", admin.email, "(the password you chose)"))
        domain = a.domain or admin.email.split("@")[1]
        if a.staff:
            for name, local, role in STARTER_STAFF:
                email = f"{local}@{domain}"
                if db.scalar(select(User).where(User.email == email)):
                    continue
                user, temp = accounts.create_user(db, admin, name, email, role)
                created.append((name, accounts.ROLE_LABELS[role], email, temp))
        if a.retire_demo:
            for u in db.scalars(select(User).where(User.email.like("%@demo.test"), User.is_active.is_(True))):
                accounts.set_active(db, admin, u.id, False)
                print(f"Deactivated old demo account {u.email}")
        has_hospital = (db.scalar(select(func.count()).select_from(Hospital)) or 0) > 0
        admin_id = admin.id

    if not has_hospital and not a.no_data:
        load_hospital_data()
    if a.hospital_name:
        from backend.services.hospital_state import resolve_hospital

        with SessionLocal() as db:
            admin_user = db.get(User, admin_id)
            assert admin_user is not None
            accounts.rename_hospital(db, admin_user, resolve_hospital(db, None).hospital.id, a.hospital_name)

    if created:
        print("\nAccounts (temporary passwords are shown only now; each must be changed at first sign-in):")
        for name, role, email, pw in created:
            print(f"  {role:<24} {email:<32} {pw}   ({name})")


if __name__ == "__main__":
    main()
