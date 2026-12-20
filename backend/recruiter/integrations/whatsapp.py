"""WhatsApp providers: mock / click-to-chat (manual) / official Cloud API.

Unofficial libraries (Baileys, whatsapp-web.js, ...) are NOT used: they violate WhatsApp's terms and risk a ban.

Cloud API outcome mapping (the crux of "never send duplicates"):
  200 + message id                         -> SENT
  connection refused / DNS / connect timeout (request never reached the server) -> FAILED   (safe to retry)
  4xx (rejected)                           -> FAILED   (safe to retry after fixing the cause)
  read timeout / reset after the request was written / 5xx / unparsable 2xx      -> UNKNOWN  (NEVER auto-retried)
  error 131047 "re-engagement": free text is not allowed outside the 24h window -> use the approved template
"""

from __future__ import annotations

import hashlib
import hmac
import urllib.parse
from dataclasses import dataclass, field
from typing import Any

import httpx

from ..config import Settings
from ..enums import OutboxState
from ..safety import normalize_phone
from .base import SendOutcome

REENGAGEMENT_CODES = {131047, 131026}  # 131047: re-engagement message; verify against current Meta docs


def wa_me_link(phone: str, text: str) -> str:
    digits = "".join(ch for ch in phone if ch.isdigit())
    return f"https://wa.me/{digits}?text={urllib.parse.quote(text)}"


class ClickToChatWhatsApp:
    """Free and fully compliant: the operator opens a wa.me link with prefilled text and presses Send."""

    name = "click_to_chat"
    can_send_automatically = False
    transmits_externally = False

    def send_text(self, to: str, body: str, *, idempotency_key: str) -> SendOutcome:
        return SendOutcome(OutboxState.MANUAL_REQUIRED, self.name, manual_link=wa_me_link(to, body))

    def send_report(self, to: str, *, full_name: str, city: str, body: str, idempotency_key: str) -> SendOutcome:
        return self.send_text(to, body, idempotency_key=idempotency_key)

    def health(self) -> dict[str, object]:
        return {"provider": self.name, "automatic": False, "note": "operator presses Send in WhatsApp"}


@dataclass
class MockWhatsApp:
    """Records messages instead of sending. `behavior` simulates provider failures in tests."""

    name: str = "mock"
    can_send_automatically: bool = True
    transmits_externally: bool = False
    behavior: str = "ok"  # ok | fail | unknown | rate_limited
    sent: list[dict[str, Any]] = field(default_factory=list)
    calls: int = 0

    def _send(self, to: str, body: str, key: str, kind: str) -> SendOutcome:
        self.calls += 1
        if self.behavior == "fail":
            return SendOutcome(OutboxState.FAILED, self.name, error="mock: connection refused")
        if self.behavior == "rate_limited":
            return SendOutcome(OutboxState.FAILED, self.name, error="mock: 429", retry_after_seconds=60)
        if self.behavior == "unknown":
            return SendOutcome(OutboxState.UNKNOWN, self.name, error="mock: timed out after request was written")
        mid = f"mock-{len(self.sent) + 1}"
        self.sent.append({"to": to, "body": body, "key": key, "kind": kind, "id": mid})
        return SendOutcome(OutboxState.SENT, self.name, provider_message_id=mid)

    def send_text(self, to: str, body: str, *, idempotency_key: str) -> SendOutcome:
        return self._send(to, body, idempotency_key, "text")

    def send_report(self, to: str, *, full_name: str, city: str, body: str, idempotency_key: str) -> SendOutcome:
        return self._send(to, body, idempotency_key, "report")

    def health(self) -> dict[str, object]:
        return {"provider": self.name, "automatic": True, "note": "simulation only", "sent": len(self.sent)}


class CloudApiWhatsApp:
    name = "cloud_api"
    can_send_automatically = True
    transmits_externally = True

    def __init__(self, settings: Settings, client: httpx.Client | None = None):
        self.cfg = settings
        self._client = client

    @property
    def configured(self) -> bool:
        return bool(self.cfg.wa_cloud_token and self.cfg.wa_phone_number_id)

    def _http(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(timeout=httpx.Timeout(20.0, connect=8.0))
        return self._client

    @property
    def _url(self) -> str:
        c = self.cfg
        return f"{c.wa_graph_base.rstrip('/')}/{c.wa_api_version}/{c.wa_phone_number_id}/messages"

    def _post(self, payload: dict[str, Any]) -> SendOutcome:
        if not self.configured:
            return SendOutcome(
                OutboxState.FAILED, self.name, error="WA_CLOUD_TOKEN / WA_PHONE_NUMBER_ID not configured", retryable=False
            )
        headers = {"Authorization": f"Bearer {self.cfg.wa_cloud_token}", "Content-Type": "application/json"}
        try:
            resp = self._http().post(self._url, json=payload, headers=headers)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
            # the request never left this machine => certain NOT delivered
            return SendOutcome(OutboxState.FAILED, self.name, error=f"not sent: {type(exc).__name__}")
        except httpx.HTTPError as exc:
            # may have been written/processed => unknown
            return SendOutcome(OutboxState.UNKNOWN, self.name, error=f"outcome unknown: {type(exc).__name__}")

        body: dict[str, Any] = {}
        try:
            parsed = resp.json()
            body = parsed if isinstance(parsed, dict) else {}
        except ValueError:
            pass

        if resp.status_code == 200:
            msgs = body.get("messages") or []
            if msgs and isinstance(msgs[0], dict) and msgs[0].get("id"):
                return SendOutcome(OutboxState.SENT, self.name, provider_message_id=str(msgs[0]["id"]))
            return SendOutcome(OutboxState.UNKNOWN, self.name, error="200 without a message id")
        if resp.status_code >= 500:
            return SendOutcome(OutboxState.UNKNOWN, self.name, error=f"server error {resp.status_code}")

        err = body.get("error") if isinstance(body.get("error"), dict) else {}
        code = int(err.get("code", 0) or 0)
        msg = str(err.get("message", ""))[:200]
        retry_after = None
        if resp.status_code == 429:
            try:
                retry_after = float(resp.headers.get("retry-after", "60"))
            except ValueError:
                retry_after = 60.0
        detail = {"code": str(code)} if code else {}
        return SendOutcome(
            OutboxState.FAILED, self.name, error=f"HTTP {resp.status_code} code={code} {msg}".strip(),
            retry_after_seconds=retry_after, retryable=resp.status_code == 429, detail=detail,
        )

    @staticmethod
    def _to(phone: str) -> str:
        p = normalize_phone(phone) or phone
        return "".join(ch for ch in p if ch.isdigit())

    def send_text(self, to: str, body: str, *, idempotency_key: str) -> SendOutcome:
        return self._post(
            {"messaging_product": "whatsapp", "to": self._to(to), "type": "text", "text": {"body": body, "preview_url": False}}
        )

    def send_template_report(self, to: str, full_name: str, city: str) -> SendOutcome:
        c = self.cfg
        if not c.wa_report_template_name:
            return SendOutcome(
                OutboxState.FAILED, self.name,
                error="Free text needs an open 24h window; set WA_REPORT_TEMPLATE_NAME to an approved template",
                retryable=False,
            )
        payload = {
            "messaging_product": "whatsapp", "to": self._to(to), "type": "template",
            "template": {
                "name": c.wa_report_template_name,
                "language": {"code": c.wa_report_template_lang},
                "components": [{
                    "type": "body",
                    "parameters": [{"type": "text", "text": full_name}, {"type": "text", "text": city}],
                }],
            },
        }
        return self._post(payload)

    def send_report(self, to: str, *, full_name: str, city: str, body: str, idempotency_key: str) -> SendOutcome:
        out = self.send_text(to, body, idempotency_key=idempotency_key)
        if out.state == OutboxState.FAILED and out.detail.get("code") and int(out.detail["code"]) in REENGAGEMENT_CODES:
            return self.send_template_report(to, full_name, city)  # the first attempt was rejected: safe to try template
        return out

    def health(self) -> dict[str, object]:
        return {
            "provider": self.name, "automatic": True, "configured": self.configured,
            "template_configured": bool(self.cfg.wa_report_template_name),
            "webhook_secret_configured": bool(self.cfg.wa_app_secret),
        }


# --------------------------------------------------------------------------------------------- webhooks


def verify_signature(app_secret: str, raw_body: bytes, header: str | None) -> bool:
    """Validate Meta's `X-Hub-Signature-256: sha256=<hex>` header (constant-time compare)."""
    if not app_secret or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.split("=", 1)[1])


@dataclass
class WebhookStatus:
    message_id: str
    status: str  # sent | delivered | read | failed
    recipient: str | None = None
    error: str | None = None


@dataclass
class WebhookInbound:
    message_id: str
    from_phone: str
    text: str
    name: str | None = None


def parse_webhook(payload: dict[str, Any]) -> tuple[list[WebhookInbound], list[WebhookStatus]]:
    inbound: list[WebhookInbound] = []
    statuses: list[WebhookStatus] = []
    for entry in payload.get("entry", []) or []:
        for change in entry.get("changes", []) or []:
            value = change.get("value", {}) or {}
            names = {c.get("wa_id"): (c.get("profile") or {}).get("name") for c in value.get("contacts", []) or []}
            for m in value.get("messages", []) or []:
                if m.get("type") == "text":
                    sender = str(m.get("from", ""))
                    inbound.append(
                        WebhookInbound(str(m.get("id", "")), sender, (m.get("text") or {}).get("body", ""), names.get(sender))
                    )
            for s in value.get("statuses", []) or []:
                errs = s.get("errors") or []
                statuses.append(
                    WebhookStatus(
                        str(s.get("id", "")), str(s.get("status", "")), s.get("recipient_id"),
                        (errs[0].get("title") if errs and isinstance(errs[0], dict) else None),
                    )
                )
    return inbound, statuses
