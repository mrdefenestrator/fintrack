"""Migration b9c0d1e2f3a4 (#145): imports.account_key and the 'sync' balance
source, up and down."""

import os
import sqlite3

import pytest
from alembic import command
from alembic.config import Config

_PREV = "a8b9c0d1e2f3"
_HEAD = "b9c0d1e2f3a4"
_ALEMBIC_INI = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "alembic.ini"
)


def _alembic(db_path, fn, revision):
    os.environ["FINTRACK_DB"] = str(db_path)
    fn(Config(_ALEMBIC_INI), revision)


def _columns(conn, table):
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def _seed(conn):
    conn.executescript(
        """
        INSERT INTO snapshots (id, name) VALUES (1, 's');
        INSERT INTO holdings (id, snapshot_id, group_key, type, name, sort_order)
            VALUES (1, 1, 'cash', 'checking', 'Checking', 0);
        INSERT INTO balance_history (account_id, as_of, balance, source)
            VALUES (1, '2026-11-01', 100, 'manual');
        """
    )


def test_import_account_key_migration_round_trip(tmp_path):
    db = tmp_path / "fintrack.db"
    _alembic(db, command.upgrade, _PREV)
    conn = sqlite3.connect(db)
    _seed(conn)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO balance_history (account_id, as_of, balance, source)"
            " VALUES (1, '2026-11-02', 1, 'sync')"
        )
    conn.commit()
    conn.close()

    _alembic(db, command.upgrade, _HEAD)
    conn = sqlite3.connect(db)
    assert "account_key" in _columns(conn, "imports")
    conn.execute(
        "INSERT INTO balance_history (account_id, as_of, balance, source)"
        " VALUES (1, '2026-11-02', 120, 'sync')"
    )
    conn.commit()
    assert conn.execute("SELECT count(*) FROM balance_history").fetchone()[0] == 2
    conn.close()

    _alembic(db, command.downgrade, _PREV)
    conn = sqlite3.connect(db)
    assert "account_key" not in _columns(conn, "imports")
    # The sync point goes; the manual one stays.
    assert conn.execute("SELECT source FROM balance_history").fetchall() == [
        ("manual",)
    ]
    conn.close()
