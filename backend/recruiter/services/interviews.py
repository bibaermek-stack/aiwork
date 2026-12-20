"""Interview slots, scheduling and attendance. The hire/reject decision is never made here — only logistics."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..actors import Actor
from ..config import Settings
from ..enums import CandidateStatus, InterviewKind, InterviewStatus
from ..models import Candidate, Interview, utcnow
from . import pipeline
from .audit import audit

WEEKDAYS = {
    "ru": ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"],
    "kk": ["Дс", "Сс", "Ср", "Бс", "Жм", "Сб", "Жс"],
}
_WD_WORDS = {
    0: ("понедельник", "дүйсенбі", "дуйсенби"), 1: ("вторник", "сейсенбі", "сейсенби"), 2: ("среда", "среду", "сәрсенбі", "сарсенби"),
    3: ("четверг", "бейсенбі", "бейсенби"), 4: ("пятниц", "жұма", "жума"), 5: ("суббот", "сенбі", "сенби"), 6: ("воскресень", "жексенбі", "жексенби"),
}


def propose_slots(session: Session, cfg: Settings, slots_cfg: dict | None, now: datetime | None = None) -> list[datetime]:
    """Upcoming free slots (UTC) from the operator-configured weekly availability. Empty list = not configured."""
    if not slots_cfg or not slots_cfg.get("times"):
        return []
    now = now or utcnow()
    tz = ZoneInfo(cfg.timezone)
    days = set(slots_cfg.get("days") or [1, 2, 3, 4, 5, 6, 7])
    horizon = int(slots_cfg.get("horizon_days", 7))
    cap = int(slots_cfg.get("capacity", 3))
    max_offers = int(slots_cfg.get("max_offers", 3))
    lead = timedelta(hours=int(slots_cfg.get("min_lead_hours", 2)))
    out: list[datetime] = []
    local_now = now.astimezone(tz)
    for d in range(horizon + 1):
        day = (local_now + timedelta(days=d)).date()
        if day.isoweekday() not in days:
            continue
        for t in slots_cfg["times"]:
            hh, mm = (int(x) for x in t.split(":"))
            at = datetime(day.year, day.month, day.day, hh, mm, tzinfo=tz).astimezone(ZoneInfo("UTC"))
            if at < now + lead:
                continue
            booked = session.scalar(
                select(func.count()).select_from(Interview).where(
                    Interview.scheduled_at == at, Interview.status == InterviewStatus.SCHEDULED.value
                )
            ) or 0
            if booked < cap:
                out.append(at)
            if len(out) >= max_offers:
                return out
    return out


def format_slot(at: datetime, cfg: Settings, lang: str) -> str:
    local = at.astimezone(ZoneInfo(cfg.timezone))
    wd = WEEKDAYS.get(lang, WEEKDAYS["ru"])[local.weekday()]
    sep = "" if lang == "kk" else " в"
    return f"{wd} {local:%d.%m}{sep} {local:%H:%M}"


def parse_slot_choice(text: str, offered: list[datetime], cfg: Settings) -> datetime | None:
    """Map 'вторая', '2', 'в 15:00', 'в пятницу', '24.12' to exactly one offered slot, else None."""
    if not offered:
        return None
    tz = ZoneInfo(cfg.timezone)
    t = text.casefold().replace("ё", "е")
    m = re.fullmatch(r"\s*(?:вариант\s*)?(\d)\s*[.)]?\s*", t)
    if m and 1 <= int(m.group(1)) <= len(offered):
        return offered[int(m.group(1)) - 1]
    ordinals = {"перв": 0, "втор": 1, "трет": 2, "бірінші": 0, "екінші": 1, "үшінші": 2}
    for word, idx in ordinals.items():
        if word in t and idx < len(offered):
            return offered[idx]
    cands = list(offered)
    tm = re.search(r"\b(\d{1,2})[:.](\d{2})\b", t)
    if tm:
        cands = [o for o in cands if o.astimezone(tz).strftime("%H:%M") == f"{int(tm.group(1)):02d}:{tm.group(2)}"]
    dm = re.search(r"\b(\d{1,2})\.(\d{2})\b", t)
    if dm and not tm:
        cands = [o for o in cands if o.astimezone(tz).strftime("%d.%m") == f"{int(dm.group(1)):02d}.{dm.group(2)}"]
    for wd, words in _WD_WORDS.items():
        if any(w in t for w in words):
            cands = [o for o in cands if o.astimezone(tz).weekday() == wd]
    return cands[0] if len(cands) == 1 and cands != offered else None


def schedule_interview(
    session: Session, cand: Candidate, at: datetime, actor: Actor, *, kind: InterviewKind = InterviewKind.OFFICE,
    location: str | None = None, notes: str | None = None,
) -> Interview:
    existing = session.scalar(
        select(Interview).where(
            Interview.candidate_id == cand.candidate_id, Interview.status == InterviewStatus.SCHEDULED.value
        )
    )
    if existing is not None:
        existing.status = InterviewStatus.CANCELLED.value  # rescheduling replaces the old one, never duplicates it
    iv = Interview(candidate_id=cand.candidate_id, scheduled_at=at, kind=kind.value, location=location, notes=notes,
                   created_by=actor.label)
    session.add(iv)
    cand.interview_status = InterviewStatus.SCHEDULED.value
    if cand.status in (CandidateStatus.NEW.value, CandidateStatus.CONTACTED.value, CandidateStatus.INTERVIEW_SCHEDULED.value):
        if cand.status == CandidateStatus.NEW.value:
            pipeline.transition(session, cand, CandidateStatus.CONTACTED, actor, "interview scheduling")
        pipeline.transition(session, cand, CandidateStatus.INTERVIEW_SCHEDULED, actor, "interview scheduled",
                            next_action=f"Interview {at:%Y-%m-%d %H:%M} UTC")
    session.flush()
    audit(session, actor, "interview.schedule", "candidate", cand.candidate_id, at=at.isoformat(), kind=kind.value)
    return iv


def confirm_pending(session: Session, cand: Candidate, actor: Actor) -> Interview | None:
    """Called when the INTERVIEW_CONFIRMATION message was really sent: only now does the interview exist."""
    pend = (cand.dialog_state or {}).get("pending_interview")
    if not pend:
        return None
    at = datetime.fromisoformat(pend["at"])
    state = dict(cand.dialog_state or {})
    state.pop("pending_interview", None)
    state.pop("offered_slots", None)
    if state.get("awaiting") == "slot":
        state["awaiting"] = None
    cand.dialog_state = state
    return schedule_interview(session, cand, at, actor, location=pend.get("location"), kind=InterviewKind(pend.get("kind", "OFFICE")))


def upcoming(session: Session, within: timedelta, now: datetime | None = None) -> list[Interview]:
    now = now or utcnow()
    return list(
        session.scalars(
            select(Interview).where(
                Interview.status == InterviewStatus.SCHEDULED.value,
                Interview.scheduled_at >= now,
                Interview.scheduled_at <= now + within,
            ).order_by(Interview.scheduled_at)
        )
    )


def overdue_unmarked(session: Session, grace: timedelta, now: datetime | None = None) -> list[Interview]:
    """Scheduled interviews whose time has passed but nobody recorded attendance."""
    now = now or utcnow()
    return list(
        session.scalars(
            select(Interview).where(Interview.status == InterviewStatus.SCHEDULED.value, Interview.scheduled_at < now - grace)
        )
    )


def record_attendance(session: Session, cand: Candidate, status: InterviewStatus, actor: Actor) -> Candidate:
    """Human records attendance. COMPLETED means the interview took place — NOT that the candidate is hired."""
    if not actor.is_human:
        from ..actors import HumanRequired

        raise HumanRequired("Interview attendance must be recorded by a human")
    iv = session.scalar(
        select(Interview).where(Interview.candidate_id == cand.candidate_id, Interview.status == InterviewStatus.SCHEDULED.value)
        .order_by(Interview.scheduled_at.desc())
    )
    if iv is not None:
        iv.status = status.value
    pipeline.mark_interview(session, cand, status, actor)
    audit(session, actor, "interview.attendance", "candidate", cand.candidate_id, status=status.value)
    return cand
