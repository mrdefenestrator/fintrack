"""Password sign-in for a Flask + SQLAlchemy app (#175).

Self-contained on purpose — nothing here imports the rest of fintrack — so
another app can adopt it: define the tables on its MetaData, build a
UserStore, and call init_auth.

    schema = define_tables(metadata)          # next to the app's own tables
    store = UserStore(engine, schema)
    init_auth(app, store, exempt_blueprints=("api",), cookie_name="myapp")

Manage users with the UserStore methods (wrap them in the app's CLI). The
sign-in page is ``auth/login.html``; an app restyles it by shipping its own
template of that name.
"""

from .schema import AuthSchema, define_tables
from .store import MIN_PASSWORD_LENGTH, AuthError, User, UserStore
from .web import cross_origin, current_user, init_auth, sign_in

__all__ = [
    "MIN_PASSWORD_LENGTH",
    "AuthError",
    "AuthSchema",
    "User",
    "UserStore",
    "cross_origin",
    "current_user",
    "define_tables",
    "init_auth",
    "sign_in",
]
