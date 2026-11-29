# Product: FlowPilot

**What:** an operations copilot for a large government hospital in Indore (MY-style district hospital,
~400 beds, thousands of OPD visits a day) and the district around it.

**Promise:** less waiting caused by coordination (not clinical) delays, less paperwork, a district view,
with authorised people in control of every decision.

## Users and what they get
| User | Page | Job to be done |
| --- | --- | --- |
| Patient / attendant | `/opd`, WhatsApp | Register in Hindi or English, get a token and wait updates; red flags → Emergency / 108 |
| Front desk | `/front-desk`, `/front-desk/tv` | See queues, override department, call next |
| Doctor | `/doctor`, `/discharge` | Consent → record → AI draft note → edit → sign; order discharge once |
| Nurse | `/nurse`, `/discharge`, `/beds` | SBAR handover with red flags; discharge steps; bed status |
| Bed manager | `/beds`, `/command` | Bed board, 2/4/8 h forecast, approve bed plans |
| Medical superintendent (MS) | `/command`, `/staffing`, `/reports`, `/demo` | KPIs, alerts, copilot plans, staffing approvals, report review |
| CMHO (district) | `/district` | Capacity map, mock 108 routing, disease surge alerts |
| Everyone | `/impact`, `/harness` | Simulated before/after results; eval pass rates, policies, traces |

## Modules (build steps)
0 foundation · 1 simulator · 2 beds & forecast · 3 planning & copilot · 4 AI scribe · 5 Smart OPD ·
6 discharge & handover · 7 staffing · 8 auto-reports · 9 command & district · 10 evaluation & demo ·
11 agent harness. One spec per module in [specs/](specs/).

## Non-goals
- No diagnosis, prescribing or triage by AI (see [safety.md](safety.md)).
- No real patient data, no real HIS, IHIP or 108 integration in the prototype (mocks only).
- No paid services: free LLM tiers or local Ollama, with record/replay and templates as the backstop.

## Success measures
Simulated (same seed, `/impact`): ED-to-bed wait (mean, p90, high priority), discharge order to bed ready,
OPD wait, occupancy, discharges before noon. Measured: documentation Start→Sign time. Harness: eval pass
rate by agent and category (`/harness`).
