"""Database guarantees (constraints, concurrency, backup→restore) and duplicate-candidate edge cases."""

from __future__ import annotations

import threading

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from recruiter.app import build_app
from recruiter.db import Database
from recruiter.integrations.kaspi import MockKaspiAdapter
from recruiter.integrations.whatsapp import MockWhatsApp
from recruiter.llm.router import LLMRouter
from recruiter.models import Candidate, DuplicateFlag, Outbox
from recruiter.services import candidates as cand_svc
from recruiter.services import health

from .helpers import OP, make_app, make_candidate, make_settings


@pytest.fixture
def app(tmp_path):
    a = make_app(tmp_path)
    yield a
    a.db.dispose()


# ------------------------------------------------------------------------------------------ schema & constraints
def _outbox(cid: str | None, key: str, body: str = "x") -> Outbox:
    return Outbox(candidate_id=cid, kind="CUSTOM", channel="KASPI", body=body, original_body=body, idempotency_key=key, content_hash="h")


def test_create_all_is_idempotent_and_pragmas_are_set(app):
    app.db.create_all()
    app.db.create_all()
    with app.db.session() as s:
        assert s.execute(text("PRAGMA foreign_keys")).scalar() == 1
        assert s.execute(text("PRAGMA journal_mode")).scalar().lower() == "wal"
        assert s.execute(text("PRAGMA busy_timeout")).scalar() >= 5000


def test_foreign_keys_are_enforced(app):
    with pytest.raises(IntegrityError), app.db.session() as s:
        s.add(_outbox("cnd_does_not_exist", "k1"))
        s.flush()


def test_outbox_idempotency_key_is_unique_at_the_database_level(app):
    cid = make_candidate(app)
    with pytest.raises(IntegrityError), app.db.session() as s:
        s.add(_outbox(cid, "same-key"))
        s.add(_outbox(cid, "same-key", body="y"))
        s.flush()
    with app.db.session() as s:  # and the failed transaction left nothing behind
        assert s.scalar(select(func.count()).select_from(Outbox)) == 0


def test_concurrent_writers_do_not_hit_database_is_locked(app):
    errors: list[BaseException] = []

    def worker(n: int) -> None:
        try:
            for i in range(10):
                with app.db.session() as s:
                    cand_svc.upsert_candidate(s, OP, full_name=f"Тест{n} Кандидат{i}", phone=f"+7701{n:03d}{i:04d}")
        except BaseException as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    [t.start() for t in threads]
    [t.join(60) for t in threads]
    assert errors == []
    with app.db.session() as s:
        assert s.scalar(select(func.count()).select_from(Candidate)) == 80


# ------------------------------------------------------------------------------------------ backup -> restore
def test_backup_can_be_restored_and_the_restored_system_works(app, tmp_path):
    a = make_candidate(app, "Айдос Нуров", "Астана", "+77011112233")
    b = make_candidate(app, "Дана Ермекова", "Алматы", "+77019998877")
    with app.db.session() as s:
        s.add(_outbox(a, "k-restore", "Сәлем"))
    backup = health.make_backup(app)
    assert backup.exists() and backup.stat().st_size > 0

    # more data arrives AFTER the backup; restoring must bring us back to the backup moment (and nothing else)
    make_candidate(app, "Кейін Келген", "Астана", "+77015550000")

    restored_url = f"sqlite:///{tmp_path}/restored.db"
    (tmp_path / "restored.db").write_bytes(backup.read_bytes())
    db2 = Database(restored_url)
    try:
        assert db2.integrity_ok()
        with db2.session() as s:
            assert {c.candidate_id for c in s.scalars(select(Candidate))} == {a, b}
            assert s.scalar(select(func.count()).select_from(Outbox)) == 1
    finally:
        db2.dispose()

    cfg = make_settings(tmp_path, database_url=restored_url, data_dir=tmp_path / "r", backup_dir=tmp_path / "r" / "bk")
    app2 = build_app(cfg, db=Database(restored_url), kaspi=MockKaspiAdapter(), whatsapp=MockWhatsApp(), llm=LLMRouter(cfg, providers={}))
    try:
        with app2.db.session() as s:
            res = cand_svc.upsert_candidate(s, OP, full_name="Айдос Нуров", phone="+7 701 111 22 33")
            assert res.created is False and res.matched_by == "phone"  # the restored data is live and matching works
    finally:
        app2.db.dispose()


def test_backup_is_consistent_while_writers_are_active(app):
    stop = threading.Event()

    def writer() -> None:
        i = 0
        while not stop.is_set():
            with app.db.session() as s:
                cand_svc.upsert_candidate(s, OP, full_name=f"Фон{i} Писатель", phone=f"+77020{i:06d}")
            i += 1

    t = threading.Thread(target=writer)
    t.start()
    try:
        backups = [health.make_backup(app) for _ in range(3)]
    finally:
        stop.set()
        t.join(30)
    for b in backups:
        db = Database(f"sqlite:///{b}")
        try:
            assert db.integrity_ok()
        finally:
            db.dispose()


# ------------------------------------------------------------------------------------------ duplicate candidates
@pytest.mark.parametrize("variant", ["+77011112233", "+7 (701) 111-22-33", "8 701 111 22 33", "87011112233", "7011112233", " +7701 111 2233 "])
def test_every_phone_format_resolves_to_the_same_candidate(app, variant):
    first = make_candidate(app, "Айдос Нуров", "Астана", "+77011112233")
    with app.db.session() as s:
        res = cand_svc.upsert_candidate(s, OP, full_name="Айдос Нуров", phone=variant)
        assert res.created is False and res.candidate.candidate_id == first and res.matched_by == "phone"
        assert s.scalar(select(func.count()).select_from(Candidate)) == 1


@pytest.mark.parametrize("other_name", ["Нуров Айдос", "айдос  нуров", "АЙДОС НУРОВ!", "Айдос Нуров."])
def test_name_variants_with_other_phone_are_flagged_as_possible_duplicates_but_never_merged(app, other_name):
    a = make_candidate(app, "Айдос Нуров", "Астана", "+77011112233")
    with app.db.session() as s:
        res = cand_svc.upsert_candidate(s, OP, full_name=other_name, phone="+77075554433")
        assert res.created is True and res.candidate.candidate_id != a
        assert res.duplicate_flags and res.duplicate_flags[0].status == "OPEN"
        assert s.scalar(select(func.count()).select_from(Candidate).where(Candidate.merged_into.is_not(None))) == 0
        assert s.scalar(select(func.count()).select_from(Candidate)) == 2


def test_yo_and_diacritics_do_not_hide_a_duplicate(app):
    make_candidate(app, "Фёдор Лебедев", "Астана", "+77011110001")
    with app.db.session() as s:
        res = cand_svc.upsert_candidate(s, OP, full_name="Федор Лебедев", phone="+77011110002")
        assert res.duplicate_flags


def test_clearly_different_names_are_not_flagged(app):
    make_candidate(app, "Айдос Нуров", "Астана", "+77011112233")
    with app.db.session() as s:
        res = cand_svc.upsert_candidate(s, OP, full_name="Марат Ибраев", phone="+77011112244")
        assert res.duplicate_flags == []
        assert s.scalar(select(func.count()).select_from(DuplicateFlag)) == 0


def test_same_name_reported_again_is_not_flagged_twice(app):
    make_candidate(app, "Айдос Нуров", "Астана", "+77011112233")
    with app.db.session() as s:
        cand_svc.upsert_candidate(s, OP, full_name="Айдос Нуров", phone="+77075554433")
        cand_svc.upsert_candidate(s, OP, full_name="Айдос Нуров", phone="+77075554433")
        assert s.scalar(select(func.count()).select_from(DuplicateFlag)) == 1


def test_a_conflicting_kaspi_id_and_phone_is_surfaced_not_silently_merged(app):
    a = make_candidate(app, "Айдос Нуров", "Астана", "+77011112233", kaspi_id="K-1")
    b = make_candidate(app, "Дана Ермекова", "Алматы", "+77019998877", kaspi_id="K-2")
    with app.db.session() as s:
        res = cand_svc.upsert_candidate(s, OP, full_name="Айдос Нуров", phone="+77011112233", kaspi_external_id="K-2")
        assert res.candidate.candidate_id in (a, b)
        assert res.warnings, "two different identities pointing at one record must produce a warning for a human"
        assert s.scalar(select(func.count()).select_from(Candidate)) == 2
