"""Small asynchronous in-process event bus for a single-worker MVP."""

import asyncio
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

EventHandler = Callable[["DomainEvent"], Awaitable[None]]


@dataclass(frozen=True)
class DomainEvent:
    """An event delivered to in-process agent subscribers."""

    event_type: str
    payload: dict[str, Any]
    source: str
    correlation_id: str | None = None


class EventBus:
    """Publish events to registered handlers without blocking other handlers."""

    def __init__(self) -> None:
        self._handlers: dict[str, list[EventHandler]] = defaultdict(list)
        self._lock = asyncio.Lock()

    async def subscribe(self, event_type: str, handler: EventHandler) -> None:
        """Register a handler for one event type."""
        async with self._lock:
            if handler not in self._handlers[event_type]:
                self._handlers[event_type].append(handler)

    async def unsubscribe(self, event_type: str, handler: EventHandler) -> None:
        """Remove a handler (no error if it was not registered)."""
        async with self._lock:
            if handler in self._handlers.get(event_type, []):
                self._handlers[event_type].remove(handler)

    async def publish(self, event: DomainEvent) -> None:
        """Deliver an event to all exact-type and wildcard subscribers."""
        async with self._lock:
            handlers = (
                *self._handlers.get(event.event_type, []),
                *self._handlers.get("*", []),
            )
        if handlers:
            await asyncio.gather(*(handler(event) for handler in handlers))


event_bus = EventBus()
