"""CLI commands run against a temporary data directory (no network, no real accounts)."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from sqlalchemy import select

from recruiter import cli
from recruiter.config import get_settings
from recruiter.models import AuditLog, Candidate, KnowledgeEntry, Message, Supervisor, utcnow

CHAT = """\
12.03.2025, 10:00 - Айгүл (менеджер): Сәлеметсіз бе! Курьерлерге арналған график: жұмыс күндері 10:00-ден 22:00-ге дейін, өзіңіз таңдайсыз.
12.03.2025, 10:01 - Данияр: Термосумка керек пе?
12.03.2025, 10:02 - Айгүл (менеджер): Термосумка қажет, ол сізге офисте беріледі, ақысыз. Қауіпсіздік үшін ешқандай депозит сұралмайды.
"""


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'data' / 'test.db'}")
    for k in ("SUPERVISOR_PHONES", "API_TOKEN", "ALLOW_LIVE_SENDING"):
        monkeypatch.delenv(k, raising=False)
    get_settings.cache_clear()
    yield tmp_path
    while cli._OPENED:  # apps the test itself opened through cli._app() to inspect the database
        cli._OPENED.pop().db.dispose()
    get_settings.cache_clear()


def run(*argv: str) -> int:
    return cli.main(list(argv))


def test_gen_token_is_random_and_not_stored(env, capsys):
    assert run("gen-token") == 0
    a = capsys.readouterr().out.strip()
    run("gen-token")
    b = capsys.readouterr().out.strip()
    assert len(a) >= 40 and a != b
    assert not list((env / "data").rglob("*.env"))


def test_init_db_and_version(env, capsys):
    assert run("version") == 0 and capsys.readouterr().out.strip()
    assert run("init-db") == 0


def test_kb_seed_creates_unverified_placeholders_only(env):
    assert run("kb-seed") == 0
    app = cli._app()
    with app.db.session() as s:
        rows = list(s.scalars(select(KnowledgeEntry)))
        assert rows and all(r.status != "VERIFIED" for r in rows)
    assert run("kb-seed") == 0  # idempotent
    with app.db.session() as s:
        assert len(list(s.scalars(select(KnowledgeEntry)))) == len(rows)


def test_kb_import_is_dry_run_by_default_and_creates_drafts_on_apply(env, capsys):
    f = env / "chat.txt"
    f.write_text(CHAT, encoding="utf-8")
    assert run("kb-import", str(f), "--staff", "Айгүл (менеджер)") == 0
    out = capsys.readouterr().out
    assert "Dry run" in out
    app = cli._app()
    with app.db.session() as s:
        assert not list(s.scalars(select(KnowledgeEntry)))
    assert run("kb-import", str(f), "--staff", "Айгүл (менеджер)", "--apply") == 0
    with app.db.session() as s:
        rows = list(s.scalars(select(KnowledgeEntry)))
        assert rows and all(r.status != "VERIFIED" for r in rows)
    assert run("kb-import", str(env / "missing.txt")) == 2


def test_supervisors_add_list_remove_masks_phone(env, capsys):
    assert run("supervisors", "add", "--name", "Нұрлан", "--phone", "+7 701 555 12 34", "--city", "Астана") == 0
    capsys.readouterr()
    assert run("supervisors", "list") == 0
    out = capsys.readouterr().out
    assert "Нұрлан" in out and "+77015551234" not in out and "active" in out
    app = cli._app()
    with app.db.session() as s:
        sid = s.scalar(select(Supervisor.id))
    assert run("supervisors", "remove", "--id", str(sid)) == 0
    assert run("supervisors", "list") == 0 and "inactive" in capsys.readouterr().out
    assert run("supervisors", "add", "--name", "X", "--phone", "abc") == 1  # invalid number is rejected


def test_backup_and_health(env, capsys):
    assert run("backup") == 0
    path = capsys.readouterr().out.strip()
    assert path.endswith(".db")
    assert run("health") in (0, 1)
    out = capsys.readouterr().out
    assert json.loads(out)["capabilities"]["kaspi_official_api"] is False


def test_purge_pii_dry_run_then_yes_only_touches_finished_old_candidates(env, capsys):
    app = cli._app()
    old = utcnow() - timedelta(days=100)
    with app.db.session() as s:
        for i, status in enumerate(["CLOSED", "CLOSED", "NEW", "REGISTERED"]):
            c = Candidate(candidate_id=f"c{i}", full_name=f"Имя {i}", phone_e164=f"+7701000000{i}", status=status, city="Астана")
            s.add(c)
            s.flush()
            c.updated_at = old if i != 1 else utcnow()  # c1 is CLOSED but recent
            s.add(Message(candidate_id=c.candidate_id, direction="IN", channel="KASPI", text="личные данные", external_id=f"m{i}"))
    assert run("purge-pii", "--days", "30") == 0
    assert "1 candidate(s) would be" in capsys.readouterr().out
    with app.db.session() as s:
        assert all(not c.anonymized for c in s.scalars(select(Candidate)))
    assert run("purge-pii", "--days", "30", "--yes") == 0
    with app.db.session() as s:
        by = {c.candidate_id: c for c in s.scalars(select(Candidate))}
        assert by["c0"].anonymized and by["c0"].full_name is None and by["c0"].phone_e164 is None
        assert not by["c1"].anonymized and not by["c2"].anonymized and not by["c3"].anonymized
        assert s.scalar(select(Message.text).where(Message.candidate_id == "c0")) == "[anonymized]"
        assert s.scalar(select(AuditLog.id).where(AuditLog.action == "candidate.anonymize"))
    assert run("purge-pii", "--days", "0") == 2


def test_serve_refuses_without_token_and_refuses_public_bind(env, capsys):
    assert run("serve") == 2
    assert "API_TOKEN" in capsys.readouterr().err


def test_serve_refuses_to_bind_public_interface(env, monkeypatch, capsys):
    monkeypatch.setenv("API_TOKEN", "x" * 40)
    get_settings.cache_clear()
    assert run("serve", "--host", "0.0.0.0") == 2
    assert "Refusing to bind" in capsys.readouterr().err
