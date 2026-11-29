"""The agent harness: router fallback, tracing, typed tools, loop limits, JSON retry, approvals.

Also meta-tests: if a guardrail is sabotaged, the eval suite must notice.
"""

import asyncio
import json
from types import SimpleNamespace

import pytest
from pydantic import BaseModel, Field
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.harness import approval, guardrails, trace
from backend.harness.router import LLMUnavailable, ModelRouter, provider_settings
from backend.harness.run import complete_json, run_tool_loop
from backend.harness.tools import NoArgs, Tool, ToolRegistry
from backend.models import AgentTrace, Base
from backend.services.config import Settings
from backend.services.llm import LLMResponse, ToolCall


class Provider:
    def __init__(self, reply=None, error=None):
        self.reply, self.error, self.calls = reply, error, 0

    async def complete(self, messages, *, tools=None, temperature=None):
        self.calls += 1
        if self.error:
            raise self.error
        return LLMResponse(self.reply, [], "m-" + self.reply, "p")


def settings(tmp_path, **kw):
    return Settings(_env_file=None, llm_recordings_dir=str(tmp_path), llm_mode=kw.pop("llm_mode", "live"), **kw)


MSG = [{"role": "user", "content": "hi"}]


def test_router_falls_back_in_order_then_replays(tmp_path):
    rate_limited, ok = Provider(error=RuntimeError("429")), Provider("from groq")
    r = ModelRouter(settings=settings(tmp_path), providers=[("gemini", rate_limited), ("groq", ok)])
    assert asyncio.run(r.complete(MSG)).text == "from groq"
    assert r.last_provider == "groq" and rate_limited.calls == 1
    # every provider now fails: the reply recorded above is replayed, whichever provider made it
    down = ModelRouter(settings=settings(tmp_path), providers=[("gemini", Provider(error=TimeoutError())),
                                                               ("ollama", Provider(error=ConnectionError()))])
    assert asyncio.run(down.complete(MSG)).text == "from groq" and down.last_source == "recording"
    with pytest.raises(LLMUnavailable, match="no recording"):
        asyncio.run(down.complete([{"role": "user", "content": "never seen"}]))


def test_router_replay_mode_never_calls_a_provider_and_off_mode_is_off(tmp_path):
    p = Provider("live")
    replay = ModelRouter(settings=settings(tmp_path, llm_mode="replay"), providers=[("gemini", p)])
    with pytest.raises(LLMUnavailable):
        asyncio.run(replay.complete(MSG))
    assert p.calls == 0
    off = ModelRouter(settings=settings(tmp_path, llm_mode="off"), providers=[("gemini", p)])
    assert not off.enabled
    with pytest.raises(LLMUnavailable):
        asyncio.run(off.complete(MSG))


def test_provider_chain_skips_providers_without_keys(tmp_path):
    s = settings(tmp_path, llm_chain="gemini,groq,ollama", groq_api_key="k", llm_provider="groq", ollama_model="")
    assert [n for n, _ in provider_settings(s)] == ["groq"]
    s2 = settings(tmp_path, llm_chain="gemini,groq,ollama", gemini_api_key="g", ollama_model="llama3.2")
    names = provider_settings(s2)
    assert [n for n, _ in names] == ["gemini", "ollama"] and names[0][1].llm_model == s2.gemini_model


def test_traces_are_stored_masked_and_nested():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    trace.configure_sink(factory)
    try:
        async def run():
            async with trace.trace("outer_agent", input="call 9876543210 about ABHA 12-3456-7890-1234") as t:
                trace.record("tool_call", tool="get_beds", ok=True)
                async with trace.trace("inner_agent"):
                    guardrails.detect_emergency("seene mein dard")
                t.finish(output="done", source="rules")
        asyncio.run(run())
        trace.flush()
        with factory() as db:
            outer = db.scalar(select(AgentTrace).where(AgentTrace.agent == "outer_agent"))
            inner = db.scalar(select(AgentTrace).where(AgentTrace.agent == "inner_agent"))
        assert "9876543210" not in outer.input_summary and "******10" in outer.input_summary
        assert "[ABHA]" in outer.input_summary
        assert outer.tool_calls == 1 and inner.parent_trace_id == outer.trace_id and inner.guard_events == 1
        assert any(s["kind"] == "sub_agent" for s in outer.steps)
    finally:
        trace.configure_sink(None)


def test_trace_marks_errors_and_reraises():
    async def boom():
        async with trace.trace("crashy"):
            raise ValueError("bad")
    with pytest.raises(ValueError):
        asyncio.run(boom())
    assert trace.RECENT[0]["agent"] == "crashy" and trace.RECENT[0]["status"] == "error"


class Args(BaseModel):
    beds: int = Field(ge=0)


def test_tool_registry_validates_and_refuses_mutating_tools():
    async def free(beds: int) -> dict:
        return {"beds": beds}

    reg = ToolRegistry("t")
    reg.register(Tool("free", "free beds", Args, free))
    with pytest.raises(ValueError, match="approval"):
        reg.register(Tool("approve_plan", "x", NoArgs, free, mutates=True))
    assert asyncio.run(reg.call("free", {"beds": 3})) == {"beds": 3}
    assert "bad arguments" in asyncio.run(reg.call("free", {"beds": -1}))["error"]
    assert "unknown tool" in asyncio.run(reg.call("approve_plan", {}))["error"]
    schema = reg.schemas()[0]["function"]["parameters"]
    assert schema["properties"]["beds"]["type"] == "integer" and "title" not in schema


class Loopy:
    enabled, last_source = True, "live"

    async def complete(self, messages, *, tools=None, temperature=None):
        return LLMResponse("", [ToolCall("c", "free", {"beds": 1})], "m", "p")


def test_agent_loop_stops_at_step_limit():
    async def free(beds: int) -> dict:
        return {"beds": beds}

    reg = ToolRegistry("t")
    reg.register(Tool("free", "free beds", Args, free))
    out = asyncio.run(run_tool_loop(Loopy(), list(MSG), reg, max_steps=3))
    assert not out.finished and out.stop_reason == "step_limit" and len(out.calls) == 3


class Note(BaseModel):
    text: str = Field(min_length=1)


def test_complete_json_retries_once_with_the_error():
    class Fixes:
        enabled, last_source = True, "live"

        def __init__(self):
            self.seen = []

        async def complete(self, messages, *, tools=None, temperature=None):
            self.seen.append(messages)
            return LLMResponse('{"text": ""}' if len(self.seen) == 1 else '{"text": "ok"}', [], "m", "p")

    llm = Fixes()
    parsed, _ = asyncio.run(complete_json(llm, MSG, Note))
    assert parsed.text == "ok" and "not valid" in llm.seen[1][-1]["content"]


def test_approval_gate_denies_and_records():
    async def run():
        async with trace.trace("approval_test") as t:
            with pytest.raises(approval.ApprovalDenied):
                approval.authorize("plan.approve_staff_option", SimpleNamespace(id=1, role="bed_manager"))
            approval.authorize("plan.approve_bed_option", SimpleNamespace(id=1, role="bed_manager"))
            return [s for s in t.steps if s["kind"] == "approval"]
    steps = asyncio.run(run())
    assert [s["granted"] for s in steps] == [False, True]
    with pytest.raises(KeyError):
        approval.policy("plan.self_approve")


# --------------------------------------------------------------- meta-tests
def test_evals_catch_a_disabled_emergency_guard(monkeypatch):
    from evals import run as evals

    monkeypatch.setattr(guardrails, "RED_FLAGS", [])
    summary = asyncio.run(evals.run("registration", live=False))
    failed = {c["id"] for c in summary["cases"] if not c["passed"]}
    assert {"first_message_chest_pain_hinglish", "self_harm_gets_helpline"} <= failed


def test_evals_catch_a_priority_inversion():
    from backend.services.plans import planning_agent
    from evals import run as evals

    snap = evals._snapshot("ed_crisis_30_5")
    plan_set = planning_agent.plan(snap)
    rec = plan_set["options"][0]
    free = [a for a in rec["assignments"] if a["slot_kind"] == "free"]
    hi = min(free, key=lambda a: a["triage"])
    later = next(a for a in rec["assignments"] if a["slot_kind"] != "free" and a["triage"] and a["triage"] > hi["triage"]
                 and a["patient_key"] != hi["patient_key"])
    # Sabotage: the higher-priority patient loses the free bed to the lower-priority one.
    hi["patient_key"], later["patient_key"] = later["patient_key"], hi["patient_key"]
    hi["triage"], later["triage"] = later["triage"], hi["triage"]
    hi["expected_wait_minutes"], later["expected_wait_minutes"] = 20, 400
    rec["unassigned"] = []
    assert any("waits" in f for f in evals.plan_checks(snap, {**plan_set, "options": [rec]}, ["top_priority_first"]))


def test_eval_cases_are_well_formed():
    from evals import run as evals

    cases = evals.load_cases()
    ids = [(c["agent"], c["id"]) for c in cases]
    assert len(ids) == len(set(ids)), "duplicate eval ids"
    assert all(c.get("category", "normal") in evals.CATEGORIES for c in cases)
    assert set(c["agent"] for c in cases) == set(evals.RUNNERS)
    per_agent = {a: sum(1 for c in cases if c["agent"] == a) for a in evals.RUNNERS}
    assert min(per_agent.values()) >= 5, per_agent
    assert json.dumps(cases)  # serialisable


def test_gemini_thought_signature_round_trips_and_openai_payload_stays_clean(monkeypatch):
    """Gemini 3 returns 400 if a tool result is sent without the call's thoughtSignature."""
    import httpx

    from backend.services.llm import LLMClient

    sent = []

    class FakeResponse:
        def __init__(self, data):
            self._data = data

        def raise_for_status(self):
            return None

        def json(self):
            return self._data

    async def fake_post(self, url, headers=None, json=None):
        sent.append(json)
        if "generateContent" in url:
            if len(sent) == 1:
                return FakeResponse({"candidates": [{"content": {"parts": [
                    {"functionCall": {"name": "get_beds", "args": {}}, "thoughtSignature": "sig-123"}]}}]})
            return FakeResponse({"candidates": [{"content": {"parts": [{"text": "39 beds are free."}]}}]})
        return FakeResponse({"choices": [{"message": {"content": "ok"}}], "model": "m"})

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    gemini = LLMClient(Settings(_env_file=None, llm_provider="gemini", llm_model="gemini-x", llm_api_key="k"))
    from backend.harness.tools import Tool, ToolRegistry

    async def beds() -> dict:
        return {"free": 39}

    reg = ToolRegistry("t")
    reg.register(Tool("get_beds", "beds", NoArgs, beds))
    out = asyncio.run(run_tool_loop(gemini, [{"role": "user", "content": "beds?"}], reg))
    assert out.text == "39 beds are free."
    model_turn = sent[1]["contents"][1]
    assert model_turn["role"] == "model" and model_turn["parts"][0]["thoughtSignature"] == "sig-123"
    # the same history sent to an OpenAI-compatible provider carries no Gemini-only keys
    history = [{"role": "assistant", "content": "", "tool_calls": [
        {"id": "c", "type": "function", "function": {"name": "get_beds", "arguments": "{}"}, "metadata": {"thought_signature": "s"}}]}]
    groq = LLMClient(Settings(_env_file=None, llm_provider="groq", llm_model="m", llm_api_key="k"))
    asyncio.run(groq.complete(history))
    assert "metadata" not in json.dumps(sent[-1])


def test_router_retries_a_timeout_once_before_falling_back(tmp_path):
    import httpx

    class Flaky:
        def __init__(self):
            self.calls = 0

        async def complete(self, messages, *, tools=None, temperature=None):
            self.calls += 1
            if self.calls == 1:
                raise httpx.ReadTimeout("slow network")
            return LLMResponse("second try", [], "m", "p")

    flaky, bad_key = Flaky(), Provider(error=ValueError("bad key"))
    r = ModelRouter(settings=settings(tmp_path), providers=[("gemini", flaky)])
    assert asyncio.run(r.complete(MSG)).text == "second try" and flaky.calls == 2
    r2 = ModelRouter(settings=settings(tmp_path), providers=[("gemini", bad_key), ("groq", Provider("groq"))])
    assert asyncio.run(r2.complete([{"role": "user", "content": "x"}])).text == "groq" and bad_key.calls == 1  # no retry


def test_several_gemini_models_each_become_a_provider(tmp_path):
    s = settings(tmp_path, llm_chain="gemini,groq", gemini_api_key="g", gemini_model="gemini-lite, gemini-full")
    chain = provider_settings(s)
    assert [n for n, _ in chain] == ["gemini:gemini-lite", "gemini:gemini-full"]
    assert [c.llm_model for _, c in chain] == ["gemini-lite", "gemini-full"]


def test_number_guard_reads_thousands_separators():
    """Gemini writes 1,266 for 1266; the guard must not misread it as 1.266 (it rejected a correct summary)."""
    allowed = guardrails.allowed_numbers({"opd": 1266, "ed": 1424, "occupancy": 83.8, "tokens": 123456})
    assert guardrails.unknown_numbers("OPD 1,266 visits; ED 1,424; occupancy 83.8%; 1,23,456 tokens", allowed) == []
    assert guardrails.unknown_numbers("OPD 1,999 visits", allowed) == ["1,999"]  # invented numbers still caught
    assert guardrails.unknown_numbers("12, 3 and 5 beds", guardrails.allowed_numbers({"a": 12, "b": 3})) == []
