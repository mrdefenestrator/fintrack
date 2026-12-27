"""Sign-in for a Flask app: ``init_auth(app, store)``.

Every request needs a signed-in session except static files, the auth pages,
and whatever the host exempts (e.g. a token-protected API). The session is
Flask's signed cookie holding the user id and their session version; the
version is checked against the database on each request, so a password
change or a removed user signs those sessions out.

Unsafe requests (POST, PUT, PATCH, DELETE) from another site are refused by
their Sec-Fetch-Site / Origin headers, the same check as Go's
``http.CrossOriginProtection``; it needs no per-form tokens, so htmx and plain
forms work unchanged. Exempt endpoints skip it too: they must not rely on
the session cookie.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import timedelta
from urllib.parse import urlsplit

from flask import (
    Blueprint,
    Flask,
    Response,
    abort,
    current_app,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask.sessions import SecureCookieSessionInterface

from .store import UserStore
from .throttle import LoginThrottle

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})
_UID = "uid"
_VERSION = "sv"

bp = Blueprint("auth", __name__, template_folder="templates")


@dataclass
class AuthState:
    store: UserStore
    exempt_endpoints: frozenset[str]
    exempt_blueprints: frozenset[str]
    setup_hint: str
    throttle: LoginThrottle = field(default_factory=LoginThrottle)


class _SessionInterface(SecureCookieSessionInterface):
    """Marks the cookie Secure whenever the request came over HTTPS, so one
    deployment works on both http:// and https:// addresses."""

    def get_cookie_secure(self, app: Flask) -> bool:
        return bool(app.config.get("SESSION_COOKIE_SECURE")) or request.is_secure


def init_auth(
    app: Flask,
    store: UserStore,
    *,
    exempt_endpoints: Iterable[str] = (),
    exempt_blueprints: Iterable[str] = (),
    cookie_name: str | None = None,
    secret_key: str | None = None,
    lifetime: timedelta = timedelta(days=30),
    setup_hint: str = "",
) -> None:
    """Require sign-in on every route of ``app``.

    ``secret_key`` signs the session cookie; without one (and with no
    ``app.secret_key``) a key is generated once and kept in the database.
    ``cookie_name`` keeps two apps on one host name from sharing a cookie.
    ``setup_hint`` is shown on the sign-in page while no user exists.
    """
    app.secret_key = secret_key or app.secret_key or store.secret_key()
    app.config["PERMANENT_SESSION_LIFETIME"] = lifetime
    # Flask's default is None (no attribute); Lax keeps the cookie off
    # cross-site POSTs while links from elsewhere still arrive signed in.
    app.config["SESSION_COOKIE_SAMESITE"] = (
        app.config.get("SESSION_COOKIE_SAMESITE") or "Lax"
    )
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    if cookie_name:
        app.config["SESSION_COOKIE_NAME"] = cookie_name
    app.session_interface = _SessionInterface()

    app.extensions["auth"] = AuthState(
        store=store,
        exempt_endpoints=frozenset(
            {"static", "auth.login", "auth.logout", *exempt_endpoints}
        ),
        exempt_blueprints=frozenset(exempt_blueprints),
        setup_hint=setup_hint,
    )
    app.register_blueprint(bp)
    # First of all the URL value preprocessors, which run before any
    # before_request hook: a blueprint's preprocessor that looks a URL value
    # up (and 404s) must not run for a visitor who isn't signed in.
    app.url_value_preprocessors.setdefault(None, []).insert(0, _guard)

    @app.context_processor
    def _current_user():
        return {"current_user": g.get("user")}


def _state() -> AuthState:
    return current_app.extensions["auth"]


def current_user():
    """The signed-in user for this request, or None."""
    return g.get("user")


def _exempt() -> bool:
    state = _state()
    if request.endpoint in state.exempt_endpoints:
        return True
    return any(b in state.exempt_blueprints for b in request.blueprints)


def cross_origin(req=None) -> bool:
    """True when an unsafe request came from another site."""
    req = req or request
    if req.method in _SAFE_METHODS:
        return False
    fetch_site = req.headers.get("Sec-Fetch-Site")
    if fetch_site:
        return fetch_site not in ("same-origin", "none")
    origin = req.headers.get("Origin")
    if not origin:
        # Neither header: not a browser (browsers send Origin on every POST),
        # so there's no ambient cookie being abused.
        return False
    return urlsplit(origin).netloc != req.host


def _load_user():
    uid = session.get(_UID)
    if uid is None:
        return None
    user = _state().store.get_user(uid)
    if user is None or user["session_version"] != session.get(_VERSION):
        session.clear()
        return None
    return user


def _guard(endpoint, values):
    g.user = None
    if _exempt():
        return
    if cross_origin():
        abort(403, description="Cross-site request refused.")
    g.user = _load_user()
    if g.user is None:
        abort(_sign_in_required())


def _sign_in_required() -> Response:
    if request.headers.get("HX-Request"):
        # htmx would swap a login page into whatever it was updating; send
        # the whole window to the sign-in page instead.
        current = request.headers.get("HX-Current-URL", "")
        target = url_for("auth.login", next=_local_path(current) or None)
        resp = current_app.make_response(("", 401))
        resp.headers["HX-Redirect"] = target
        return resp
    if request.method in ("GET", "HEAD"):
        here = request.full_path.rstrip("?")
        return redirect(url_for("auth.login", next=None if here == "/" else here))
    return current_app.make_response(("Sign-in required.", 401))


def _local_path(url: str) -> str:
    """``url``'s path and query if it is on this site, else ''."""
    parts = urlsplit(url or "")
    if parts.netloc and parts.netloc != request.host:
        return ""
    if parts.scheme and parts.scheme not in ("http", "https"):
        return ""
    path = parts.path or ""
    if not path.startswith("/") or path.startswith("//") or "\\" in path:
        return ""
    return path + (f"?{parts.query}" if parts.query else "")


def _safe_next(raw: str | None) -> str:
    """A post-sign-in redirect target that stays on this site."""
    raw = (raw or "").strip()
    parts = urlsplit(raw)
    if parts.scheme or parts.netloc:
        return "/"
    return _local_path(raw) or "/"


def session_values(user) -> dict:
    """What a signed-in session holds for ``user``."""
    return {_UID: user["id"], _VERSION: user["session_version"]}


def sign_in(user) -> None:
    """Start a session for ``user``."""
    session.clear()
    session.update(session_values(user))
    session.permanent = True


@bp.route("/login", methods=["GET", "POST"])
def login():
    state = _state()
    next_url = _safe_next(request.values.get("next"))
    if request.method == "GET" and _load_user():
        return redirect(next_url)

    error, status, username = None, 200, ""
    if request.method == "POST":
        if cross_origin():
            abort(403, description="Cross-site request refused.")
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        keys = (f"ip:{request.remote_addr}", f"user:{username.lower()}")
        wait = state.throttle.retry_after(*keys)
        if wait:
            minutes = (wait + 59) // 60
            error = (
                "Too many failed sign-ins. Try again in "
                f"{minutes} minute{'s' if minutes != 1 else ''}."
            )
            status = 429
        else:
            user = state.store.authenticate(username, password)
            if user is None:
                state.throttle.fail(*keys)
                error, status = "Wrong username or password.", 401
            else:
                state.throttle.reset(*keys)
                state.store.record_login(user["id"])
                sign_in(user)
                return redirect(next_url)

    return (
        render_template(
            "auth/login.html",
            error=error,
            next=next_url if next_url != "/" else "",
            username=username,
            no_users=state.store.count_users() == 0,
            setup_hint=state.setup_hint,
        ),
        status,
    )


@bp.route("/logout", methods=["POST"])
def logout():
    if cross_origin():
        abort(403, description="Cross-site request refused.")
    session.clear()
    return redirect(url_for("auth.login"))
