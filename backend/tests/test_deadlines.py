"""Kaspi reply-deadline timer: levels, what starts/stops the clock, human sync, one alert per level, API and MCP."""

from __future__ import annotations

import asyncio
import uuid
from datetime import timedelta
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from mcp import Client
from sqlalchemy import select

from recruiter.actors import agent
from recruiter.agents.conversation import ConversationAgent
from recruiter.agents.supervisor import SupervisorAgent
from recruiter.api import create_api
from recruiter.enums import Channel, Mode
from recruiter.integrations.base import InboundEvent
from recruiter.mcp_server.server import build_server
from recruiter.models import Alert, AuditLog, Candidate, Outbox, utcnow
from recruiter.services import deadlines, delivery, ingest, stats
from recruiter.services import messages as msg_svc
from recruiter.services import outbox as outbox_svc

from .helpers import OP, cand_by_kid, make_app, make_candidate

TOKEN = "t0ken-for-deadline-tests-123456"
H = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def app(tmp_path):
    a = make_app(tmp_path, api_token=TOKEN)
    with a.db.session() as s:
        a.runtime.set_mode(s, Mode.MANUAL, OP)
    yield a
    a.db.dispose()


def apply(app, text: str = "Здравствуйте", *, kid: str = "K1", hours_ago: float = 0.0, name: str | None = None, ext: str | None = None):
    """A Kaspi application that arrived `hours_ago` hours ago (the adapter/operator supplied the real timestamp)."""
    ts = utcnow() - timedelta(hours=hours_ago) if hours_ago else None
    ev = InboundEvent(external_id=ext or f"ev-{uuid.uuid4().hex[:8]}", text=text, kaspi_candidate_id=kid, name=name, ts=ts)
    return ingest.ingest_events(app, [ev])


def deadline(app, kid: str = "K1"):
    cid = cand_by_kid(app, kid).id
    with app.db.session() as s:
        c = s.get(Candidate, cid)
        return deadlines.compute_many(s, app.settings, [c]).get(cid)


# ------------------------------------------------------------------------------------------ levels
@pytest.mark.parametrize(
    ("hours_ago", "level"),
    [(1, "ok"), (30, "ok"), (38, "soon"), (46, "urgent"), (50, "overdue")],
)
def test_level_follows_hours_left(app, hours_ago, level):
    apply(app, hours_ago=hours_ago)
    d = deadline(app)
    assert d is not None and d.level == level
    assert d.hours_left == pytest.approx(48 - hours_ago, abs=0.05)
    assert d.source == "event"  # the timestamp came with the event


def test_window_and_thresholds_are_configurable(tmp_path):
    a = make_app(tmp_path, kaspi_reply_deadline_hours=24.0, kaspi_deadline_warn_hours=6.0, kaspi_deadline_urgent_hours=1.0)
    try:
        apply(a, hours_ago=20)
        assert deadline(a).level == "soon" and deadline(a).hours_left == pytest.approx(4, abs=0.05)
    finally:
        a.db.dispose()


# ------------------------------------------------------------------------------------------ what starts the clock
def test_bare_application_without_text_starts_the_clock(app):
    apply(app, "(новая заявка)", kid="K9", name="Айдос Нуров")
    with app.db.session() as s:
        assert s.scalar(select(msg_svc.Message.id)) is None  # no chat message exists yet
    d = deadline(app, "K9")
    assert d is not None and d.source == "received" and d.hours_left == pytest.approx(48, abs=0.1)


def test_reingesting_or_a_later_message_never_restarts_the_clock(app):
    apply(app, hours_ago=40, ext="m1")
    first = deadline(app)
    apply(app, "Ещё вопрос", ext="m2")  # a fresh message now
    apply(app, "Здравствуйте", hours_ago=2, ext="m1")  # duplicate id: ignored
    assert deadline(app).started_at == first.started_at and deadline(app).level == "soon"


def test_a_bare_application_seen_again_later_keeps_its_original_start(app):
    apply(app, "(новая заявка)", kid="K9", name="Айдос Нуров", hours_ago=40, ext="bare-1")
    started = deadline(app, "K9").started_at
    apply(app, "(новая заявка)", kid="K9", name="Айдос Нуров", ext="bare-2")  # no message exists to anchor the clock
    d = deadline(app, "K9")
    assert d.started_at == started and d.level == "soon"


def test_an_older_timestamp_moves_the_clock_earlier_never_later(app):
    apply(app, ext="a")  # arrived just now
    assert deadline(app).source == "received"
    apply(app, "Вот ответ", hours_ago=30, ext="b")  # same candidate; the message is older than what we recorded
    d = deadline(app)
    assert d.hours_left == pytest.approx(18, abs=0.1)  # earliest evidence wins: safer to under- than over-estimate


def test_candidate_added_by_hand_has_no_kaspi_clock(app):
    cid = make_candidate(app)
    with app.db.session() as s:
        assert deadlines.compute_many(s, app.settings, [s.get(Candidate, cid)]) == {}


def test_legacy_rows_without_the_marker_fall_back_to_the_first_inbound_message(app):
    apply(app, hours_ago=20)
    cid = cand_by_kid(app).id
    with app.db.session() as s:
        c = s.get(Candidate, cid)
        state = dict(c.dialog_state or {})
        state.pop(deadlines.APPLIED_KEY, None)
        state.pop(deadlines.SOURCE_KEY, None)
        c.dialog_state = state
    d = deadline(app)
    assert d is not None and d.hours_left == pytest.approx(28, abs=0.1) and d.source == "received"


# ------------------------------------------------------------------------------------------ what stops the clock
def test_only_a_confirmed_kaspi_reply_stops_the_clock(app):
    apply(app, "Здравствуйте")
    ConversationAgent(app).process_pending()
    assert deadline(app) is not None  # a draft exists, nobody answered yet
    with app.db.session() as s:
        oid = s.scalar(select(Outbox.id))
        outbox_svc.approve(s, oid, OP)
    delivery.deliver_due(app)  # Kaspi has no send API: MANUAL_REQUIRED, the operator must paste it into the chat
    with app.db.session() as s:
        assert s.get(Outbox, oid).state == "MANUAL_REQUIRED"
    assert deadline(app) is not None  # approved but not yet sent: Kaspi still counts down
    with app.db.session() as s:
        delivery.confirm_manual_sent(app, s, oid, OP)
    assert deadline(app) is None


def test_closed_and_merged_candidates_are_not_tracked(app):
    apply(app, kid="K1")
    apply(app, kid="K2", name="Ерлан Серіков")
    with app.db.session() as s:
        s.get(Candidate, cand_by_kid(app, "K1").id).status = "CLOSED"
        s.get(Candidate, cand_by_kid(app, "K2").id).merged_into = "cnd_other"
    assert deadline(app, "K1") is None and deadline(app, "K2") is None


@pytest.mark.parametrize("status", ["REGISTERED", "SUPERVISOR_NOTIFIED"])
def test_finished_candidates_are_not_listed_as_overdue(app, status):
    apply(app, hours_ago=60)  # long past the window, but the person is already registered: nothing left to answer
    assert deadline(app).level == "overdue"
    with app.db.session() as s:
        s.get(Candidate, cand_by_kid(app).id).status = status
    assert deadline(app) is None
    with app.db.session() as s:
        assert deadlines.summary(s, app.settings)["items"] == []


# ------------------------------------------------------------------------------------------ human sync
def test_operator_sync_follows_the_countdown_in_the_kaspi_app(app):
    apply(app)  # we think 48 h are left
    with app.db.session() as s:
        c = s.get(Candidate, cand_by_kid(app).id)
        d = deadlines.set_remaining(s, app.settings, c, 30.0, OP)
        assert d.source == "operator" and d.hours_left == pytest.approx(30, abs=0.05)
    apply(app, "Ещё", hours_ago=40, ext="late-older-evidence")  # must not override what the human read from Kaspi
    d = deadline(app)
    assert d.source == "operator" and d.hours_left == pytest.approx(30, abs=0.1)
    with app.db.session() as s:
        assert s.scalar(select(AuditLog).where(AuditLog.action == "candidate.kaspi_timer_sync")) is not None


def test_sync_is_human_only_and_validated(app):
    apply(app)
    with app.db.session() as s:
        c = s.get(Candidate, cand_by_kid(app).id)
        with pytest.raises(PermissionError):
            deadlines.set_remaining(s, app.settings, c, 10.0, agent("conversation"))
        for bad in (-0.1, 48.5, 1000):
            with pytest.raises(ValueError):
                deadlines.set_remaining(s, app.settings, c, bad, OP)


def test_sync_refuses_a_candidate_that_was_already_answered(app):
    apply(app)
    with app.db.session() as s:
        c = s.get(Candidate, cand_by_kid(app).id)
        msg_svc.record_outbound(s, c, text="Здравствуйте!", channel=Channel.KASPI)
        with pytest.raises(ValueError):
            deadlines.set_remaining(s, app.settings, c, 10.0, OP)


# ------------------------------------------------------------------------------------------ alerts & pending tasks
def _alerts(app):
    with app.db.session() as s:
        return sorted((a.key.split(":", 2)[2], a.level) for a in s.scalars(select(Alert).where(Alert.key.like("reply-deadline:%"))))


def test_each_level_alerts_once_per_candidate_and_ok_stays_silent(app):
    apply(app, kid="OK", name="Тест Окей", hours_ago=2)
    apply(app, kid="SOON", name="Тест Скоро", hours_ago=38)
    sup = SupervisorAgent(app)
    sup.housekeeping()
    sup.housekeeping()  # a second pass must not repeat anything
    assert _alerts(app) == [("soon", "warning")]
    with app.db.session() as s:  # hours later the generic 30-minute alert de-duplication has long expired
        for a in s.scalars(select(Alert)):
            a.created_at = utcnow() - timedelta(hours=3)
    sup.housekeeping()
    assert _alerts(app) == [("soon", "warning")]  # still exactly one alert for that level

    def age(kid, hours):  # time passes: move the application time back
        with app.db.session() as s:
            c = s.get(Candidate, cand_by_kid(app, kid).id)
            st = dict(c.dialog_state)
            st[deadlines.APPLIED_KEY] = (utcnow() - timedelta(hours=hours)).isoformat()
            c.dialog_state = st

    age("SOON", 46)
    sup.housekeeping()
    age("SOON", 49)
    sup.housekeeping()
    sup.housekeeping()
    assert _alerts(app) == [("overdue", "error"), ("soon", "warning"), ("urgent", "error")]
    with app.db.session() as s:
        texts = {a.key: a.message for a in s.scalars(select(Alert).where(Alert.key.like("reply-deadline:%")))}
    assert any("estimate" in t for k, t in texts.items() if k.endswith(":soon"))  # tells the operator it is an estimate
    assert any("passed" in t for k, t in texts.items() if k.endswith(":overdue"))


def test_synced_timer_does_not_nag_about_being_an_estimate(app):
    apply(app, hours_ago=1)
    with app.db.session() as s:
        deadlines.set_remaining(s, app.settings, s.get(Candidate, cand_by_kid(app).id), 5.0, OP)
    SupervisorAgent(app).housekeeping()
    with app.db.session() as s:
        [a] = list(s.scalars(select(Alert).where(Alert.key.like("reply-deadline:%"))))
    assert a.key.endswith(":soon") and "estimate" not in a.message


def test_pending_tasks_list_the_urgent_ones_first(app):
    apply(app, kid="A", name="Ақ Мерзім", hours_ago=2)  # ok -> not listed
    apply(app, kid="B", name="Бұл Скоро", hours_ago=38)
    apply(app, kid="C", name="Ол Просрочен", hours_ago=60)
    with app.db.session() as s:
        items = [i for i in stats.pending_tasks(s, cfg=app.settings) if i["type"] == "reply_deadline"]
        assert [i["level"] for i in items] == ["overdue", "soon"]
        assert items[0]["priority"] == 1 and items[1]["priority"] == 2
        assert "PASSED" in items[0]["title"] and all("A" != i["candidate_id"] for i in items)
        # callers that pass no settings (older code paths) are unaffected
        assert not [i for i in stats.pending_tasks(s) if i["type"] == "reply_deadline"]


# ------------------------------------------------------------------------------------------ HTTP API
@pytest.fixture
def client(app):
    return TestClient(create_api(app, static_dir=app.settings.data_dir / "nodist"))


def test_api_exposes_deadlines_in_overview_candidates_outbox_and_own_endpoint(app, client):
    apply(app, kid="B", name="Бұл Скоро", hours_ago=38)
    apply(app, kid="C", name="Ол Просрочен", hours_ago=60)
    apply(app, kid="D", name="Ақ Мерзім", hours_ago=1)
    ConversationAgent(app).process_pending()

    ov = client.get("/api/overview", headers=H).json()["deadlines"]
    assert ov["window_hours"] == 48 and ov["counts"] == {"ok": 1, "soon": 1, "urgent": 0, "overdue": 1}
    assert [i["full_name"] for i in ov["items"]] == ["Ол Просрочен", "Бұл Скоро", "Ақ Мерзім"]  # most urgent first

    items = {i["full_name"]: i for i in client.get("/api/deadlines", headers=H).json()["items"]}
    assert items["Ол Просрочен"]["level"] == "overdue" and items["Ол Просрочен"]["hours_left"] < 0

    lst = {c["full_name"]: c for c in client.get("/api/candidates", headers=H).json()["items"]}
    assert lst["Бұл Скоро"]["reply_deadline"]["level"] == "soon"
    cid = lst["Бұл Скоро"]["candidate_id"]
    assert client.get(f"/api/candidates/{cid}", headers=H).json()["candidate"]["reply_deadline"]["level"] == "soon"

    drafts = client.get("/api/outbox", headers=H).json()
    assert drafts and all(d["reply_deadline"] is not None for d in drafts)  # the approver sees the urgency next to the draft


def test_api_sync_endpoint_is_operator_only_audited_and_validated(app, client):
    apply(app, hours_ago=1)
    cid = cand_by_kid(app).id
    url = f"/api/candidates/{cid}/kaspi-timer"
    assert client.post(url, json={"hours_left": 20}).status_code == 401
    ok = client.post(url, json={"hours_left": 20}, headers={**H, "X-Operator": quote("Нұрлан")})  # the dashboard percent-encodes names
    assert ok.status_code == 200 and ok.json()["reply_deadline"]["source"] == "operator"
    assert ok.json()["reply_deadline"]["hours_left"] == pytest.approx(20, abs=0.1)
    for bad in (-1, 49, "abc"):
        assert client.post(url, json={"hours_left": bad}, headers=H).status_code == 422
    assert client.post("/api/candidates/cnd_unknown/kaspi-timer", json={"hours_left": 5}, headers=H).status_code == 404
    with app.db.session() as s:
        row = s.scalar(select(AuditLog).where(AuditLog.action == "candidate.kaspi_timer_sync"))
        assert row is not None and row.actor == "human:Нұрлан"


# ------------------------------------------------------------------------------------------ MCP
def test_mcp_sees_deadlines_as_pending_tasks_but_cannot_change_the_timer(app):
    apply(app, kid="C", name="Ол Просрочен", hours_ago=60)

    async def go():
        async with Client(build_server(app)) as c:
            tools = {t.name for t in (await c.list_tools()).tools}
            res = await c.call_tool("get_pending_tasks", {})
            return tools, res.structured_content

    tools, out = asyncio.run(go())
    assert len(tools) == 14 and not any("timer" in t or "deadline" in t for t in tools)
    assert [t["level"] for t in out["tasks"] if t["type"] == "reply_deadline"] == ["overdue"]
