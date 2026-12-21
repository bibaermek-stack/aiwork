"""DB-backed task queue with atomic claim, exponential backoff and stale-lock recovery.

Handlers MUST be idempotent: a task may run more than once after a crash. (Outbound sending is protected
separately by the outbox state machine, so a re-run task can never send a message twice.)
"""

from __future__ import annotations

import random
from datetime import timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..enums import TaskState
from ..models import Task, utcnow

BACKOFF_BASE = 5.0
BACKOFF_MAX = 15 * 60.0


def enqueue(
    session: Session,
    type_: str,
    payload: dict[str, Any] | None = None,
    *,
    run_in: float = 0.0,
    dedupe_key: str | None = None,
    max_attempts: int = 5,
) -> Task | None:
    """Add a task. With a dedupe_key an identical pending/finished task is not added twice (returns the old one)."""
    if dedupe_key:
        existing = session.scalar(select(Task).where(Task.dedupe_key == dedupe_key))
        if existing is not None:
            return existing
    task = Task(
        type=type_,
        payload=payload or {},
        run_at=utcnow() + timedelta(seconds=run_in),
        dedupe_key=dedupe_key,
        max_attempts=max_attempts,
    )
    try:
        with session.begin_nested():
            session.add(task)
            session.flush()
    except IntegrityError:
        return session.scalar(select(Task).where(Task.dedupe_key == dedupe_key))
    return task


def claim_next(session: Session, worker_id: str, types: list[str] | None = None) -> Task | None:
    """Atomically claim the next due task (safe with several workers)."""
    now = utcnow()
    for _ in range(5):
        q = select(Task.id).where(Task.state.in_([TaskState.PENDING.value, TaskState.FAILED.value]), Task.run_at <= now)
        if types:
            q = q.where(Task.type.in_(types))
        task_id = session.scalar(q.order_by(Task.run_at, Task.id).limit(1))
        if task_id is None:
            return None
        res = session.execute(
            update(Task)
            .where(Task.id == task_id, Task.state.in_([TaskState.PENDING.value, TaskState.FAILED.value]))
            .values(state=TaskState.RUNNING.value, locked_by=worker_id, locked_at=now, attempts=Task.attempts + 1)
        )
        if res.rowcount == 1:
            session.flush()
            session.expire_all()
            return session.get(Task, task_id)
    return None


def complete(session: Session, task_id: int) -> None:
    session.execute(
        update(Task).where(Task.id == task_id).values(state=TaskState.DONE.value, finished_at=utcnow(), locked_by=None)
    )


def fail(session: Session, task_id: int, error: str, *, retry: bool = True) -> TaskState:
    task = session.get(Task, task_id)
    if task is None:
        return TaskState.DEAD
    task.last_error = error[:2000]
    task.locked_by = None
    if retry and task.attempts < task.max_attempts:
        delay = min(BACKOFF_MAX, BACKOFF_BASE * (2 ** (task.attempts - 1)))
        # Retry jitter only; not a security-sensitive random value.
        delay *= 1 + random.uniform(0, 0.25)  # nosec B311
        task.state = TaskState.FAILED.value
        task.run_at = utcnow() + timedelta(seconds=delay)
    else:
        task.state = TaskState.DEAD.value
        task.finished_at = utcnow()
    session.flush()
    return TaskState(task.state)


def recover_stale(session: Session, stale_seconds: int) -> int:
    """Tasks stuck in RUNNING (worker crashed) go back to PENDING."""
    cutoff = utcnow() - timedelta(seconds=stale_seconds)
    res = session.execute(
        update(Task)
        .where(Task.state == TaskState.RUNNING.value, Task.locked_at < cutoff)
        .values(state=TaskState.PENDING.value, locked_by=None, last_error="recovered after stale lock")
    )
    return res.rowcount or 0


def requeue_dead(session: Session, task_id: int) -> None:
    session.execute(
        update(Task).where(Task.id == task_id, Task.state == TaskState.DEAD.value).values(
            state=TaskState.PENDING.value, attempts=0, run_at=utcnow(), finished_at=None
        )
    )


def counts(session: Session) -> dict[str, int]:
    from sqlalchemy import func

    rows = session.execute(select(Task.state, func.count()).group_by(Task.state)).all()
    out = {s.value: 0 for s in TaskState}
    for state, n in rows:
        out[state] = n
    return out
