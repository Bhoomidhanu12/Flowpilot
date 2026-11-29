"""Persistence helpers for domain events and audit records."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from backend.models.operations import AuditLog, Event
from backend.services.event_bus import DomainEvent, event_bus


def record_audit(
    db: Session,
    *,
    actor_type: str,
    action: str,
    entity_type: str,
    details: dict[str, Any],
    actor_user_id: int | None = None,
    entity_id: str | int | None = None,
    correlation_id: str | None = None,
) -> AuditLog:
    """Persist an AI suggestion or human decision in the audit log."""
    entry = AuditLog(
        actor_type=actor_type,
        actor_user_id=actor_user_id,
        action=action,
        entity_type=entity_type,
        entity_id=str(entity_id) if entity_id is not None else None,
        details=details,
        correlation_id=correlation_id,
    )
    db.add(entry)
    db.flush()
    return entry


async def emit_event(
    db: Session,
    *,
    event_type: str,
    payload: dict[str, Any],
    source: str,
    correlation_id: str | None = None,
    published_at: datetime | None = None,
) -> Event:
    """Persist a domain event, commit it, then notify in-process subscribers.

    ``published_at`` defaults to now; pass the hospital's clock for simulated
    hospitals so their event stream stays in simulated time.
    """
    persisted = Event(
        event_type=event_type,
        payload=payload,
        source=source,
        correlation_id=correlation_id,
        published_at=published_at or datetime.now(UTC),
    )
    db.add(persisted)
    db.commit()
    db.refresh(persisted)
    await event_bus.publish(
        DomainEvent(
            event_type=event_type,
            payload=payload,
            source=source,
            correlation_id=correlation_id,
        )
    )
    return persisted
