"""Sign-in for e2e servers (#175).

Every server the e2e tests start shares one signing key and has the same
first user, so a single pre-signed session cookie works on all of them
(cookies ignore the port). Browser contexts get it from the ``context``
fixture, or ``sign_in(context)`` for contexts a test builds itself; the
urllib seeding helpers send it as a header. Sign-in tests use a fresh
context without it.
"""

from pathlib import Path

from flask import Flask
from flask.sessions import SecureCookieSessionInterface
from sqlalchemy import create_engine

from fintrack.auth import UserStore
from fintrack.auth.testing import ensure_user
from fintrack.auth.web import session_values
from fintrack.core.db import init_db
from fintrack.core.models import auth_schema

SECRET_KEY = "e2e-only-signing-key"
COOKIE_NAME = "fintrack_session"
USERNAME = "tester"
PASSWORD = "e2e-password"
SERVER_ENV = {"FINTRACK_SECRET_KEY": SECRET_KEY}


def prepare_db(db_path: Path) -> None:
    """Create the schema and the e2e user before the server starts."""
    engine = create_engine(f"sqlite:///{db_path}", future=True)
    init_db(engine)
    user = ensure_user(UserStore(engine, auth_schema), USERNAME, PASSWORD)
    engine.dispose()
    # The cookie below is signed for this user; every e2e DB starts empty.
    assert (user["id"], user["session_version"]) == (1, 1)


def _cookie_value() -> str:
    app = Flask(__name__)
    app.secret_key = SECRET_KEY
    serializer = SecureCookieSessionInterface().get_signing_serializer(app)
    return serializer.dumps(
        {**session_values({"id": 1, "session_version": 1}), "_permanent": True}
    )


COOKIE_VALUE = _cookie_value()
COOKIE_HEADER = {"Cookie": f"{COOKIE_NAME}={COOKIE_VALUE}"}


def sign_in(context) -> None:
    """Give a Playwright browser context the e2e session."""
    context.add_cookies(
        [
            {
                "name": COOKIE_NAME,
                "value": COOKIE_VALUE,
                "domain": "127.0.0.1",
                "path": "/",
                "httpOnly": True,
                "sameSite": "Lax",
            }
        ]
    )
