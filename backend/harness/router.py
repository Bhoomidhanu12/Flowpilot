"""Model router: the only way FlowPilot code talks to an LLM.

Fallback chain (``LLM_CHAIN``, default ``gemini,groq,ollama``) → recorded
replay → ``LLMUnavailable`` (callers then use their deterministic template).

* ``LLM_MODE=live``   try each configured provider in order; every success is
  saved to the replay cache, so the demo backup builds itself.
* ``LLM_MODE=replay`` never call a provider (CI, rehearsed demo).
* ``LLM_MODE=off``    no LLM at all; agents use rules/templates.

The replay key is provider-independent (messages + tools + temperature), so a
reply recorded from Gemini is replayed when Gemini is down. Each attempt is
recorded on the active trace (provider, model, latency, error).
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from pathlib import Path
from typing import Any, Protocol

from backend.harness.trace import record
from backend.services.config import Settings, get_settings
from backend.services.llm import LLMClient, LLMResponse, ToolCall

log = logging.getLogger(__name__)
KEYED = {"gemini", "groq"}


class LLMUnavailable(RuntimeError):
    """No provider answered and nothing was recorded for this request."""


class Completer(Protocol):
    async def complete(self, messages: list[dict[str, Any]], *, tools: list[dict[str, Any]] | None = None,
                       temperature: float | None = None) -> LLMResponse: ...


def provider_settings(settings: Settings) -> list[tuple[str, Settings]]:
    """The configured chain, one Settings copy per usable provider (missing keys are skipped)."""
    names = [n.strip() for n in (settings.llm_chain or settings.llm_provider).split(",") if n.strip()]
    legacy_key = settings.llm_api_key.get_secret_value()
    out: list[tuple[str, Settings]] = []
    for name in dict.fromkeys(names):
        if name == "gemini":
            key = settings.gemini_api_key.get_secret_value() or (legacy_key if settings.llm_provider == "gemini" else "")
            model = settings.gemini_model if settings.gemini_api_key.get_secret_value() or settings.llm_provider != "gemini" \
                else settings.llm_model
            base = settings.llm_base_url
            # GEMINI_MODEL may list several models: each has its own free daily quota, tried in order.
            models = [m.strip() for m in model.split(",") if m.strip()]
            if key and len(models) > 1:
                for m in models:
                    out.append((f"gemini:{m}", settings.model_copy(update={
                        "llm_provider": "gemini", "llm_model": m, "llm_api_key": type(settings.llm_api_key)(key),
                        "llm_base_url": base})))
                continue
        elif name == "groq":
            key = settings.groq_api_key.get_secret_value() or (legacy_key if settings.llm_provider == "groq" else "")
            model = settings.groq_model if settings.groq_api_key.get_secret_value() or settings.llm_provider != "groq" \
                else settings.llm_model
            base = "https://api.groq.com/openai/v1"
        elif name == "ollama":
            model = settings.ollama_model or (settings.llm_model if settings.llm_provider == "ollama" else "")
            if not model:
                continue
            key, base = "ollama", settings.ollama_base_url
        else:
            log.warning("unknown provider %r in LLM_CHAIN", name)
            continue
        if name in KEYED and not key:
            continue
        out.append((name, settings.model_copy(update={
            "llm_provider": name, "llm_model": model, "llm_api_key": type(settings.llm_api_key)(key),
            "llm_base_url": base})))
    return out


class ModelRouter:
    """Drop-in for the old ``RecordingLLM``: ``enabled``, ``complete()``, ``last_source``."""

    def __init__(self, client: Completer | None = None, settings: Settings | None = None,
                 providers: list[tuple[str, Completer]] | None = None) -> None:
        self.settings = settings or get_settings()
        timeout = self.settings.llm_timeout_seconds
        if providers is not None:
            self.providers = providers
        elif client is not None:  # tests inject one fake client
            self.providers = [(self.settings.llm_provider, client)]
        else:
            self.providers = [(n, LLMClient(s, timeout_seconds=timeout)) for n, s in provider_settings(self.settings)]
        self.dir = Path(self.settings.llm_recordings_dir)
        self.last_source = "none"  # live | recording | none
        self.last_provider: str | None = None

    @property
    def enabled(self) -> bool:
        return self.settings.llm_mode != "off"

    @staticmethod
    def cache_key(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None,
                  temperature: float | None) -> str:
        body = json.dumps({"messages": messages, "tools": tools, "temperature": temperature},
                          sort_keys=True, ensure_ascii=False, default=str)
        return hashlib.sha256(body.encode()).hexdigest()[:32]

    async def complete(self, messages: list[dict[str, Any]], *, tools: list[dict[str, Any]] | None = None,
                       temperature: float | None = None) -> LLMResponse:
        if not self.enabled:
            record("llm_call", provider="none", ok=False, error="LLM_MODE=off")
            raise LLMUnavailable("LLM_MODE=off")
        path = self.dir / f"{self.cache_key(messages, tools, temperature)}.json"
        errors: list[str] = []
        if self.settings.llm_mode == "live":
            for name, client in self.providers:
                response = None
                for attempt in range(2):  # one retry for a timeout or "busy" answer, then the next provider
                    t0 = time.perf_counter()
                    try:
                        response = await client.complete(messages, tools=tools, temperature=temperature)
                        break
                    except Exception as exc:  # rate limit, timeout, connection, bad key …
                        record("llm_call", provider=name, ok=False, attempt=attempt, error=f"{type(exc).__name__}: {exc}",
                               latency_ms=round((time.perf_counter() - t0) * 1000, 1))
                        if attempt == 1 or not _transient(exc):
                            errors.append(f"{name}: {type(exc).__name__}")
                            break
                if response is None:
                    continue
                record("llm_call", provider=name, model=response.model, ok=True, source="live",
                       latency_ms=round((time.perf_counter() - t0) * 1000, 1), tool_calls=len(response.tool_calls))
                self._save(path, response)
                self.last_source, self.last_provider = "live", name
                self._set_model(response.model)
                return response
        if path.exists():
            response = self._load(path)
            record("llm_call", provider="replay", model=response.model, ok=True, source="recording")
            self.last_source, self.last_provider = "recording", "replay"
            self._set_model(f"{response.model} (replay)")
            return response
        reason = "; ".join(errors) or ("LLM_MODE=replay" if self.settings.llm_mode == "replay" else "no provider configured")
        record("llm_call", provider="replay", ok=False, error=f"no recording ({reason})")
        raise LLMUnavailable(f"No LLM answered and no recording for this request ({reason})")

    @staticmethod
    def _set_model(model: str) -> None:
        from backend.harness.trace import current

        t = current()
        if t is not None:
            t.model = model

    def _save(self, path: Path, response: LLMResponse) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({
                "text": response.text, "model": response.model, "provider": response.provider,
                "tool_calls": [{"id": c.id, "name": c.name, "arguments": c.arguments, "metadata": c.metadata}
                               for c in response.tool_calls],
            }, ensure_ascii=False, indent=1))
        except OSError as exc:
            log.warning("could not record LLM response: %s", exc)

    @staticmethod
    def _load(path: Path) -> LLMResponse:
        data = json.loads(path.read_text())
        return LLMResponse(text=data["text"], model=data["model"], provider=data["provider"],
                           tool_calls=[ToolCall(**c) for c in data["tool_calls"]])


def _transient(exc: Exception) -> bool:
    """Worth one retry: timeouts, dropped connections, 429 (rate limit) and 5xx (provider busy)."""
    import httpx

    if isinstance(exc, (httpx.TimeoutException, httpx.TransportError)):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code == 429 or exc.response.status_code >= 500
    return False


def call_llm() -> ModelRouter:
    """Factory used by agents (kept as a function so tests can monkeypatch it)."""
    return ModelRouter()
