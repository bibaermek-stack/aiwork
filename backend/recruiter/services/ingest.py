"""Kaspi -> database. Idempotent: the same event can be delivered any number of times and is stored once.

Events are acknowledged to the adapter only AFTER they are durably stored, so a crash in between re-delivers them
(and the idempotency on `external_id` swallows the repeat).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from ..actors import agent
from ..app import AppContext
from ..integrations.base import InboundEvent
from . import deadlines
from .candidates import upsert_candidate
from .delivery import notify
from .messages import ingest_inbound

log = logging.getLogger("recruiter.ingest")
ACTOR = agent("kaspi-ingest")


@dataclass
class IngestResult:
    events: int = 0
    new_candidates: int = 0
    new_messages: int = 0
    duplicates: int = 0
    unattached: int = 0
    errors: list[str] = field(default_factory=list)


def ingest_events(app: AppContext, events: list[InboundEvent]) -> IngestResult:
    res = IngestResult(events=len(events))
    stored: list[InboundEvent] = []
    alerts: list[tuple[str, str, str]] = []
    for ev in events:
        if not ev.kaspi_candidate_id and not ev.phone and not ev.name:
            # A bare message that cannot be attached to anybody. Never guess: keep it un-acked and ask a human.
            res.unattached += 1
            alerts.append((f"unattached:{ev.external_id}",
                           "An inbound message has no candidate id, phone or name and cannot be attached to a person. Fix it in the inbox.", "warning"))
            continue
        try:
            with app.db.session() as s:
                up = upsert_candidate(
                    s, ACTOR, full_name=ev.name, phone=ev.phone, kaspi_external_id=ev.kaspi_candidate_id, city=ev.city,
                )
                if up.created:
                    res.new_candidates += 1
                cand = up.candidate
                deadlines.record_application(cand, at=ev.ts, given=ev.ts is not None)
                if ev.text and ev.text != "(новая заявка)":
                    _msg, is_new = ingest_inbound(s, cand, text=ev.text, external_id=ev.external_id, created_at=ev.ts)
                    if is_new:
                        res.new_messages += 1
                    else:
                        res.duplicates += 1
            stored.append(ev)
        except Exception as exc:  # one bad event must not block the others
            log.exception("Could not ingest event %s", ev.external_id)
            res.errors.append(f"{ev.external_id}: {type(exc).__name__}")
    if stored:
        app.kaspi.ack(stored)
    for key, text, level in alerts:
        notify(app, key, text, level)
    if res.errors:
        notify(app, "ingest-errors", f"{len(res.errors)} inbound events could not be stored (see logs)", "error")
    return res


def poll_and_ingest(app: AppContext) -> IngestResult:
    return ingest_events(app, app.kaspi.poll())
