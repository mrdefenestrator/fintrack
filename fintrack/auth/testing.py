"""Test helpers: a Flask test client that is already signed in."""

import secrets

from flask.testing import FlaskClient

from .store import AuthError
from .web import session_values

TEST_USERNAME = "tester"


def ensure_user(store, username: str = TEST_USERNAME, password: str | None = None):
    """The named user, created (with ``password`` or a random one) if
    missing."""
    for user in store.list_users():
        if user["username"] == username:
            return user
    try:
        return store.add_user(username, password or secrets.token_urlsafe(16))
    except AuthError:
        # Lost a race with another client creating the same user.
        return next(u for u in store.list_users() if u["username"] == username)


def login_client(client: FlaskClient, username: str = TEST_USERNAME) -> None:
    """Give ``client`` a signed-in session as ``username``."""
    user = ensure_user(client.application.extensions["auth"].store, username)
    with client.session_transaction() as sess:
        sess.update(session_values(user))
        sess.permanent = True


class SignedInClient(FlaskClient):
    """A test client signed in as TEST_USERNAME from the start. Set it as an
    app's ``test_client_class``."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        login_client(self)
