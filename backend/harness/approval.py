"""Approval gate: the one place that says who may approve which state change.

Agents never change hospital state themselves. They produce *proposals*
(a ``Plan`` with status ``proposed``, a staffing suggestion, a report draft,
a scribe draft). A human with the right role then approves, and the service
calls ``authorize(action, user)`` before writing anything. The decision is
recorded on the active trace; the service writes the audit-log entry.

``AUTOMATIONS`` lists the few reactions that run without a new approval
because they follow a human action that already happened (for example, a
doctor signs a discharge order and the event chain opens pharmacy and billing
tasks). They create tasks and notifications only; they never move a patient,
assign a bed or change staff.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from backend.harness.trace import record

MS = ("medical_superintendent", "admin")
BED = ("bed_manager", "medical_superintendent", "admin")


@dataclass(frozen=True)
class Policy:
    action: str
    roles: tuple[str, ...]
    proposed_by: str  # agent (or person) that proposes
    changes: str  # what approval changes in the hospital
    extra: str = ""  # additional rule enforced by the service


POLICIES: dict[str, Policy] = {p.action: p for p in [
    Policy("plan.approve_bed_option", BED, "planning_agent", "Reserves beds and creates ED→ward move tasks"),
    Policy("plan.approve_staff_option", MS, "planning_agent", "Moves a nurse or calls in staff, plus bed moves",
           "Options with staff levers need the MS"),
    Policy("plan.reject", BED, "planning_agent", "Nothing; the rejection reason is stored"),
    Policy("plan.edit", BED, "planning_agent", "Re-scores the edited plan; still needs approval"),
    Policy("staffing.approve_replacement", MS, "staffing_agent", "Moves a shift or creates a call-in shift"),
    Policy("report.review", MS, "reporting_agent", "Marks the daily report reviewed"),
    Policy("report.submit", MS, "reporting_agent", "Submits to IHIP (mock): records a reference only",
           "Only after review"),
    Policy("scribe.sign", ("doctor",), "scribe_agent", "Saves the note and documents as signed clinical notes",
           "Blocked while any item is marked [unclear – please verify]"),
    Policy("discharge.order", ("doctor",), "discharge_agent (forecast only)", "Starts the discharge checklist"),
    Policy("discharge.summary_sign", ("doctor",), "discharge_agent", "Signs the drafted discharge summary",
           "Every [blank] must be filled"),
    Policy("discharge.pharmacy", ("nurse", "admin"), "discharge_agent", "Marks discharge medicines handed over"),
    Policy("discharge.billing", ("bed_manager", "admin", "nurse"), "discharge_agent", "Marks billing cleared"),
    Policy("discharge.transport", ("nurse", "bed_manager", "admin"), "discharge_agent", "Marks transport arranged"),
    Policy("discharge.depart", ("nurse", "bed_manager", "admin"), "bed_agent", "Records departure; bed goes to cleaning"),
    Policy("handover.confirm", ("nurse", "admin"), "handover_agent", "Outgoing nurse confirms the SBAR handover"),
    Policy("handover.acknowledge", ("nurse", "admin"), "handover_agent", "Incoming nurse accepts the handover",
           "Must be a different nurse; every red-flag patient must be opened"),
    Policy("user.manage", ("admin",), "administrator", "Creates staff accounts, resets passwords, (de)activates accounts",
           "Never yourself; never the last administrator"),
    Policy("hospital.configure", ("admin",), "administrator", "Renames the hospital shown across the app"),
    Policy("facility.manage", ("cmho", "admin"), "CMHO", "Adds or edits district facilities, issues facility update links"),
    Policy("integration.manage", ("admin",), "administrator", "Creates or revokes API keys for outside systems (108, facility feeds)"),
    Policy("opd.override_department", ("nurse", "bed_manager", "medical_superintendent", "admin"),
           "registration_agent", "Changes the patient's department"),
]}

AUTOMATIONS = [
    {"trigger": "doctor signs a discharge order", "reaction": "pharmacy, billing and transport tasks; summary draft",
     "agent": "event_chain"},
    {"trigger": "nurse records the patient left", "reaction": "bed set to cleaning, housekeeping task", "agent": "bed_agent"},
    {"trigger": "housekeeping marks the bed clean", "reaction": "bed available; waiting ED patient's ward notified",
     "agent": "bed_agent"},
    {"trigger": "patient message contains a red-flag symptom", "reaction": "registration stops; patient told to go to "
     "Emergency or call 108; front desk alerted", "agent": "registration_agent"},
]


class ApprovalDenied(PermissionError):
    status = 403


def policy(action: str) -> Policy:
    if action not in POLICIES:
        raise KeyError(f"No approval policy for {action!r}: add one to backend/harness/approval.py")
    return POLICIES[action]


def allowed(action: str, role: str) -> bool:
    return role in policy(action).roles


def authorize(action: str, user: Any, *, entity: str | None = None) -> Policy:
    """Raise ``ApprovalDenied`` unless ``user.role`` may approve ``action``. Records the decision."""
    p = policy(action)
    ok = getattr(user, "role", None) in p.roles
    record("approval", action=action, user_id=getattr(user, "id", None), role=getattr(user, "role", None),
           granted=ok, entity=entity)
    if not ok:
        raise ApprovalDenied(f"{action} needs approval by: " + ", ".join(r.replace("_", " ") for r in p.roles))
    return p


def submit_for_approval(action: str, entity: str, summary: str) -> dict[str, Any]:
    """Mark an agent output as a proposal waiting for a human (status needs_approval on the trace)."""
    from backend.harness.trace import current

    p = policy(action)
    record("approval_requested", action=action, entity=entity, roles=list(p.roles), summary=summary)
    t = current()
    if t is not None:
        t.status = "needs_approval"
    return {"action": action, "entity": entity, "approver_roles": list(p.roles), "status": "proposed"}


def describe() -> dict[str, Any]:
    return {"policies": [asdict(p) for p in POLICIES.values()], "automations": AUTOMATIONS}
