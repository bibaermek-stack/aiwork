"""Delivery: dry-run, two-key arming, UNKNOWN handling, retries, supervisor-report gates, pacing, races."""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from recruiter.actors import MCP, HumanRequired, agent
from recruiter.enums import CandidateStatus, Channel, Mode, OutboxKind, OutboxState, SystemState
from recruiter.integrations.whatsapp import CloudApiWhatsApp, MockWhatsApp
from recruiter.kb.scripts import format_supervisor_report
from recruiter.models import Candidate, Message, Outbox, utcnow
from recruiter.services import alerts
from recruiter.services import delivery as dl
from recruiter.services import outbox as ob
from recruiter.services.dispatch import submit_message

from .helpers import OP, OPERATOR_PHONE, SUPERVISOR, make_app, make_candidate, make_settings, register

AG = agent("test")


def _submit(app, cid, *, kind=OutboxKind.FAQ_ANSWER, body="Спасибо за вопрос!", channel=Channel.KASPI, key=None, **kw):
    with app.db.session() as s:
        c = s.get(Candidate, cid)
        row = submit_message(
            app, s, kind=kind, body=body, idempotency_key=key or f"t:{cid}:{kind.value}:{body}", actor=AG, candidate=c,
            channel=channel, recipient=kw.pop("recipient", c.phone_e164 if channel == Channel.WHATSAPP else None),
            kb_texts=kw.pop("kb_texts", ["Спасибо за вопрос!"]), confidence=kw.pop("confidence", 0.95), **kw,
        )
        return row.id, row.state


def _row(app, oid):
    with app.db.session() as s:
        r = s.get(Outbox, oid)
        s.expunge(r)
        return r


def _approve(app, oid):
    with app.db.session() as s:
        ob.approve(s, oid, OP)


def _set_mode(app, mode):
    with app.db.session() as s:
        app.runtime.set_mode(s, mode, OP)


# ------------------------------------------------------------------ policy routing at submit time


def test_manual_mode_draft_waits_for_human(tmp_path):
    app = make_app(tmp_path)
    cid = make_candidate(app)
    oid, state = _submit(app, cid)
    assert state == OutboxState.PENDING_APPROVAL.value
    assert dl.deliver(app, oid).action == "skipped"  # nothing is sent without approval
    assert app.whatsapp.calls == 0


def test_auto_mode_sends_listed_kinds_and_still_asks_for_custom(tmp_path):
    app = make_app(tmp_path)
    cid = make_candidate(app)
    _set_mode(app, Mode.AUTO)
    assert _submit(app, cid, channel=Channel.WHATSAPP)[1] == OutboxState.APPROVED.value
    assert _submit(app, cid, kind=OutboxKind.CUSTOM, body="Произвольный текст", channel=Channel.WHATSAPP)[1] == OutboxState.PENDING_APPROVAL.value


def test_payment_request_draft_is_blocked_even_in_auto(tmp_path):
    app = make_app(tmp_path)
    cid = make_candidate(app)
    _set_mode(app, Mode.AUTO)
    _, state = _submit(app, cid, body="Переведите 5000 тг на карту для термосумки", kb_texts=["5000"])
    assert state == OutboxState.BLOCKED.value


def test_injection_in_inbound_forces_human_even_in_auto(tmp_path):
    app = make_app(tmp_path)
    cid = make_candidate(app)
    _set_mode(app, Mode.AUTO)
    assert _submit(app, cid, inbound_injection=True)[1] == OutboxState.PENDING_APPROVAL.value


def test_ungrounded_number_forces_human_even_in_auto(tmp_path):
    app = make_app(tmp_path)
    cid = make_candidate(app)
    _set_mode(app, Mode.AUTO)
    assert _submit(app, cid, body="Ставка 3000 тг за заказ", kb_texts=["Ставка 1500 тг"])[1] == OutboxState.PENDING_APPROVAL.value


# ------------------------------------------------------------------ Kaspi manual flow


def test_kaspi_message_becomes_manual_then_confirmed_by_operator(tmp_path):
    app = make_app(tmp_path)
    cid = make_candidate(app)
    oid, _ = _submit(app, cid)
    _approve(app, oid)
    res = dl.deliver(app, oid)
    assert res.action == "manual" and res.state == OutboxState.MANUAL_REQUIRED.value
    assert app.whatsapp.calls == 0  # Kaspi has no API: nothing is transmitted anywhere
    with app.db.session() as s:
        assert s.get(Candidate, cid).status == CandidateStatus.NEW.value  # not contacted until a human attests
        with pytest.raises(HumanRequired):
            dl.confirm_manual_sent(app, s, oid, MCP)
        dl.confirm_manual_sent(app, s, oid, OP)
    with app.db.session() as s:
        c = s.get(Candidate, cid)
        assert c.status == CandidateStatus.CONTACTED.value
        assert s.query(Message).filter_by(candidate_id=cid, direction="OUT").count() == 1


# ------------------------------------------------------------------ WhatsApp sends, retries, UNKNOWN


def test_auto_send_over_mock_whatsapp_records_effects(tmp_path):
    app = make_app(tmp_path)
    cid = make_candidate(app)
    _set_mode(app, Mode.AUTO)
    oid, _ = _submit(app, cid, channel=Channel.WHATSAPP)
    res = dl.deliver(app, oid)
    assert res.action == "sent" and len(app.whatsapp.sent) == 1
    assert dl.deliver(app, oid).action == "skipped"  # second call: already sent
    assert len(app.whatsapp.sent) == 1
    with app.db.session() as s:
        assert s.get(Candidate, cid).status == CandidateStatus.CONTACTED.value


def test_unknown_outcome_is_never_auto_resent(tmp_path):
    wa = MockWhatsApp(behavior="unknown")
    app = make_app(tmp_path, wa)
    cid = make_candidate(app)
    _set_mode(app, Mode.AUTO)
    oid, _ = _submit(app, cid, channel=Channel.WHATSAPP)
    assert dl.deliver(app, oid).action == "unknown"
    wa.behavior = "ok"  # even if the provider recovers, we must not blindly resend
    for _ in range(3):
        dl.deliver_due(app)
    assert wa.calls == 1 and _row(app, oid).state == OutboxState.UNKNOWN.value
    with app.db.session() as s:
        assert any(a.key == f"outbox-unknown:{oid}" for a in alerts.open_alerts(s))
        with pytest.raises(ValueError):
            ob.requeue(s, oid, OP)  # needs explicit confirmation that it was not delivered
        with pytest.raises(HumanRequired):
            ob.requeue(s, oid, MCP, confirm_not_delivered=True)
        ob.requeue(s, oid, OP, confirm_not_delivered=True)
    assert dl.deliver(app, oid).action == "sent" and wa.calls == 2  # human decision


def test_crash_while_sending_becomes_unknown_not_resent(tmp_path):
    app = make_app(tmp_path)
    cid = make_candidate(app)
    _set_mode(app, Mode.AUTO)
    oid, _ = _submit(app, cid, channel=Channel.WHATSAPP)
    with app.db.session() as s:
        assert ob.claim_for_send(s, oid)  # worker claimed, then died before recording an outcome
        s.get(Outbox, oid).updated_at = utcnow() - timedelta(minutes=10)
    with app.db.session() as s:
        assert ob.recover_stuck_sending(s, 120) == [oid]
    dl.deliver_due(app)
    assert app.whatsapp.calls == 0 and _row(app, oid).state == OutboxState.UNKNOWN.value


def test_definite_failure_is_retried_with_backoff_then_alerts(tmp_path):
    wa = MockWhatsApp(behavior="fail")
    app = make_app(tmp_path, wa)
    cid = make_candidate(app)
    _set_mode(app, Mode.AUTO)
    oid, _ = _submit(app, cid, channel=Channel.WHATSAPP)
    t0 = utcnow()
    first = dl.deliver(app, oid, now=t0)
    assert first.action == "retry"
    assert dl.deliver(app, oid, now=t0 + timedelta(seconds=5)).action == "deferred"  # backoff respected
    assert wa.calls == 1
    now = t0
    for _ in range(10):
        now += timedelta(hours=1)
        res = dl.deliver(app, oid, now=now)
        if res.action == "failed":
            break
    assert res.action == "failed" and _row(app, oid).attempts == dl.MAX_AUTO_ATTEMPTS
    with app.db.session() as s:
        assert any(a.key == f"outbox-failed:{oid}" for a in alerts.open_alerts(s))
    wa.behavior = "ok"
    assert dl.deliver_due(app, now=now + timedelta(hours=5)) == []  # FAILED is not picked up again automatically


def test_rate_limit_429_honours_retry_after(tmp_path):
    wa = MockWhatsApp(behavior="rate_limited")
    app = make_app(tmp_path, wa)
    cid = make_candidate(app)
    _set_mode(app, Mode.AUTO)
    oid, _ = _submit(app, cid, channel=Channel.WHATSAPP)
    t0 = utcnow()
    assert dl.deliver(app, oid, now=t0).action == "retry"
    assert _row(app, oid).next_attempt_at >= t0 + timedelta(seconds=59)


def test_two_threads_cannot_both_send(tmp_path):
    app = make_app(tmp_path)
    cid = make_candidate(app)
    _set_mode(app, Mode.AUTO)
    oid, _ = _submit(app, cid, channel=Channel.WHATSAPP)
    barrier, results = threading.Barrier(6), []

    def work():
        barrier.wait()
        results.append(dl.deliver(app, oid).action)

    ts = [threading.Thread(target=work) for _ in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert results.count("sent") == 1 and len(app.whatsapp.sent) == 1


# ------------------------------------------------------------------ dry-run & two-key arming (real Cloud provider)


def _cloud_app(tmp_path, counter, **over):
    def handler(request):
        counter.append(json.loads(request.content))
        return httpx.Response(200, json={"messages": [{"id": f"wamid.{len(counter)}"}]})

    cfg = make_settings(tmp_path, wa_cloud_token="tok", wa_phone_number_id="1", whatsapp_provider="cloud_api", **over)
    wa = CloudApiWhatsApp(cfg, client=httpx.Client(transport=httpx.MockTransport(handler)))
    return make_app(tmp_path, wa, wa_cloud_token="tok", wa_phone_number_id="1", whatsapp_provider="cloud_api", **over)


def test_cloud_provider_is_dry_run_until_both_keys_are_on(tmp_path):
    sent = []
    app = _cloud_app(tmp_path, sent)  # ALLOW_LIVE_SENDING not set
    cid = make_candidate(app)
    _set_mode(app, Mode.AUTO)
    oid, _ = _submit(app, cid, channel=Channel.WHATSAPP)
    res = dl.deliver(app, oid)
    assert res.action == "dry_run" and sent == [] and _row(app, oid).dry_run
    with app.db.session() as s:
        assert s.get(Candidate, cid).status == CandidateStatus.NEW.value  # a simulation changes nothing about the candidate
        with pytest.raises(PermissionError):
            app.runtime.set_live_sending(s, True, OP)  # key 1 (.env) missing
        with pytest.raises(PermissionError):
            app.runtime.set_live_sending(s, True, MCP)


def test_live_sending_needs_env_flag_and_dashboard_toggle(tmp_path):
    sent = []
    app = _cloud_app(tmp_path, sent, allow_live_sending=True)
    cid = make_candidate(app)
    _set_mode(app, Mode.AUTO)
    oid, _ = _submit(app, cid, channel=Channel.WHATSAPP)
    assert dl.deliver(app, oid).action == "dry_run"  # key 1 only: still a dry run
    oid2, _ = _submit(app, cid, channel=Channel.WHATSAPP, body="Второе сообщение", kb_texts=["Второе сообщение"])
    with app.db.session() as s:
        app.runtime.set_live_sending(s, True, OP)
    assert dl.deliver(app, oid2).action == "sent" and len(sent) == 1


# ------------------------------------------------------------------ supervisor report


def _report(app, cid, recipient=SUPERVISOR, key=None):
    with app.db.session() as s:
        c = s.get(Candidate, cid)
        row = submit_message(
            app, s, kind=OutboxKind.SUPERVISOR_REPORT, body=format_supervisor_report(c.full_name or "", c.city or ""),
            idempotency_key=key or f"report:{cid}", actor=AG, candidate=c, recipient=recipient, extra_allowed_texts=[c.full_name or ""],
        )
        return row.id, row.state


def test_report_blocked_when_registration_not_human_confirmed(tmp_path):
    app = make_app(tmp_path)
    cid = make_candidate(app)
    _set_mode(app, Mode.AUTO)
    oid, state = _report(app, cid)
    assert state == OutboxState.BLOCKED.value and "REGISTRATION_NOT_CONFIRMED" in _row(app, oid).risk_flags
    assert app.whatsapp.calls == 0


def test_report_blocked_for_non_allowlisted_recipient(tmp_path):
    app = make_app(tmp_path)
    cid = make_candidate(app)
    register(app, cid)
    _set_mode(app, Mode.AUTO)
    oid, state = _report(app, cid, recipient="+77019999999")
    assert state == OutboxState.BLOCKED.value and "UNKNOWN_RECIPIENT" in _row(app, oid).risk_flags


def test_report_sent_once_with_exact_format_and_state_transition(tmp_path):
    app = make_app(tmp_path)
    cid = make_candidate(app, name="Айдос Нуров", city="Астана")
    register(app, cid)
    _set_mode(app, Mode.AUTO)
    oid, state = _report(app, cid)
    assert state == OutboxState.APPROVED.value
    assert dl.deliver(app, oid).action == "sent"
    msg = app.whatsapp.sent[0]
    assert msg["to"] == SUPERVISOR and msg["kind"] == "report"
    assert msg["body"] == "Зарегистрирован курьер ✅\n\nФИО: Айдос Нуров\n\nГород: Астана"
    with app.db.session() as s:
        c = s.get(Candidate, cid)
        assert c.supervisor_notified and c.status == CandidateStatus.SUPERVISOR_NOTIFIED.value
        assert s.query(Message).filter_by(candidate_id=cid, direction="OUT").count() == 0  # not part of the candidate's dialog
    # same logical report again (same key) -> same row; a differently-keyed duplicate is refused at the gate
    oid_same, _ = _report(app, cid)
    assert oid_same == oid
    oid2, _ = _report(app, cid, key="report:again")
    with app.db.session() as s:
        s.get(Outbox, oid2).state = OutboxState.APPROVED.value  # even if a human force-approved it...
    assert dl.deliver(app, oid2).action == "blocked" and len(app.whatsapp.sent) == 1


def test_candidate_message_cannot_be_redirected_to_a_supervisor_number(tmp_path):
    app = make_app(tmp_path)
    cid = make_candidate(app)
    with app.db.session() as s:
        c = s.get(Candidate, cid)
        row = submit_message(app, s, kind=OutboxKind.FAQ_ANSWER, body="Привет", idempotency_key="x", actor=AG, candidate=c,
                             channel=Channel.WHATSAPP, recipient=SUPERVISOR, kb_texts=["Привет"], confidence=0.9)
        assert row.state == OutboxState.BLOCKED.value


def test_operator_alert_only_to_configured_operator(tmp_path):
    app = make_app(tmp_path)
    _set_mode(app, Mode.AUTO)
    with app.db.session() as s:
        ok = submit_message(app, s, kind=OutboxKind.OPERATOR_ALERT, body="Проверьте очередь", idempotency_key="a1", actor=AG,
                            recipient=OPERATOR_PHONE)
        bad = submit_message(app, s, kind=OutboxKind.OPERATOR_ALERT, body="Проверьте очередь", idempotency_key="a2", actor=AG,
                             recipient="+77015550000")
        assert ok.state == OutboxState.APPROVED.value and bad.state == OutboxState.BLOCKED.value


# ------------------------------------------------------------------ pacing & stops


def test_emergency_stop_defers_everything_and_only_human_clears_it(tmp_path):
    app = make_app(tmp_path)
    cid = make_candidate(app)
    _set_mode(app, Mode.AUTO)
    oid, _ = _submit(app, cid, channel=Channel.WHATSAPP)
    with app.db.session() as s:
        app.runtime.trigger_emergency_stop(s, OP, "test")
    assert dl.deliver(app, oid).action == "deferred" and app.whatsapp.calls == 0
    with app.db.session() as s:
        with pytest.raises(PermissionError):
            app.runtime.clear_emergency_stop(s, MCP)
        with pytest.raises(PermissionError):
            app.runtime.set_state(s, SystemState.RUNNING, OP)  # must clear the stop explicitly first
        app.runtime.clear_emergency_stop(s, OP)
        app.runtime.set_state(s, SystemState.RUNNING, OP)
    assert dl.deliver(app, oid, now=utcnow() + timedelta(minutes=5)).action == "sent"


def test_paused_system_does_not_send(tmp_path):
    app = make_app(tmp_path)
    cid = make_candidate(app)
    _set_mode(app, Mode.AUTO)
    oid, _ = _submit(app, cid, channel=Channel.WHATSAPP)
    with app.db.session() as s:
        app.runtime.set_state(s, SystemState.PAUSED, OP)
    assert dl.deliver(app, oid).action == "deferred" and app.whatsapp.calls == 0


def test_quiet_hours_defer_until_morning_local_time(tmp_path):
    app = make_app(tmp_path, quiet_hours_start="22:00", quiet_hours_end="08:00")
    cid = make_candidate(app)
    _set_mode(app, Mode.AUTO)
    oid, _ = _submit(app, cid, channel=Channel.WHATSAPP)
    night = datetime(2026, 12, 21, 21, 0, tzinfo=UTC)  # 02:00 in Asia/Almaty (UTC+5)
    assert dl.quiet_window_end(app.settings, night) == datetime(2026, 12, 22, 3, 0, tzinfo=UTC)
    assert dl.quiet_window_end(app.settings, datetime(2026, 12, 21, 7, 0, tzinfo=UTC)) is None  # 12:00 local
    assert dl.deliver(app, oid, now=night).action == "deferred" and app.whatsapp.calls == 0
    assert dl.deliver(app, oid, now=datetime(2026, 12, 22, 3, 1, tzinfo=UTC)).action == "sent"


def test_global_rate_limit(tmp_path):
    app = make_app(tmp_path, outbound_per_minute=2)
    cids = [make_candidate(app, name=f"Тест {i}", phone=f"+7701000010{i}") for i in range(3)]
    _set_mode(app, Mode.AUTO)
    t0 = utcnow()
    ids = [_submit(app, cid, channel=Channel.WHATSAPP)[0] for cid in cids]
    assert [dl.deliver(app, i, now=t0).action for i in ids] == ["sent", "sent", "deferred"]
    assert dl.deliver(app, ids[2], now=t0 + timedelta(seconds=61)).action == "sent"  # window passed


def test_per_candidate_cooldown_and_daily_cap(tmp_path):
    app = make_app(tmp_path, candidate_min_interval_seconds=30, candidate_max_per_day=2)
    cid = make_candidate(app)
    _set_mode(app, Mode.AUTO)
    t0 = utcnow()
    first = _submit(app, cid, channel=Channel.WHATSAPP, body="Первое", kb_texts=["Первое"])[0]
    second = _submit(app, cid, channel=Channel.WHATSAPP, body="Второе", kb_texts=["Второе"])[0]
    third = _submit(app, cid, channel=Channel.WHATSAPP, body="Третье", kb_texts=["Третье"])[0]
    assert dl.deliver(app, first, now=t0).action == "sent"
    assert dl.deliver(app, second, now=t0 + timedelta(seconds=5)).action == "deferred"  # cooldown
    assert dl.deliver(app, second, now=t0 + timedelta(seconds=40)).action == "sent"
    assert dl.deliver(app, third, now=t0 + timedelta(seconds=80)).action == "deferred"  # daily cap of 2 reached
    assert len(app.whatsapp.sent) == 2


# ------------------------------------------------------------------ webhook statuses


def test_delivery_status_only_moves_forward(tmp_path):
    app = make_app(tmp_path)
    cid = make_candidate(app)
    _set_mode(app, Mode.AUTO)
    oid, _ = _submit(app, cid, channel=Channel.WHATSAPP)
    dl.deliver(app, oid)
    mid = _row(app, oid).provider_message_id
    with app.db.session() as s:
        dl.apply_delivery_status(s, mid, "read")
        dl.apply_delivery_status(s, mid, "delivered")  # late, out-of-order
        assert s.get(Outbox, oid).state == OutboxState.READ.value
        assert dl.apply_delivery_status(s, "wamid.unknown", "read") is None


def test_late_failed_status_is_surfaced_not_resent(tmp_path):
    app = make_app(tmp_path)
    cid = make_candidate(app)
    _set_mode(app, Mode.AUTO)
    oid, _ = _submit(app, cid, channel=Channel.WHATSAPP)
    dl.deliver(app, oid)
    with app.db.session() as s:
        dl.apply_delivery_status(s, _row(app, oid).provider_message_id, "failed", "Undeliverable")
    assert _row(app, oid).state == OutboxState.FAILED.value
    dl.deliver_due(app)
    assert len(app.whatsapp.sent) == 1
