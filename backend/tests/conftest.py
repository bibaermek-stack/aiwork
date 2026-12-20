from __future__ import annotations

import pytest

from recruiter.db import Database


@pytest.fixture
def db(tmp_path):
    database = Database(f"sqlite:///{tmp_path}/test.db")
    database.create_all()
    yield database
    database.dispose()
