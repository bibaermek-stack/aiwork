"""Kaspi adapters, WhatsApp providers (Cloud API via httpx.MockTransport), webhook parsing."""

from __future__ import annotations

import hashlib
import hmac
import json

import httpx
import pytest

from recruiter.enums import OutboxState
from recruiter.integrations.kaspi import ManualInboxAdapter, MockKaspiAdapter, event_from_dict
from recruiter.integrations.whatsapp import (
    ClickToChatWhatsApp,
    CloudApiWhatsApp,
    MockWhatsApp,
    parse_webhook,
    verify_signature,
    wa_me_link,
)

from .helpers import make_settings

# ------------------------------------------------------------------ Kaspi


def test_manual_inbox_reads_acks_and_archives(tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "a.json").write_text(json.dumps([
        {"external_id": "k1", "name": "Айдос", "city": "Астана", "text": "Здравствуйте"},
        {"external_id": "k2", "kaspi_candidate_id": "K9", "text": "Ещё актуально?"},
    ]), encoding="utf-8")
    (inbox / "bad.json").write_text("{not json", encoding="utf-8")
    ad = ManualInboxAdapter(inbox)
    events = ad.poll()
    assert [e.external_id for e in events] == ["k1", "k2"]
    assert (inbox / "rejected" / "bad.json").exists() and ad.last_error
    assert (inbox / "a.json").exists()  # NOT moved until the DB confirms the data is stored
    ad.ack(events[:1])
    assert (inbox / "a.json").exists()  # the second event in the same file is still pending
    ad.ack(events[1:])
    assert not (inbox / "a.json").exists() and list((inbox / "processed").glob("*a.json"))


def test_inbox_item_validation():
    with pytest.raises(ValueError):
        event_from_dict({})
    ev = event_from_dict({"text": "hi"})
    assert ev.external_id.startswith("manual-")  # generated, so every pasted message is unique


def test_mock_kaspi_roundtrip():
    k = MockKaspiAdapter()
    k.push(external_id="m1", text="hello")
    evs = k.poll()
    assert len(evs) == 1
    k.ack(evs)
    assert k.poll() == []
    assert k.supports_send is False  # no pretend-API


# ------------------------------------------------------------------ WhatsApp


def _cloud(tmp_path, handler, **over):
    cfg = make_settings(tmp_path, wa_cloud_token="tok", wa_phone_number_id="123", wa_report_template_name="courier_registered", **over)
    return CloudApiWhatsApp(cfg, client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_cloud_success_payload(tmp_path):
    seen = {}

    def handler(request):
        seen["url"], seen["auth"], seen["body"] = str(request.url), request.headers["authorization"], json.loads(request.content)
        return httpx.Response(200, json={"messages": [{"id": "wamid.1"}]})

    out = _cloud(tmp_path, handler).send_text("+7 701 000 00 01", "привет", idempotency_key="k")
    assert out.state == OutboxState.SENT and out.provider_message_id == "wamid.1"
    assert seen["url"].endswith("/v21.0/123/messages") and seen["auth"] == "Bearer tok"
    assert seen["body"]["to"] == "77010000001" and seen["body"]["text"]["body"] == "привет"


def test_cloud_certain_not_sent_is_failed_and_retryable(tmp_path):
    def handler(request):
        raise httpx.ConnectError("refused", request=request)

    out = _cloud(tmp_path, handler).send_text("+77010000001", "x", idempotency_key="k")
    assert out.state == OutboxState.FAILED and out.retryable


@pytest.mark.parametrize("exc", [httpx.ReadTimeout, httpx.RemoteProtocolError, httpx.WriteTimeout])
def test_cloud_ambiguous_network_errors_are_unknown(tmp_path, exc):
    def handler(request):
        raise exc("lost", request=request)

    out = _cloud(tmp_path, handler).send_text("+77010000001", "x", idempotency_key="k")
    assert out.state == OutboxState.UNKNOWN  # may have been delivered: must never be auto-resent


@pytest.mark.parametrize("response", [httpx.Response(500), httpx.Response(502, text="bad gateway"), httpx.Response(200, json={})])
def test_cloud_server_errors_and_idless_200_are_unknown(tmp_path, response):
    assert _cloud(tmp_path, lambda r: response).send_text("+77010000001", "x", idempotency_key="k").state == OutboxState.UNKNOWN


def test_cloud_4xx_is_failed_not_retryable_except_429(tmp_path):
    bad = _cloud(tmp_path, lambda r: httpx.Response(400, json={"error": {"code": 131030, "message": "not allowed"}}))
    out = bad.send_text("+77010000001", "x", idempotency_key="k")
    assert out.state == OutboxState.FAILED and not out.retryable and "131030" in (out.error or "")
    limited = _cloud(tmp_path, lambda r: httpx.Response(429, headers={"retry-after": "7"}))
    out = limited.send_text("+77010000001", "x", idempotency_key="k")
    assert out.state == OutboxState.FAILED and out.retryable and out.retry_after_seconds == 7


def test_cloud_reengagement_falls_back_to_template(tmp_path):
    calls = []

    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        if body["type"] == "text":
            return httpx.Response(400, json={"error": {"code": 131047, "message": "Re-engagement message"}})
        return httpx.Response(200, json={"messages": [{"id": "wamid.T"}]})

    out = _cloud(tmp_path, handler).send_report("+77010000001", full_name="Айдос Нуров", city="Астана", body="x", idempotency_key="k")
    assert out.state == OutboxState.SENT and out.provider_message_id == "wamid.T"
    tpl = calls[1]["template"]
    assert tpl["name"] == "courier_registered"
    assert [p["text"] for p in tpl["components"][0]["parameters"]] == ["Айдос Нуров", "Астана"]


def test_cloud_reengagement_without_template_is_failed(tmp_path):
    cfg = make_settings(tmp_path, wa_cloud_token="tok", wa_phone_number_id="123")
    handler = lambda r: httpx.Response(400, json={"error": {"code": 131047, "message": "re-engagement"}})  # noqa: E731
    wa = CloudApiWhatsApp(cfg, client=httpx.Client(transport=httpx.MockTransport(handler)))
    out = wa.send_report("+77010000001", full_name="A", city="B", body="x", idempotency_key="k")
    assert out.state == OutboxState.FAILED and not out.retryable and "TEMPLATE" in (out.error or "")


def test_cloud_unconfigured_never_calls_network(tmp_path):
    cfg = make_settings(tmp_path)

    def handler(request):  # pragma: no cover - must not be reached
        raise AssertionError("network used while unconfigured")

    wa = CloudApiWhatsApp(cfg, client=httpx.Client(transport=httpx.MockTransport(handler)))
    out = wa.send_text("+77010000001", "x", idempotency_key="k")
    assert out.state == OutboxState.FAILED and not out.retryable


def test_click_to_chat_builds_link_and_never_sends():
    out = ClickToChatWhatsApp().send_text("+7 701 000 00 01", "Привет мир", idempotency_key="k")
    assert out.state == OutboxState.MANUAL_REQUIRED
    assert out.manual_link == wa_me_link("+77010000001", "Привет мир") and out.manual_link.startswith("https://wa.me/77010000001?text=")


def test_mock_whatsapp_behaviours():
    m = MockWhatsApp()
    assert m.send_text("+7", "a", idempotency_key="1").state == OutboxState.SENT and len(m.sent) == 1
    m.behavior = "unknown"
    assert m.send_text("+7", "a", idempotency_key="2").state == OutboxState.UNKNOWN and len(m.sent) == 1


# ------------------------------------------------------------------ webhooks


def test_signature_verification():
    body = b'{"x":1}'
    good = "sha256=" + hmac.new(b"secret", body, hashlib.sha256).hexdigest()
    assert verify_signature("secret", body, good)
    assert not verify_signature("secret", body, good[:-1] + "0")
    assert not verify_signature("secret", b'{"x":2}', good)
    assert not verify_signature("", body, good)  # no secret configured => reject, never "allow"
    assert not verify_signature("secret", body, None)
    assert not verify_signature("secret", body, "md5=abc")


def test_parse_webhook_messages_and_statuses():
    payload = {"entry": [{"changes": [{"value": {
        "contacts": [{"wa_id": "77011112233", "profile": {"name": "Айдос"}}],
        "messages": [{"id": "wamid.in1", "from": "77011112233", "type": "text", "text": {"body": "Здравствуйте"}},
                     {"id": "wamid.in2", "from": "77011112233", "type": "image"}],
        "statuses": [{"id": "wamid.out1", "status": "delivered", "recipient_id": "77010000001"},
                     {"id": "wamid.out2", "status": "failed", "errors": [{"title": "Undeliverable"}]}],
    }}]}]}
    inbound, statuses = parse_webhook(payload)
    assert len(inbound) == 1 and inbound[0].name == "Айдос" and inbound[0].text == "Здравствуйте"
    assert [(s.message_id, s.status) for s in statuses] == [("wamid.out1", "delivered"), ("wamid.out2", "failed")]
    assert statuses[1].error == "Undeliverable"
    assert parse_webhook({}) == ([], [])
