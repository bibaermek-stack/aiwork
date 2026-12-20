"""Registration agent: registration link for candidates who are ready, and the supervisor report after a
HUMAN has confirmed the registration.

Interview != registration. A candidate becomes REGISTERED only when a human confirms it (pipeline.confirm_registration),
and the supervisor report is created only for those candidates.
"""

from __future__ import annotations

import logging

from sqlalchemy import select

from ..actors import agent
from ..app import AppContext
from ..enums import CandidateStatus, Channel, InterviewStatus, OutboxKind, OutboxState, RegistrationStatus
from ..kb import scripts
from ..models import Candidate, Outbox
from ..services import candidates as cand_svc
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
        """Create the supervisor report for every human-confirmed courier that has not been reported yet."""
        created: list[int] = []
        missing: list[str] = []
        with self.app.db.session() as s:
            q = select(Candidate).where(
                Candidate.status == CandidateStatus.REGISTERED.value, Candidate.supervisor_notified.is_(False)
            ).limit(limit)
            for cand in s.scalars(q):
                if not cand.full_name or not cand.city:
                    continue  # confirm_registration already requires both; belt and braces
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

    def prepare_report(self, candidate_id: str) -> Outbox:
        """MCP/dashboard entry: draft the report for ONE candidate (blocked automatically if not confirmed)."""
        with self.app.db.session() as s:
            cand = cand_svc.require(s, candidate_id)
            recipient = supervisor_for_city(s, self.app.settings, cand.city)
            row = submit_message(
                self.app, s, kind=OutboxKind.SUPERVISOR_REPORT,
                body=scripts.format_supervisor_report(cand.full_name or "", cand.city or ""),
                idempotency_key=f"report:{cand.candidate_id}", actor=ACTOR, candidate=cand, recipient=recipient,
                extra_allowed_texts=[cand.full_name or "", cand.city or ""],
            )
            s.expunge(row)
            return row
