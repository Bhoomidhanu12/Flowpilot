"""Push new domain events to WebSocket subscribers.

The simulator runs in its own process, so the in-process event bus cannot
reach the API. Instead this feed tails the persisted ``events`` table (one
indexed query per second) and fans events out per hospital scope (the
``correlation_id``: a simulation ``run_id`` or ``hospital-<id>``).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import defaultdict
from collections.abc import Callable
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.agents.bed_agent import as_utc
from backend.models import Event

log = logging.getLogger(__name__)

RELEVANT_PREFIXES = ("bed.", "ed.", "ipd.", "task.", "plan.", "sim.metrics_snapshot", "sim.run_")
QUEUE_SIZE = 64
MAX_EVENTS_PER_POLL = 2000


def is_relevant(event_type: str) -> bool:
    return event_type.startswith(RELEVANT_PREFIXES)


def event_message(ev: Event) -> dict[str, Any]:
    payload = ev.payload or {}
    return {
        "id": ev.id,
        "type": ev.event_type,
        "at": payload.get("sim_time") or as_utc(ev.published_at).isoformat(),
        "payload": payload,
    }


class LiveFeed:
    def __init__(self) -> None:
        self._subscribers: dict[str, set[asyncio.Queue]] = defaultdict(set)
        self._last_id: int | None = None
        self._task: asyncio.Task | None = None

    # -- subscriptions
    def subscribe(self, scope: str) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=QUEUE_SIZE)
        self._subscribers[scope].add(queue)
        return queue

    def unsubscribe(self, scope: str, queue: asyncio.Queue) -> None:
        self._subscribers[scope].discard(queue)
        if not self._subscribers[scope]:
            del self._subscribers[scope]

    @property
    def subscriber_count(self) -> int:
        return sum(len(s) for s in self._subscribers.values())

    # -- polling
    def poll_once(self, session_factory: Callable[[], Session]) -> dict[str, list[dict[str, Any]]]:
        """Fetch events newer than the last poll, grouped by scope."""
        with session_factory() as db:
            if self._last_id is None:
                self._last_id = db.scalar(select(func.max(Event.id))) or 0
                return {}
            rows = list(db.scalars(select(Event).where(Event.id > self._last_id)
                                   .order_by(Event.id).limit(MAX_EVENTS_PER_POLL)))
        if rows:
            self._last_id = rows[-1].id
        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for ev in rows:
            if ev.correlation_id and is_relevant(ev.event_type):
                grouped[ev.correlation_id].append(event_message(ev))
        return grouped

    def dispatch(self, grouped: dict[str, list[dict[str, Any]]]) -> None:
        for scope, events in grouped.items():
            for queue in list(self._subscribers.get(scope, ())):
                message = {"type": "events", "events": events}
                if queue.full():
                    # Slow client: drop the backlog and tell it to refetch.
                    while not queue.empty():
                        queue.get_nowait()
                    message = {"type": "resync"}
                queue.put_nowait(message)

    async def run(self, session_factory: Callable[[], Session], interval: float = 1.0) -> None:
        while True:
            try:
                if self.subscriber_count:
                    grouped = await asyncio.to_thread(self.poll_once, session_factory)
                    self.dispatch(grouped)
                else:
                    self._last_id = None  # start from "now" when someone subscribes
            except Exception:  # keep the feed alive across transient DB errors
                log.exception("live feed poll failed")
            await asyncio.sleep(interval)

    def start(self, session_factory: Callable[[], Session]) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self.run(session_factory))

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None


live_feed = LiveFeed()
