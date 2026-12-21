from __future__ import annotations

import pytest

from recruiter.db import Database


@pytest.fixture
def db(tmp_path):
    database = Database(f"sqlite:///{tmp_path}/test.db")
    database.create_all()
    yield database
    database.dispose()


@pytest.fixture(autouse=True)
def _dispose_databases_after_each_test():
    """No test may leak an open SQLite connection (they show up as ResourceWarnings and can lock files on Windows)."""
    from .helpers import CREATED_DBS

    yield
    while CREATED_DBS:
        CREATED_DBS.pop().dispose()
