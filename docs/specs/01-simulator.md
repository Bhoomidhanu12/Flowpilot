# Hospital simulator

Goal: A SimPy model of a 400-bed Indore hospital that writes the same events a hospital system would, under a baseline or FlowPilot policy.

Users: Developers, `/impact`, demo data.

Inputs: Seed, days, policy, optional dengue surge, arrival rates, absence rate.

Outputs: Patients, encounters, beds, shifts, tasks, events in the DB; metrics JSON (ED, OPD, IPD, capacity).

Must:
- Synthetic people only (local names, valid ages).
- Same seed ⇒ same arrivals for both policies (common random numbers).
- FlowPilot-policy plans in the sim are still recorded as human-approved.

Approval: —

Acceptance tests:
- [test] backend/tests/test_sim.py::test_synthetic_people_are_local_and_well_formed — synthetic, local data
- [test] backend/tests/test_sim.py::test_policies_share_arrivals_and_flowpilot_plans_are_human_approved — same demand, approvals recorded
- [test] backend/tests/test_sim.py::test_dengue_surge_raises_ed_load — surge scenario works
