"""User accounts: the only module here that queries the auth tables."""

import re
import secrets
from datetime import UTC, datetime
from typing import TypedDict

from sqlalchemy import Engine, func, insert, select, update
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

from .schema import AuthSchema

MIN_PASSWORD_LENGTH = 8
_USERNAME = re.compile(r"^[a-z0-9][a-z0-9._@-]{0,63}$")
_SECRET_KEY = "secret_key"

# Checked when the username doesn't exist, so a wrong name takes as long as a
# wrong password and timing doesn't reveal which usernames are real.
_DUMMY_HASH = generate_password_hash(secrets.token_hex(16))


class AuthError(ValueError):
    """A user-management request that can't be done (bad name, short
    password, duplicate or missing user). The message is fit to show."""


class User(TypedDict):
    id: int
    username: str
    session_version: int
    created_at: datetime | None
    last_login_at: datetime | None


def normalize_username(username: str) -> str:
    name = (username or "").strip().lower()
    if not _USERNAME.match(name):
        raise AuthError(
            "Usernames are 1-64 characters: letters, digits, '.', '_', '@' or "
            "'-', starting with a letter or digit."
        )
    return name


def _check_password(password: str) -> None:
    if len(password or "") < MIN_PASSWORD_LENGTH:
        raise AuthError(f"Passwords need at least {MIN_PASSWORD_LENGTH} characters.")


class UserStore:
    """User accounts and the session signing key, over the tables from
    ``define_tables``."""

    def __init__(self, engine: Engine, schema: AuthSchema):
        self.engine = engine
        self.schema = schema

    def _user_columns(self):
        u = self.schema.users
        return (
            u.c.id,
            u.c.username,
            u.c.session_version,
            u.c.created_at,
            u.c.last_login_at,
        )

    def _row_to_user(self, row) -> User:
        return User(
            id=row.id,
            username=row.username,
            session_version=row.session_version,
            created_at=row.created_at,
            last_login_at=row.last_login_at,
        )

    def count_users(self) -> int:
        with self.engine.connect() as conn:
            return conn.execute(
                select(func.count()).select_from(self.schema.users)
            ).scalar_one()

    def list_users(self) -> list[User]:
        u = self.schema.users
        with self.engine.connect() as conn:
            rows = conn.execute(select(*self._user_columns()).order_by(u.c.username))
            return [self._row_to_user(r) for r in rows]

    def get_user(self, user_id: int) -> User | None:
        u = self.schema.users
        with self.engine.connect() as conn:
            row = conn.execute(
                select(*self._user_columns()).where(u.c.id == user_id)
            ).first()
        return self._row_to_user(row) if row else None

    def add_user(self, username: str, password: str) -> User:
        name = normalize_username(username)
        _check_password(password)
        u = self.schema.users
        try:
            with self.engine.begin() as conn:
                user_id = conn.execute(
                    insert(u).values(
                        username=name,
                        password_hash=generate_password_hash(password),
                        session_version=1,
                    )
                ).inserted_primary_key[0]
        except IntegrityError:
            raise AuthError(f"User already exists: {name}") from None
        return self.get_user(user_id)

    def set_password(self, username: str, password: str) -> None:
        """Change a password and sign that user out of every session."""
        name = normalize_username(username)
        _check_password(password)
        u = self.schema.users
        with self.engine.begin() as conn:
            changed = conn.execute(
                update(u)
                .where(u.c.username == name)
                .values(
                    password_hash=generate_password_hash(password),
                    session_version=u.c.session_version + 1,
                )
            ).rowcount
        if not changed:
            raise AuthError(f"No such user: {name}")

    def remove_user(self, username: str) -> None:
        name = normalize_username(username)
        u = self.schema.users
        with self.engine.begin() as conn:
            removed = conn.execute(u.delete().where(u.c.username == name)).rowcount
        if not removed:
            raise AuthError(f"No such user: {name}")

    def authenticate(self, username: str, password: str) -> User | None:
        """The user these credentials belong to, or None."""
        try:
            name = normalize_username(username)
        except AuthError:
            name = None
        u = self.schema.users
        row = None
        if name:
            with self.engine.connect() as conn:
                row = conn.execute(
                    select(*self._user_columns(), u.c.password_hash).where(
                        u.c.username == name
                    )
                ).first()
        if row is None:
            check_password_hash(_DUMMY_HASH, password or "")
            return None
        if not check_password_hash(row.password_hash, password or ""):
            return None
        return self._row_to_user(row)

    def record_login(self, user_id: int) -> None:
        u = self.schema.users
        with self.engine.begin() as conn:
            conn.execute(
                update(u)
                .where(u.c.id == user_id)
                .values(last_login_at=datetime.now(UTC))
            )

    def secret_key(self) -> str:
        """The session signing key, generated and saved on first use."""
        s = self.schema.settings
        with self.engine.begin() as conn:
            value = conn.execute(
                select(s.c.value).where(s.c.key == _SECRET_KEY)
            ).scalar_one_or_none()
            if value is None:
                value = secrets.token_hex(32)
                conn.execute(insert(s).values(key=_SECRET_KEY, value=value))
        return value
