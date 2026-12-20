"""Message ingestion/recording. Secrets are redacted BEFORE anything is stored."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..enums import Channel, Direction
from ..models import Candidate, Message, utcnow
from ..safety import detect_injection, detect_language, mentions_payment_topic, redact_secrets
from .candidates import touch_message_times

MAX_TEXT = 4000


def ingest_inbound(
    session: Session,
    cand: Candidate,
    *,
    text: str,
    channel: Channel = Channel.KASPI,
    external_id: str | None = None,
    created_at: datetime | None = None,
) -> tuple[Message, bool]:
    """Store an inbound candidate message. Returns (message, is_new). Idempotent on (channel, external_id)."""
    if external_id:
        existing = session.scalar(
            select(Message).where(
                Message.channel == channel.value,
                Message.direction == Direction.IN.value,
                Message.external_id == external_id,
            )
        )
        if existing is not None:
            return existing, False

    clean, secret_flags = redact_secrets((text or "")[:MAX_TEXT])
    flags: list[str] = [f"secret:{f}" for f in secret_flags]
    flags += [f"injection:{label}" for label in detect_injection(clean)]
    if mentions_payment_topic(clean):
        flags.append("payment_topic")

    lang = detect_language(clean, previous=cand.language)
    msg = Message(
        candidate_id=cand.candidate_id,
        direction=Direction.IN.value,
        channel=channel.value,
        text=clean,
        language=lang,
        external_id=external_id,
        flags=flags,
        created_at=created_at or utcnow(),
    )
    session.add(msg)
    if lang in ("kk", "ru"):
        cand.language = lang
    touch_message_times(cand, inbound=True)
    session.flush()
    return msg, True


def record_outbound(
    session: Session, cand: Candidate, *, text: str, channel: Channel, outbox_id: int | None = None
) -> Message:
    msg = Message(
        candidate_id=cand.candidate_id,
        direction=Direction.OUT.value,
        channel=channel.value,
        text=text,
        language=cand.language,
        outbox_id=outbox_id,
        processed_at=utcnow(),
    )
    session.add(msg)
    touch_message_times(cand, inbound=False)
    session.flush()
    return msg


def history(session: Session, candidate_id: str, limit: int = 50) -> list[Message]:
    rows = session.scalars(
        select(Message).where(Message.candidate_id == candidate_id).order_by(Message.id.desc()).limit(limit)
    ).all()
    return list(reversed(rows))


def unprocessed_inbound(session: Session, limit: int = 100) -> list[Message]:
    return list(
        session.scalars(
            select(Message)
            .where(Message.direction == Direction.IN.value, Message.processed_at.is_(None))
            .order_by(Message.id)
            .limit(limit)
        )
    )
