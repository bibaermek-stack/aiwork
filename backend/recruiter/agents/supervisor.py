"""Supervisor agent: watches the whole system and keeps humans informed. It never sends candidate-facing text
except scheduled follow-ups / reminders (which go through the same policy gate as everything else)."""

from __future__ import annotations

import logging
from datetime import timedelta

from sqlalchemy import select

from ..actors import agent
from ..app import AppContext
from ..enums import CandidateStatus, Channel, OutboxKind, OutboxState
from ..kb import scripts
from ..kb import service as kb
from ..models import Candidate, Outbox, utcnow
from ..services import deadlines, interviews, stats
from ..services import outbox as outbox_svc
from ..services import tasks as task_svc
from ..services.delivery import notify
from ..services.dispatch import submit_message

log = logging.getLogger("recruiter.supervisor")
ACTOR = agent("supervisor")
FOLLOWUP_STATUSES = (CandidateStatus.CONTACTED.value, CandidateStatus.INTERVIEW_SCHEDULED.value, CandidateStatus.REGISTRATION_PENDING.value)


OPEN_STATES = (
    OutboxState.PENDING_APPROVAL.value, OutboxState.APPROVED.value, OutboxState.MANUAL_REQUIRED.value,
    OutboxState.SENDING.value, OutboxState.UNKNOWN.value,
)


def _key_exists(s, key: str) -> bool:
    return s.scalar(select(Outbox.id).where(Outbox.idempotency_key == key)) is not None


def _has_open_outbox(s, candidate_id: str) -> bool:
    return s.scalar(select(Outbox.id).where(Outbox.candidate_id == candidate_id, Outbox.state.in_(OPEN_STATES)).limit(1)) is not None


class SupervisorAgent:
    def __init__(self, app: AppContext):
        self.app = app

    def housekeeping(self) -> dict[str, int]:
        """Recovery + monitoring. Safe to run every minute."""
        cfg = self.app.settings
        report = {"stale_tasks": 0, "stuck_sending": 0}
        alerts: list[tuple[str, str, str]] = []
        with self.app.db.session() as s:
            report["stale_tasks"] = task_svc.recover_stale(s, cfg.task_stale_seconds)
            stuck = outbox_svc.recover_stuck_sending(s, cfg.sending_stale_seconds)
            report["stuck_sending"] = len(stuck)
            for oid in stuck:
                alerts.append((f"outbox-unknown:{oid}", f"Message #{oid} was interrupted while sending: delivery UNKNOWN. It will NOT be resent automatically.", "error"))

            now = utcnow()
            # unanswered candidates: last inbound is newer than last outbound and old enough
            wait = timedelta(minutes=30)
            for c in s.scalars(select(Candidate).where(
                Candidate.last_inbound_at.is_not(None), Candidate.last_inbound_at < now - wait,
                Candidate.status.not_in([CandidateStatus.CLOSED.value, CandidateStatus.NEEDS_HUMAN_REVIEW.value]),
            )):
                if c.last_outbound_at is None or c.last_outbound_at < c.last_inbound_at:
                    pending = s.scalar(select(Outbox.id).where(Outbox.candidate_id == c.candidate_id, Outbox.state.in_(
                        [OutboxState.PENDING_APPROVAL.value, OutboxState.APPROVED.value, OutboxState.MANUAL_REQUIRED.value])).limit(1))
                    if pending is None:
                        report["unanswered"] = report.get("unanswered", 0) + 1
                        alerts.append((f"unanswered:{c.candidate_id}", f"{c.full_name or c.candidate_id} is waiting for an answer > 30 min", "warning"))
            # Kaspi reply deadline: one alert per candidate and level (soon -> urgent -> overdue), never repeated
            for c, d in deadlines.awaiting(s, cfg, now):
                if d.level == "ok":
                    continue
                key = f"reply-deadline:{c.candidate_id}:{d.level}"
                if not deadlines.alert_once(s, key):
                    continue
                report[f"deadline_{d.level}"] = report.get(f"deadline_{d.level}", 0) + 1
                who = c.full_name or c.candidate_id
                text = (f"Kaspi reply deadline passed for {who}: answer in the Kaspi chat as soon as possible"
                        if d.level == "overdue" else
                        f"Kaspi reply deadline: {who} has about {max(d.hours_left, 0):.0f} h left to get a first answer"
                        + ("" if d.source == "operator" else " (estimate: sync it with the countdown in the Kaspi app)"))
                alerts.append((key, text, "warning" if d.level == "soon" else "error"))
            # approvals waiting too long
            old = s.scalar(select(Outbox.id).where(Outbox.state == OutboxState.PENDING_APPROVAL.value, Outbox.created_at < now - timedelta(hours=2)).limit(1))
            if old is not None:
                alerts.append(("approvals-stale", "Messages have been waiting for approval for over 2 hours", "warning"))
            # KB freshness
            exp = kb.expiring(s, 3)
            if exp:
                alerts.append(("kb-expiring", f"{len(exp)} verified knowledge entries expire within 3 days (or already expired): re-verify them", "warning"))
            # attendance not recorded
            if interviews.overdue_unmarked(s, timedelta(hours=2)):
                alerts.append(("attendance-missing", "Some interviews have passed without recorded attendance", "info"))
            counts = task_svc.counts(s)
            if counts.get("DEAD", 0):
                alerts.append(("dead-tasks", f"{counts['DEAD']} background tasks failed permanently", "error"))
        for key, text, level in alerts:
            notify(self.app, key, text, level)
        report["alerts"] = len(alerts)
        return report

    def followups(self, limit: int = 30) -> list[int]:
        """Polite nudge to candidates who went quiet. Capped by FOLLOWUP_MAX; never to humans-in-review or closed."""
        cfg = self.app.settings
        created: list[int] = []
        with self.app.db.session() as s:
            cutoff = utcnow() - timedelta(hours=cfg.followup_after_hours)
            q = select(Candidate).where(
                Candidate.status.in_(FOLLOWUP_STATUSES), Candidate.followup_count < cfg.followup_max,
                Candidate.last_outbound_at.is_not(None), Candidate.last_outbound_at < cutoff,
                (Candidate.last_inbound_at.is_(None)) | (Candidate.last_inbound_at < Candidate.last_outbound_at),
                Candidate.anonymized.is_(False), Candidate.merged_into.is_(None),
            ).limit(limit)
            for c in s.scalars(q):
                if _has_open_outbox(s, c.candidate_id):
                    continue  # something is already waiting for approval / manual sending: don't pile up
                lang = c.language if c.language in ("ru", "kk") else "ru"
                missing = {"ru": "на мой последний вопрос.", "kk": "соңғы сұрағыма"}[lang]
                body = scripts.render(s, "follow_up", lang, missing=missing)
                key = f"followup:{c.candidate_id}:{c.followup_count + 1}"
                if _key_exists(s, key):
                    continue
                row = submit_message(
                    self.app, s, kind=OutboxKind.FOLLOW_UP, body=body, idempotency_key=key,
                    actor=ACTOR, candidate=c, channel=Channel.KASPI, confidence=1.0,
                )
                if row.state != OutboxState.BLOCKED.value:
                    c.followup_count += 1
                    created.append(row.id)
        return created

    def interview_reminders(self, within_hours: float = 3.0) -> list[int]:
        created: list[int] = []
        cfg = self.app.settings
        with self.app.db.session() as s:
            for iv in interviews.upcoming(s, timedelta(hours=within_hours)):
                c = s.get(Candidate, iv.candidate_id)
                if c is None:
                    continue
                key = f"reminder:{iv.id}"
                if _key_exists(s, key):
                    continue  # reminder for this interview was already produced
                lang = c.language if c.language in ("ru", "kk") else "ru"
                when = interviews.format_slot(iv.scheduled_at, cfg, lang)
                loc = f"{iv.location}. " if iv.location else ""
                row = submit_message(
                    self.app, s, kind=OutboxKind.INTERVIEW_REMINDER, body=scripts.render(s, "interview_reminder", lang, when=when, location=loc),
                    idempotency_key=key, actor=ACTOR, candidate=c, channel=Channel.KASPI, confidence=1.0,
                    extra_allowed_texts=[when, iv.location or ""],
                )
                if row.state != OutboxState.BLOCKED.value:
                    created.append(row.id)
        return created

    def statistics(self) -> dict[str, object]:
        with self.app.db.session() as s:
            return stats.daily_statistics(s)

    def pending_tasks(self) -> list[dict[str, object]]:
        with self.app.db.session() as s:
            return stats.pending_tasks(s, cfg=self.app.settings)

