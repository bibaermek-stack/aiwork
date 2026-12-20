"""Route a drafted message through the policy engine into the outbox.

Every outbound message — candidate reply, interview invitation, supervisor report, operator alert — enters the
system here and nowhere else. The result is an Outbox row in PENDING_APPROVAL (human must click), APPROVED
(policy allowed auto-send in the current mode) or BLOCKED (hard guard).
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from .. import policy
from ..actors import Actor
from ..app import AppContext
from ..enums import Channel, Decision, OutboxKind, OutboxState
from ..models import Candidate, Outbox
from ..safety import normalize_phone
from . import outbox as outbox_svc
from .supervisors import allowed_operator_phones, allowed_supervisor_phones

SUPERVISOR_KINDS = {OutboxKind.SUPERVISOR_REPORT}
OPERATOR_KINDS = {OutboxKind.OPERATOR_ALERT}


def submit_message(
    app: AppContext,
    session: Session,
    *,
    kind: OutboxKind,
    body: str,
    idempotency_key: str,
    actor: Actor,
    candidate: Candidate | None = None,
    channel: Channel = Channel.KASPI,
    recipient: str | None = None,
    confidence: float | None = None,
    kb_texts: list[str] | None = None,
    kb_entry_ids: list[int] | None = None,
    candidate_text: str = "",
    extra_allowed_texts: list[str] | None = None,
    inbound_injection: bool = False,
    extra_flags: list[str] | None = None,
    source_message_id: int | None = None,
    force_approval: bool = False,
) -> Outbox:
    cfg = app.settings
    flags = set(extra_flags or [])
    flags |= set(
        policy.assess_draft(
            body,
            kb_texts=kb_texts,
            candidate_text=candidate_text,
            extra_allowed_texts=extra_allowed_texts,
            inbound_injection=inbound_injection,
            kind=kind,
        )
    )

    rcpt = normalize_phone(recipient) if recipient else None
    if kind in SUPERVISOR_KINDS:
        confirmed = bool(
            candidate
            and candidate.registration_evidence in {"OPERATOR_CONFIRMED", "SUPERVISOR_CONFIRMED"}
            and candidate.registration_status == "CONFIRMED"
        )
        flags |= set(
            policy.check_supervisor_report(
                recipient=rcpt, allowed_recipients=allowed_supervisor_phones(session, cfg), registration_confirmed=confirmed
            )
        )
        channel = Channel.WHATSAPP
    elif kind in OPERATOR_KINDS:
        if not rcpt or rcpt not in allowed_operator_phones(cfg):
            flags.add("UNKNOWN_RECIPIENT")
        channel = Channel.WHATSAPP
    elif channel == Channel.WHATSAPP:
        if not candidate or not rcpt or rcpt != candidate.phone_e164:
            flags.add("UNKNOWN_RECIPIENT")

    mode = app.runtime.mode(session)
    result = policy.decide(
        mode=mode,
        kind=kind,
        flags=sorted(flags),
        confidence=confidence,
        auto_kinds=app.runtime.auto_kinds(session, mode),
        min_confidence=cfg.auto_confidence,
        emergency_stop=app.runtime.emergency_stop(session),
        system_state=app.runtime.state(session),
    )
    decision = result.decision
    if force_approval and decision == Decision.AUTO_SEND:
        decision = Decision.NEEDS_APPROVAL
        result.reason = "Operator policy: approval required"

    state = {
        Decision.AUTO_SEND: OutboxState.APPROVED,
        Decision.NEEDS_APPROVAL: OutboxState.PENDING_APPROVAL,
        Decision.BLOCK: OutboxState.BLOCKED,
    }[decision]

    row, _ = outbox_svc.create_outbox(
        session,
        candidate_id=candidate.candidate_id if candidate else None,
        channel=channel.value,
        recipient=rcpt,
        kind=kind,
        body=body,
        idempotency_key=idempotency_key,
        actor=actor,
        state=state,
        decision_reason=result.reason,
        risk_flags=result.flags,
        confidence=confidence,
        kb_entry_ids=kb_entry_ids,
        source_message_id=source_message_id,
        approved_by="policy:auto" if state == OutboxState.APPROVED else None,
    )
    return row
