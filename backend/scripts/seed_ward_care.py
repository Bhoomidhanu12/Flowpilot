"""Fill synthetic vitals, medicines, labs and nursing notes for current inpatients.

    python -m backend.scripts.seed_ward_care            # latest simulated hospital
    python -m backend.scripts.seed_ward_care --hospital-id 2
"""

import argparse

from backend.models import Base
from backend.services.database import SessionLocal, engine
from backend.services.hospital_state import resolve_hospital
from backend.services.ward_seed import seed_ward_care


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--hospital-id", type=int, default=None)
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args()
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        ctx = resolve_hospital(db, args.hospital_id)
        counts = seed_ward_care(db, ctx, args.seed)
    print(f"{ctx.hospital.name}: {counts}")


if __name__ == "__main__":
    main()
