"""Ingestion, worker scheduler, recovery, task queue, health, backups and one end-to-end synthetic journey."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from recruiter.enums import InterviewStatus, Mode, SystemState
from recruiter.integrations.base import InboundEvent
from recruiter.models import Alert, Candidate, Heartbeat, Message, Outbox, Task, utcnow
from recruiter.services import delivery, health, ingest, stats
from recruiter.services import tasks as task_svc
from recruiter.worker.runner import ALERT_AFTER_FAILURES, Worker

from .helpers import OP, SLOTS, SUPERVISOR, cand_by_kid, make_app, outbox_rows


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float = 400.0) -> None:
        self.t += seconds


@pytest.fixture
def env(tmp_path):
    app = make_app(tmp_path)
    clock = Clock()
    worker = Worker(app, clock=clock, worker_id="test-worker")
    yield app, worker, clock
    app.db.dispose()


def run(worker, clock, n=1):
    last = {}
    for _ in range(n):
        last = worker.tick()
        clock.advance()
    return last


# ------------------------------------------------------------------------------------------ ingestion


def test_ingest_is_idempotent_and_acks_only_stored_events(env):
    app, _w, _c = env
    ev = InboundEvent(external_id="x1", text="Здравствуйте", kaspi_candidate_id="K1", name=None)
    r1 = ingest.ingest_events(app, [ev])
    r2 = ingest.ingest_events(app, [ev])
    assert (r1.new_messages, r1.new_candidates) == (1, 1)
    assert (r2.new_messages, r2.duplicates, r2.new_candidates) == (0, 1, 0)
    with app.db.session() as s:
        assert len(list(s.scalars(select(Message)))) == 1
        assert len(list(s.scalars(select(Candidate)))) == 1


def test_event_that_cannot_be_attached_is_not_acked_and_is_reported(env):
    app, _w, _c = env
    app.kaspi.push(external_id="orphan", text="привет")
    app.kaspi._queue[0].kaspi_candidate_id = None  # no id, no phone, no name
    res = ingest.poll_and_ingest(app)
    assert res.unattached == 1
    assert len(app.kaspi.poll()) == 1  # still waiting: nothing was lost
    with app.db.session() as s:
        assert s.scalar(select(Alert).where(Alert.key == "unattached:orphan")) is not None


def test_two_different_people_with_the_same_name_are_never_merged(env):
    app, _w, _c = env
    ingest.ingest_events(app, [InboundEvent("a1", "Здравствуйте", "KA", "Айдос Нуров")])
    ingest.ingest_events(app, [InboundEvent("b1", "Здравствуйте", "KB", "Айдос Нуров")])
    with app.db.session() as s:
        assert len(list(s.scalars(select(Candidate)))) == 2
        from recruiter.models import DuplicateFlag
        assert s.scalar(select(DuplicateFlag)) is not None  # flagged for a human, not merged


def test_same_person_by_phone_is_matched(env):
    app, _w, _c = env
    ingest.ingest_events(app, [InboundEvent("a1", "Здравствуйте", "KA", "Айдос Нуров", phone="8 701 111 22 33")])
    ingest.ingest_events(app, [InboundEvent("a2", "Ещё вопрос", None, None, phone="+77011112233")])
    with app.db.session() as s:
        assert len(list(s.scalars(select(Candidate)))) == 1


# ------------------------------------------------------------------------------------------ scheduler


def test_tick_processes_a_message_end_to_end(env):
    app, w, c = env
    with app.db.session() as s:
        app.runtime.set_mode(s, Mode.SEMI_AUTO, OP)
    app.kaspi.push(external_id="m1", text="Здравствуйте, хочу работать", kaspi_candidate_id="K1")
    out = run(w, c, 1)
    assert out["kaspi_poll"] == "ok" and out["conversation"] == "ok"
    run(w, c, 1)
    [o] = outbox_rows(app)
    assert o.kind == "GREETING_ASK_INFO" and o.state == "MANUAL_REQUIRED"  # Kaspi: the operator pastes it
    assert app.kaspi.poll() == []  # acknowledged


def test_paused_keeps_ingesting_but_agents_and_delivery_stop(env):
    app, w, c = env
    with app.db.session() as s:
        app.runtime.set_state(s, SystemState.PAUSED, OP)
    app.kaspi.push(external_id="m1", text="Здравствуйте", kaspi_candidate_id="K1")
    out = run(w, c, 2)
    assert cand_by_kid(app).status == "NEW"  # stored...
    assert outbox_rows(app) == []  # ...but nothing was drafted
    assert out["conversation"] == "skipped" and out["deliver"] == "skipped"
    with app.db.session() as s:
        assert len(list(s.scalars(select(Message)))) == 1
        app.runtime.set_state(s, SystemState.RUNNING, OP)
    run(w, c, 1)
    assert len(outbox_rows(app)) == 1  # resumes where it left off


def test_stopped_and_emergency_run_only_the_heartbeat(env):
    app, w, c = env
    with app.db.session() as s:
        app.runtime.trigger_emergency_stop(s, OP, "test")
    app.kaspi.push(external_id="m1", text="Здравствуйте", kaspi_candidate_id="K1")
    out = run(w, c, 1)
    assert out["heartbeat"] == "ok" and out["kaspi_poll"] == "skipped" and out["conversation"] == "skipped"
    assert len(app.kaspi.poll()) == 1
    with app.db.session() as s:
        assert s.get(Heartbeat, "worker") is not None


def test_failing_job_is_isolated_backed_off_and_alerted(env):
    app, w, c = env
    calls = {"n": 0}

    def boom():
        calls["n"] += 1
        raise RuntimeError("synthetic failure")

    w.jobs["conversation"].fn = boom
    first = w.tick()
    assert first["conversation"] == "failed" and first["heartbeat"] == "ok" and first["kaspi_poll"] == "ok"
    job = w.jobs["conversation"]
    gaps = []
    for _ in range(ALERT_AFTER_FAILURES + 1):
        c.t = job.next_at  # jump to the moment the retry is due
        w.tick()
        gaps.append(job.next_at - c.t)
    assert gaps == sorted(gaps) and gaps[-1] > gaps[0]  # exponential back-off
    with app.db.session() as s:
        assert s.scalar(select(Alert).where(Alert.key == "job-failing:conversation")) is not None
    w.jobs["conversation"].fn = lambda: None
    c.t = job.next_at
    assert w.tick()["conversation"] == "ok" and job.failures == 0  # recovers by itself


def test_stuck_sending_is_recovered_by_the_worker(env):
    app, w, c = env
    with app.db.session() as s:
        app.runtime.set_mode(s, Mode.SEMI_AUTO, OP)
    app.kaspi.push(external_id="m1", text="Здравствуйте", kaspi_candidate_id="K1")
    run(w, c, 1)
    with app.db.session() as s:
        o = s.scalar(select(Outbox))
        o.state, o.updated_at = "SENDING", utcnow() - timedelta(hours=1)  # simulated crash mid-send
    run(w, c, 1)
    assert outbox_rows(app)[0].state == "UNKNOWN"
    run(w, c, 2)
    assert outbox_rows(app)[0].state == "UNKNOWN"  # never re-sent automatically


def test_task_queue_runs_retries_and_dies_visibly(env):
    app, w, c = env
    with app.db.session() as s:
        app.runtime.set_mode(s, Mode.SEMI_AUTO, OP)
        task_svc.enqueue(s, "backup_now", dedupe_key="b1")
        task_svc.enqueue(s, "backup_now", dedupe_key="b1")  # deduped
        t = task_svc.enqueue(s, "process_candidate", {"candidate_id": "does-not-exist"}, max_attempts=2)
        tid = t.id
    for _ in range(3):
        run(w, c, 1)
        with app.db.session() as s:
            row = s.get(Task, tid)
            row.run_at = utcnow() - timedelta(seconds=1)  # skip the real-time back-off
    with app.db.session() as s:
        counts = task_svc.counts(s)
        assert counts["DONE"] == 1 and counts["DEAD"] == 1
        assert any(i["type"] == "dead_task" for i in stats.pending_tasks(s))
    assert list(app.settings.backup_dir.glob("recruiter-*.db"))


def test_backup_rotation_keeps_only_the_newest(env):
    app, _w, _c = env
    app.settings.backup_keep = 3
    base = utcnow()
    for i in range(6):
        health.make_backup(app, now=base + timedelta(seconds=i))
    files = health.list_backups(app.settings.backup_dir)
    assert len(files) == 3
    # a backup is a real, readable database
    import sqlite3
    con = sqlite3.connect(files[-1])
    assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    con.close()


def test_second_worker_is_refused(env):
    app, w, c = env
    w.tick()
    other = Worker(app, clock=c, worker_id="another")
    with pytest.raises(SystemExit):
        other.run_forever()
    assert other.other_worker_alive()


# ------------------------------------------------------------------------------------------ health


def test_health_report_is_honest(env):
    app, w, c = env
    h = health.check_system_health(app)
    assert h["database"]["reachable"] and h["database"]["integrity_ok"]
    assert h["capabilities"]["kaspi_official_api"] is False
    assert "Worker heartbeat is stale or missing — messages are not being processed" in h["warnings"]
    w.tick()
    h = health.check_system_health(app)
    assert h["worker"]["alive"] is True
    assert all("Worker heartbeat" not in x for x in h["warnings"])


def test_health_flags_unknown_delivery_and_emergency_stop(env):
    app, w, c = env
    with app.db.session() as s:
        app.runtime.trigger_emergency_stop(s, OP)
    h = health.check_system_health(app)
    assert any("EMERGENCY" in p for p in h["problems"]) and h["status"] != "ok"


# ------------------------------------------------------------------------------------------ end-to-end


def test_end_to_end_new_candidate_to_supervisor_report(env):
    """Synthetic courier: NEW -> CONTACTED -> INTERVIEW_SCHEDULED -> COMPLETED -> REGISTRATION_PENDING ->
    REGISTERED (human) -> SUPERVISOR_NOTIFIED, with every human gate exercised."""
    app, w, c = env
    with app.db.session() as s:
        app.runtime.set_mode(s, Mode.AUTO, OP)
        app.runtime.set_interview_slots_config(s, SLOTS, OP)
        app.runtime.set_registration_link(s, "https://example.test/register", OP, confirmed_by="supervisor")

    def operator_pastes_pending_kaspi_messages():
        """Kaspi has no send API: the operator copies each MANUAL_REQUIRED text into the chat and presses 'sent'."""
        with app.db.session() as s:
            ids = list(s.scalars(select(Outbox.id).where(Outbox.state == "MANUAL_REQUIRED")))
            for oid in ids:
                delivery.confirm_manual_sent(app, s, oid, OP)

    def say(text):
        app.kaspi.push(external_id=f"e{c.t}-{len(text)}", text=text, kaspi_candidate_id="K1")
        run(w, c, 2)
        operator_pastes_pending_kaspi_messages()

    say("Здравствуйте, хочу работать курьером")
    assert cand_by_kid(app).status == "CONTACTED"
    say("Меня зовут Данияр Серіков, Астана, на самокате")
    assert outbox_rows(app)[-1].kind == "INTERVIEW_PROPOSAL"
    say("1")
    assert cand_by_kid(app).status == "INTERVIEW_SCHEDULED"

    with app.db.session() as s:
        cand = s.get(Candidate, cand_by_kid(app).id)
        from recruiter.services import interviews
        interviews.record_attendance(s, cand, InterviewStatus.COMPLETED, OP)
    run(w, c, 2)
    operator_pastes_pending_kaspi_messages()
    st = cand_by_kid(app)
    assert st.status == "REGISTRATION_PENDING"
    assert any(o.kind == "REGISTRATION_LINK" and "https://example.test/register" in o.body for o in outbox_rows(app))

    say("Я зарегистрировался")
    assert cand_by_kid(app).status != "REGISTERED"  # a claim is not a registration
    assert not [o for o in outbox_rows(app) if o.kind == "SUPERVISOR_REPORT"]

    with app.db.session() as s:
        from recruiter.services import pipeline
        pipeline.confirm_registration(s, s.get(Candidate, st.id), OP)  # the human gate
    run(w, c, 3)
    final = cand_by_kid(app)
    assert final.status == "SUPERVISOR_NOTIFIED" and final.notified

    reports = [o for o in outbox_rows(app) if o.kind == "SUPERVISOR_REPORT"]
    assert len(reports) == 1 and reports[0].state in ("SENT", "DELIVERED")
    assert reports[0].body == "Зарегистрирован курьер ✅\n\nФИО: Данияр Серіков\n\nГород: Астана"
    assert app.whatsapp.sent and app.whatsapp.sent[0]["to"] == SUPERVISOR
    run(w, c, 3)
    assert len(app.whatsapp.sent) == 1  # exactly once
    with app.db.session() as s:
        assert stats.overview(s)["registered"] == 1
