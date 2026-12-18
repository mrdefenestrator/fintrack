"""Script endpoints for bank userscripts (#145)."""

import io
from decimal import Decimal
from unittest.mock import patch

import pytest

from fintrack.accounts.balance_history import get_balance_history
from fintrack.ledger.repository.accounts import add_account, get_account_by_id
from fintrack.ledger.repository.imports import get_staging_imports
from fintrack.snapshots.repository import get_snapshot_id

TOKEN = "s3cret"
AUTH = {"Authorization": f"Bearer {TOKEN}"}

_CARD_QFX = b"""<?xml version="1.0" encoding="UTF-8"?>
<?OFX OFXHEADER="200" VERSION="220"?>
<OFX>
  <SIGNONMSGSRSV1><SONRS>
    <STATUS><CODE>0</CODE><SEVERITY>INFO</SEVERITY></STATUS>
    <DTSERVER>20261110120000</DTSERVER><LANGUAGE>ENG</LANGUAGE>
    <FI><ORG>B1</ORG><FID>10898</FID></FI>
  </SONRS></SIGNONMSGSRSV1>
  <CREDITCARDMSGSRSV1><CCSTMTTRNRS><CCSTMTRS>
    <CCACCTFROM><ACCTID>4111111111110886</ACCTID></CCACCTFROM>
    <BANKTRANLIST>
      <STMTTRN><TRNTYPE>DEBIT</TRNTYPE><DTPOSTED>20261101</DTPOSTED>
        <TRNAMT>-12.34</TRNAMT><FITID>F1</FITID><NAME>COFFEE</NAME></STMTTRN>
    </BANKTRANLIST>
  </CCSTMTRS></CCSTMTTRNRS></CREDITCARDMSGSRSV1>
</OFX>"""


@pytest.fixture
def app(app):
    app.config["API_TOKEN"] = TOKEN
    return app


@pytest.fixture
def sid(conn):
    return get_snapshot_id(conn, "ledger")


def _add(conn, sid, name, institution, account_type):
    return add_account(
        conn,
        name=name,
        institution=institution,
        account_type=account_type,
        snapshot_id=sid,
    )


def _send(client, name, body=_CARD_QFX, **form):
    with patch("web.routes.imports.classify_and_cache", return_value=(0, None)):
        return client.post(
            "/s/ledger/api/import",
            data={"file": (io.BytesIO(body), name), **form},
            content_type="multipart/form-data",
            headers=AUTH,
        )


# -- token -------------------------------------------------------------------


def test_endpoints_are_off_without_a_configured_token(app, client):
    app.config["API_TOKEN"] = None
    r = client.post("/s/ledger/api/balance", json={}, headers=AUTH)
    assert r.status_code == 403
    assert "FINTRACK_API_TOKEN" in r.get_json()["error"]


@pytest.mark.parametrize(
    "headers", [{}, {"Authorization": "Bearer nope"}, {"Authorization": TOKEN}]
)
def test_a_missing_or_wrong_token_is_refused(client, headers):
    r = client.post("/s/ledger/api/balance", json={}, headers=headers)
    assert r.status_code == 401
    assert r.get_json() == {"ok": False, "error": "Missing or wrong token."}


# -- import ------------------------------------------------------------------


def test_import_picks_the_account_and_stages(client, conn, sid):
    card = _add(conn, sid, "Sapphire [0886]", "Chase", "credit_card")
    _add(conn, sid, "Chase Checking", "Chase", "checking")
    r = _send(client, "Chase0886_Activity_20261110.QFX")
    assert r.status_code == 200, r.get_json()
    [f] = r.get_json()["files"]
    assert f["status"] == "staged"
    assert (f["account_id"], f["account"]) == (card, "Sapphire [0886]")
    assert f["reason"] == "bank name, last 4 digits 0886"
    assert f["new"] == 1
    [staged] = get_staging_imports(conn, sid)
    assert staged["account_id"] == card


def test_resending_the_same_file_is_not_an_error(client, conn, sid):
    _add(conn, sid, "Sapphire [0886]", "Chase", "credit_card")
    _send(client, "Chase0886_Activity_20261110.QFX")
    r = _send(client, "Chase0886_Activity_20261110.QFX")
    assert r.status_code == 200
    assert r.get_json()["files"][0]["status"] == "already_imported"


def test_an_unmatched_file_is_refused_not_guessed(client, conn, sid):
    _add(conn, sid, "One", "Bank A", "credit_card")
    _add(conn, sid, "Two", "Bank B", "credit_card")
    r = _send(client, "2026-11-10T19_47_02.607Z.QFX")
    assert r.status_code == 422
    body = r.get_json()
    assert body["ok"] is False
    assert body["files"][0]["status"] == "unmatched"
    assert get_staging_imports(conn, sid) == []


def test_import_into_a_named_account(client, conn, sid):
    two = _add(conn, sid, "Two", "Bank B", "credit_card")
    _add(conn, sid, "One", "Bank A", "credit_card")
    r = _send(client, "2026-11-10T19_47_02.607Z.QFX", account="two")
    assert r.status_code == 200
    assert r.get_json()["files"][0]["account_id"] == two


def test_import_without_a_file(client):
    r = client.post("/s/ledger/api/import", data={}, headers=AUTH)
    assert r.status_code == 400


# -- balance -----------------------------------------------------------------


def test_balance_for_a_cash_account(client, conn, sid):
    acct = _add(conn, sid, "Venmo", "Venmo", "checking")
    r = client.post(
        "/s/ledger/api/balance",
        json={"account": "Venmo", "balance": "$1,234.50", "as_of": "2026-11-10"},
        headers=AUTH,
    )
    assert r.status_code == 200, r.get_json()
    assert r.get_json() == {
        "ok": True,
        "account": "Venmo",
        "account_id": acct,
        "balance": "1234.50",
        "as_of": "2026-11-10",
    }
    [point] = get_balance_history(conn, acct)
    assert (point["source"], point["balance"]) == ("sync", Decimal("1234.50"))
    assert get_account_by_id(conn, acct)["balance"] == Decimal("1234.50")


@pytest.mark.parametrize(
    ("account_type", "sent", "stored"),
    [
        ("credit_card", "512.00", "-512.00"),  # owed
        ("credit_card", "-20.00", "20.00"),  # a credit balance
        ("loan", "180000", "-180000.00"),
        ("loan", "-180000", "-180000.00"),
    ],
)
def test_cards_and_loans_store_owed_as_negative(
    client, conn, sid, account_type, sent, stored
):
    acct = _add(conn, sid, "Owed", "Bank", account_type)
    r = client.post(
        "/s/ledger/api/balance",
        data={"account": str(acct), "balance": sent},
        headers=AUTH,
    )
    assert r.status_code == 200, r.get_json()
    assert get_balance_history(conn, acct)[-1]["balance"] == Decimal(stored)


def test_balance_needs_one_clear_account(client, conn, sid):
    _add(conn, sid, "Savings", "Bank A", "savings")
    b = _add(conn, sid, "Savings", "Bank B", "savings")
    r = client.post(
        "/s/ledger/api/balance",
        json={"account": "Savings", "balance": "1"},
        headers=AUTH,
    )
    assert r.status_code == 422
    assert "add institution" in r.get_json()["error"]
    r = client.post(
        "/s/ledger/api/balance",
        json={"account": "Savings", "institution": "bank b", "balance": "1"},
        headers=AUTH,
    )
    assert r.get_json()["account_id"] == b


@pytest.mark.parametrize(
    ("body", "error"),
    [
        ({"account": "Wallet"}, "Send 'balance'"),
        ({"account": "Wallet", "balance": "lots"}, "isn't a number"),
        ({"account": "Wallet", "balance": "1", "as_of": "11/10"}, "YYYY-MM-DD"),
        ({"account": "Nope", "balance": "1"}, "No cash, card or loan account"),
    ],
)
def test_balance_input_errors(client, conn, sid, body, error):
    _add(conn, sid, "Wallet", "Bank", "checking")
    r = client.post("/s/ledger/api/balance", json=body, headers=AUTH)
    assert r.status_code == 422
    assert error in r.get_json()["error"]


def test_unknown_snapshot_answers_json(client):
    r = client.post("/s/nope/api/balance", json={}, headers=AUTH)
    assert r.status_code == 404
    assert r.get_json()["ok"] is False
