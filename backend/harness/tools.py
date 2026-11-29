"""Tool registry: the typed tools an agent may call, and nothing else.

Each tool declares a Pydantic argument model; the JSON schema sent to the LLM
is generated from it, and the arguments the LLM sends are validated against
it before the tool runs. Tools are read-only or *propose-only*: a registry
refuses to register a tool marked ``mutates=True``, so an LLM can never
approve, assign or submit anything by itself.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from backend.harness.trace import record

ToolFn = Callable[..., Awaitable[dict[str, Any]]]


class NoArgs(BaseModel):
    pass


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    args: type[BaseModel]
    fn: ToolFn
    effect: str = "read"  # read | propose
    mutates: bool = False

    def schema(self) -> dict[str, Any]:
        params = self.args.model_json_schema()
        params.pop("title", None)
        for prop in params.get("properties", {}).values():
            prop.pop("title", None)
            if "anyOf" in prop:  # Optional[int] → plain type; LLM APIs dislike anyOf with null
                types = [t for t in prop.pop("anyOf") if t.get("type") != "null"]
                if types:
                    prop.update(types[0])
            prop.pop("default", None)
        params.setdefault("properties", {})
        return {"type": "function", "function": {"name": self.name, "description": self.description,
                                                 "parameters": params}}


class ToolRegistry:
    def __init__(self, agent: str) -> None:
        self.agent = agent
        self.tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        if tool.mutates:
            raise ValueError(f"{tool.name}: agent tools may only read or propose; state changes need approval")
        self.tools[tool.name] = tool

    def schemas(self) -> list[dict[str, Any]]:
        return [t.schema() for t in self.tools.values()]

    def __contains__(self, name: str) -> bool:
        return name in self.tools

    async def call(self, name: str, args: dict[str, Any] | None) -> dict[str, Any]:
        tool = self.tools.get(name)
        if tool is None:
            record("tool_call", tool=name, ok=False, error="unknown tool")
            return {"error": f"unknown tool {name}; available: {', '.join(self.tools)}"}
        try:
            parsed = tool.args.model_validate({k: v for k, v in (args or {}).items() if v is not None})
        except ValidationError as exc:
            msg = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
            record("tool_call", tool=name, ok=False, error=f"bad arguments: {msg}")
            return {"error": f"bad arguments for {name}: {msg}"}
        t0 = time.perf_counter()
        result = await tool.fn(**parsed.model_dump(exclude_none=True))
        record("tool_call", tool=name, ok="error" not in result, effect=tool.effect, args=parsed.model_dump(exclude_none=True),
               latency_ms=round((time.perf_counter() - t0) * 1000, 1))
        return result
