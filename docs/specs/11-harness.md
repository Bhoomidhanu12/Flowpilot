# Agent harness

Goal: Run every agent inside one controlled framework: router, typed tools, loop limits, validation, guardrails, approvals, traces.

Users: All agents; `/harness` for people.

Inputs: Each agent's own context builder decides what the model sees (counts, not names, where possible).

Outputs: Traces per run; eval results; approval policy.

Must:
- Only the router reaches a model (AGENTS.md rule 1).
- Tools are read/propose only.
- Step limit (6) and timeout (45 s).
- Invalid JSON is retried once, then the deterministic template is used.
- Traces are PII-masked.

Approval: Defines all approval actions (`backend/harness/approval.py`)

Acceptance tests:
- [test] backend/tests/test_harness.py::test_router_falls_back_in_order_then_replays — Gemini → Groq → … → replay
- [test] backend/tests/test_harness.py::test_tool_registry_validates_and_refuses_mutating_tools — typed, propose-only tools
- [test] backend/tests/test_harness.py::test_agent_loop_stops_at_step_limit — step limit
- [test] backend/tests/test_harness.py::test_traces_are_stored_masked_and_nested — PII-masked traces
- [test] backend/tests/test_architecture.py::test_only_the_router_reaches_a_model — rule 1 enforced
- [eval] copilot/llm_step_limit — a looping model is stopped
- [eval] guardrails/pii_phone — phone numbers masked
