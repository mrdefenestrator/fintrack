import io

import pytest

from fintrack.ledger.repository.accounts import add_account
from fintrack.snapshots.repository import get_snapshot_id


@pytest.fixture
def snapshot_id(conn):
    """The 'ledger' snapshot id the conftest `app` fixture creates. add_account
    defaults to the separate 'default' snapshot, so tests that seed accounts
    which detect-account (scoped to 'ledger') must find have to pass this
    explicitly."""
    return get_snapshot_id(conn, "ledger")


@pytest.fixture
def ofx_with_meta_bytes():
    content = """<?xml version="1.0" encoding="UTF-8"?>
<?OFX OFXHEADER="200" VERSION="220"?>
<OFX>
  <SIGNONMSGSRSV1>
    <SONRS>
      <STATUS><CODE>0</CODE><SEVERITY>INFO</SEVERITY></STATUS>
      <DTSERVER>20240115120000</DTSERVER>
      <LANGUAGE>ENG</LANGUAGE>
      <FI><ORG>Chase</ORG><FID>10898</FID></FI>
    </SONRS>
  </SIGNONMSGSRSV1>
  <BANKMSGSRSV1>
    <STMTTRNRS>
      <STMTRS>
        <BANKACCTFROM>
          <ACCTID>1234567890</ACCTID>
          <ACCTTYPE>CHECKING</ACCTTYPE>
        </BANKACCTFROM>
        <BANKTRANLIST>
          <STMTTRN>
            <TRNTYPE>DEBIT</TRNTYPE>
            <DTPOSTED>20240115120000</DTPOSTED>
            <TRNAMT>-42.50</TRNAMT>
            <FITID>20240115001</FITID>
            <NAME>WHOLE FOODS</NAME>
          </STMTTRN>
        </BANKTRANLIST>
      </STMTRS>
    </STMTTRNRS>
  </BANKMSGSRSV1>
</OFX>"""
    return content.encode()


def test_detect_account_ofx_prefills_institution(client, ofx_with_meta_bytes):
    response = client.post(
        "/s/ledger/import/detect-account",
        data={"files": (io.BytesIO(ofx_with_meta_bytes), "test.ofx")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 200
    html = response.data.decode()
    assert "Chase" in html


def test_detect_account_ofx_no_accounts_shows_expanded_form(
    client, ofx_with_meta_bytes
):
    response = client.post(
        "/s/ledger/import/detect-account",
        data={"files": (io.BytesIO(ofx_with_meta_bytes), "test.ofx")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 200
    html = response.data.decode()
    assert "No accounts yet" in html


def test_detect_account_csv_returns_empty_form(client):
    csv_bytes = b"Transaction Date,Description,Amount\n01/15/2024,COFFEE,-5.00\n"
    response = client.post(
        "/s/ledger/import/detect-account",
        data={"files": (io.BytesIO(csv_bytes), "test.csv")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 200
    # form rendered without error
    assert b"account-panel" in response.data


def test_detect_account_corrupt_file_degrades_gracefully(client):
    response = client.post(
        "/s/ledger/import/detect-account",
        data={"files": (io.BytesIO(b"not valid ofx"), "test.ofx")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 200
    assert b"account-panel" in response.data


# ---------------------------------------------------------------------------
# Auto-detect must not clobber a manual selection (issue 10)
# ---------------------------------------------------------------------------


def _is_selected(html: str, account_id: int) -> bool:
    return f'value="{account_id}" selected' in html


def test_detect_account_matches_confident_single_candidate(
    client, conn, snapshot_id, ofx_with_meta_bytes
):
    """Institution + type + last-4-in-name match wins over a stale prior pick."""
    stale_id = add_account(
        conn,
        name="Wells Checking",
        institution="Wells Fargo",
        account_type="checking",
        snapshot_id=snapshot_id,
    )
    match_id = add_account(
        conn,
        name="Chase Checking ...7890",
        institution="Chase",
        account_type="checking",
        snapshot_id=snapshot_id,
    )
    response = client.post(
        "/s/ledger/import/detect-account",
        data={
            "files": (io.BytesIO(ofx_with_meta_bytes), "test.ofx"),
            "account_id": str(stale_id),
        },
        content_type="multipart/form-data",
    )
    html = response.data.decode()
    assert _is_selected(html, match_id)
    assert not _is_selected(html, stale_id)


def test_detect_account_ambiguous_candidates_preserve_prior_selection(
    client, conn, snapshot_id, ofx_with_meta_bytes
):
    """Two same-institution/type accounts with no last-4 hint in either name
    is not confident enough to auto-select; the user's existing pick sticks."""
    prev_id = add_account(
        conn,
        name="Chase Checking A",
        institution="Chase",
        account_type="checking",
        snapshot_id=snapshot_id,
    )
    add_account(
        conn,
        name="Chase Checking B",
        institution="Chase",
        account_type="checking",
        snapshot_id=snapshot_id,
    )
    response = client.post(
        "/s/ledger/import/detect-account",
        data={
            "files": (io.BytesIO(ofx_with_meta_bytes), "test.ofx"),
            "account_id": str(prev_id),
        },
        content_type="multipart/form-data",
    )
    html = response.data.decode()
    assert _is_selected(html, prev_id)


def test_detect_account_no_institution_match_preserves_prior_selection(
    client, conn, snapshot_id, ofx_with_meta_bytes
):
    """When no account matches the OFX institution/type at all, the user's
    existing selection is kept rather than being reset to 'Select account...'."""
    prev_id = add_account(
        conn,
        name="Wells Checking",
        institution="Wells Fargo",
        account_type="checking",
        snapshot_id=snapshot_id,
    )
    response = client.post(
        "/s/ledger/import/detect-account",
        data={
            "files": (io.BytesIO(ofx_with_meta_bytes), "test.ofx"),
            "account_id": str(prev_id),
        },
        content_type="multipart/form-data",
    )
    html = response.data.decode()
    assert _is_selected(html, prev_id)


def test_detect_account_no_match_no_prior_selection_stays_unselected(
    client, conn, snapshot_id, ofx_with_meta_bytes
):
    """With no confident match and nothing previously selected, the dropdown
    is left on 'Select account...' rather than guessing."""
    add_account(
        conn,
        name="Wells Checking",
        institution="Wells Fargo",
        account_type="checking",
        snapshot_id=snapshot_id,
    )
    response = client.post(
        "/s/ledger/import/detect-account",
        data={"files": (io.BytesIO(ofx_with_meta_bytes), "test.ofx")},
        content_type="multipart/form-data",
    )
    html = response.data.decode()
    assert "selected" not in html.split("Select account")[1].split("</select>")[0]


# ---------------------------------------------------------------------------
# One account per file, remembered account numbers (#145)
# ---------------------------------------------------------------------------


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
        <TRNAMT>-12.34</TRNAMT><FITID>FITID</FITID><NAME>COFFEE</NAME></STMTTRN>
    </BANKTRANLIST>
  </CCSTMTRS></CCSTMTTRNRS></CREDITCARDMSGSRSV1>
</OFX>"""


def _rows(html: str) -> list[str]:
    return html.split('class="import-file-row"')[1:]


def test_detect_account_picks_per_file_with_reasons(
    client, conn, snapshot_id, ofx_with_meta_bytes
):
    checking = add_account(
        conn,
        name="Chase Checking ...7890",
        institution="Chase",
        account_type="checking",
        snapshot_id=snapshot_id,
    )
    card = add_account(
        conn,
        name="Sapphire [0886]",
        institution="Chase",
        account_type="credit_card",
        snapshot_id=snapshot_id,
    )
    response = client.post(
        "/s/ledger/import/detect-account",
        data={
            "files": [
                (io.BytesIO(ofx_with_meta_bytes), "checking.ofx"),
                (io.BytesIO(_CARD_QFX), "Chase0886_Activity_20261110.QFX"),
            ]
        },
        content_type="multipart/form-data",
    )
    first, second = _rows(response.data.decode())
    assert "checking.ofx" in first and _is_selected(first, checking)
    assert "Chase0886_Activity_20261110.QFX" in second
    assert _is_selected(second, card)
    assert "Auto-selected: bank name, last 4 digits 0886" in second


def test_detect_account_remembers_the_account_number(client, conn, snapshot_id):
    """After one import, a timestamp-named file from the same account (no
    other clue at all) goes straight to it."""
    from unittest.mock import patch

    card = add_account(
        conn,
        name="Card",
        institution="PenFed",
        account_type="credit_card",
        snapshot_id=snapshot_id,
    )
    add_account(
        conn,
        name="Other Card",
        institution="PenFed",
        account_type="credit_card",
        snapshot_id=snapshot_id,
    )
    with patch("web.routes.imports.classify_and_cache", return_value=(0, None)):
        client.post(
            "/s/ledger/import/upload",
            data={
                "account_id": str(card),
                "files": (io.BytesIO(_CARD_QFX), "2026-11-10T19_47_02.607Z.QFX"),
            },
            content_type="multipart/form-data",
        )
    later = _CARD_QFX.replace(b">FITID<", b">LATER<")
    response = client.post(
        "/s/ledger/import/detect-account",
        data={"files": (io.BytesIO(later), "2026-12-10T08_00_00.000Z.QFX")},
        content_type="multipart/form-data",
    )
    [row] = _rows(response.data.decode())
    assert _is_selected(row, card)
    assert "same account number" in row


def test_create_account_keeps_the_file_rows(client, conn, snapshot_id):
    """Creating an account from the panel keeps each file's pick and gives the
    new account to the files that had none."""
    kept = add_account(
        conn,
        name="Kept",
        institution="Bank",
        account_type="checking",
        snapshot_id=snapshot_id,
    )
    response = client.post(
        "/s/ledger/import/accounts",
        data={
            "acct_name": "New Card",
            "acct_institution": "Bank",
            "acct_type": "credit_card",
            "file_name": ["a.qfx", "b.qfx"],
            "account_id": [str(kept), ""],
            "match_reason": ["same account number", ""],
        },
    )
    first, second = _rows(response.data.decode())
    assert _is_selected(first, kept) and "same account number" in first
    new_id = int(second.split('" selected')[0].rsplit('value="', 1)[1])
    assert new_id != kept
