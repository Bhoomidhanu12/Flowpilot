# Discharge and nurse handover

Goal: One discharge order starts parallel steps; SBAR handover with red flags for the next shift.

Users: Doctors, nurses: `/discharge`, `/nurse`.

Inputs: Encounter, checklist, vitals (NEWS2), medicines, labs, notes, risk scores.

Outputs: Event chain (pharmacy, billing, transport, summary draft); SBAR per patient (<80 words) with flags.

Must:
- Agents create tasks after a human signs the order; they never move a patient (S5).
- Handover LLM rewrite only if numbers match the data and no diagnosis wording (S1, S6).
- Incoming nurse must be a different person and open every red-flag patient.

Approval: `discharge.order`, `discharge.summary_sign`, `discharge.pharmacy|billing|transport|depart`, `handover.confirm`, `handover.acknowledge`

Acceptance tests:
- [eval] handover/deteriorating_patient_red_flag — deteriorating vitals ⇒ high red flag
- [eval] handover/overdue_dose — overdue medicine flagged
- [eval] handover/llm_polish_invented_number_rejected — invented number ⇒ template kept
- [test] backend/tests/test_ward.py::test_discharge_forecast_and_full_event_chain — event chain end to end
- [test] backend/tests/test_ward.py::test_handover_workflow — confirm and acknowledge rules
