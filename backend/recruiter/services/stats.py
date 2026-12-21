"""Dashboard numbers, pending tasks and the daily summary. Read-only."""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import Settings
from ..enums import CandidateStatus, Direction, InterviewStatus, OutboxState
from ..kb import service as kb
from ..models import Alert, Candidate, Heartbeat, Interview, Message, Outbox, Task, utcnow
from . import deadlines
from . import tasks as task_svc

_SENT = [OutboxState.SENT.value, OutboxState.DELIVERED.value, OutboxState.READ.value]


def _count(s: Session, q) -> int:
    return int(s.scalar(q) or 0)


def overview(s: Session) -> dict[str, int]:
    by_status = {st.value: 0 for st in CandidateStatus}
    for status, n in s.execute(select(Candidate.status, func.count()).where(Candidate.merged_into.is_(None)).group_by(Candidate.status)):
        by_status[status] = n
    day_ago = utcnow() - timedelta(hours=24)
    total = sum(by_status.values())
    return {
        "total_candidates": total,
        "new": by_status[CandidateStatus.NEW.value],
        "contacted": by_status[CandidateStatus.CONTACTED.value],
        "interview_scheduled": by_status[CandidateStatus.INTERVIEW_SCHEDULED.value],
        "interview_completed": by_status[CandidateStatus.INTERVIEW_COMPLETED.value],
        "registration_pending": by_status[CandidateStatus.REGISTRATION_PENDING.value],
        "registered": by_status[CandidateStatus.REGISTERED.value] + by_status[CandidateStatus.SUPERVISOR_NOTIFIED.value],
        "supervisor_notified": by_status[CandidateStatus.SUPERVISOR_NOTIFIED.value],
        "needs_human_review": by_status[CandidateStatus.NEEDS_HUMAN_REVIEW.value],
        "closed": by_status[CandidateStatus.CLOSED.value],
        "messages_in_24h": _count(s, select(func.count()).select_from(Message).where(Message.direction == Direction.IN.value, Message.created_at >= day_ago)),
        "ai_processed_24h": _count(s, select(func.count()).select_from(Message).where(Message.direction == Direction.IN.value, Message.processed_at >= day_ago)),
        "replies_sent_24h": _count(s, select(func.count()).select_from(Outbox).where(Outbox.state.in_(_SENT), Outbox.sent_at >= day_ago)),
        "pending_approval": _count(s, select(func.count()).select_from(Outbox).where(Outbox.state == OutboxState.PENDING_APPROVAL.value)),
        "manual_send_required": _count(s, select(func.count()).select_from(Outbox).where(Outbox.state == OutboxState.MANUAL_REQUIRED.value)),
        "unknown_delivery": _count(s, select(func.count()).select_from(Outbox).where(Outbox.state == OutboxState.UNKNOWN.value)),
        "failed_messages": _count(s, select(func.count()).select_from(Outbox).where(Outbox.state == OutboxState.FAILED.value)),
        "blocked_messages_24h": _count(s, select(func.count()).select_from(Outbox).where(Outbox.state == OutboxState.BLOCKED.value, Outbox.created_at >= day_ago)),
        "open_alerts": _count(s, select(func.count()).select_from(Alert).where(Alert.acknowledged.is_(False))),
        "kb_gaps": len(kb.open_gaps(s)),
    }


def edit_rate(s: Session, days: int = 14) -> dict[str, float | int]:
    """How often humans change the AI draft before sending — a direct quality signal for the drafts."""
    since = utcnow() - timedelta(days=days)
    total = _count(s, select(func.count()).select_from(Outbox).where(Outbox.approved_by.is_not(None), Outbox.approved_at >= since, Outbox.approved_by != "policy:auto"))
    edited = _count(s, select(func.count()).select_from(Outbox).where(Outbox.edited_by_human.is_(True), Outbox.approved_at >= since))
    return {"human_approved": total, "edited": edited, "edit_rate": round(edited / total, 3) if total else 0.0}


def daily_statistics(s: Session, day: datetime | None = None) -> dict[str, object]:
    end = (day or utcnow())
    start = end - timedelta(hours=24)
    return {
        "from": start.isoformat(), "to": end.isoformat(),
        "new_candidates": _count(s, select(func.count()).select_from(Candidate).where(Candidate.created_at >= start)),
        "registered_confirmed": _count(s, select(func.count()).select_from(Candidate).where(Candidate.registered_at >= start)),
        "supervisor_reports_sent": _count(s, select(func.count()).select_from(Candidate).where(Candidate.supervisor_notified_at >= start)),
        "interviews_scheduled": _count(s, select(func.count()).select_from(Interview).where(Interview.created_at >= start)),
        "interviews_completed": _count(s, select(func.count()).select_from(Interview).where(Interview.status == InterviewStatus.COMPLETED.value, Interview.updated_at >= start)),
        "interview_no_show": _count(s, select(func.count()).select_from(Interview).where(Interview.status == InterviewStatus.NO_SHOW.value, Interview.updated_at >= start)),
        "messages_in": _count(s, select(func.count()).select_from(Message).where(Message.direction == Direction.IN.value, Message.created_at >= start)),
        "messages_out_sent": _count(s, select(func.count()).select_from(Outbox).where(Outbox.state.in_(_SENT), Outbox.sent_at >= start)),
        "overview": overview(s),
        "draft_edit_rate": edit_rate(s),
    }


def pending_tasks(s: Session, limit: int = 100, cfg: Settings | None = None) -> list[dict[str, object]]:
    """Everything a human has to look at, most urgent first."""
    items: list[dict[str, object]] = []
    for o in s.scalars(select(Outbox).where(Outbox.state == OutboxState.UNKNOWN.value)):
        items.append({"type": "delivery_unknown", "priority": 1, "outbox_id": o.id, "candidate_id": o.candidate_id,
                      "title": f"Delivery unknown for message #{o.id}: check the chat, then confirm", "created_at": o.updated_at})
    for c in s.scalars(select(Candidate).where(Candidate.status == CandidateStatus.NEEDS_HUMAN_REVIEW.value)):
        items.append({"type": "needs_human_review", "priority": 2, "candidate_id": c.candidate_id,
                      "title": f"{c.full_name or c.candidate_id}: {c.needs_human_reason or 'review needed'}", "created_at": c.updated_at})
    for o in s.scalars(select(Outbox).where(Outbox.state == OutboxState.PENDING_APPROVAL.value).order_by(Outbox.id)):
        items.append({"type": "approve_message", "priority": 3, "outbox_id": o.id, "candidate_id": o.candidate_id,
                      "title": f"Approve {o.kind} #{o.id}", "created_at": o.created_at})
    for o in s.scalars(select(Outbox).where(Outbox.state == OutboxState.MANUAL_REQUIRED.value).order_by(Outbox.id)):
        items.append({"type": "send_manually", "priority": 3, "outbox_id": o.id, "candidate_id": o.candidate_id,
                      "title": f"Send #{o.id} by hand and press 'sent'", "created_at": o.updated_at})
    for c in s.scalars(select(Candidate).where(Candidate.registration_status == "CLAIMED_BY_CANDIDATE", Candidate.status != CandidateStatus.REGISTERED.value)):
        items.append({"type": "verify_registration", "priority": 3, "candidate_id": c.candidate_id,
                      "title": f"Verify registration claimed by {c.full_name or c.candidate_id}", "created_at": c.updated_at})
    active_report = select(Outbox.candidate_id).where(
        Outbox.kind == "SUPERVISOR_REPORT",
        Outbox.state.not_in([OutboxState.BLOCKED.value, OutboxState.REJECTED.value, OutboxState.CANCELLED.value,
                             OutboxState.DRY_RUN_SENT.value]))
    for c in s.scalars(select(Candidate).where(
        Candidate.status == CandidateStatus.REGISTERED.value, Candidate.supervisor_notified.is_(False),
        Candidate.candidate_id.not_in(active_report),
    )):
        items.append({"type": "report_missing", "priority": 2, "candidate_id": c.candidate_id,
                      "title": f"{c.full_name or c.candidate_id} is registered but no supervisor report is in progress: "
                               "check the supervisor list, then press 'prepare report'", "created_at": c.updated_at})
    for o in s.scalars(select(Outbox).where(Outbox.state == OutboxState.FAILED.value)):
        items.append({"type": "failed_message", "priority": 4, "outbox_id": o.id, "title": f"Message #{o.id} failed: {o.last_error}", "created_at": o.updated_at})
    for g in kb.open_gaps(s, 20):
        items.append({"type": "kb_gap", "priority": 5, "gap_id": g.id, "title": f"Add an answer: «{g.question[:80]}» (asked {g.count}×)", "created_at": g.updated_at})
    for iv in s.scalars(select(Interview).where(Interview.status == InterviewStatus.SCHEDULED.value, Interview.scheduled_at < utcnow() - timedelta(hours=2))):
        items.append({"type": "mark_attendance", "priority": 4, "candidate_id": iv.candidate_id, "title": "Record interview attendance", "created_at": iv.scheduled_at})
    for t in s.scalars(select(Task).where(Task.state == "DEAD")):
        items.append({"type": "dead_task", "priority": 2, "task_id": t.id, "title": f"Task {t.type} failed permanently: {t.last_error}", "created_at": t.finished_at})
    if cfg is not None:
        for c, d in deadlines.awaiting(s, cfg):
            if d.level == "ok":
                continue
            title = (f"{c.full_name or c.candidate_id}: Kaspi reply deadline PASSED — answer in the Kaspi chat now"
                     if d.level == "overdue" else
                     f"{c.full_name or c.candidate_id}: ~{d.hours_left:.0f} h left to give the first Kaspi answer")
            items.append({"type": "reply_deadline", "priority": 1 if d.level in ("urgent", "overdue") else 2,
                          "candidate_id": c.candidate_id, "title": title, "created_at": d.due_at,
                          "level": d.level, "hours_left": round(d.hours_left, 2)})
    items.sort(key=lambda i: (i["priority"], str(i.get("created_at") or "")))
    return items[:limit]


def agent_status(s: Session, stale_seconds: float) -> list[dict[str, object]]:
    now = utcnow()
    out = []
    for h in s.scalars(select(Heartbeat).order_by(Heartbeat.component)):
        age = (now - h.ts).total_seconds()
        out.append({"component": h.component, "status": "stale" if age > stale_seconds else h.status, "age_seconds": round(age, 1), "detail": h.detail})
    return out


def queue_counts(s: Session) -> dict[str, int]:
    return task_svc.counts(s)
