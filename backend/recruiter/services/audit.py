"""Append-only audit trail for sensitive actions."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..actors import Actor
from ..models import AuditLog


def audit(
    session: Session,
    actor: Actor | str,
    action: str,
    entity_type: str | None = None,
    entity_id: str | int | None = None,
    **details: Any,
) -> AuditLog:
    row = AuditLog(
        actor=actor.label if isinstance(actor, Actor) else actor,
        action=action,
        entity_type=entity_type,
        entity_id=str(entity_id) if entity_id is not None else None,
        details=_jsonable(details),
    )
    session.add(row)
    session.flush()
    return row


def recent(session: Session, limit: int = 100, after_id: int | None = None) -> list[AuditLog]:
    q = select(AuditLog).order_by(AuditLog.id.desc()).limit(limit)
    if after_id:
        q = select(AuditLog).where(AuditLog.id > after_id).order_by(AuditLog.id.desc()).limit(limit)
    return list(session.scalars(q))


def _jsonable(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, list | tuple | set):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, str | int | float | bool) or obj is None:
        return obj
    return str(obj)
