"""Buffered database writer for simulation entities and events."""

from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from backend.models.operations import AuditLog, Event

EventListener = Callable[[str, float, dict[str, Any]], None]


class SimWriter:
    """Write rows and domain events stamped with *simulated* time.

    Rows are flushed when an id is needed and committed periodically by the
    hospital's commit loop, so live readers (API, dashboard) see the run
    progress roughly once per simulated minute.
    """

    def __init__(
        self,
        session: Session,
        *,
        run_id: str,
        policy: str,
        start: datetime,
    ) -> None:
        self.session = session
        self.run_id = run_id
        self.policy = policy
        self.start = start
        self.source = f"sim.{policy}"
        self.event_counts: Counter[str] = Counter()
        self.listeners: list[EventListener] = []

    def at(self, t: float) -> datetime:
        """Sim minute -> timezone-aware IST datetime."""
        return self.start + timedelta(minutes=t)

    def at_utc(self, t: float) -> datetime:
        """Sim minute -> UTC datetime for storage (SQLite drops tz offsets)."""
        return self.at(t).astimezone(UTC)

    def create(self, obj: Any) -> Any:
        """Add a row and flush so its primary key is available."""
        self.session.add(obj)
        self.session.flush()
        return obj

    def add(self, obj: Any) -> Any:
        self.session.add(obj)
        return obj

    def event(self, event_type: str, t: float, **payload: Any) -> None:
        body = {
            "run_id": self.run_id,
            "policy": self.policy,
            "sim_time": self.at(t).isoformat(timespec="seconds"),
            **payload,
        }
        self.session.add(
            Event(
                event_type=event_type,
                payload=body,
                source=self.source,
                correlation_id=self.run_id,
                published_at=self.at_utc(t),
            )
        )
        self.event_counts[event_type] += 1
        for listener in self.listeners:
            listener(event_type, t, body)

    def audit(
        self,
        *,
        actor_type: str,
        action: str,
        entity_type: str,
        entity_id: Any,
        details: dict[str, Any],
    ) -> None:
        self.session.add(
            AuditLog(
                actor_type=actor_type,
                action=action,
                entity_type=entity_type,
                entity_id=str(entity_id) if entity_id is not None else None,
                details={"run_id": self.run_id, "simulated": True, **details},
                correlation_id=self.run_id,
            )
        )

    def commit(self) -> None:
        self.session.commit()

