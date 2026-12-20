"""Delivery: the last gate before a message leaves the machine, and the handling of every possible outcome.

Order of defences for one outbox row:
  1. state must be APPROVED (human approved or policy auto-allowed)       -- otherwise nothing happens
  2. emergency stop / PAUSED / STOPPED / quiet hours / rate limits         -- defer (row stays APPROVED)
  3. recipient allow-list + registration evidence + no duplicate report    -- BLOCKED
  4. two-key live arming for providers that transmit data externally       -- DRY_RUN_SENT otherwise
  5. atomic APPROVED -> SENDING claim (only one worker can ever win)
  6. network call OUTSIDE any DB transaction
  7. outcome: SENT | FAILED(certain, maybe auto-retry) | UNKNOWN(never auto-retried) | MANUAL_REQUIRED

A crash between 5 and the outcome leaves SENDING, which `recover_stuck_sending` turns into UNKNOWN. Duplicates
are impossible by construction: UNKNOWN is only resolved by a human.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..actors import SYSTEM, Actor, HumanRequired, agent
from ..app import AppContext
from ..config import Settings
from ..enums import (
    CONFIRMED_EVIDENCE,
    CandidateStatus,
    Channel,
    OutboxKind,
    OutboxState,
    RegistrationStatus,
    SystemState,
)
from ..integrations.base import SendOutcome
from ..models import Candidate, Outbox, utcnow
from ..safety import normalize_phone
from . import alerts, interviews, pipeline
from . import outbox as outbox_svc
from .audit import audit
from .messages import record_outbound
from .supervisors import allowed_operator_phones, allowed_supervisor_phones

log = logging.getLogger("recruiter.delivery")
MAX_AUTO_ATTEMPTS = 5
_COUNTED = [
    OutboxState.SENT.value, OutboxState.DELIVERED.value, OutboxState.READ.value,
    OutboxState.DRY_RUN_SENT.value, OutboxState.MANUAL_REQUIRED.value,
]
SYSTEM_KINDS = {OutboxKind.SUPERVISOR_REPORT, OutboxKind.OPERATOR_ALERT}
DELIVERY_AGENT = agent("delivery")


@dataclass
class DeliveryResult:
    outbox_id: int
    action: str  # sent | dry_run | manual | retry | failed | unknown | deferred | blocked | skipped
    state: str
    detail: str = ""


# ------------------------------------------------------------------------------------------ time helpers


def quiet_window_end(cfg: Settings, now_utc: datetime) -> datetime | None:
    """If `now` falls inside quiet hours (local time), return when they end (UTC); else None."""
    if not cfg.quiet_hours_start or not cfg.quiet_hours_end:
        return None
    tz = ZoneInfo(cfg.timezone)
    local = now_utc.astimezone(tz) if now_utc.tzinfo else now_utc.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz)
    sh, sm = (int(x) for x in cfg.quiet_hours_start.split(":"))
    eh, em = (int(x) for x in cfg.quiet_hours_end.split(":"))
    start, end = local.replace(hour=sh, minute=sm, second=0, microsecond=0), local.replace(hour=eh, minute=em, second=0, microsecond=0)
    if start == end:
        return None
    if start < end:
        inside = start <= local < end
        end_local = end
    else:
        inside = local >= start or local < end
        end_local = end if local < end else end + timedelta(days=1)
    return end_local.astimezone(ZoneInfo("UTC")) if inside else None


# ------------------------------------------------------------------------------------------ gates


def _defer(row: Outbox, until: datetime, reason: str) -> DeliveryResult:
    row.next_attempt_at = until
    row.last_error = f"deferred: {reason}"[:500]
    return DeliveryResult(row.id, "deferred", row.state, reason)


def _block(session: Session, row: Outbox, reason: str, flag: str | None = None) -> DeliveryResult:
    row.state = OutboxState.BLOCKED.value
    row.decision_reason = reason[:500]
    if flag:
        row.risk_flags = sorted(set(row.risk_flags or []) | {flag})
    audit(session, SYSTEM, "outbox.blocked", "outbox", row.id, reason=reason)
    return DeliveryResult(row.id, "blocked", row.state, reason)


def _gates(app: AppContext, session: Session, row: Outbox, cand: Candidate | None, now: datetime) -> DeliveryResult | None:
    cfg = app.settings
    if app.runtime.emergency_stop(session) or app.runtime.state(session) != SystemState.RUNNING:
        return _defer(row, now + timedelta(seconds=30), "system is paused/stopped")

    kind = OutboxKind(row.kind)
    # --- recipient & evidence checks (hard blocks; re-validated at send time, not just at creation)
    if kind == OutboxKind.SUPERVISOR_REPORT:
        if not row.recipient or row.recipient not in allowed_supervisor_phones(session, cfg):
            return _block(session, row, "Recipient is not an allow-listed supervisor", "UNKNOWN_RECIPIENT")
        if cand is None or not (
            cand.registration_evidence in {e.value for e in CONFIRMED_EVIDENCE}
            and cand.registration_status == RegistrationStatus.CONFIRMED.value
        ):
            return _block(session, row, "Registration is not confirmed by a human", "REGISTRATION_NOT_CONFIRMED")
        if cand.supervisor_notified:
            return _block(session, row, "Supervisor was already notified about this courier", "DUPLICATE_CONTENT")
    elif kind == OutboxKind.OPERATOR_ALERT:
        if not row.recipient or row.recipient not in allowed_operator_phones(cfg):
            return _block(session, row, "Recipient is not the configured operator", "UNKNOWN_RECIPIENT")
    else:
        if cand is None:
            return _block(session, row, "Candidate message without a candidate", "UNKNOWN_RECIPIENT")
        if cand.anonymized or cand.merged_into:
            return _block(session, row, "Candidate was anonymised or merged", "UNKNOWN_RECIPIENT")
        if row.channel == Channel.WHATSAPP.value and normalize_phone(row.recipient) != cand.phone_e164:
            return _block(session, row, "Recipient does not match the candidate's number", "UNKNOWN_RECIPIENT")
        if cand.status == CandidateStatus.CLOSED.value and kind in (OutboxKind.FOLLOW_UP, OutboxKind.INTERVIEW_REMINDER):
            return _block(session, row, "Candidate is closed")

    # --- pacing (operator alerts are exempt: they are how we tell a human something is wrong)
    if kind != OutboxKind.OPERATOR_ALERT:
        end = quiet_window_end(cfg, now)
        if end is not None:
            return _defer(row, end, "quiet hours")
        recent = session.scalar(
            select(func.count()).select_from(Outbox).where(
                Outbox.state.in_(_COUNTED), Outbox.sent_at >= now - timedelta(seconds=60)
            )
        ) or 0
        if recent >= cfg.outbound_per_minute:
            return _defer(row, now + timedelta(seconds=30), "global rate limit")
        if cand is not None and kind not in SYSTEM_KINDS:
            last = session.scalar(
                select(func.max(Outbox.sent_at)).where(Outbox.candidate_id == cand.candidate_id, Outbox.state.in_(_COUNTED))
            )
            if last and (now - last).total_seconds() < cfg.candidate_min_interval_seconds:
                wait = cfg.candidate_min_interval_seconds - (now - last).total_seconds()
                return _defer(row, now + timedelta(seconds=wait + 1), "per-candidate cooldown")
            day = session.scalar(
                select(func.count()).select_from(Outbox).where(
                    Outbox.candidate_id == cand.candidate_id, Outbox.state.in_(_COUNTED),
                    Outbox.sent_at >= now - timedelta(hours=24),
                )
            ) or 0
            if day >= cfg.candidate_max_per_day:
                return _defer(row, now + timedelta(hours=1), "per-candidate daily cap")
    return None


# ------------------------------------------------------------------------------------------ side effects


def apply_sent_effects(session: Session, row: Outbox, actor: Actor, now: datetime) -> None:
    """State changes that follow a message that REALLY went out (or a human attested it did)."""
    cand = session.get(Candidate, row.candidate_id) if row.candidate_id else None
    if cand is None:
        return
    kind = OutboxKind(row.kind)
    if kind not in SYSTEM_KINDS:
        record_outbound(session, cand, text=row.body, channel=Channel(row.channel), outbox_id=row.id)
        if cand.status == CandidateStatus.NEW.value:
            pipeline.transition(session, cand, CandidateStatus.CONTACTED, actor, "first message sent")
        if kind == OutboxKind.INTERVIEW_CONFIRMATION:
            # the interview exists only once its confirmation really went out
            interviews.confirm_pending(session, cand, actor)
        if kind == OutboxKind.REGISTRATION_LINK:
            if cand.registration_status == RegistrationStatus.NOT_STARTED.value:
                cand.registration_status = RegistrationStatus.LINK_SENT.value
            if cand.status in (CandidateStatus.CONTACTED.value, CandidateStatus.INTERVIEW_COMPLETED.value):
                pipeline.transition(
                    session, cand, CandidateStatus.REGISTRATION_PENDING, actor, "registration link sent",
                    next_action="Wait for the candidate to register",
                )
    elif kind == OutboxKind.SUPERVISOR_REPORT:
        cand.supervisor_notified = True
        cand.supervisor_notified_at = now
        if cand.status == CandidateStatus.REGISTERED.value:
            pipeline.transition(session, cand, CandidateStatus.SUPERVISOR_NOTIFIED, actor, "supervisor report sent",
                                next_action="Done")


# ------------------------------------------------------------------------------------------ main entry


def deliver(app: AppContext, outbox_id: int, *, now: datetime | None = None) -> DeliveryResult:
    now = now or utcnow()
    wa = app.whatsapp

    with app.db.session() as s:
        row = s.get(Outbox, outbox_id)
        if row is None:
            return DeliveryResult(outbox_id, "skipped", "MISSING")
        if row.state != OutboxState.APPROVED.value:
            return DeliveryResult(outbox_id, "skipped", row.state, "not approved")
        if row.next_attempt_at and row.next_attempt_at > now:
            return DeliveryResult(outbox_id, "deferred", row.state, "not due yet")
        cand = s.get(Candidate, row.candidate_id) if row.candidate_id else None

        gate = _gates(app, s, row, cand, now)
        if gate is not None:
            return gate

        # Kaspi has no send API: the operator copies the text into the Kaspi chat.
        if row.channel == Channel.KASPI.value:
            row.state = OutboxState.MANUAL_REQUIRED.value
            row.provider = f"kaspi:{app.kaspi.name}"
            row.sent_at = now  # for pacing statistics; real send is attested by the operator later
            audit(s, DELIVERY_AGENT, "outbox.manual", "outbox", row.id)
            return DeliveryResult(row.id, "manual", row.state, "copy into Kaspi chat, then press 'sent'")

        if not wa.can_send_automatically:
            out = wa.send_text(row.recipient or "", row.body, idempotency_key=row.idempotency_key)
            row.state = OutboxState.MANUAL_REQUIRED.value
            row.provider = wa.name
            row.manual_link = out.manual_link
            row.sent_at = now
            audit(s, DELIVERY_AGENT, "outbox.manual", "outbox", row.id)
            return DeliveryResult(row.id, "manual", row.state, "open the WhatsApp link and press Send")

        if wa.transmits_externally and not app.runtime.live_sending(s):
            row.state = OutboxState.DRY_RUN_SENT.value
            row.dry_run = True
            row.provider = wa.name
            row.sent_at = now
            row.last_error = None
            audit(s, DELIVERY_AGENT, "outbox.dry_run", "outbox", row.id)
            return DeliveryResult(row.id, "dry_run", row.state, "live sending is not armed; nothing was sent")

        if not outbox_svc.claim_for_send(s, row.id):
            return DeliveryResult(row.id, "skipped", row.state, "claimed by another worker")
        snapshot = dict(
            to=row.recipient or "", body=row.body, key=row.idempotency_key, kind=row.kind,
            name=(cand.full_name if cand else "") or "", city=(cand.city if cand else "") or "",
        )
    # <- transaction committed: the row is now SENDING in the database. Network I/O happens outside it.

    try:
        if snapshot["kind"] == OutboxKind.SUPERVISOR_REPORT.value:
            outcome = wa.send_report(
                snapshot["to"], full_name=snapshot["name"], city=snapshot["city"], body=snapshot["body"],
                idempotency_key=snapshot["key"],
            )
        else:
            outcome = wa.send_text(snapshot["to"], snapshot["body"], idempotency_key=snapshot["key"])
    except Exception as exc:  # noqa: BLE001
        # we cannot know whether the request went out -> UNKNOWN, never FAILED/retry
        log.exception("send raised for outbox %s", outbox_id)
        outcome = SendOutcome(OutboxState.UNKNOWN, wa.name, error=f"exception during send: {type(exc).__name__}")
    return _finish(app, outbox_id, outcome, now)


def _finish(app: AppContext, outbox_id: int, outcome: SendOutcome, now: datetime) -> DeliveryResult:
    alert: tuple[str, str] | None = None
    with app.db.session() as s:
        row = outbox_svc.get(s, outbox_id)
        row.provider = outcome.provider
        if outcome.state == OutboxState.SENT:
            row.state = OutboxState.SENT.value
            row.provider_message_id = outcome.provider_message_id
            row.sent_at = now
            row.last_error = None
            apply_sent_effects(s, row, DELIVERY_AGENT, now)
            audit(s, DELIVERY_AGENT, "outbox.sent", "outbox", row.id, provider=outcome.provider)
            result = DeliveryResult(row.id, "sent", row.state)
        elif outcome.state == OutboxState.FAILED:
            row.last_error = (outcome.error or "send failed")[:500]
            if outcome.retryable and row.attempts < MAX_AUTO_ATTEMPTS:
                delay = outcome.retry_after_seconds or min(30 * 2 ** max(row.attempts - 1, 0), 1800)
                row.state = OutboxState.APPROVED.value
                row.next_attempt_at = now + timedelta(seconds=delay)
                result = DeliveryResult(row.id, "retry", row.state, f"retry in {int(delay)}s: {row.last_error}")
            else:
                row.state = OutboxState.FAILED.value
                alert = (f"outbox-failed:{row.id}", f"Message #{row.id} could not be sent: {row.last_error}")
                result = DeliveryResult(row.id, "failed", row.state, row.last_error)
        else:  # UNKNOWN
            row.state = OutboxState.UNKNOWN.value
            row.last_error = (outcome.error or "delivery unknown")[:500]
            alert = (
                f"outbox-unknown:{row.id}",
                f"Message #{row.id}: delivery status UNKNOWN ({row.last_error}). It will NOT be re-sent automatically; "
                "check the chat and confirm in the dashboard.",
            )
            result = DeliveryResult(row.id, "unknown", row.state, row.last_error)
        if alert:
            audit(s, DELIVERY_AGENT, "outbox.problem", "outbox", row.id, state=row.state)
    if alert:
        notify(app, *alert)
    return result


def notify(app: AppContext, key: str, message: str, level: str = "error") -> None:
    with app.db.session() as s:
        al, is_new = alerts.raise_alert(s, key, message, level)
    if is_new and al is not None:
        alerts.post_webhook(app.settings.alert_webhook_url, al)


def deliver_due(app: AppContext, limit: int = 25, *, now: datetime | None = None) -> list[DeliveryResult]:
    now = now or utcnow()
    with app.db.session() as s:
        ids = list(
            s.scalars(
                select(Outbox.id)
                .where(
                    Outbox.state == OutboxState.APPROVED.value,
                    (Outbox.next_attempt_at.is_(None)) | (Outbox.next_attempt_at <= now),
                )
                .order_by(Outbox.id)
                .limit(limit)
            )
        )
    return [deliver(app, i, now=now) for i in ids]


# ------------------------------------------------------------------------------------------ human confirmations


def confirm_manual_sent(app: AppContext, session: Session, outbox_id: int, actor: Actor) -> Outbox:
    """Operator attests the message went out (copied into Kaspi chat / sent via wa.me link / UNKNOWN resolved)."""
    if not actor.is_human:
        raise HumanRequired("Only a human can confirm that a message was sent")
    row = outbox_svc.reconcile_as_sent(session, outbox_id, actor)
    apply_sent_effects(session, row, actor, utcnow())
    return row


_RANK = {OutboxState.SENT.value: 1, OutboxState.DELIVERED.value: 2, OutboxState.READ.value: 3}


def apply_delivery_status(session: Session, provider_message_id: str, status: str, error: str | None = None) -> Outbox | None:
    """WhatsApp webhook status callback. States only move forward; a late 'failed' is surfaced, never auto-resent."""
    row = session.scalar(select(Outbox).where(Outbox.provider_message_id == provider_message_id))
    if row is None:
        return None
    target = {"sent": OutboxState.SENT, "delivered": OutboxState.DELIVERED, "read": OutboxState.READ}.get(status)
    if target is not None:
        if _RANK.get(row.state, 0) < _RANK[target.value]:
            row.state = target.value
    elif status == "failed" and row.state in (OutboxState.SENT.value, OutboxState.DELIVERED.value):
        row.state = OutboxState.FAILED.value
        row.last_error = (error or "provider reported failed delivery")[:500]
        audit(session, SYSTEM, "outbox.delivery_failed", "outbox", row.id, error=error)
    return row
