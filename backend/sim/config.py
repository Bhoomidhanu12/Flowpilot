"""Simulation configuration and calibrated hospital constants.

Sim time is measured in **minutes** from the run's start (local midnight, IST).
All numbers here are synthetic calibrations for a ~330-bed government
district hospital in Indore; they are not drawn from any real facility.
"""

from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Literal

IST = timezone(timedelta(hours=5, minutes=30), name="IST")
MINUTES_PER_DAY = 24 * 60

PolicyName = Literal["baseline", "flowpilot"]


@dataclass(frozen=True)
class WardSpec:
    """An inpatient ward and its length-of-stay distribution."""

    code: str
    name: str
    ward_type: str
    floor: str
    beds: int
    los_median_days: float  # lognormal median, clinical length of stay
    los_sigma: float  # lognormal shape
    initial_occupancy: float  # fraction of beds occupied at t=0
    overflow_to: tuple[str, ...] = ()  # wards that can accept outliers


# Bed counts are sized so baseline runs at ~86-90% occupancy in normal weeks;
# "time to medically fit" LOS excludes the wait for the next ward round and
# the discharge process, which add roughly 0.5-0.8 days on top.
WARDS: tuple[WardSpec, ...] = (
    WardSpec("MED-M", "Medicine Ward (Male)", "medicine", "1", 74, 3.0, 0.55, 0.87, ("SURG",)),
    WardSpec("MED-F", "Medicine Ward (Female)", "medicine", "1", 70, 3.0, 0.55, 0.87, ("OBG",)),
    WardSpec("SURG", "General Surgery Ward", "surgery", "2", 50, 3.5, 0.6, 0.86, ("ORTHO",)),
    WardSpec("ORTHO", "Orthopaedics Ward", "orthopaedics", "2", 44, 5.0, 0.6, 0.86, ("SURG",)),
    WardSpec("PAED", "Paediatrics Ward", "paediatrics", "3", 28, 2.5, 0.5, 0.84, ()),
    WardSpec("OBG", "Obstetrics & Gynaecology Ward", "obstetrics", "3", 52, 2.0, 0.45, 0.84, ()),
    WardSpec("ICU", "Medical ICU", "icu", "G", 16, 3.0, 0.6, 0.86, ()),
)
WARD_BY_CODE = {w.code: w for w in WARDS}

# Planner rules per ward. Max patients per nurse (day, night) by ward type;
# rosters are sized to exactly meet the ratio at full occupancy, so one absence
# makes the ratio a binding constraint when the ward is nearly full.
NURSE_RATIOS: dict[str, tuple[float, float]] = {
    "icu": (2, 3),
    "paediatrics": (10, 14),
    "obstetrics": (10, 14),
}
DEFAULT_NURSE_RATIO = (12, 16)
WARD_SEX = {"MED-M": "male", "MED-F": "female", "OBG": "female"}
WARD_AGE = {"PAED": (None, 13), "MED-M": (14, None), "MED-F": (14, None),
            "ICU": (None, None), "SURG": (14, None), "ORTHO": (None, None), "OBG": (14, None)}
ISOLATION_BEDS = {"MED-M": 4, "MED-F": 4, "SURG": 2, "ORTHO": 1, "PAED": 2, "OBG": 2, "ICU": 2}


def ward_nurses(spec: "WardSpec", shift: str) -> int:
    import math
    day, night = NURSE_RATIOS.get(spec.ward_type, DEFAULT_NURSE_RATIO)
    return math.ceil(spec.beds / (night if shift == "night" else day))


@dataclass(frozen=True)
class DepartmentSpec:
    """An OPD department: share of daily footfall, doctors and consult time."""

    code: str
    name: str
    share: float
    doctors: int
    consult_minutes: float  # mean consultation time (government OPD pace)
    admit_rate: float  # fraction of OPD visits that lead to an elective admission
    admit_ward: str | None


OPD_DEPARTMENTS: tuple[DepartmentSpec, ...] = (
    # Sized for ~75-85% average doctor utilisation, so the 09:00-11:00 rush
    # builds a queue that drains by early afternoon.
    DepartmentSpec("MED", "General Medicine", 0.30, 6, 3.6, 0.012, "MED-*"),
    DepartmentSpec("PAED", "Paediatrics", 0.12, 4, 4.0, 0.020, "PAED"),
    DepartmentSpec("OBG", "Obstetrics & Gynaecology", 0.11, 4, 4.5, 0.015, "OBG"),
    DepartmentSpec("SURG", "General Surgery", 0.08, 3, 4.5, 0.012, "SURG"),
    DepartmentSpec("ORTHO", "Orthopaedics", 0.09, 3, 4.0, 0.008, "ORTHO"),
    DepartmentSpec("ENT", "ENT", 0.06, 2, 4.0, 0.0, None),
    DepartmentSpec("EYE", "Ophthalmology", 0.07, 2, 3.5, 0.0, None),
    DepartmentSpec("DERM", "Dermatology", 0.06, 2, 3.5, 0.0, None),
    DepartmentSpec("DENT", "Dental", 0.04, 2, 6.0, 0.0, None),
    DepartmentSpec("PSY", "Psychiatry", 0.03, 1, 4.5, 0.0, None),
    DepartmentSpec("CHEST", "TB & Chest", 0.04, 2, 5.0, 0.0, None),
)
DEPT_BY_CODE = {d.code: d for d in OPD_DEPARTMENTS}

# Shifts follow the common government pattern M 08-14, E 14-20, N 20-08.
SHIFTS: dict[str, tuple[int, int]] = {
    "morning": (8 * 60, 14 * 60),
    "evening": (14 * 60, 20 * 60),
    "night": (20 * 60, 32 * 60),  # ends 08:00 next day
}

# Rostered headcount per staff pool and shift.
STAFFING: dict[str, dict[str, int]] = {
    "ed_doctor": {"morning": 4, "evening": 4, "night": 3},
    "ed_triage_nurse": {"morning": 2, "evening": 2, "night": 1},
    "ward_nurse": {"morning": 0, "evening": 0, "night": 0},  # per ward: see ward_nurses()
    "housekeeping": {"morning": 6, "evening": 5, "night": 3},
    "pharmacist": {"morning": 4, "evening": 3, "night": 1},
    "billing_clerk": {"morning": 4, "evening": 2, "night": 1},
    "bed_manager": {"morning": 1, "evening": 1, "night": 1},
    "floating_mo": {"morning": 3},  # medical officers who can cover any OPD
}


@dataclass
class SimConfig:
    """Runtime options for one simulation run."""

    policy: PolicyName = "baseline"
    days: float = 7.0
    speed: float = 360.0  # sim seconds per real second; 0 = as fast as possible
    seed: int = 42
    start_date: date = field(default_factory=lambda: datetime.now(IST).date())
    dengue_surge: bool = False
    surge_start_day: float = 1.0  # surge ramps up over two days from here
    surge_ed_multiplier: float = 1.4
    surge_opd_multiplier: float = 1.25
    surge_opd_extra_admit_rate: float = 0.008  # Medicine/Paeds OPD admissions for platelet monitoring
    ed_daily_mean: float = 165.0
    opd_daily_mean: float = 2150.0
    staff_absence_rate: float = 0.05
    returning_patient_rate: float = 0.18
    abha_rate: float = 0.42
    snapshot_every_minutes: int = 60
    commit_every_minutes: int = 1
    quiet: bool = False

    # Policy knobs (kept here so tests and "what-if" runs can tune them).
    baseline_bed_round_day_minutes: int = 60
    baseline_bed_round_night_minutes: int = 120
    flowpilot_overflow_after_minutes: int = 120
    flowpilot_discharge_recall: float = 0.8
    flowpilot_ed_queue_trigger: int = 8  # doctor-queue length that triggers surge support

    def __post_init__(self) -> None:
        if self.policy not in ("baseline", "flowpilot"):
            raise ValueError(f"Unknown policy: {self.policy}")
        if self.days <= 0:
            raise ValueError("days must be positive")
        if self.speed < 0:
            raise ValueError("speed must be >= 0")
        if not 0 <= self.staff_absence_rate < 1:
            raise ValueError("staff_absence_rate must be in [0, 1)")

    @property
    def horizon_minutes(self) -> float:
        return self.days * MINUTES_PER_DAY

    @property
    def start_datetime(self) -> datetime:
        return datetime.combine(self.start_date, time(0, 0), tzinfo=IST)

    def to_json(self) -> dict[str, Any]:
        data = asdict(self)
        data["start_date"] = self.start_date.isoformat()
        return data
