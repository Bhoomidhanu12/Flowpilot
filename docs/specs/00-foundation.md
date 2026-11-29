# Foundation

Goal: App skeleton every module builds on: auth, roles, models, event bus, audit, LLM client.

Users: Developers; every page signs in with a bearer token.

Inputs: Environment config (`.env`), users with one of 7 roles.

Outputs: FastAPI app on :8000 (`/api/v1`), Next.js on :3000, SQLite tables created on start.

Must:
- Production refuses the development JWT secret.
- Roles are a closed list (DB check constraint).
- Every human decision and agent action can be audited (`audit_log`).

Approval: —

Acceptance tests:
- [test] backend/tests/test_foundation.py::test_required_roles_are_available — the 7 roles exist
- [test] backend/tests/test_foundation.py::test_production_settings_reject_development_jwt_secret — no dev secret in production
- [test] backend/tests/test_foundation.py::test_audit_record_captures_actor_and_decision — audit has actor and decision
- [test] backend/tests/test_foundation.py::test_event_bus_delivers_to_type_and_wildcard_subscribers — event bus delivery
