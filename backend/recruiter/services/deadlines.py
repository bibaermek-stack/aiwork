"""Kaspi Работа reply deadline.

Kaspi gives an employer a limited time (reported: 48 h) to answer a candidate who responded to a vacancy.
Kaspi has no API, so we cannot read ITS timer. We ESTIMATE it from the earliest evidence we hold of the
application, and a human can sync it with the countdown shown in the Kaspi app (`set_remaining`).

* Clock starts at the EARLIEST of: the application time recorded at ingestion (`dialog_state.kaspi_applied_at`,
  which uses the event's own timestamp when the adapter/operator supplied one) and the first inbound Kaspi message.
  Taking the earliest is deliberate: an underestimate of the time left is safe, an overestimate loses candidates.
* Clock stops when the first Kaspi reply really went out (an outbound KASPI message is recorded only after the
  operator confirmed the manual send) or when the candidate is closed / merged / anonymised.
* No database column: legacy databases keep working (there is no schema-migration tool in this project).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..actors import Actor
from ..config import Settings
from ..enums import CandidateStatus, Channel, Direction
from ..models import Alert, Candidate, Message, utcnow
from .audit import audit

APPLIED_KEY = "kaspi_applied_at"
SOURCE_KEY = "kaspi_applied_source"
SOURCES = ("received", "event", "operator")  # system clock | timestamp that came with the event | synced by a human
LEVELS = ("ok", "soon", "urgent", "overdue")
# Finished candidates (closed, or registration confirmed by a human) no longer need a first answer: listing them as
# "overdue" would only bury the people who still do.
_NOT_TRACKED = (CandidateStatus.CLOSED.value, CandidateStatus.REGISTERED.value, CandidateStatus.SUPERVISOR_NOTIFIED.value)


@dataclass(frozen=True)
class ReplyDeadline:
    candidate_id: str
    started_at: datetime
    due_at: datetime
    hours_left: float
    level: str
    source: str

    def view(self) -> dict[str, Any]:
        return {
            "started_at": self.started_at.isoformat(), "due_at": self.due_at.isoformat(),
            "hours_left": round(self.hours_left, 2), "level": self.level, "source": self.source,
        }


def level_for(hours_left: float, cfg: Settings) -> str:
    if hours_left <= 0:
        return "overdue"
    if hours_left <= cfg.kaspi_deadline_urgent_hours:
        return "urgent"
    if hours_left <= cfg.kaspi_deadline_warn_hours:
        return "soon"
    return "ok"


def _parse(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        d = datetime.fromisoformat(value)
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=utcnow().tzinfo)


def record_application(cand: Candidate, *, at: datetime | None, given: bool) -> bool:
    """Remember when this application reached us. Never moves the clock LATER (re-ingesting is harmless).
    Returns True when the stored value changed."""
    state = dict(cand.dialog_state or {})
    new = (at or utcnow())
    if new.tzinfo is None:
        new = new.replace(tzinfo=utcnow().tzinfo)
    old = _parse(state.get(APPLIED_KEY))
    if state.get(SOURCE_KEY) == "operator" and old is not None:
        return False  # a human sync always wins over the system's guess
    if old is not None and old <= new:
        return False
    state[APPLIED_KEY] = new.isoformat()
    state[SOURCE_KEY] = "event" if given else "received"
    cand.dialog_state = state  # reassign: JSON columns do not track in-place changes
    return True


def compute_many(s: Session, cfg: Settings, candidates: list[Candidate], now: datetime | None = None) -> dict[str, ReplyDeadline]:
    """Deadlines for candidates that still wait for a first Kaspi reply. Two grouped queries, no N+1."""
    now = now or utcnow()
    live = [c for c in candidates if c.status not in _NOT_TRACKED and c.merged_into is None and not c.anonymized]
    if not live:
        return {}
    ids = [c.candidate_id for c in live]
    first_in = dict(s.execute(
        select(Message.candidate_id, func.min(Message.created_at)).where(
            Message.candidate_id.in_(ids), Message.direction == Direction.IN.value, Message.channel == Channel.KASPI.value,
        ).group_by(Message.candidate_id)
    ).all())
    replied = set(s.scalars(
        select(Message.candidate_id).where(
            Message.candidate_id.in_(ids), Message.direction == Direction.OUT.value, Message.channel == Channel.KASPI.value,
        ).distinct()
    ))
    out: dict[str, ReplyDeadline] = {}
    window = timedelta(hours=cfg.kaspi_reply_deadline_hours)
    for c in live:
        if c.candidate_id in replied:
            continue
        state = c.dialog_state or {}
        applied = _parse(state.get(APPLIED_KEY))
        evidence = [d for d in (applied, first_in.get(c.candidate_id)) if d is not None]
        if not evidence:
            continue  # never came through Kaspi (e.g. added by hand): no Kaspi clock applies
        if state.get(SOURCE_KEY) == "operator" and applied is not None:
            started, source = applied, "operator"  # a human read Kaspi's own countdown: authoritative
        else:
            started = min(evidence)
            source = state.get(SOURCE_KEY) if state.get(SOURCE_KEY) in SOURCES else "received"
        due = started + window
        left = (due - now).total_seconds() / 3600.0
        out[c.candidate_id] = ReplyDeadline(c.candidate_id, started, due, left, level_for(left, cfg), source)
    return out


def awaiting(s: Session, cfg: Settings, now: datetime | None = None, *, limit: int = 500) -> list[tuple[Candidate, ReplyDeadline]]:
    """All candidates still waiting for a first reply, most urgent first."""
    rows = list(s.scalars(select(Candidate).where(
        Candidate.merged_into.is_(None), Candidate.anonymized.is_(False), Candidate.status.not_in(_NOT_TRACKED),
    )))
    by_id = compute_many(s, cfg, rows, now)
    pairs = [(c, by_id[c.candidate_id]) for c in rows if c.candidate_id in by_id]
    pairs.sort(key=lambda p: p[1].hours_left)
    return pairs[:limit]


def summary(s: Session, cfg: Settings, now: datetime | None = None, *, limit: int = 50) -> dict[str, Any]:
    pairs = awaiting(s, cfg, now)
    counts = {lv: 0 for lv in LEVELS}
    for _c, d in pairs:
        counts[d.level] += 1
    return {
        "window_hours": cfg.kaspi_reply_deadline_hours, "counts": counts,
        "items": [
            {"candidate_id": c.candidate_id, "full_name": c.full_name, "city": c.city, "status": c.status, **d.view()}
            for c, d in pairs[:limit]
        ],
    }


def set_remaining(s: Session, cfg: Settings, cand: Candidate, hours_left: float, actor: Actor,
                  now: datetime | None = None) -> ReplyDeadline:
    """A human copies the countdown from the Kaspi app: the clock then follows Kaspi's real timer."""
    if not actor.is_human:
        raise PermissionError("Only a human can sync the Kaspi timer")
    if not (0 <= hours_left <= cfg.kaspi_reply_deadline_hours):
        raise ValueError(f"Hours left must be between 0 and {cfg.kaspi_reply_deadline_hours:g}")
    now = now or utcnow()
    applied = now + timedelta(hours=hours_left) - timedelta(hours=cfg.kaspi_reply_deadline_hours)
    state = dict(cand.dialog_state or {})
    state[APPLIED_KEY] = applied.isoformat()
    state[SOURCE_KEY] = "operator"
    cand.dialog_state = state
    audit(s, actor, "candidate.kaspi_timer_sync", "candidate", cand.candidate_id, hours_left=hours_left)
    s.flush()
    got = compute_many(s, cfg, [cand], now).get(cand.candidate_id)
    if got is None:
        raise ValueError("This candidate is not waiting for a first Kaspi reply")
    return got


def alert_once(s: Session, key: str) -> bool:
    """True the first time a key is seen (alerts are stored forever; a level fires once per candidate)."""
    return s.scalar(select(Alert.id).where(Alert.key == key).limit(1)) is None
