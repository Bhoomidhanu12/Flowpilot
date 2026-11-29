"""Provider-agnostic asynchronous LLM client with normalized tool calls."""

import json
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

import httpx

from backend.services.config import Settings, get_settings


@dataclass(frozen=True)
class ToolCall:
    """A model-requested tool invocation; execution is handled elsewhere."""

    id: str
    name: str
    arguments: dict[str, Any]
    # Provider data that must travel back with the call, e.g. Gemini 3 "thoughtSignature".
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class LLMResponse:
    """Normalized response returned by any configured provider."""

    text: str
    tool_calls: list[ToolCall]
    model: str
    provider: str


class LLMClient:
    """Call Gemini, Groq, or Ollama using one asynchronous interface."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        timeout_seconds: float = 60.0,
    ) -> None:
        self.settings = settings or get_settings()
        self.timeout_seconds = timeout_seconds

    async def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        temperature: float | None = None,
    ) -> LLMResponse:
        """Generate a response and return any requested tool calls unexecuted."""
        if not messages:
            raise ValueError("At least one message is required")
        if self.settings.llm_provider == "gemini":
            return await self._complete_gemini(messages, tools, temperature)
        return await self._complete_openai_compatible(messages, tools, temperature)

    async def _complete_openai_compatible(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        temperature: float | None,
    ) -> LLMResponse:
        settings = self.settings
        if settings.llm_provider == "groq":
            base_url = settings.llm_base_url
            if base_url == "http://localhost:11434/v1":
                base_url = "https://api.groq.com/openai/v1"
            api_key = settings.llm_api_key.get_secret_value()
            if not api_key:
                raise ValueError("LLM_API_KEY is required for the Groq provider")
        else:
            base_url = settings.llm_base_url
            api_key = settings.llm_api_key.get_secret_value() or "ollama"

        payload: dict[str, Any] = {
            "model": settings.llm_model,
            "messages": _openai_messages(messages),
            "temperature": (
                settings.llm_temperature if temperature is None else temperature
            ),
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            response = await client.post(
                f"{base_url.rstrip('/')}/chat/completions",
                headers={"Authorization": f"Bearer {api_key}"},
                json=payload,
            )
            response.raise_for_status()
            data = response.json()

        message = data["choices"][0]["message"]
        calls = [
            ToolCall(
                id=call.get("id", f"call_{index}"),
                name=call["function"]["name"],
                arguments=_parse_arguments(call["function"].get("arguments")),
            )
            for index, call in enumerate(message.get("tool_calls", []))
        ]
        return LLMResponse(
            text=message.get("content") or "",
            tool_calls=calls,
            model=data.get("model", settings.llm_model),
            provider=settings.llm_provider,
        )

    async def _complete_gemini(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        temperature: float | None,
    ) -> LLMResponse:
        settings = self.settings
        api_key = settings.llm_api_key.get_secret_value()
        if not api_key:
            raise ValueError("LLM_API_KEY is required for the Gemini provider")

        system_parts: list[str] = []
        contents: list[dict[str, Any]] = []
        for message in messages:
            role = message.get("role", "user")
            content = message.get("content") or ""
            if role == "system":
                system_parts.append(content)
            elif role == "tool":
                # OpenAI-style tool result -> Gemini functionResponse.
                try:
                    result: Any = json.loads(content)
                except (TypeError, ValueError):
                    result = content
                contents.append({"role": "user", "parts": [{"functionResponse": {
                    "name": message.get("name", "tool"),
                    "response": result if isinstance(result, dict) else {"content": result},
                }}]})
            elif role == "assistant" and message.get("tool_calls"):
                parts: list[dict[str, Any]] = [{"text": content}] if content else []
                for call in message["tool_calls"]:
                    fn = call.get("function", call)
                    part: dict[str, Any] = {"functionCall": {
                        "name": fn["name"], "args": _parse_arguments(fn.get("arguments")),
                    }}
                    # Gemini 3 rejects a tool result whose call lost its signature (HTTP 400). Calls without one
                    # (e.g. replayed from an older recording) get Google's documented placeholder.
                    part["thoughtSignature"] = ((call.get("metadata") or {}).get("thought_signature")
                                                or "skip_thought_signature_validator")
                    parts.append(part)
                contents.append({"role": "model", "parts": parts})
            else:
                contents.append(
                    {
                        "role": "model" if role == "assistant" else "user",
                        "parts": [{"text": content}],
                    }
                )

        generation_config: dict[str, Any] = {
            "temperature": (
                settings.llm_temperature if temperature is None else temperature
            )
        }
        request_body: dict[str, Any] = {
            "contents": contents,
            "generationConfig": generation_config,
        }
        if system_parts:
            # Gemini takes the system prompt as a top-level Content object,
            # not as a generationConfig field (that returns HTTP 400).
            request_body["systemInstruction"] = {
                "parts": [{"text": "\n".join(system_parts)}]
            }
        if tools:
            request_body["tools"] = [
                {"function_declarations": [self._gemini_function(tool) for tool in tools]}
            ]

        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{quote(settings.llm_model, safe='')}:generateContent"
        )
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            response = await client.post(
                url,
                headers={"x-goog-api-key": api_key},
                json=request_body,
            )
            response.raise_for_status()
            data = response.json()

        parts = data["candidates"][0]["content"].get("parts", [])
        text = "\n".join(part["text"] for part in parts if "text" in part)
        calls = [
            ToolCall(
                id=f"call_{index}",
                name=part["functionCall"]["name"],
                arguments=part["functionCall"].get("args", {}),
                metadata={"thought_signature": part["thoughtSignature"]} if part.get("thoughtSignature") else {},
            )
            for index, part in enumerate(parts)
            if "functionCall" in part
        ]
        return LLMResponse(
            text=text,
            tool_calls=calls,
            model=settings.llm_model,
            provider="gemini",
        )

    @staticmethod
    def _gemini_function(tool: dict[str, Any]) -> dict[str, Any]:
        """Convert an OpenAI-style tool declaration to Gemini's REST shape."""
        function = tool.get("function", tool)
        declaration = {
            "name": function["name"],
            "description": function.get("description", ""),
        }
        if "parameters" in function:
            declaration["parameters"] = function["parameters"]
        return declaration


def _openai_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """OpenAI-compatible APIs reject unknown keys: drop provider metadata from tool calls."""
    out = []
    for m in messages:
        if m.get("tool_calls"):
            m = {**m, "tool_calls": [{k: v for k, v in c.items() if k != "metadata"} for c in m["tool_calls"]]}
        out.append(m)
    return out


def _parse_arguments(raw: Any) -> dict[str, Any]:
    """Tool-call arguments arrive as a JSON string (OpenAI) or an object (Gemini/Ollama)."""
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}
