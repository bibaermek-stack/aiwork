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


def make_app(tmp_path: Path, wa: object | None = None, **over: object) -> AppContext:
    cfg = make_settings(tmp_path, **over)
    db = Database(cfg.database_url)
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
