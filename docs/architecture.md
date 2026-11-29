# Architecture

```
 Sources                    Backend (FastAPI)                                         Frontend (Next.js)
 ───────                    ─────────────────                                         ──────────────────
 SimPy simulator ─events─▶  Event bus (in-process) ──▶ event-chain agents             pages per role
 WhatsApp / web chat ─────▶ Registration agent                                        EN / हिंदी
 Microphone ─▶ Whisper ───▶ Scribe agent          ┌──────── AGENT HARNESS ────────┐
                            Copilot / planner      │ context builder (per agent)   │
                            Handover, staffing,    │ model router  (router.py)     │
                            reporting agents  ───▶ │ tool registry (tools.py)      │
                                                   │ agent loop    (run.py)        │
                                                   │ output validation (run.py)    │
                                                   │ guardrails    (guardrails.py) │
                                                   │ approval gate (approval.py)   │
                                                   │ tracer        (trace.py)      │
                                                   └───────────────┬───────────────┘
                            Services (DB writes, audit log) ◀──────┘
                            SQLite / Postgres (SQLAlchemy 2)  ──WebSocket / REST──▶  UI
                            Evals (evals/) + simulator (/impact) measure it all
```

## Layers
| Layer | Folder | Rule |
| --- | --- | --- |
| Routes | `backend/api/routes/` | Auth + role check, parse input, call a service. No business logic. |
| Services | `backend/services/` | DB reads/writes, audit log, `authorize()` before applying a human decision. |
| Agents | `backend/agents/` | Pure decision logic: rules, optimiser, prompts. Return proposals; never commit. |
| Harness | `backend/harness/` | Everything around the LLM (see below). The only place that reaches a model. |
| Simulator | `backend/sim/` | SimPy hospital; writes the same events a hospital system would. |

## The harness, per agent
| Agent | Context it gets | Model use | Tools | Output check | Approval |
| --- | --- | --- | --- | --- | --- |
| copilot | question + tool results (counts, no names) | tool loop, ≤6 steps, 45 s | `get_beds/queue/staff/forecast`, `propose_plan` (propose) | numbers ⊆ tool results; no diagnosis wording | plan approval |
| planning_agent | snapshot: waiting patients, slots, wards, staff | none (OR-Tools CP-SAT) | — | hard constraints in the model | `plan.approve_*` |
| plan_explainer | plan facts JSON | JSON explanation | — | schema + numbers ⊆ plan facts | — |
| scribe_agent | transcript | JSON note | — | schema, evidence quotes, medicine/dose grounding, `[unclear]` | `scribe.sign` |
| registration_agent | chat state + message | none (rules) | — | emergency/advice/injection input guards; no-diagnosis output guard | `opd.override_department` |
| handover_agent | vitals, meds, labs, notes | optional JSON rewrite | — | <80 words, numbers ⊆ data, no diagnosis wording | `handover.confirm/acknowledge` |
| reporting_agent | day's metrics | JSON bullets EN+HI | — | schema 5–7 bullets, numbers ⊆ metrics | `report.review/submit` |
| incident_agent | staff text | JSON structure | — | schema (category/severity enums), numbers ⊆ text | — |
| staffing_agent | ward loads, candidates | none (rules) | — | cap, rest, skill, donor ratio | `staffing.approve_replacement` |

## Model router fallback
`LLM_MODE=live`: each provider in `LLM_CHAIN` (default `gemini,groq,ollama`; keyless ones skipped) →
recorded reply for the same request (provider-independent key) → `LLMUnavailable` → the agent's
deterministic template. `replay` never calls a provider (CI, rehearsed demo); `off` disables LLMs.
Every successful live call is recorded, so the demo backup builds itself.

## Events
Agents subscribe to events (`ipd.discharge_ordered`, `bed.available`, …) and emit new ones with a shared
`correlation_id` (chain). The bus is in-process (single worker); swap in Redis Streams to scale out.

## Traces
One `agent_traces` row per agent run: agent, user, status (`ok | fallback | blocked | needs_approval |
error`), source (`llm | llm_recording | rules | optimiser`), model, latency, counts, PII-masked input/output
summaries and the step list (LLM attempts per provider, tool calls, guard events, approvals). Nested agent
runs link by `parent_trace_id`. Viewer: `/harness`.
