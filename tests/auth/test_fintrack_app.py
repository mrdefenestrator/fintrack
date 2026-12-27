"""Sign-in wired into the fintrack web app and CLI (#175)."""

import pytest
from click.testing import CliRunner

from fintrack.cli import cli
from fintrack.core.models import auth_schema
from tests.conftest import anonymous_client
from web.app import create_app

PASSWORD = "correct horse"


@pytest.fixture
def app(tmp_path):
    app = create_app(db_path=str(tmp_path / "t.db"))
    app.config["TESTING"] = True
    app.config["API_TOKEN"] = "s3cret"
    store = app.extensions["auth"].store
    store.add_user("me", PASSWORD)
    app.test_client().post("/files/new", data={"name": "home"})
    return app


def test_every_page_needs_sign_in(app):
    c = anonymous_client(app)
    for url in ("/", "/s/home", "/s/home/holdings", "/s/home/transactions"):
        resp = c.get(url)
        assert resp.status_code == 302, url
        assert resp.location.startswith("/login"), url
    # An unknown snapshot doesn't 404 (which would reveal that it doesn't
    # exist) before sign-in.
    assert c.get("/s/nope").status_code == 302
    assert c.post("/files/new", data={"name": "x"}).status_code == 401


def test_static_files_need_no_sign_in(app):
    c = anonymous_client(app)
    assert c.get("/static/manifest.webmanifest").status_code == 200
    assert c.get("/static/favicon.svg").status_code == 200


def test_script_endpoints_use_their_token_not_a_session(app):
    c = anonymous_client(app)
    resp = c.post("/s/home/api/balance", data={"account": "x", "balance": "1"})
    assert resp.status_code == 401
    assert resp.get_json()["error"] == "Missing or wrong token."
    resp = c.post(
        "/s/home/api/balance",
        headers={"Authorization": "Bearer s3cret"},
        data={"account": "x", "balance": "1"},
    )
    assert resp.status_code == 422  # past auth: no such account


def test_sign_in_page_and_sign_out(app):
    c = anonymous_client(app)
    page = c.get("/login")
    assert b"data-login-form" in page.data
    assert b"dist/tailwind.css" in page.data
    resp = c.post(
        "/login",
        data={"username": "me", "password": PASSWORD, "next": "/s/home"},
    )
    assert resp.location == "/s/home"
    overview = c.get("/s/home")
    assert overview.status_code == 200
    assert b"data-sign-out" in overview.data
    assert b"Sign out me" in overview.data
    assert c.post("/logout").location == "/login"
    assert c.get("/s/home").status_code == 302


def test_cookie_name_is_app_specific(app):
    c = anonymous_client(app)
    c.post("/login", data={"username": "me", "password": PASSWORD})
    assert c.get_cookie("fintrack_session") is not None


def test_secret_key_from_env(tmp_path, monkeypatch):
    monkeypatch.setenv("FINTRACK_SECRET_KEY", "k" * 40)
    app = create_app(db_path=str(tmp_path / "t.db"))
    assert app.secret_key == "k" * 40


def test_secret_key_is_kept_in_the_db(tmp_path, monkeypatch):
    monkeypatch.delenv("FINTRACK_SECRET_KEY", raising=False)
    db = str(tmp_path / "t.db")
    assert create_app(db_path=db).secret_key == create_app(db_path=db).secret_key


def _invoke(db, *args, input=None):
    return CliRunner().invoke(cli, ["--db", str(db), *args], input=input)


def test_cli_user_commands(tmp_path):
    db = tmp_path / "t.db"
    r = _invoke(db, "user", "list")
    assert "No users" in r.output
    r = _invoke(db, "user", "add", "Me", input=f"{PASSWORD}\n{PASSWORD}\n")
    assert r.exit_code == 0 and "Added user: me" in r.output
    r = _invoke(db, "user", "add", "me", "--password-stdin", input=f"{PASSWORD}\n")
    assert r.exit_code != 0 and "already exists" in r.output
    r = _invoke(db, "user", "passwd", "me", "--password-stdin", input="short\n")
    assert r.exit_code != 0 and "at least 8" in r.output
    r = _invoke(db, "user", "passwd", "me", "--password-stdin", input="new password\n")
    assert r.exit_code == 0
    assert "me" in _invoke(db, "user", "list").output

    app = create_app(db_path=str(db))
    store = app.extensions["auth"].store
    assert store.schema is auth_schema
    assert store.authenticate("me", "new password") is not None

    r = _invoke(db, "user", "remove", "me", "--yes")
    assert r.exit_code == 0
    assert "No users" in _invoke(db, "user", "list").output
