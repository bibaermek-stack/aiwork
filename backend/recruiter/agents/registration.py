"""Registration agent: registration link for candidates who are ready, and the supervisor report after a
HUMAN has confirmed the registration.

Interview != registration. A candidate becomes REGISTERED only when a human confirms it (pipeline.confirm_registration),
and the supervisor report is created only for those candidates.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy import select

from ..actors import agent
from ..app import AppContext
from ..enums import CandidateStatus, Channel, InterviewStatus, OutboxKind, OutboxState, RegistrationStatus
from ..kb import scripts
from ..models import Candidate, Outbox
from ..services import candidates as cand_svc
from ..services.audit import audit
from ..services.delivery import notify
from ..services.dispatch import submit_message
from ..services.supervisors import supervisor_for_city

log = logging.getLogger("recruiter.registration")
ACTOR = agent("registration")


class RegistrationAgent:
    def __init__(self, app: AppContext):
        self.app = app

    def offer_registration_links(self, limit: int = 50) -> list[int]:
        """Draft the (supervisor-confirmed) registration link for candidates whose interview is done.

        If no approved link is configured nothing is sent: the operator sees a pending task instead.
        """
        cfg = self.app.settings
        created: list[int] = []
        with self.app.db.session() as s:
            link = self.app.runtime.registration_link(s)
            if not link:
                return []
            slots_cfg = self.app.runtime.interview_slots_config(s)
            q = select(Candidate).where(
                Candidate.registration_status == RegistrationStatus.NOT_STARTED.value,
                Candidate.anonymized.is_(False), Candidate.merged_into.is_(None),
                Candidate.full_name.is_not(None), Candidate.city.is_not(None),
            ).limit(limit)
            for cand in s.scalars(q):
                ready = cand.status == CandidateStatus.INTERVIEW_COMPLETED.value or (
                    cand.status == CandidateStatus.CONTACTED.value
                    and cand.interview_status == InterviewStatus.NONE.value
                    and not slots_cfg and not cfg.registration_requires_interview and cand.vehicle_type
                )
                if not ready:
                    continue
                lang = cand.language if cand.language in ("ru", "kk") else "ru"
                body = scripts.render(s, "registration_link", lang, link=link)
                channel = Channel.KASPI  # registration is explained in the same Kaspi chat the candidate uses
                row = submit_message(
                    self.app, s, kind=OutboxKind.REGISTRATION_LINK, body=body, idempotency_key=f"reglink:{cand.candidate_id}",
                    actor=ACTOR, candidate=cand, channel=channel, confidence=1.0, extra_allowed_texts=[link],
                )
                if row.state not in (OutboxState.BLOCKED.value,):
                    created.append(row.id)
        return created

    def report_registered(self, limit: int = 50) -> list[int]:
        """Create the supervisor report for every human-confirmed courier that has no report yet.

        Automatic creation happens at most once per courier: if an earlier attempt exists (even a BLOCKED one) a human
        decides what to do next (dashboard/MCP `prepare_report`) — otherwise a permanent block would respawn rows forever.
        """
        created: list[int] = []
        missing: list[str] = []
        with self.app.db.session() as s:
            q = select(Candidate).where(
                Candidate.status == CandidateStatus.REGISTERED.value, Candidate.supervisor_notified.is_(False)
            ).limit(limit)
            for cand in s.scalars(q):
                if not cand.full_name or not cand.city:
                    continue  # confirm_registration already requires both; belt and braces
                if _report_rows(s, cand.candidate_id):
                    continue
                recipient = supervisor_for_city(s, self.app.settings, cand.city)
                if not recipient:
                    log.warning("No supervisor configured for report of %s", cand.candidate_id)
                    missing.append(cand.candidate_id)
                    continue
                row = submit_message(
                    self.app, s, kind=OutboxKind.SUPERVISOR_REPORT, body=scripts.format_supervisor_report(cand.full_name, cand.city),
                    idempotency_key=f"report:{cand.candidate_id}", actor=ACTOR, candidate=cand,
                    recipient=recipient, extra_allowed_texts=[cand.full_name, cand.city],
                )
                created.append(row.id)
        for cid in missing:
            notify(self.app, f"no-supervisor:{cid}", "A registration was confirmed but no supervisor phone is configured (SUPERVISOR_PHONES)")
        return created

    def prepare_report(self, candidate_id: str) -> ReportDraft:
        """Dashboard/MCP entry: (re)draft the report for ONE courier.

        * not confirmed by a human -> nothing is stored; a BLOCKED preview is returned (and audited);
        * a report already queued/sent -> that one is returned (never a second report about the same courier);
        * no supervisor configured -> nothing is stored; a BLOCKED preview (NO_SUPERVISOR) is returned;
        * earlier attempts that died (BLOCKED/REJECTED/CANCELLED/dry-run) -> a fresh attempt is created.
        """
        with self.app.db.session() as s:
            cand = cand_svc.require(s, candidate_id)
            body = scripts.format_supervisor_report(cand.full_name or "", cand.city or "")
            recipient = supervisor_for_city(s, self.app.settings, cand.city)
            confirmed = (cand.registration_status == RegistrationStatus.CONFIRMED.value
                         and cand.registration_evidence in ("OPERATOR_CONFIRMED", "SUPERVISOR_CONFIRMED"))
            if not confirmed:
                audit(s, ACTOR, "report.prepare_blocked", "candidate", cand.candidate_id, reason="registration not confirmed")
                return ReportDraft(None, "BLOCKED", recipient, body, ["REGISTRATION_NOT_CONFIRMED"],
                                   "Registration has not been confirmed by a human; nothing was stored.")
            rows = _report_rows(s, cand.candidate_id)
            live = [r for r in rows if r.state not in DEAD_REPORT_STATES]
            if live:
                r = live[-1]
                return ReportDraft(r.id, r.state, r.recipient, r.body, list(r.risk_flags or []), r.decision_reason)
            if not recipient:
                # No allowlisted supervisor for this city: storing a BLOCKED row on every click would only pile up dead rows.
                audit(s, ACTOR, "report.prepare_blocked", "candidate", cand.candidate_id, reason="no supervisor configured")
                return ReportDraft(None, "BLOCKED", None, body, ["NO_SUPERVISOR"],
                                   "No supervisor phone is configured for this city (Settings -> Supervisors); nothing was stored.")
            key = f"report:{cand.candidate_id}" if not rows else f"report:{cand.candidate_id}:{len(rows) + 1}"
            row = submit_message(
                self.app, s, kind=OutboxKind.SUPERVISOR_REPORT, body=body, idempotency_key=key, actor=ACTOR,
                candidate=cand, recipient=recipient, extra_allowed_texts=[cand.full_name or "", cand.city or ""],
            )
            return ReportDraft(row.id, row.state, row.recipient, row.body, list(row.risk_flags or []), row.decision_reason)


DEAD_REPORT_STATES = {OutboxState.BLOCKED.value, OutboxState.REJECTED.value, OutboxState.CANCELLED.value,
                      OutboxState.DRY_RUN_SENT.value}


@dataclass
class ReportDraft:
    id: int | None
    state: str
    recipient: str | None
    body: str
    risk_flags: list[str]
    decision_reason: str | None


def _report_rows(s, candidate_id: str) -> list[Outbox]:
    return list(s.scalars(select(Outbox).where(
        Outbox.candidate_id == candidate_id, Outbox.kind == OutboxKind.SUPERVISOR_REPORT.value).order_by(Outbox.id)))
