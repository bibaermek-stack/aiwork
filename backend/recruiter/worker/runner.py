"""Background worker: scheduler + task queue consumer + heartbeat + automatic recovery.

Design rules:
  * every job runs in isolation: an exception is logged, backed off exponentially, alerted — never fatal;
  * the worker honours SystemState: RUNNING = everything, PAUSED = ingestion + monitoring only, STOPPED/emergency =
    heartbeat only;
  * all state lives in the database, so killing the process at any moment is safe (see `recover_*`);
  * `tick()` is deterministic (injectable clock) so the whole scheduler is unit-testable without sleeping.
"""

from __future__ import annotations

import logging
import os
import signal
import socket
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field

from ..agents.conversation import ConversationAgent
from ..agents.registration import RegistrationAgent
from ..agents.supervisor import SupervisorAgent
from ..app import AppContext, build_app
from ..config import get_settings
from ..enums import SystemState
from ..logging_setup import configure_logging
from ..services import delivery, health, ingest
from ..services import tasks as task_svc
from ..services.delivery import notify

log = logging.getLogger("recruiter.worker")

BACKOFF_BASE = 2.0
BACKOFF_MAX = 300.0
ALERT_AFTER_FAILURES = 3

# Job "scope": which system states may run the job.
ALWAYS, MONITOR, ACTIVE = "always", "monitor", "active"
#   ALWAYS  - heartbeat only (even STOPPED)
#   MONITOR - ingestion/monitoring: RUNNING and PAUSED
#   ACTIVE  - agents and delivery: RUNNING only


@dataclass
class Job:
    name: str
    every: float
    fn: Callable[[], object]
    scope: str = ACTIVE
    next_at: float = 0.0
    failures: int = 0
    runs: int = 0
    last_error: str | None = None
    last_ok_at: float | None = None
    results: list[object] = field(default_factory=list, repr=False)


class Worker:
    def __init__(self, app: AppContext, *, clock: Callable[[], float] = time.monotonic, worker_id: str | None = None):
        self.app = app
        self.clock = clock
        self.id = worker_id or f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"
        self.stop_event = threading.Event()
        self.conversation = ConversationAgent(app)
        self.registration = RegistrationAgent(app)
        self.supervisor = SupervisorAgent(app)
        cfg = app.settings
        self.jobs: dict[str, Job] = {j.name: j for j in [
            Job("heartbeat", cfg.heartbeat_seconds, self._job_heartbeat, ALWAYS),
            Job("kaspi_poll", cfg.kaspi_poll_seconds, lambda: ingest.poll_and_ingest(app), MONITOR),
            Job("recover", 30.0, self.supervisor.housekeeping, MONITOR),
            Job("conversation", max(cfg.worker_poll_seconds, 0.5), lambda: self.conversation.process_pending(), ACTIVE),
            Job("registration_links", 15.0, self.registration.offer_registration_links, ACTIVE),
            Job("supervisor_reports", 15.0, self.registration.report_registered, ACTIVE),
            Job("deliver", max(cfg.worker_poll_seconds, 0.5), lambda: delivery.deliver_due(app), ACTIVE),
            Job("tasks", max(cfg.worker_poll_seconds, 0.5), self._job_tasks, ACTIVE),
            Job("followups", 300.0, self.supervisor.followups, ACTIVE),
            Job("interview_reminders", 300.0, self.supervisor.interview_reminders, ACTIVE),
            Job("backup", 600.0, self._job_backup, MONITOR),
        ]}

    # ------------------------------------------------------------------------------------ state

    def _state(self) -> SystemState:
        with self.app.db.session() as s:
            if self.app.runtime.emergency_stop(s):
                return SystemState.STOPPED
            return self.app.runtime.state(s)

    @staticmethod
    def _allowed(scope: str, state: SystemState) -> bool:
        if scope == ALWAYS:
            return True
        if scope == MONITOR:
            return state in (SystemState.RUNNING, SystemState.PAUSED)
        return state == SystemState.RUNNING

    # ------------------------------------------------------------------------------------ scheduler

    def tick(self) -> dict[str, str]:
        """Run every job that is due once. Returns {job: ok|failed|skipped} for jobs that were due."""
        now = self.clock()
        try:
            state = self._state()
        except Exception:  # database temporarily unavailable
            log.exception("cannot read system state; skipping this tick")
            return {"*": "db-unavailable"}
        out: dict[str, str] = {}
        for job in self.jobs.values():
            if now < job.next_at:
                continue
            if not self._allowed(job.scope, state):
                job.next_at = now + job.every
                out[job.name] = "skipped"
                continue
            try:
                job.fn()
                job.runs += 1
                job.failures = 0
                job.last_error = None
                job.last_ok_at = now
                job.next_at = now + job.every
                out[job.name] = "ok"
            except Exception as exc:  # noqa: BLE001 - isolation is the point
                job.failures += 1
                job.last_error = f"{type(exc).__name__}: {exc}"[:300]
                delay = min(BACKOFF_MAX, BACKOFF_BASE * (2 ** (job.failures - 1)))
                job.next_at = now + max(job.every, delay)
                out[job.name] = "failed"
                log.exception("job %s failed (%d in a row), next try in %.0fs", job.name, job.failures, delay)
                if job.failures >= ALERT_AFTER_FAILURES:
                    try:
                        notify(self.app, f"job-failing:{job.name}",
                               f"Background job '{job.name}' keeps failing: {job.last_error}", "error")
                    except Exception:  # noqa: BLE001
                        log.exception("could not raise alert")
        return out

    # ------------------------------------------------------------------------------------ jobs

    def _job_heartbeat(self) -> None:
        state = self._state()
        detail = {
            "instance": self.id, "state": state.value,
            "jobs": {n: {"runs": j.runs, "failures": j.failures, "error": j.last_error} for n, j in self.jobs.items()},
        }
        failing = [n for n, j in self.jobs.items() if j.failures >= ALERT_AFTER_FAILURES]
        health.beat(self.app, "worker", "degraded" if failing else "ok", detail)
        for name, label in (("conversation", "conversation"), ("registration_links", "registration"),
                            ("supervisor_reports", "supervisor"), ("deliver", "delivery"), ("kaspi_poll", "kaspi")):
            j = self.jobs[name]
            health.beat(self.app, label, "error" if j.failures else ("idle" if state != SystemState.RUNNING and j.scope == ACTIVE else "ok"),
                        {"runs": j.runs, "error": j.last_error})

    def _job_backup(self) -> None:
        if self.app.db.is_sqlite and health.backup_due(self.app):
            path = health.make_backup(self.app)
            log.info("backup written: %s", path.name)

    def _job_tasks(self) -> None:
        for _ in range(20):
            with self.app.db.session() as s:
                task = task_svc.claim_next(s, self.id, list(self.handlers))
                if task is None:
                    return
                tid, ttype, payload = task.id, task.type, dict(task.payload or {})
            try:
                self.handlers[ttype](payload)
            except Exception as exc:  # noqa: BLE001
                with self.app.db.session() as s:
                    task_svc.fail(s, tid, f"{type(exc).__name__}: {exc}")
                log.exception("task %s (%s) failed", tid, ttype)
            else:
                with self.app.db.session() as s:
                    task_svc.complete(s, tid)

    @property
    def handlers(self) -> dict[str, Callable[[dict], object]]:
        return {
            "process_candidate": lambda p: self.conversation.process_candidate(p["candidate_id"]),
            "deliver_outbox": lambda p: delivery.deliver(self.app, int(p["outbox_id"])),
            "backup_now": lambda p: health.make_backup(self.app),
        }

    # ------------------------------------------------------------------------------------ lifecycle

    def other_worker_alive(self) -> bool:
        with self.app.db.session() as s:
            from ..models import Heartbeat, utcnow
            hb = s.get(Heartbeat, "worker")
            if hb is None:
                return False
            mine = (hb.detail or {}).get("instance") == self.id
            return not mine and (utcnow() - hb.ts).total_seconds() < self.app.settings.heartbeat_stale_seconds

    def run_forever(self, *, allow_multiple: bool = False) -> None:
        if not allow_multiple and self.other_worker_alive():
            raise SystemExit("Another worker is already running against this database (fresh heartbeat). Refusing to start a second one.")
        log.info("worker %s started", self.id)
        while not self.stop_event.is_set():
            self.tick()
            self.stop_event.wait(self.app.settings.worker_poll_seconds)
        try:
            health.beat(self.app, "worker", "stopped", {"instance": self.id})
        finally:
            log.info("worker %s stopped", self.id)

    def stop(self) -> None:
        self.stop_event.set()


def main() -> None:
    cfg = get_settings()
    configure_logging(cfg.log_level, cfg.data_dir / "logs")
    app = build_app(cfg)
    worker = Worker(app)

    def _sig(_signo: int, _frame: object) -> None:
        worker.stop()

    signal.signal(signal.SIGINT, _sig)
    signal.signal(signal.SIGTERM, _sig)
    worker.run_forever()


if __name__ == "__main__":  # pragma: no cover
    main()
