"""One command to prepare a demo database (synthetic data only).

    python -m backend.scripts.seed_demo                  # users + 2-day sim with dengue surge + ward care + evaluation
    python -m backend.scripts.seed_demo --users-only

Creates one account per role (doctor, two nurses, bed manager, medical
superintendent, CMHO, admin) at @demo.test. The password comes from
DEMO_PASSWORD or is prompted for; it is never hard-coded. Refuses to run when
ENVIRONMENT=production.
"""

import argparse
import os
from datetime import date
from getpass import getpass

from sqlalchemy import select

from backend.models import Base, User
from backend.services.auth import hash_password
from backend.services.config import get_settings
from backend.services.database import SessionLocal, engine
from backend.services.evaluation import run_evaluation, save
from backend.services.hospital_state import resolve_hospital
from backend.services.ward_seed import seed_ward_care
from backend.sim.config import SimConfig
from backend.sim.runner import run_simulation

PERSONAS = [
    ("dr@demo.test", "Dr Meena Rao", "doctor"),
    ("nurse@demo.test", "Sister Kavita Patel", "nurse"),
    ("nurse2@demo.test", "Nurse Rahul Yadav", "nurse"),
    ("bm@demo.test", "Imran Khan (bed manager)", "bed_manager"),
    ("ms@demo.test", "Dr Asha Verma (MS)", "medical_superintendent"),
    ("cmho@demo.test", "Dr Sunil Jain (CMHO)", "cmho"),
    ("admin@demo.test", "Demo admin", "admin"),
]


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--users-only", action="store_true")
    p.add_argument("--days", type=float, default=2.45, help="simulated days before 'now' (default 2.45 → mid-morning)")
    p.add_argument("--seed", type=int, default=42)
    a = p.parse_args()
    if get_settings().environment.casefold() == "production":
        raise SystemExit("Refusing to seed demo data in production.")
    password = os.environ.get("DEMO_PASSWORD") or getpass("Password for all demo accounts (min 12 chars): ")
    if len(password) < 12:
        raise SystemExit("Password must contain at least 12 characters.")
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        for email, name, role in PERSONAS:
            if db.scalar(select(User).where(User.email == email)) is None:
                db.add(User(email=email, full_name=name, role=role, password_hash=hash_password(password)))
        db.commit()
    print("Demo accounts: " + ", ".join(e for e, *_ in PERSONAS))
    if a.users_only:
        return
    print(f"Simulating {a.days} days (baseline policy, dengue surge) …")
    r = run_simulation(SimConfig(policy="baseline", days=a.days, speed=0, seed=a.seed, dengue_surge=True,
                                 start_date=date(2026, 8, 17), quiet=True), session_factory=SessionLocal)
    with SessionLocal() as db:
        print("Ward care:", seed_ward_care(db, resolve_hospital(db, r["hospital_id"])))
        print("Running the 7-day baseline vs FlowPilot evaluation (~25 s) …")
        ev = save(db, run_evaluation(7, a.seed, False, db))
    print(f"Done. Evaluation #{ev.id} is on /impact. Sign in as ms@demo.test and open /demo.")


if __name__ == "__main__":
    main()
