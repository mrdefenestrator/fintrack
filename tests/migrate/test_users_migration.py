"""Migration d1e2f3a4b5c6 (#175): users and auth_settings, up and down."""

import os
import sqlite3

import pytest
from alembic import command
from alembic.config import Config

_PREV = "c0d1e2f3a4b5"
_HEAD = "d1e2f3a4b5c6"
_ALEMBIC_INI = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "alembic.ini"
)


def _alembic(db_path, fn, revision):
    os.environ["FINTRACK_DB"] = str(db_path)
    fn(Config(_ALEMBIC_INI), revision)


def _tables(conn):
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}


def test_users_migration_round_trip(tmp_path):
    db = tmp_path / "fintrack.db"
    _alembic(db, command.upgrade, _PREV)
    _alembic(db, command.upgrade, _HEAD)
    conn = sqlite3.connect(db)
    assert {"users", "auth_settings"} <= _tables(conn)
    conn.execute(
        "INSERT INTO users (username, password_hash, session_version)"
        " VALUES ('me', 'x', 1)"
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO users (username, password_hash, session_version)"
            " VALUES ('me', 'y', 1)"
        )
    conn.commit()
    conn.close()

    _alembic(db, command.downgrade, _PREV)
    conn = sqlite3.connect(db)
    assert not {"users", "auth_settings"} & _tables(conn)
    conn.close()
