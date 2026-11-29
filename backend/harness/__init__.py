"""The FlowPilot agent harness: everything around the LLM that makes it safe, reliable and measurable.

    router.py      model router: Gemini → Groq → Ollama → recorded replay → templates
    tools.py       typed tool registry (read / propose only)
    run.py         agent loop with step and time limits; JSON output validation with one retry
    guardrails.py  emergencies, prompt injection, medical-advice requests, diagnosis wording,
                   numbers-match-facts, PII masking
    approval.py    who may approve which state change; automations that follow a human action
    trace.py       one trace per agent run: steps, model, latency, outcome (PII-masked)

Rules for contributors are in AGENTS.md and docs/safety.md.
"""
