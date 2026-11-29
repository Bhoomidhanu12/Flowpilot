# Evaluation and demo

Goal: Show before/after impact with the simulator and run a 3-minute scripted demo on the real services.

Users: Everyone: `/impact`; MS: `/demo`.

Inputs: Two 7-day simulations with the same seed; signed scribe sessions.

Outputs: Comparison table and charts; eight demo scenes.

Must:
- Same seed for both policies.
- Documentation time is measured, never assumed; scripted sign-offs excluded.
- Demo approval is a real, audited approval by the MS who pressed Play.

Approval: Demo scene 4 uses `plan.approve_*` as the signed-in MS

Acceptance tests:
- [test] backend/tests/test_operations.py::test_evaluation_uses_common_random_numbers — same demand, nothing invented
- [test] backend/tests/test_operations.py::test_impact_and_demo_scenes — every scene runs and is audited
