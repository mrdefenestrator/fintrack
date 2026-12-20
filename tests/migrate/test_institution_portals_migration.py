"""Migration c0d1e2f3a4b5 (#155): the institution_portals table, up and down."""

import os
import sqlite3

import pytest
from alembic import command
from alembic.config import Config

_PREV = "b9c0d1e2f3a4"
_HEAD = "c0d1e2f3a4b5"
_ALEMBIC_INI = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "alembic.ini"
)


def _alembic(db_path, fn, revision):
    os.environ["FINTRACK_DB"] = str(db_path)
    fn(Config(_ALEMBIC_INI), revision)


def _tables(conn):
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}


def test_institution_portals_migration_round_trip(tmp_path):
    db = tmp_path / "fintrack.db"
    _alembic(db, command.upgrade, _PREV)
    _alembic(db, command.upgrade, _HEAD)
    conn = sqlite3.connect(db)
    assert "institution_portals" in _tables(conn)
    conn.execute("INSERT INTO snapshots (id, name) VALUES (1, 's')")
    insert = (
        "INSERT INTO institution_portals (snapshot_id, institution_key,"
        " institution, url) VALUES (1, 'chase', 'Chase', 'https://chase.com')"
    )
    conn.execute(insert)
    # One link per institution per snapshot.
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(insert)
    conn.commit()
    conn.close()

    _alembic(db, command.downgrade, _PREV)
    conn = sqlite3.connect(db)
    assert "institution_portals" not in _tables(conn)
    conn.close()
