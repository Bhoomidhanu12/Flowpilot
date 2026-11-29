# FlowPilot – rules for AI coding agents

Read this file first. It applies to every AI coding tool (Claude Code, Cursor,
Copilot, Codex …) and to humans. `backend/tests/test_architecture.py` enforces
the hard rules below, so breaking one fails `make check`.

## Project
AI operations copilot for government hospitals in Indore, Madhya Pradesh.
Prototype, zero budget, **synthetic data only**. Before any task read
[docs/product.md](docs/product.md), [docs/architecture.md](docs/architecture.md)
and [docs/safety.md](docs/safety.md), then the spec for the module in
[docs/specs/](docs/specs/).

## Stack (do not change without asking)
- Backend: Python 3.11, FastAPI, SQLAlchemy 2, SQLite (dev) / Postgres (deploy), SimPy, OR-Tools, Pydantic 2.
- Frontend: Next.js 14 (app router) + TypeScript + Tailwind. No component library; small local components.
  `teal` is a custom single colour (not a scale): use `bg-teal`, `text-teal`, or emerald-* shades.
  TypeScript target is ES5: no spreading a `Set`, no `for…of` over typed arrays (use `Array.from`).
- LLM: only through `backend/harness/router.py` (Gemini → Groq → Ollama → recorded replay → templates).

## Hard rules
1. **Never call an LLM SDK or HTTP API directly.** Use `call_llm()` / `ModelRouter` from
   `backend/harness/router.py`. Only `backend/services/llm.py` (the provider client) and the router may
   touch provider APIs. No `openai`, `google.generativeai`, `groq`, `anthropic` SDK imports.
2. **Every agent run is traced.** Wrap the agent's entry point in `trace()` / `trace_sync()` from
   `backend/harness/trace.py`. Never log raw patient text; traces are PII-masked by the harness.
3. **State changes go through the approval gate.** Agents only *propose*. A service that applies a
   human decision calls `authorize(action, user)` from `backend/harness/approval.py`; every action
   string must exist in `POLICIES`. Agent tools are read or propose only (`ToolRegistry` refuses
   `mutates=True`).
4. **The LLM explains or structures; it never computes.** Numbers come from SQL, the simulator,
   OR-Tools or rules. Validate LLM output with `complete_json(…, Schema)` and check numbers with
   `check_numbers()`; on any failure fall back to the deterministic template, in English and Hindi.
5. **AI never diagnoses, prescribes or sets triage.** Patient-facing text passes `check_patient_output()`;
   patient input passes `detect_emergency()` first. See [docs/safety.md](docs/safety.md).
6. **No real patient data, no paid services, no secrets in code.** Config comes from `.env`
   (see `.env.example`). Datetimes are stored in UTC.
7. **New tables only.** `create_all` cannot alter existing tables; adding a column to an existing table
   needs a migration plan agreed with a human first.

## Workflow for every task
1. Read the module spec in `docs/specs/`. If there is none, write one (template: `docs/specs/README.md`).
2. Write a short plan, then implement one module at a time.
3. Add or update tests in `backend/tests/` **and** eval cases in `evals/cases/<agent>/`
   (normal, edge, safety, adversarial). Spec acceptance tests must point at real tests/evals.
4. Run `make check`. It must pass. Never weaken a test or eval to make it pass: fix the code, or
   explain to a human why the expectation was wrong.
5. Summarise what changed, how to run it, and anything you could not verify.

## Commands
```bash
make app           # run FlowPilot as an app (production build, LAN access, opens the browser)
make setup         # venv + backend deps + dev tools + frontend deps
make dev           # backend :8000 + frontend :3000
make check         # lint + types (ratchet) + tests + evals + docs drift + frontend types/lint
make test          # pytest only
make evals         # agent behaviour evals → evals/results/latest.json (shown on /harness)
make sim           # 7-day simulator run, both policies
make seed          # demo accounts + simulated hospital + evaluation
make data-model    # regenerate docs/data-model.md after changing models
make mypy-baseline # after fixing type errors, lower the ratchet
```

## Where things are
| Need | Look in |
| --- | --- |
| Agent logic (pure, testable) | `backend/agents/` |
| Harness (router, tools, loop, guardrails, approval, trace) | `backend/harness/` |
| Business services (DB, audit, approvals) | `backend/services/` |
| HTTP routes | `backend/api/routes/` |
| Prompts (verbatim, reviewed) | `backend/agents/prompts.py` |
| Agent evals | `evals/cases/`, runner `evals/run.py` |
| Pages | `frontend/app/<page>/page.tsx` |
