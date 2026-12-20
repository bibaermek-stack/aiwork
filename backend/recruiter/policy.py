"""Deterministic policy engine: decides whether a drafted message may be sent without a human click.

The LLM never decides this. It only proposes text; this module looks at the *mode*, the message *kind*, the
*risk flags* and the *confidence* and returns AUTO_SEND / NEEDS_APPROVAL / BLOCK with a human-readable reason.

Hard guards apply in every mode, including AUTO:
* emergency stop / STOPPED system state                -> BLOCK
* a draft that asks the candidate for money/deposit      -> BLOCK
* a draft containing sensitive data (codes, cards...)    -> BLOCK
* supervisor report without confirmed registration       -> BLOCK
* recipient is not an allow-listed supervisor            -> BLOCK
* ungrounded numbers, injection, low confidence, no verified KB source, CUSTOM text -> NEEDS_APPROVAL
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .enums import Decision, Mode, OutboxKind, RiskFlag, SystemState
from .kb.grounding import ungrounded_numbers
from .safety import draft_requests_payment, redact_secrets

# Flags that make a message impossible to send at all (even with a human click): fix or rewrite instead.
BLOCKING_FLAGS = {
    RiskFlag.PAYMENT_REQUEST.value,
    RiskFlag.SENSITIVE_DATA.value,
    RiskFlag.UNKNOWN_RECIPIENT.value,
    RiskFlag.REGISTRATION_NOT_CONFIRMED.value,
    RiskFlag.DUPLICATE_CONTENT.value,
}
# Flags that only force a human to look at the message first.
APPROVAL_FLAGS = {
    RiskFlag.UNVERIFIED_NUMBER.value,
    RiskFlag.LOW_CONFIDENCE.value,
    RiskFlag.INJECTION_SUSPECTED.value,
    RiskFlag.NO_VERIFIED_SOURCE.value,
}
# Kinds whose content depends on KB facts: they need a verified source and sufficient confidence to be auto-sent.
KB_DEPENDENT_KINDS = {
    OutboxKind.FAQ_ANSWER.value,
    OutboxKind.JOB_CONDITIONS.value,
    OutboxKind.REGISTRATION_HELP.value,
}


@dataclass
class PolicyResult:
    decision: Decision
    reason: str
    flags: list[str] = field(default_factory=list)

    @property
    def auto(self) -> bool:
        return self.decision == Decision.AUTO_SEND


def assess_draft(
    body: str,
    *,
    kb_texts: list[str] | None = None,
    candidate_text: str = "",
    extra_allowed_texts: list[str] | None = None,
    inbound_injection: bool = False,
    kind: OutboxKind | None = None,
) -> list[str]:
    """Compute risk flags for an outgoing draft."""
    flags: set[str] = set()
    allowed = list(kb_texts or []) + list(extra_allowed_texts or []) + [candidate_text]
    if ungrounded_numbers(body, *allowed):
        flags.add(RiskFlag.UNVERIFIED_NUMBER.value)
    if draft_requests_payment(body):
        flags.add(RiskFlag.PAYMENT_REQUEST.value)
    _, secret_flags = redact_secrets(body, strict=False)
    if secret_flags:
        flags.add(RiskFlag.SENSITIVE_DATA.value)
    if inbound_injection:
        flags.add(RiskFlag.INJECTION_SUSPECTED.value)
    if kind is not None and kind.value in KB_DEPENDENT_KINDS and not kb_texts:
        flags.add(RiskFlag.NO_VERIFIED_SOURCE.value)
    return sorted(flags)


def decide(
    *,
    mode: Mode,
    kind: OutboxKind,
    flags: list[str] | None = None,
    confidence: float | None = None,
    auto_kinds: set[str] | None = None,
    min_confidence: float = 0.75,
    emergency_stop: bool = False,
    system_state: SystemState = SystemState.RUNNING,
) -> PolicyResult:
    fl = set(flags or [])

    if emergency_stop or system_state == SystemState.STOPPED:
        return PolicyResult(Decision.BLOCK, "System is stopped (emergency stop / STOPPED state)", sorted(fl))

    blocking = fl & BLOCKING_FLAGS
    if blocking:
        return PolicyResult(Decision.BLOCK, "Blocked by policy: " + ", ".join(sorted(blocking)), sorted(fl))

    if (
        kind.value in KB_DEPENDENT_KINDS
        and confidence is not None
        and confidence < min_confidence
    ):
        fl.add(RiskFlag.LOW_CONFIDENCE.value)

    needs = fl & APPROVAL_FLAGS
    if needs:
        return PolicyResult(Decision.NEEDS_APPROVAL, "Needs a human look: " + ", ".join(sorted(needs)), sorted(fl))

    if mode == Mode.MANUAL:
        return PolicyResult(Decision.NEEDS_APPROVAL, "MANUAL mode: operator sends everything", sorted(fl))

    if kind == OutboxKind.CUSTOM:
        return PolicyResult(Decision.NEEDS_APPROVAL, "Free-form text is never auto-sent", sorted(fl))

    if auto_kinds is None or kind.value not in auto_kinds:
        return PolicyResult(
            Decision.NEEDS_APPROVAL, f"{kind.value} is not in the auto-send list for {mode.value}", sorted(fl)
        )

    return PolicyResult(Decision.AUTO_SEND, f"{kind.value} auto-send allowed in {mode.value}", sorted(fl))


def check_supervisor_report(
    *, recipient: str | None, allowed_recipients: list[str], registration_confirmed: bool
) -> list[str]:
    """Extra flags for SUPERVISOR_REPORT: only to an allow-listed supervisor, only for confirmed registrations."""
    flags: list[str] = []
    if not recipient or recipient not in allowed_recipients:
        flags.append(RiskFlag.UNKNOWN_RECIPIENT.value)
    if not registration_confirmed:
        flags.append(RiskFlag.REGISTRATION_NOT_CONFIRMED.value)
    return flags
