"""fintrack.auth in a bare Flask app: nothing here depends on fintrack, the
same as an app adopting the package would use it."""

from datetime import timedelta

import pytest
from flask import Blueprint, Flask, g, url_for
from flask.testing import FlaskClient
from sqlalchemy import MetaData, create_engine
from sqlalchemy.pool import StaticPool

from fintrack.auth import UserStore, define_tables, init_auth
from fintrack.auth.testing import SignedInClient

PASSWORD = "correct horse"


def _plain(app):
    return FlaskClient(app, app.response_class, use_cookies=True)


@pytest.fixture
def app():
    metadata = MetaData()
    schema = define_tables(metadata)
    engine = create_engine(
        "sqlite://",
        future=True,
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    metadata.create_all(engine)
    app = Flask(__name__)

    @app.route("/")
    def home():
        return f"home {g.user['username']}"

    @app.route("/items/<int:item>", methods=["GET", "POST"])
    def item(item):
        return f"item {item}"

    api = Blueprint("api", __name__, url_prefix="/api")

    @api.route("/ping", methods=["POST"])
    def ping():
        return "pong"

    # A blueprint whose URL preprocessor 404s: must not run before sign-in.
    lookup = Blueprint("lookup", __name__, url_prefix="/s/<name>")

    @lookup.url_value_preprocessor
    def _pull(endpoint, values):
        from flask import abort

        if values.pop("name") != "real":
            abort(404)

    @lookup.route("/page")
    def page():
        return "page"

    app.register_blueprint(api)
    app.register_blueprint(lookup)
    store = UserStore(engine, schema)
    store.add_user("me", PASSWORD)
    init_auth(
        app,
        store,
        exempt_blueprints=("api",),
        cookie_name="myapp",
        setup_hint="Run the CLI.",
    )
    return app


def _login(client, username="me", password=PASSWORD, **extra):
    return client.post(
        "/login", data={"username": username, "password": password, **extra}
    )


def test_pages_redirect_to_sign_in_with_next(app):
    c = _plain(app)
    resp = c.get("/items/3?x=1")
    assert resp.status_code == 302
    assert resp.location == "/login?next=/items/3?x%3D1"
    assert c.get("/").location == "/login"


def test_unknown_lookup_url_doesnt_leak_before_sign_in(app):
    resp = _plain(app).get("/s/secret/page")
    assert resp.status_code == 302


def test_static_and_exempt_blueprint_need_no_session(app):
    c = _plain(app)
    assert c.post("/api/ping").data == b"pong"
    assert c.get("/static/missing.css").status_code == 404


def test_sign_in_and_out(app):
    c = _plain(app)
    resp = _login(c, next="/items/3")
    assert resp.status_code == 302 and resp.location == "/items/3"
    assert c.get("/").data == b"home me"
    cookie = c.get_cookie("myapp")
    assert cookie.http_only and cookie.same_site == "Lax"
    assert not cookie.secure  # plain http
    c.post("/logout")
    assert c.get("/").status_code == 302


def test_cookie_is_secure_over_https(app):
    c = _plain(app)
    _login(c)  # http
    resp = c.post(
        "/login",
        base_url="https://localhost",
        data={"username": "me", "password": PASSWORD},
    )
    assert "Secure" in resp.headers["Set-Cookie"]


def test_session_lasts_thirty_days(app):
    assert app.permanent_session_lifetime == timedelta(days=30)
    c = _plain(app)
    resp = _login(c)
    assert "Expires=" in resp.headers["Set-Cookie"]


def test_wrong_password(app):
    c = _plain(app)
    resp = _login(c, password="nope")
    assert resp.status_code == 401
    assert b"Wrong username or password" in resp.data
    assert c.get("/").status_code == 302


@pytest.mark.parametrize(
    "target",
    [
        "https://evil.example/",
        "//evil.example/x",
        "/\\evil.example",
        "javascript:alert(1)",
    ],
)
def test_next_stays_on_site(app, target):
    resp = _login(_plain(app), next=target)
    assert resp.location == "/"


def test_throttles_repeated_failures(app):
    c = _plain(app)
    for _ in range(5):
        assert _login(c, password="nope").status_code == 401
    resp = _login(c)  # right password, but locked
    assert resp.status_code == 429
    assert b"Too many failed sign-ins" in resp.data


def test_password_change_signs_out_other_sessions(app):
    c = _plain(app)
    _login(c)
    app.extensions["auth"].store.set_password("me", "a new password")
    assert c.get("/").status_code == 302


def test_removed_user_is_signed_out(app):
    c = _plain(app)
    _login(c)
    app.extensions["auth"].store.remove_user("me")
    assert c.get("/").status_code == 302


def test_htmx_request_gets_hx_redirect(app):
    resp = _plain(app).post(
        "/items/3",
        headers={
            "HX-Request": "true",
            "HX-Current-URL": "http://localhost/items/3?y=2",
        },
    )
    assert resp.status_code == 401
    assert resp.headers["HX-Redirect"] == "/login?next=/items/3?y%3D2"


def test_cross_site_posts_are_refused(app):
    c = _plain(app)
    _login(c)
    assert (
        c.post("/items/1", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    )
    assert (
        c.post("/items/1", headers={"Sec-Fetch-Site": "same-site"}).status_code == 403
    )
    assert (
        c.post("/items/1", headers={"Origin": "http://evil.example"}).status_code == 403
    )
    assert c.post("/items/1", headers={"Origin": "null"}).status_code == 403
    assert (
        c.post("/items/1", headers={"Sec-Fetch-Site": "same-origin"}).status_code == 200
    )
    assert c.post("/items/1", headers={"Origin": "http://localhost"}).status_code == 200
    assert c.post("/items/1").status_code == 200  # no browser headers
    # GETs are never refused.
    assert (
        c.get("/items/1", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 200
    )


def test_cross_site_login_and_logout_are_refused(app):
    c = _plain(app)
    hdr = {"Origin": "http://evil.example"}
    assert (
        c.post(
            "/login", headers=hdr, data={"username": "me", "password": PASSWORD}
        ).status_code
        == 403
    )
    _login(c)
    assert c.post("/logout", headers=hdr).status_code == 403
    assert c.get("/").status_code == 200


def test_signed_in_page_redirects_away_from_login(app):
    c = _plain(app)
    _login(c)
    assert c.get("/login?next=/items/2").location == "/items/2"


def test_setup_hint_when_no_users(app):
    app.extensions["auth"].store.remove_user("me")
    resp = _plain(app).get("/login")
    assert b"No users yet" in resp.data and b"Run the CLI." in resp.data


def test_signed_in_test_client(app):
    app.test_client_class = SignedInClient
    assert app.test_client().get("/").data == b"home tester"


def test_login_page_template_is_overridable(app, tmp_path):
    (tmp_path / "auth").mkdir()
    (tmp_path / "auth" / "login.html").write_text("custom {{ next }}")
    from jinja2 import ChoiceLoader, FileSystemLoader

    app.jinja_loader = FileSystemLoader(str(tmp_path))
    app.jinja_env.loader = ChoiceLoader(
        [FileSystemLoader(str(tmp_path)), app.jinja_env.loader]
    )
    assert _plain(app).get("/login?next=/x").data == b"custom /x"


def test_url_for_login(app):
    with app.test_request_context():
        assert url_for("auth.login") == "/login"
