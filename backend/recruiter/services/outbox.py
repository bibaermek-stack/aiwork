"""Outbox: the single gate for every outbound message.

State machine
-------------
PENDING_APPROVAL -> APPROVED -> SENDING -> SENT | DRY_RUN_SENT | MANUAL_REQUIRED | FAILED | UNKNOWN
SENT -> DELIVERED -> READ  (WhatsApp status webhooks)
PENDING_APPROVAL -> REJECTED | CANCELLED ;  anything -> BLOCKED by policy

Safety properties
-----------------
* `idempotency_key` is UNIQUE: creating the same logical message twice returns the first row.
* `claim_for_send` is an atomic compare-and-set (APPROVED -> SENDING): only one worker can ever send a row.
* If the outcome of a send is not known (timeout after the request was written, crash while SENDING)
  the row becomes UNKNOWN and is NEVER re-sent automatically. A human reconciles it.
"""

from __future__ import annotations

import hashlib
import re
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..actors import Actor, HumanRequired
from ..enums import OutboxKind, OutboxState, RiskFlag
from ..models import Outbox, utcnow
from .audit import audit

DUPLICATE_WINDOW = timedelta(hours=24)
_ACTIVE_FOR_DUP = {
    OutboxState.PENDING_APPROVAL.value, OutboxState.APPROVED.value, OutboxState.SENDING.value,
    OutboxState.SENT.value, OutboxState.DELIVERED.value, OutboxState.READ.value, OutboxState.MANUAL_REQUIRED.value,
    OutboxState.UNKNOWN.value,
}


def content_hash(body: str) -> str:
    norm = re.sub(r"\s+", " ", body.strip().casefold())
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def create_outbox(
    session: Session,
    *,
    candidate_id: str | None,
    channel: str,
    recipient: str | None,
    kind: OutboxKind,
    body: str,
    idempotency_key: str,
    actor: Actor,
    state: OutboxState = OutboxState.PENDING_APPROVAL,
    decision_reason: str | None = None,
    risk_flags: list[str] | None = None,
    confidence: float | None = None,
    kb_entry_ids: list[int] | None = None,
    source_message_id: int | None = None,
    approved_by: str | None = None,
) -> tuple[Outbox, bool]:
    """Create (or return the existing) outbox row for `idempotency_key`. Returns (row, created)."""
    existing = session.scalar(select(Outbox).where(Outbox.idempotency_key == idempotency_key))
    if existing is not None:
        return existing, False

    chash = content_hash(body)
    flags = list(risk_flags or [])
    reason = decision_reason
    # Same text to the same candidate within 24h -> do not send again.
    if candidate_id and kind not in (OutboxKind.SUPERVISOR_REPORT, OutboxKind.OPERATOR_ALERT):
        since = utcnow() - DUPLICATE_WINDOW
        dup = session.scalar(
            select(Outbox.id).where(
                Outbox.candidate_id == candidate_id,
                Outbox.content_hash == chash,
                Outbox.created_at >= since,
                Outbox.state.in_(_ACTIVE_FOR_DUP),
            ).limit(1)
        )
        if dup is not None:
            state = OutboxState.BLOCKED
            flags.append(RiskFlag.DUPLICATE_CONTENT.value)
            reason = f"Identical message already queued/sent (outbox #{dup}) within 24h"

    row = Outbox(
        candidate_id=candidate_id,
        channel=channel,
        recipient=recipient,
        kind=kind.value,
        body=body,
        original_body=body,
        idempotency_key=idempotency_key,
        content_hash=chash,
        state=state.value,
        decision_reason=reason,
        risk_flags=sorted(set(flags)),
        confidence=confidence,
        kb_entry_ids=kb_entry_ids or [],
        source_message_id=source_message_id,
        approved_by=approved_by,
        approved_at=utcnow() if state == OutboxState.APPROVED else None,
        created_by=actor.label,
    )
    try:
        with session.begin_nested():
            session.add(row)
            session.flush()
    except IntegrityError:  # lost a race on the unique key
        existing = session.scalar(select(Outbox).where(Outbox.idempotency_key == idempotency_key))
        if existing is None:
            raise
        return existing, False
    audit(session, actor, "outbox.create", "outbox", row.id, kind=kind.value, state=row.state,
          flags=row.risk_flags, candidate=candidate_id)
    return row, True


def get(session: Session, outbox_id: int) -> Outbox:
    row = session.get(Outbox, outbox_id)
    if row is None:
        raise LookupError(f"Outbox item {outbox_id} not found")
    return row


def approve(session: Session, outbox_id: int, actor: Actor, *, edited_body: str | None = None) -> Outbox:
    """Human approval. Optionally with an edited text (recorded; the original AI draft is kept)."""
    if not actor.is_human:
        raise HumanRequired("Only a human operator can approve outbound messages")
    row = get(session, outbox_id)
    if row.state != OutboxState.PENDING_APPROVAL.value:
        raise ValueError(f"Outbox #{outbox_id} is {row.state}, not PENDING_APPROVAL")
    if edited_body is not None and edited_body.strip() and edited_body != row.body:
        row.body = edited_body.strip()
        row.content_hash = content_hash(row.body)
        row.edited_by_human = True
        row.risk_flags = sorted(set(row.risk_flags or []) | {RiskFlag.EDITED_BY_HUMAN.value})
    row.state = OutboxState.APPROVED.value
    row.approved_by = actor.name
    row.approved_at = utcnow()
    audit(session, actor, "outbox.approve", "outbox", row.id, edited=row.edited_by_human)
    return row


def reject(session: Session, outbox_id: int, actor: Actor, reason: str = "") -> Outbox:
    if not actor.is_human:
        raise HumanRequired("Only a human operator can reject outbound messages")
    row = get(session, outbox_id)
    if row.state not in (OutboxState.PENDING_APPROVAL.value, OutboxState.APPROVED.value, OutboxState.BLOCKED.value):
        raise ValueError(f"Outbox #{outbox_id} is {row.state}; cannot reject")
    row.state = OutboxState.REJECTED.value
    row.decision_reason = (reason or "rejected by operator")[:500]
    audit(session, actor, "outbox.reject", "outbox", row.id, reason=reason)
    return row


def cancel(session: Session, outbox_id: int, actor: Actor, reason: str = "") -> Outbox:
    row = get(session, outbox_id)
    if row.state not in (OutboxState.PENDING_APPROVAL.value, OutboxState.APPROVED.value, OutboxState.FAILED.value):
        raise ValueError(f"Outbox #{outbox_id} is {row.state}; cannot cancel")
    row.state = OutboxState.CANCELLED.value
    row.decision_reason = (reason or "cancelled")[:500]
    audit(session, actor, "outbox.cancel", "outbox", row.id, reason=reason)
    return row


def claim_for_send(session: Session, outbox_id: int) -> bool:
    """Atomic APPROVED -> SENDING. Returns True only for the single caller that wins."""
    res = session.execute(
        update(Outbox)
        .where(Outbox.id == outbox_id, Outbox.state == OutboxState.APPROVED.value)
        .values(state=OutboxState.SENDING.value, attempts=Outbox.attempts + 1, updated_at=utcnow())
    )
    session.flush()
    return res.rowcount == 1


def recover_stuck_sending(session: Session, stale_seconds: int) -> list[int]:
    """Crash while SENDING => we cannot know whether it left the building => UNKNOWN (never auto-resent)."""
    cutoff = utcnow() - timedelta(seconds=stale_seconds)
    ids = list(
        session.scalars(
            select(Outbox.id).where(Outbox.state == OutboxState.SENDING.value, Outbox.updated_at < cutoff)
        )
    )
    for oid in ids:
        row = session.get(Outbox, oid)
        if row is None:  # deleted concurrently
            continue
        row.state = OutboxState.UNKNOWN.value
        row.last_error = "Interrupted while sending; delivery status unknown. Check manually before retrying."
        audit(session, "system", "outbox.unknown", "outbox", oid, reason="stuck in SENDING")
    return ids


def requeue(session: Session, outbox_id: int, actor: Actor, *, confirm_not_delivered: bool = False) -> Outbox:
    """Human explicitly re-queues a FAILED item, or an UNKNOWN one after confirming it was NOT delivered."""
    if not actor.is_human:
        raise HumanRequired("Only a human operator can re-queue a message")
    row = get(session, outbox_id)
    if row.state == OutboxState.UNKNOWN.value and not confirm_not_delivered:
        raise ValueError("Delivery of this message is UNKNOWN. Verify it was not delivered, then confirm explicitly.")
    if row.state not in (OutboxState.FAILED.value, OutboxState.UNKNOWN.value):
        raise ValueError(f"Outbox #{outbox_id} is {row.state}; only FAILED/UNKNOWN can be re-queued")
    row.state = OutboxState.APPROVED.value
    row.next_attempt_at = None
    row.last_error = None
    audit(session, actor, "outbox.requeue", "outbox", row.id, was_unknown=confirm_not_delivered)
    return row


def reconcile_as_sent(session: Session, outbox_id: int, actor: Actor) -> Outbox:
    """Human confirms an UNKNOWN / MANUAL_REQUIRED message actually went out."""
    if not actor.is_human:
        raise HumanRequired("Only a human operator can reconcile delivery")
    row = get(session, outbox_id)
    if row.state not in (OutboxState.UNKNOWN.value, OutboxState.MANUAL_REQUIRED.value, OutboxState.FAILED.value):
        raise ValueError(f"Outbox #{outbox_id} is {row.state}; nothing to reconcile")
    row.state = OutboxState.SENT.value
    row.sent_at = row.sent_at or utcnow()
    row.last_error = None
    audit(session, actor, "outbox.reconcile_sent", "outbox", row.id)
    return row


def pending_approval(session: Session, limit: int = 200) -> list[Outbox]:
    return list(
        session.scalars(
            select(Outbox).where(Outbox.state == OutboxState.PENDING_APPROVAL.value).order_by(Outbox.id).limit(limit)
        )
    )


def by_state(session: Session, states: list[OutboxState], limit: int = 200) -> list[Outbox]:
    return list(
        session.scalars(
            select(Outbox).where(Outbox.state.in_([s.value for s in states])).order_by(Outbox.id.desc()).limit(limit)
        )
    )
