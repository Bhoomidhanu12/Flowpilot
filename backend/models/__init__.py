"""SQLAlchemy model registry."""

from backend.models.account import UserSecurity
from backend.models.base import Base, TimestampMixin
from backend.models.flow import BedRequest, TriageAssessment
from backend.models.harness import AgentTrace
from backend.models.hospital import Hospital, Ward
from backend.models.integrations import ApiKey, Facility, FacilityStatus
from backend.models.opd import OpdChat, OpdChatMessage, OpdRegistration
from backend.models.operations import (
    AuditLog,
    ClinicalNote,
    DischargeChecklist,
    Encounter,
    Event,
    OpdToken,
    Patient,
    Plan,
    Report,
    Shift,
    Staff,
    Task,
    Vital,
)
from backend.models.planning import (
    BedCapability,
    Notification,
    PatientPrecaution,
    PlanDetail,
    WardRule,
)
from backend.models.reporting import Evaluation, Incident, ReportReview
from backend.models.resources import Bed
from backend.models.scribe import ScribeSession
from backend.models.simulation import SimRun
from backend.models.user import User
from backend.models.ward import (
    Handover,
    LabOrder,
    MedicationAdministration,
    MedicationOrder,
    NursingRiskAssessment,
)

__all__ = [
    "ApiKey",
    "Facility",
    "FacilityStatus",
    "AgentTrace",
    "BedCapability",
    "Notification",
    "NursingRiskAssessment",
    "PatientPrecaution",
    "PlanDetail",
    "WardRule",
    "AuditLog",
    "Base",
    "Bed",
    "BedRequest",
    "ClinicalNote",
    "DischargeChecklist",
    "Encounter",
    "Evaluation",
    "Event",
    "Handover",
    "Hospital",
    "Incident",
    "LabOrder",
    "MedicationAdministration",
    "MedicationOrder",
    "OpdChat",
    "OpdChatMessage",
    "OpdRegistration",
    "OpdToken",
    "Patient",
    "Plan",
    "Report",
    "ReportReview",
    "ScribeSession",
    "Shift",
    "SimRun",
    "Staff",
    "Task",
    "TimestampMixin",
    "TriageAssessment",
    "User",
    "UserSecurity",
    "Vital",
    "Ward",
]
