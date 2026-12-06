"""imports remember their account number; 'sync' balance source

Revision ID: b9c0d1e2f3a4
Revises: a8b9c0d1e2f3
Create Date: 2026-12-06 00:00:00.000000

Issue #145: faster statement imports.

1. ``imports.account_key`` holds a hash of the OFX institution + account
   number, so a later file from the same account picks the holding the last
   one went to. NULL for CSVs and for imports made before this change.
2. balance_history gains a 'sync' source: a balance a userscript read off a
   bank site and sent to the balance endpoint. SQLite can't alter a CHECK,
   so the table is rebuilt (same shape as e7f8a9b0c1d2's).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b9c0d1e2f3a4"
down_revision: str | Sequence[str] | None = "a8b9c0d1e2f3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD_SOURCES = "'statement','manual','migration','price','baseline'"
_NEW_SOURCES = "'statement','manual','migration','price','baseline','sync'"


def _rebuild_balance_history(sources: str) -> None:
    op.execute(
        f"""
        CREATE TABLE balance_history_new (
            id INTEGER PRIMARY KEY,
            account_id INTEGER NOT NULL,
            as_of DATE NOT NULL,
            balance NUMERIC(14,2) NOT NULL,
            available NUMERIC(14,2),
            source VARCHAR NOT NULL,
            import_id INTEGER,
            note VARCHAR,
            created_at DATETIME,
            CONSTRAINT ck_balance_history_source CHECK (source IN ({sources})),
            CONSTRAINT uq_balance_history_point UNIQUE (account_id, as_of, source),
            FOREIGN KEY (account_id) REFERENCES holdings (id) ON DELETE CASCADE,
            FOREIGN KEY (import_id) REFERENCES imports (id)
        )
        """
    )
    op.execute(
        "INSERT INTO balance_history_new "
        "SELECT id, account_id, as_of, balance, available, source, import_id, "
        "note, created_at FROM balance_history"
    )
    op.execute("DROP TABLE balance_history")
    op.execute("ALTER TABLE balance_history_new RENAME TO balance_history")


def upgrade() -> None:
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("imports")}
    if "account_key" not in columns:
        op.add_column("imports", sa.Column("account_key", sa.String(), nullable=True))
        op.create_index("ix_imports_account_key", "imports", ["account_key"])
    _rebuild_balance_history(_NEW_SOURCES)


def downgrade() -> None:
    op.execute("DELETE FROM balance_history WHERE source = 'sync'")
    _rebuild_balance_history(_OLD_SOURCES)
    op.drop_index("ix_imports_account_key", "imports")
    with op.batch_alter_table("imports") as batch:
        batch.drop_column("account_key")
