"""Candidate status state machine.

Rules (enforced in code, not in prompts):
* Only listed transitions are allowed.
* REGISTERED can only be set by a human (via `confirm_registration`).
* Agents/MCP can never "hire" or "reject": they may only CLOSE on the candidate's own explicit decline,
  or route to NEEDS_HUMAN_REVIEW.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from ..actors import Actor, HumanRequired
from ..enums import (
    CandidateStatus as S,
)
from ..enums import (
    InterviewStatus,
    RegistrationEvidence,
    RegistrationStatus,
)
from ..models import Candidate, utcnow
from .audit import audit

ALLOWED: dict[S, set[S]] = {
    S.NEW: {S.CONTACTED, S.NEEDS_HUMAN_REVIEW, S.CLOSED},
    S.CONTACTED: {S.INTERVIEW_SCHEDULED, S.REGISTRATION_PENDING, S.NEEDS_HUMAN_REVIEW, S.CLOSED},
    S.INTERVIEW_SCHEDULED: {S.INTERVIEW_COMPLETED, S.CONTACTED, S.NEEDS_HUMAN_REVIEW, S.CLOSED},
    S.INTERVIEW_COMPLETED: {S.REGISTRATION_PENDING, S.NEEDS_HUMAN_REVIEW, S.CLOSED},
    S.REGISTRATION_PENDING: {S.REGISTERED, S.INTERVIEW_COMPLETED, S.CONTACTED, S.NEEDS_HUMAN_REVIEW, S.CLOSED},
    S.REGISTERED: {S.SUPERVISOR_NOTIFIED, S.NEEDS_HUMAN_REVIEW, S.CLOSED},
    S.SUPERVISOR_NOTIFIED: {S.CLOSED, S.NEEDS_HUMAN_REVIEW},
    S.NEEDS_HUMAN_REVIEW: set(S) - {S.NEEDS_HUMAN_REVIEW},  # operator decides where to go
    S.CLOSED: {S.CONTACTED, S.NEEDS_HUMAN_REVIEW},  # reopen
}

# targets that need a human actor
HUMAN_ONLY_TARGETS = {S.REGISTERED}
# when an agent leaves NEEDS_HUMAN_REVIEW it is not allowed to; only humans resolve reviews
HUMAN_ONLY_SOURCES = {S.NEEDS_HUMAN_REVIEW}


class InvalidTransition(ValueError):
    pass


def can_transition(old: S, new: S) -> bool:
    return new in ALLOWED.get(old, set())


def transition(
    session: Session,
    cand: Candidate,
    new: S,
    actor: Actor,
    reason: str = "",
    *,
    next_action: str | None = None,
) -> Candidate:
    old = S(cand.status)
    if old == new:
        return cand
    if not can_transition(old, new):
        raise InvalidTransition(f"{old.value} -> {new.value} is not allowed")
    if new in HUMAN_ONLY_TARGETS and not actor.is_human:
        raise HumanRequired(f"{new.value} must be confirmed by a human operator (dashboard)")
    if old in HUMAN_ONLY_SOURCES and not actor.is_human:
        raise HumanRequired("A candidate under human review can only be moved by a human operator")
    if new == S.SUPERVISOR_NOTIFIED and cand.registration_evidence not in {
        RegistrationEvidence.OPERATOR_CONFIRMED.value,
        RegistrationEvidence.SUPERVISOR_CONFIRMED.value,
    }:
        raise InvalidTransition("Registration is not confirmed by a human; cannot mark supervisor notified")

    if new == S.NEEDS_HUMAN_REVIEW:
        cand.review_return_status = old.value
        cand.needs_human_reason = (reason or "needs review")[:1000]
    elif old == S.NEEDS_HUMAN_REVIEW:
        cand.needs_human_reason = None
        cand.review_return_status = None

    cand.status = new.value
    if next_action is not None:
        cand.next_action = next_action[:300]
    cand.updated_at = utcnow()
    audit(session, actor, "candidate.status", "candidate", cand.candidate_id, old=old.value, new=new.value, reason=reason)
    return cand


def flag_for_review(session: Session, cand: Candidate, actor: Actor, reason: str) -> Candidate:
    """Route to a human. Idempotent: if already under review, append the reason."""
    if cand.status == S.NEEDS_HUMAN_REVIEW.value:
        prev = cand.needs_human_reason or ""
        if reason not in prev:
            cand.needs_human_reason = (prev + " | " + reason)[:1000]
        return cand
    if cand.status == S.CLOSED.value:
        return cand
    return transition(session, cand, S.NEEDS_HUMAN_REVIEW, actor, reason, next_action="Operator review needed")


def resolve_review(session: Session, cand: Candidate, to: S, actor: Actor, note: str = "") -> Candidate:
    if not actor.is_human:
        raise HumanRequired("Only a human can resolve a review")
    if S(cand.status) != S.NEEDS_HUMAN_REVIEW:
        raise InvalidTransition("Candidate is not under review")
    return transition(session, cand, to, actor, note or "review resolved")


def confirm_registration(
    session: Session,
    cand: Candidate,
    actor: Actor,
    *,
    evidence: RegistrationEvidence = RegistrationEvidence.OPERATOR_CONFIRMED,
) -> Candidate:
    """Human-only: marks the courier as truly registered (not merely interviewed / claiming)."""
    if not actor.is_human:
        raise HumanRequired("Registration must be confirmed by a human operator")
    if evidence not in {RegistrationEvidence.OPERATOR_CONFIRMED, RegistrationEvidence.SUPERVISOR_CONFIRMED}:
        raise ValueError("Evidence must be OPERATOR_CONFIRMED or SUPERVISOR_CONFIRMED")
    if not cand.full_name or not cand.city:
        raise InvalidTransition("Full name and city are required before confirming registration")
    status = S(cand.status)
    if status in (S.NEW, S.CONTACTED, S.INTERVIEW_SCHEDULED, S.INTERVIEW_COMPLETED):
        transition(session, cand, S.REGISTRATION_PENDING, actor, "registration confirmation started")
    elif status == S.NEEDS_HUMAN_REVIEW:
        resolve_review(session, cand, S.REGISTRATION_PENDING, actor, "registration being confirmed")
    cand.registration_status = RegistrationStatus.CONFIRMED.value
    cand.registration_evidence = evidence.value
    cand.registration_confirmed_by = actor.name
    cand.registered_at = utcnow()
    transition(session, cand, S.REGISTERED, actor, "registration confirmed", next_action="Notify supervisor")
    audit(session, actor, "registration.confirmed", "candidate", cand.candidate_id, evidence=evidence.value)
    return cand


def note_registration_claim(session: Session, cand: Candidate, actor: Actor) -> Candidate:
    """Candidate says they registered. This is a CLAIM, never proof."""
    if cand.registration_evidence == RegistrationEvidence.NONE.value:
        cand.registration_evidence = RegistrationEvidence.CANDIDATE_CLAIM.value
    if cand.registration_status != RegistrationStatus.CONFIRMED.value:
        cand.registration_status = RegistrationStatus.CLAIMED_BY_CANDIDATE.value
    st = S(cand.status)
    if st in (S.CONTACTED, S.INTERVIEW_COMPLETED):
        transition(session, cand, S.REGISTRATION_PENDING, actor, "candidate claims registration",
                   next_action="Verify registration, then confirm")
    elif st == S.INTERVIEW_SCHEDULED:
        # claimed registration without an interview: keep status, ask a human
        flag_for_review(session, cand, actor, "Candidate claims registration before interview")
    audit(session, actor, "registration.claimed", "candidate", cand.candidate_id)
    return cand


def mark_interview(session: Session, cand: Candidate, status: InterviewStatus, actor: Actor) -> Candidate:
    cand.interview_status = status.value
    if status == InterviewStatus.COMPLETED and S(cand.status) == S.INTERVIEW_SCHEDULED:
        transition(session, cand, S.INTERVIEW_COMPLETED, actor, "interview completed", next_action="Send registration")
    elif status in (InterviewStatus.NO_SHOW, InterviewStatus.CANCELLED) and S(cand.status) == S.INTERVIEW_SCHEDULED:
        transition(session, cand, S.CONTACTED, actor, f"interview {status.value.lower()}", next_action="Reschedule")
    return cand
