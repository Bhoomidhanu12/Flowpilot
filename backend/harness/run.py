"""Agent loop and output validation.

``run_tool_loop``  think → call a typed tool → observe, at most N steps and
                   T seconds; stops cleanly with a reason the caller can show.
``complete_json``  ask for JSON, validate against a Pydantic schema, and
                   retry once with the validation error; then give up so the
                   caller uses its deterministic template.

Business-rule checks (numbers match the optimiser, evidence exists, no
diagnosis wording) stay with each agent, because they need its facts; they
use ``backend.harness.guardrails``.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field
from typing import Any, TypeVar, overload

from pydantic import BaseModel, ValidationError

from backend.harness.router import Completer, LLMUnavailable
from backend.harness.tools import ToolRegistry
from backend.harness.trace import record
from backend.services.config import get_settings

T = TypeVar("T", bound=BaseModel)


@dataclass
class LoopResult:
    text: str
    results: dict[str, dict[str, Any]] = field(default_factory=dict)
    calls: list[dict[str, Any]] = field(default_factory=list)
    finished: bool = True
    stop_reason: str = "answered"  # answered | step_limit | timeout
    recorded: bool = False


async def run_tool_loop(llm: Completer, messages: list[dict[str, Any]], registry: ToolRegistry, *,
                        max_steps: int | None = None, timeout_seconds: float | None = None,
                        temperature: float | None = None) -> LoopResult:
    settings = get_settings()
    steps = max_steps or settings.harness_max_steps
    out = LoopResult(text="", finished=False)

    async def loop() -> None:
        for step in range(steps):
            response = await llm.complete(messages, tools=registry.schemas(), temperature=temperature)
            if getattr(llm, "last_source", "live") == "recording":
                out.recorded = True
            record("agent_step", step=step, tool_calls=[c.name for c in response.tool_calls])
            if not response.tool_calls:
                out.text, out.finished = response.text.strip(), True
                return
            messages.append({"role": "assistant", "content": response.text or "", "tool_calls": [
                {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": json.dumps(c.arguments)},
                 **({"metadata": c.metadata} if c.metadata else {})}
                for c in response.tool_calls]})
            for c in response.tool_calls:
                result = await registry.call(c.name, c.arguments)
                out.results[c.name] = result
                out.calls.append({"name": c.name, "arguments": c.arguments})
                messages.append({"role": "tool", "tool_call_id": c.id, "name": c.name,
                                 "content": json.dumps(result, ensure_ascii=False, default=str)})
        out.stop_reason = "step_limit"

    try:
        await asyncio.wait_for(loop(), timeout=timeout_seconds or settings.harness_agent_timeout_seconds)
    except TimeoutError:
        out.stop_reason, out.finished = "timeout", False
    if not out.finished:
        record("guard", guard="agent_loop_limit", action="fallback", labels=[out.stop_reason])
    return out


def parse_json_object(text: str) -> Any:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise ValueError("no JSON object in the reply")
    return json.loads(m.group(0))


@overload
async def complete_json(llm: Completer, messages: list[dict[str, Any]], schema: type[T], *,
                        temperature: float | None = 0, retries: int = 1) -> tuple[T, str]: ...
@overload
async def complete_json(llm: Completer, messages: list[dict[str, Any]], schema: None = None, *,
                        temperature: float | None = 0, retries: int = 1) -> tuple[dict[str, Any], str]: ...
async def complete_json(llm: Completer, messages: list[dict[str, Any]], schema: type[T] | None = None, *,
                        temperature: float | None = 0, retries: int = 1) -> tuple[T | dict[str, Any], str]:
    """Return (parsed output, raw text). Raises ``LLMUnavailable`` or ``ValueError`` (caller falls back)."""
    msgs = list(messages)
    last_error = ""
    for attempt in range(retries + 1):
        response = await llm.complete(msgs, temperature=temperature)
        try:
            data = parse_json_object(response.text)
            if not isinstance(data, dict):
                raise ValueError("reply JSON is not an object")
            parsed: T | dict[str, Any] = schema.model_validate(data) if schema is not None else data
            record("output_validation", ok=True, attempt=attempt, schema=schema.__name__ if schema else "object")
            return parsed, response.text
        except (ValueError, ValidationError) as exc:
            last_error = str(exc)[:400]
            record("output_validation", ok=False, attempt=attempt, error=last_error)
            msgs = msgs + [{"role": "assistant", "content": response.text or ""},
                           {"role": "user", "content": f"Your reply was not valid: {last_error}. "
                                                        "Reply again with only the corrected JSON object."}]
    raise ValueError(f"invalid JSON after {retries + 1} attempts: {last_error}")


__all__ = ["LLMUnavailable", "LoopResult", "complete_json", "parse_json_object", "run_tool_loop"]
