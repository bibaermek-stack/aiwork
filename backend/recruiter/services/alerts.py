"""Operator alerts: stored in DB (dashboard banner), optionally POSTed to a webhook. De-duplicated per key."""

from __future__ import annotations

import logging
from datetime import timedelta

import httpx
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..models import Alert, utcnow

log = logging.getLogger("recruiter.alerts")
DEDUPE_WINDOW = timedelta(minutes=30)


def raise_alert(session: Session, key: str, message: str, level: str = "error") -> tuple[Alert | None, bool]:
    """Create an alert unless the same key fired in the last 30 min. Returns (alert, is_new)."""
    since = utcnow() - DEDUPE_WINDOW
    recent = session.scalar(select(Alert).where(Alert.key == key, Alert.created_at >= since).limit(1))
    if recent is not None:
        return recent, False
    alert = Alert(key=key, level=level, message=message[:1000])
    session.add(alert)
    session.flush()
    log.warning("ALERT [%s] %s: %s", level, key, message)
    return alert, True


def post_webhook(url: str, alert: Alert, timeout: float = 5.0) -> bool:
    if not url:
        return False
    try:
        r = httpx.post(url, json={"key": alert.key, "level": alert.level, "message": alert.message}, timeout=timeout)
        return r.status_code < 300
    except httpx.HTTPError as e:  # never let alerting crash the worker
        log.error("alert webhook failed: %s", e)
        return False


def open_alerts(session: Session, limit: int = 50) -> list[Alert]:
    return list(session.scalars(select(Alert).where(Alert.acknowledged.is_(False)).order_by(Alert.id.desc()).limit(limit)))


def acknowledge(session: Session, alert_id: int | None = None) -> int:
    q = update(Alert).where(Alert.acknowledged.is_(False))
    if alert_id is not None:
        q = q.where(Alert.id == alert_id)
    return session.execute(q.values(acknowledged=True)).rowcount or 0
