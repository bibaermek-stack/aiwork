"""Integration contracts."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from ..enums import OutboxState


@dataclass
class InboundEvent:
    """One inbound item from Kaspi Работа (a new application and/or a candidate chat message)."""

    external_id: str  # unique per message — makes ingestion idempotent
    text: str
    kaspi_candidate_id: str | None = None
    name: str | None = None
    phone: str | None = None
    city: str | None = None
    ts: datetime | None = None


@dataclass
class SendOutcome:
    """Result of one send attempt.

    SENT/DRY_RUN_SENT/MANUAL_REQUIRED: terminal for the router.
    FAILED  : we are CERTAIN the message was not sent (connection refused, 4xx) -> may be retried.
    UNKNOWN : the request may have reached the provider (timeout after write, 5xx, crash) -> NEVER auto-retried.
    """

    state: OutboxState
    provider: str
    provider_message_id: str | None = None
    error: str | None = None
    manual_link: str | None = None
    retry_after_seconds: float | None = None
    retryable: bool = True  # FAILED + retryable=False (e.g. HTTP 400 invalid number) is not auto-retried
    detail: dict[str, str] = field(default_factory=dict)


class KaspiAdapter(Protocol):
    name: str
    supports_send: bool  # False => outbound Kaspi messages are copied by the operator (MANUAL_REQUIRED)

    def poll(self) -> list[InboundEvent]: ...

    def ack(self, events: list[InboundEvent]) -> None: ...

    def health(self) -> dict[str, object]: ...


class WhatsAppProvider(Protocol):
    name: str
    can_send_automatically: bool
    transmits_externally: bool  # True => data leaves the machine => needs two-key live arming

    def send_text(self, to: str, body: str, *, idempotency_key: str) -> SendOutcome: ...

    def send_report(self, to: str, *, full_name: str, city: str, body: str, idempotency_key: str) -> SendOutcome: ...

    def health(self) -> dict[str, object]: ...
