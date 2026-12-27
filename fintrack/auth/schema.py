"""Tables for sign-in, defined on the host app's MetaData.

The host calls ``define_tables(metadata)`` once, next to its own tables, so
its migrations (Alembic autogenerate, or ``create_all``) see them like any
other table.
"""

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import Column, DateTime, Integer, MetaData, String, Table


def _utcnow():
    return datetime.now(UTC)


@dataclass(frozen=True)
class AuthSchema:
    users: Table
    settings: Table


def define_tables(metadata: MetaData) -> AuthSchema:
    users = Table(
        "users",
        metadata,
        Column("id", Integer, primary_key=True),
        # Stored lower-cased: usernames match case-insensitively.
        Column("username", String, unique=True, nullable=False),
        # Werkzeug's salted hash string (scrypt), algorithm and salt included.
        Column("password_hash", String, nullable=False),
        # Copied into the session at sign-in and checked on every request;
        # bumping it (password change) signs the user out everywhere else.
        Column("session_version", Integer, nullable=False, default=1),
        Column("created_at", DateTime, default=_utcnow),
        Column("last_login_at", DateTime),
    )
    # Small key/value store; holds the generated session signing key.
    settings = Table(
        "auth_settings",
        metadata,
        Column("key", String, primary_key=True),
        Column("value", String, nullable=False),
    )
    return AuthSchema(users=users, settings=settings)
