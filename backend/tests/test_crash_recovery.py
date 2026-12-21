"""Process-level crash recovery: the real worker is killed with SIGKILL in the middle of work and restarted.

Unit tests cover the logic (stuck SENDING -> UNKNOWN, retry/backoff, idempotency). This one proves it with a real process:
nothing lost, nothing duplicated, the database is intact, and a restarted worker is not locked out by the dead one.
"""

from __future__ import annotations

import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from recruiter.enums import Mode, SystemState

from .helpers import OP, make_app

BACKEND = Path(__file__).resolve().parents[1]
N = 1200


def _count(db_path: Path, sql: str) -> int:
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
    try:
        return con.execute(sql).fetchone()[0]
    except sqlite3.OperationalError:
        return -1
    finally:
        con.close()


def _start_worker(env: dict[str, str], log: Path) -> subprocess.Popen:
    with log.open("ab") as fh:  # the child keeps its own copy of the descriptor; ours is closed right away
        return subprocess.Popen([sys.executable, "-m", "recruiter.cli", "worker"], cwd=str(BACKEND), env=env,
                                stdout=fh, stderr=subprocess.STDOUT)


@pytest.mark.skipif(sys.platform == "win32", reason="uses SIGKILL")
def test_worker_killed_mid_ingestion_loses_nothing_duplicates_nothing_and_restarts(tmp_path):
    data = tmp_path / "data"
    app = make_app(tmp_path, data_dir=data, database_url=f"sqlite:///{data}/recruiter.db", kaspi_adapter="manual")
    with app.db.session() as s:
        app.runtime.set_mode(s, Mode.MANUAL, OP)
        app.runtime.set_state(s, SystemState.PAUSED, OP)  # paused = it still ingests, agents and sending stay off
    app.db.dispose()

    inbox = data / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    for i in range(N):
        (inbox / f"m{i:05d}.json").write_text(json.dumps({"external_id": f"ext-{i}", "kaspi_candidate_id": f"K{i}", "text": f"сообщение {i}"}),
                                              encoding="utf-8")

    db_path = data / "recruiter.db"
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{db_path}", "DATA_DIR": str(data), "KASPI_ADAPTER": "manual",
           "WHATSAPP_PROVIDER": "mock", "LLM_PROVIDER_CHAIN": "rule_based", "KASPI_POLL_SECONDS": "0.2",
           "HEARTBEAT_SECONDS": "0.3", "HEARTBEAT_STALE_SECONDS": "1.5", "SUPERVISOR_PHONES": "+77010000001"}
    log = tmp_path / "worker.log"

    first = _start_worker(env, log)
    try:
        deadline = time.time() + 60
        while time.time() < deadline:
            n = _count(db_path, "SELECT count(*) FROM messages")
            if n >= 20:
                break
            if first.poll() is not None:
                pytest.fail("worker exited early:\n" + log.read_text(errors="replace")[-2000:])
            time.sleep(0.005)
        else:
            pytest.fail("worker never started ingesting:\n" + log.read_text(errors="replace")[-2000:])
        first.send_signal(signal.SIGKILL)  # no cleanup, no finally-blocks, no commit — like a power cut
        first.wait(10)
    finally:
        if first.poll() is None:
            first.kill()

    stored_at_kill = _count(db_path, "SELECT count(*) FROM messages")
    assert 20 <= stored_at_kill, "something must have been stored before the kill"
    con = sqlite3.connect(db_path)
    assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "SQLite must survive SIGKILL (WAL)"
    con.close()
    killed_midway = stored_at_kill < N

    time.sleep(2.0)  # the dead worker's heartbeat must go stale; a restart must NOT be refused forever
    second = _start_worker(env, log)
    try:
        deadline = time.time() + 120
        while time.time() < deadline:
            if _count(db_path, "SELECT count(*) FROM messages") >= N and not list(inbox.glob("*.json")):
                break
            if second.poll() is not None:
                pytest.fail("restarted worker exited:\n" + log.read_text(errors="replace")[-2000:])
            time.sleep(0.2)
        else:
            pytest.fail(f"restarted worker did not finish: messages={_count(db_path, 'SELECT count(*) FROM messages')}\n"
                        + log.read_text(errors="replace")[-2000:])
    finally:
        second.terminate()
        try:
            second.wait(15)
        except subprocess.TimeoutExpired:
            second.kill()

    assert _count(db_path, "SELECT count(*) FROM messages") == N, "every message stored exactly once"
    assert _count(db_path, "SELECT count(DISTINCT external_id) FROM messages") == N
    assert _count(db_path, "SELECT count(*) FROM candidates") == N
    assert len(list((inbox / "processed").glob("*.json"))) == N, "each file acknowledged (moved) once the data was durable"
    assert not list((inbox / "rejected").glob("*")) if (inbox / "rejected").exists() else True
    con = sqlite3.connect(db_path)
    assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    con.close()
    # honesty about the test itself: we want to have really interrupted work in progress
    assert killed_midway, f"worker finished all {N} before the kill; raise N so the crash window is real"
