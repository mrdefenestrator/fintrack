import io
from unittest.mock import patch

import pytest

from fintrack.ledger.repository.accounts import add_account
from fintrack.snapshots.repository import get_snapshot_id

_SIMPLE_OFX = b"""\
<?xml version="1.0" encoding="UTF-8"?>
<?OFX OFXHEADER="200" VERSION="220"?>
<OFX>
  <BANKMSGSRSV1>
    <STMTTRNRS>
      <STMTRS>
        <BANKACCTFROM><ACCTID>1234567890</ACCTID></BANKACCTFROM>
        <BANKTRANLIST>
          <STMTTRN>
            <TRNTYPE>DEBIT</TRNTYPE>
            <DTPOSTED>20260401120000</DTPOSTED>
            <TRNAMT>-42.50</TRNAMT>
            <FITID>T001</FITID>
            <NAME>WHOLE FOODS</NAME>
          </STMTTRN>
        </BANKTRANLIST>
      </STMTRS>
    </STMTTRNRS>
  </BANKMSGSRSV1>
</OFX>"""


@pytest.fixture
def snapshot_id(conn):
    """The 'ledger' snapshot the uploads below post to."""
    return get_snapshot_id(conn, "ledger")


def _account(conn, snapshot_id, name="Test"):
    return add_account(
        conn,
        name=name,
        institution="Test Bank",
        account_type="checking",
        snapshot_id=snapshot_id,
    )


def test_upload_shows_classified_count(client, conn, snapshot_id):
    acct_id = _account(conn, snapshot_id)
    with patch("web.routes.imports.classify_and_cache", return_value=(3, None)):
        response = client.post(
            "/s/ledger/import/upload",
            data={
                "account_id": str(acct_id),
                "files": (io.BytesIO(_SIMPLE_OFX), "test.ofx"),
            },
            content_type="multipart/form-data",
        )
    html = response.data.decode()
    assert "3 merchants auto-classified" in html


def test_upload_no_classified_count_when_zero(client, conn, snapshot_id):
    acct_id = _account(conn, snapshot_id)
    with patch("web.routes.imports.classify_and_cache", return_value=(0, None)):
        response = client.post(
            "/s/ledger/import/upload",
            data={
                "account_id": str(acct_id),
                "files": (io.BytesIO(_SIMPLE_OFX), "test.ofx"),
            },
            content_type="multipart/form-data",
        )
    html = response.data.decode()
    assert "auto-classified" not in html


def test_upload_without_file_shows_error_as_422(client, conn, snapshot_id):
    """A request missing its file body (e.g. iPadOS Safari losing access to
    the picked file, #74) re-renders the page with a visible error."""
    acct_id = _account(conn, snapshot_id)
    response = client.post(
        "/s/ledger/import/upload",
        data={"account_id": str(acct_id)},
        content_type="multipart/form-data",
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 422
    html = response.data.decode()
    assert 'id="import-error"' in html
    assert "didn&#39;t include a statement file" in html
    assert "Import Statements" in html


def test_upload_without_account_names_the_missing_field(client, conn):
    response = client.post(
        "/s/ledger/import/upload",
        data={"files": (io.BytesIO(_SIMPLE_OFX), "test.ofx")},
        content_type="multipart/form-data",
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 422
    html = response.data.decode()
    assert "didn&#39;t include an account" in html
    assert "include a statement file" not in html


def test_upload_empty_file_reports_unreadable(client, conn, snapshot_id):
    acct_id = _account(conn, snapshot_id)
    response = client.post(
        "/s/ledger/import/upload",
        data={
            "account_id": str(acct_id),
            "files": (io.BytesIO(b""), "test.ofx"),
        },
        content_type="multipart/form-data",
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    html = response.data.decode()
    assert "test.ofx: file arrived empty" in html


def test_upload_records_the_uploaded_filename(client, conn, snapshot_id):
    from fintrack.ledger.repository.imports import get_staging_imports

    acct_id = _account(conn, snapshot_id)
    with patch("web.routes.imports.classify_and_cache", return_value=(0, None)):
        client.post(
            "/s/ledger/import/upload",
            data={
                "account_id": str(acct_id),
                "files": (io.BytesIO(_SIMPLE_OFX), "april.qfx"),
            },
            content_type="multipart/form-data",
        )
    [staged] = get_staging_imports(conn, snapshot_id)
    assert staged["filename"] == "april.qfx"


def _ofx(fitid: str) -> bytes:
    return _SIMPLE_OFX.replace(b"T001", fitid.encode())


def test_upload_takes_one_account_per_file(client, conn, snapshot_id):
    """A batch from several accounts lands each file in its own (#145)."""
    from fintrack.ledger.repository.imports import get_staging_imports

    a = _account(conn, snapshot_id, "A")
    b = _account(conn, snapshot_id, "B")
    with patch("web.routes.imports.classify_and_cache", return_value=(0, None)):
        response = client.post(
            "/s/ledger/import/upload",
            data={
                "account_id": [str(a), str(b)],
                "files": [
                    (io.BytesIO(_ofx("X1")), "a.ofx"),
                    (io.BytesIO(_ofx("X2")), "b.ofx"),
                ],
            },
            content_type="multipart/form-data",
        )
    assert "a.ofx: 1 new, 0 skipped, 0 flagged → A" in response.data.decode()
    staged = {
        i["filename"]: i["account_id"] for i in get_staging_imports(conn, snapshot_id)
    }
    assert staged == {"a.ofx": a, "b.ofx": b}


def test_upload_with_a_file_missing_its_account_is_refused(client, conn, snapshot_id):
    a = _account(conn, snapshot_id)
    response = client.post(
        "/s/ledger/import/upload",
        data={
            "account_id": [str(a), ""],
            "files": [
                (io.BytesIO(_ofx("X1")), "a.ofx"),
                (io.BytesIO(_ofx("X2")), "b.ofx"),
            ],
        },
        content_type="multipart/form-data",
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 422
    assert "Choose an account for each file" in response.data.decode()


def test_upload_into_another_snapshots_account_is_refused(client, conn):
    other = add_account(
        conn, name="Elsewhere", institution="Bank", account_type="checking"
    )
    response = client.post(
        "/s/ledger/import/upload",
        data={
            "account_id": str(other),
            "files": (io.BytesIO(_SIMPLE_OFX), "test.ofx"),
        },
        content_type="multipart/form-data",
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 422
    assert "isn&#39;t in this snapshot" in response.data.decode()
