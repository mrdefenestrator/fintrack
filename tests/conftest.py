"""Suite-wide test setup."""

from flask.testing import FlaskClient

from fintrack.auth.testing import SignedInClient
from web.app import FintrackFlask

# Every page needs a signed-in user (#175). Route tests are about their pages,
# not sign-in, so ``app.test_client()`` starts signed in — set here, at
# collection, so module-scoped client fixtures get it too. Tests of sign-in
# itself use ``anonymous_client(app)``.
FintrackFlask.test_client_class = SignedInClient


def anonymous_client(app) -> FlaskClient:
    return FlaskClient(app, app.response_class, use_cookies=True)
