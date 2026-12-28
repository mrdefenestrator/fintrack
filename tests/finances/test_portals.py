"""Institution portal links (#155): fintrack.accounts.portals and the
`fintrack institutions` command."""

import pytest
from click.testing import CliRunner
from sqlalchemy import create_engine

from fintrack.accounts.portals import (
    get_portal_urls,
    list_portals,
    normalize_url,
    portal_label,
    portal_url,
    set_portal,
)
from fintrack.accounts.repository import add_account
from fintrack.cli import cli
from fintrack.core.db import init_db
from fintrack.core.names import name_key
from fintrack.snapshots.repository import (
    copy_snapshot,
    create_snapshot,
    delete_snapshot,
)


@pytest.fixture()
def conn():
    engine = create_engine("sqlite:///:memory:", future=True)
    init_db(engine)
    with engine.connect() as c:
        yield c


@pytest.mark.parametrize(
    ("raw", "stored"),
    [
        ("https://www.chase.com/login", "https://www.chase.com/login"),
        ("  chase.com ", "https://chase.com"),
        ("http://localhost:8080/x", "http://localhost:8080/x"),
        ("", None),
        (None, None),
    ],
)
def test_normalize_url(raw, stored):
    assert normalize_url(raw) == stored


@pytest.mark.parametrize(
    "raw",
    [
        "javascript:alert(1)",
        "ftp://chase.com",
        "chase",
        "https://chase .com",
        "https://chase.com:abc",
        "data:text/html,hi",
        "mailto:a@b.com",
        "https://user:pw@chase.com",
        "https://chase.com\\@evil.com",
        "https://.",
        "https://chase.",
        "https://.com",
    ],
)
def test_normalize_url_rejects_non_web_addresses(raw):
    with pytest.raises(ValueError, match="web address"):
        normalize_url(raw)


def test_name_key_ignores_case_and_punctuation_in_any_script():
    assert name_key("U.S. Bank") == name_key("us bank") == "usbank"
    assert name_key("招商银行") == "招商银行"
    assert name_key("Société Générale") == name_key("SOCIÉTÉ GÉNÉRALE")
    assert name_key("—") == name_key(None) == ""


def test_non_latin_institutions_get_links(conn):
    sid = create_snapshot(conn, "s")
    set_portal(conn, sid, "招商银行", "cmbchina.com")
    assert portal_url(get_portal_urls(conn, sid), "招商银行") == "https://cmbchina.com"


def test_portal_label_is_the_host():
    assert portal_label("https://www.chase.com/login?x=1") == "chase.com"
    assert portal_label("https://secure.ally.com") == "secure.ally.com"


def test_set_update_and_clear(conn):
    sid = create_snapshot(conn, "s")
    set_portal(conn, sid, "US Bank", "usbank.com")
    set_portal(conn, sid, "U.S. Bank", "https://onlinebanking.usbank.com")
    urls = get_portal_urls(conn, sid)
    assert urls == {"usbank": "https://onlinebanking.usbank.com"}
    assert portal_url(urls, "us bank") == "https://onlinebanking.usbank.com"
    assert portal_url(urls, None) is None
    set_portal(conn, sid, "US Bank", "")
    assert get_portal_urls(conn, sid) == {}
    with pytest.raises(ValueError):
        set_portal(conn, sid, " ", "chase.com")


def test_links_are_per_snapshot_copied_and_cascade(conn):
    a = create_snapshot(conn, "a")
    b = create_snapshot(conn, "b")
    set_portal(conn, a, "Chase", "chase.com")
    assert get_portal_urls(conn, b) == {}
    copy = copy_snapshot(conn, a, "copy")
    assert get_portal_urls(conn, copy) == {"chase": "https://chase.com"}
    delete_snapshot(conn, a)
    assert get_portal_urls(conn, a) == {}
    assert get_portal_urls(conn, copy) == {"chase": "https://chase.com"}


def test_list_portals_joins_holdings_and_links(conn):
    sid = create_snapshot(conn, "s")
    add_account(
        conn, sid, {"name": "Checking", "type": "checking", "institution": "Chase"}
    )
    add_account(
        conn, sid, {"name": "Card", "type": "credit_card", "institution": "chase"}
    )
    add_account(
        conn, sid, {"name": "Savings", "type": "savings", "institution": "Ally"}
    )
    add_account(conn, sid, {"name": "Cash", "type": "checking"})
    set_portal(conn, sid, "Chase", "chase.com")
    set_portal(conn, sid, "Old Bank", "oldbank.com")  # no holding names it
    assert list_portals(conn, sid) == [
        {"institution": "Ally", "url": "", "holdings": 1},
        {"institution": "Chase", "url": "https://chase.com", "holdings": 2},
        {"institution": "Old Bank", "url": "https://oldbank.com", "holdings": 0},
    ]


def _invoke(db, *args):
    return CliRunner().invoke(cli, ["--db", str(db), *args])


def test_cli_institutions(tmp_path, monkeypatch):
    db = tmp_path / "t.db"
    assert _invoke(db, "snapshots", "add", "main").exit_code == 0
    assert "No institutions yet." in _invoke(db, "institutions").output
    assert (
        _invoke(
            db,
            "accounts",
            "add",
            "--name",
            "Checking",
            "--type",
            "checking",
            "--institution",
            "Chase",
        ).exit_code
        == 0
    )

    out = _invoke(db, "institutions", "set", "chase", "chase.com/login")
    assert out.exit_code == 0, out.output
    assert "https://chase.com/login" in out.output
    assert "No holding names" not in out.output
    listing = _invoke(db, "institutions", "list").output
    assert "Chase" in listing and "https://chase.com/login" in listing

    assert (
        "No holding names Ally"
        in _invoke(db, "institutions", "set", "Ally", "ally.com").output
    )
    assert _invoke(db, "institutions", "set", "Ally", "javascript:x").exit_code != 0

    opened = []
    monkeypatch.setattr("click.launch", lambda url: opened.append(url))
    assert _invoke(db, "institutions", "open", "CHASE").exit_code == 0
    assert opened == ["https://chase.com/login"]

    assert _invoke(db, "institutions", "clear", "Chase").exit_code == 0
    assert _invoke(db, "institutions", "clear", "Chase").exit_code != 0
    missing = _invoke(db, "institutions", "open", "Chase")
    assert missing.exit_code != 0
    assert "has no portal link" in missing.output
