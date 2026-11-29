# Planning agent and copilot

Goal: When ED demand exceeds beds, propose 2–3 plans; a manager approves.

Users: Bed manager and MS: `/command` (copilot docked right).

Inputs: ED queue with nurse-assigned triage, beds free/freeing, staff on shift, forecast; what-if numbers from the question.

Outputs: Plan JSON {id, options[{levers, assignments, unassigned, scores}], recommended_option, explanation EN/HI}.

Must:
- The optimiser (OR-Tools) computes every number; the LLM only explains (S6).
- Sex, age and isolation rules are hard constraints (S10).
- Priority: higher acuity first; waiting-time ageing never crosses a triage band (S9).
- Approval required before anything changes (S5).

Approval: `plan.approve_bed_option` (bed manager/MS/admin), `plan.approve_staff_option` (MS/admin), `plan.edit`, `plan.reject`

Acceptance tests:
- [eval] planning/ed_crisis_30_5_core — 30 waiting, 5 free beds: ≤5 free beds used, priority first, explanation numbers = optimiser numbers
- [eval] planning/crisis_sex_and_isolation_safety — no male patient in a female ward, isolation respected
- [eval] plan_explainer/invented_numbers_rejected — LLM numbers not in the plan ⇒ template
- [eval] copilot/crisis_question_rules — the copilot proposes a plan from the question
- [eval] copilot/llm_unknown_tool_ignored — the model cannot approve anything
- [test] backend/tests/test_planning.py::test_approve_edit_reject_flow — human approve/edit/reject
- [test] backend/tests/test_harness.py::test_evals_catch_a_priority_inversion — the priority check has teeth
