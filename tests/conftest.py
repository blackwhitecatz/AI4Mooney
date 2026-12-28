from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import Settings
from app.db import connect, init_db


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "test.sqlite3"


@pytest.fixture
def settings(db_path):
    return Settings(db_path=db_path, initial_capital=200000.0)


@pytest.fixture
def conn(db_path):
    c = connect(db_path)
    init_db(c, initial_capital=200000.0)
    try:
        yield c
    finally:
        c.close()
