"""Shared test helpers (synthetic data only)."""

from __future__ import annotations

from pathlib import Path

from recruiter.actors import operator
from recruiter.app import AppContext, build_app
from recruiter.config import Settings
from recruiter.db import Database
from recruiter.enums import CandidateStatus
from recruiter.integrations.kaspi import MockKaspiAdapter
from recruiter.integrations.whatsapp import MockWhatsApp
from recruiter.llm.router import LLMRouter
from recruiter.services import candidates as cand_svc
from recruiter.services import pipeline

OP = operator("tester")
SUPERVISOR = "+77010000001"
OPERATOR_PHONE = "+77010000002"


def make_settings(tmp_path: Path, **over: object) -> Settings:
    base: dict[str, object] = dict(
        database_url=f"sqlite:///{tmp_path}/t.db",
        data_dir=tmp_path,
        backup_dir=tmp_path / "bk",
        kaspi_adapter="mock",
        whatsapp_provider="mock",
        supervisor_phones=SUPERVISOR,
        operator_phone=OPERATOR_PHONE,
        quiet_hours_start="",
        quiet_hours_end="",
        candidate_min_interval_seconds=0,
        outbound_per_minute=1000,
        candidate_max_per_day=1000,
        llm_provider_chain="rule_based",
    )
    base.update(over)
    return Settings(_env_file=None, **base)  # type: ignore[arg-type]


CREATED_DBS: list[Database] = []  # disposed after every test by the autouse fixture in conftest.py


def make_app(tmp_path: Path, wa: object | None = None, **over: object) -> AppContext:
    cfg = make_settings(tmp_path, **over)
    db = Database(cfg.database_url)
    CREATED_DBS.append(db)
    return build_app(
        cfg, db=db, kaspi=MockKaspiAdapter(), whatsapp=wa or MockWhatsApp(), llm=LLMRouter(cfg, providers={})
    )


def make_candidate(app: AppContext, name: str = "Айдос Нуров", city: str = "Астана", phone: str | None = "+77011112233",
                   kaspi_id: str | None = None):
    with app.db.session() as s:
        res = cand_svc.upsert_candidate(s, OP, full_name=name, city=city, phone=phone, kaspi_external_id=kaspi_id)
        return res.candidate.candidate_id


def register(app: AppContext, cid: str) -> None:
    """Drive a synthetic candidate to a human-confirmed REGISTERED state."""
    with app.db.session() as s:
        c = cand_svc.require(s, cid)
        if c.status == CandidateStatus.NEW.value:
            pipeline.transition(s, c, CandidateStatus.CONTACTED, OP)
        pipeline.confirm_registration(s, c, OP)


# ------------------------------------------------------------------------------------------ Stage 4 helpers
import uuid  # noqa: E402
from types import SimpleNamespace  # noqa: E402

from sqlalchemy import select  # noqa: E402

from recruiter.enums import KBCategory  # noqa: E402
from recruiter.integrations.base import InboundEvent  # noqa: E402
from recruiter.kb import service as kb_svc  # noqa: E402
from recruiter.models import Candidate, Outbox  # noqa: E402
from recruiter.services import ingest  # noqa: E402

SLOTS = {"days": [1, 2, 3, 4, 5, 6, 7], "times": ["10:00", "15:00", "17:00"], "location": "Офис, ул. Тестовая 1",
         "horizon_days": 7, "capacity": 3, "max_offers": 3, "min_lead_hours": 1}


def inbound(app: AppContext, text: str, *, kid: str = "K1", ext: str | None = None, name: str | None = None,
            phone: str | None = None):
    ev = InboundEvent(external_id=ext or f"ev-{uuid.uuid4().hex[:8]}", text=text, kaspi_candidate_id=kid, name=name, phone=phone)
    return ingest.ingest_events(app, [ev])


def outbox_rows(app: AppContext, candidate_id: str | None = None) -> list[SimpleNamespace]:
    with app.db.session() as s:
        q = select(Outbox).order_by(Outbox.id)
        if candidate_id:
            q = q.where(Outbox.candidate_id == candidate_id)
        return [SimpleNamespace(id=o.id, kind=o.kind, state=o.state, body=o.body, flags=list(o.risk_flags or []),
                                confidence=o.confidence, channel=o.channel, recipient=o.recipient, error=o.last_error)
                for o in s.scalars(q)]


def cand_by_kid(app: AppContext, kid: str = "K1") -> SimpleNamespace:
    with app.db.session() as s:
        c = s.scalar(select(Candidate).where(Candidate.kaspi_external_id == kid))
        assert c is not None, f"candidate {kid} not found"
        return SimpleNamespace(id=c.candidate_id, status=c.status, name=c.full_name, city=c.city, vehicle=c.vehicle_type,
                               lang=c.language, state=dict(c.dialog_state or {}), reg_status=c.registration_status,
                               notified=c.supervisor_notified, review=c.needs_human_reason, followups=c.followup_count,
                               interview_status=c.interview_status)


def add_kb(app: AppContext, title: str, answer: str, *, category: KBCategory = KBCategory.FAQ, keywords: str = "",
           language: str = "ru", volatile: bool = False, verify: bool = True) -> int:
    with app.db.session() as s:
        e = kb_svc.create_entry(s, OP, category=category, title=title, answer=answer, language=language,
                                keywords=keywords, volatile=volatile)
        if verify:
            kb_svc.verify(s, e.id, OP)
        return e.id
