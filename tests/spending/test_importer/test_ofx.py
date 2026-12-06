from datetime import date
from decimal import Decimal

from fintrack.ledger.importer.ofx import extract_ofx_metadata, parse_ofx


def test_parse_ofx_returns_transactions(sample_ofx):
    result = parse_ofx(sample_ofx)
    assert len(result["transactions"]) == 2


def test_parse_ofx_debit_transaction(sample_ofx):
    result = parse_ofx(sample_ofx)
    txn = result["transactions"][0]
    assert txn["date"] == date(2024, 1, 15)
    assert txn["amount"] == Decimal("-42.50")
    assert txn["raw_description"] == "WHOLE FOODS MARKET #10234"


def test_parse_ofx_credit_transaction(sample_ofx):
    result = parse_ofx(sample_ofx)
    txn = result["transactions"][1]
    assert txn["date"] == date(2024, 1, 16)
    assert txn["amount"] == Decimal("1500.00")


def test_parse_ofx_account_name_is_none(sample_ofx):
    result = parse_ofx(sample_ofx)
    assert result["account_name"] is None


def test_extract_ofx_metadata_institution(sample_ofx_with_meta):
    meta = extract_ofx_metadata(sample_ofx_with_meta)
    assert meta is not None
    assert meta["institution"] == "Chase"


def test_extract_ofx_metadata_account_type(sample_ofx_with_meta):
    meta = extract_ofx_metadata(sample_ofx_with_meta)
    assert meta is not None
    assert meta["account_type"] == "checking"


def test_extract_ofx_metadata_suggested_name(sample_ofx_with_meta):
    meta = extract_ofx_metadata(sample_ofx_with_meta)
    assert meta is not None
    assert "7890" in meta["suggested_name"]
    assert "Chase" in meta["suggested_name"]


def test_parse_ofx_ledger_balance(sample_ofx_with_balances):
    result = parse_ofx(sample_ofx_with_balances)
    assert result.get("ledger_balance") == Decimal("1234.56")


def test_parse_ofx_ledger_balance_date(sample_ofx_with_balances):
    result = parse_ofx(sample_ofx_with_balances)
    assert result.get("ledger_balance_date") == date(2026, 1, 31)


def test_parse_ofx_available_balance(sample_ofx_with_balances):
    result = parse_ofx(sample_ofx_with_balances)
    assert result.get("available_balance") == Decimal("1184.56")


def test_parse_ofx_available_balance_date(sample_ofx_with_balances):
    result = parse_ofx(sample_ofx_with_balances)
    assert result.get("available_balance_date") == date(2026, 1, 31)


def test_parse_ofx_no_balances_returns_none(sample_ofx_no_balances):
    result = parse_ofx(sample_ofx_no_balances)
    assert result.get("ledger_balance") is None
    assert result.get("available_balance") is None


def test_extract_ofx_metadata_corrupt_file(tmp_path):
    bad = tmp_path / "bad.ofx"
    bad.write_text("not valid ofx content at all")
    meta = extract_ofx_metadata(bad)
    assert meta is None


def test_parse_ofx_keeps_fitid_as_external_id(sample_ofx):
    result = parse_ofx(sample_ofx)
    assert [t["external_id"] for t in result["transactions"]] == [
        "20240115001",
        "20240116001",
    ]


_CARD_QFX = """OFXHEADER:100
DATA:OFXSGML
VERSION:102
SECURITY:NONE
ENCODING:USASCII
CHARSET:1252
COMPRESSION:NONE
OLDFILEUID:NONE
NEWFILEUID:NONE

<OFX>
<SIGNONMSGSRSV1><SONRS><STATUS><CODE>0<SEVERITY>INFO</STATUS>
<DTSERVER>20261110120000<LANGUAGE>ENG<FI><ORG>B1<FID>10898</FI></SONRS></SIGNONMSGSRSV1>
<CREDITCARDMSGSRSV1><CCSTMTTRNRS><TRNUID>1<STATUS><CODE>0<SEVERITY>INFO</STATUS>
<CCSTMTRS><CURDEF>USD<CCACCTFROM><ACCTID>4111111111110886</CCACCTFROM>
<BANKTRANLIST><DTSTART>20261001<DTEND>20261110
<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>20261101<TRNAMT>-12.34<FITID>C1<NAME>COFFEE</STMTTRN>
</BANKTRANLIST>
<LEDGERBAL><BALAMT>-512.00<DTASOF>20261110</LEDGERBAL>
</CCSTMTRS></CCSTMTTRNRS></CREDITCARDMSGSRSV1>
</OFX>
"""


def test_extract_ofx_metadata_credit_card_without_accttype(tmp_path):
    """Card QFX files have no <ACCTTYPE>; the statement kind says it's a card
    (#145), so it must not fall back to checking."""
    path = tmp_path / "Chase0886_Activity_20261110.QFX"
    path.write_text(_CARD_QFX)
    meta = extract_ofx_metadata(path)
    assert meta["account_type"] == "credit_card"
    assert meta["last4"] == "0886"


def test_account_key_is_stable_and_hides_the_number(tmp_path, sample_ofx_with_meta):
    card = tmp_path / "card.qfx"
    card.write_text(_CARD_QFX)
    key = extract_ofx_metadata(card)["account_key"]
    assert key and "4111111111110886" not in key
    assert parse_ofx(card)["account_key"] == key
    other = extract_ofx_metadata(sample_ofx_with_meta)["account_key"]
    assert other and other != key


def test_account_key_absent_without_account_number(tmp_path):
    path = tmp_path / "x.qfx"
    path.write_text(_CARD_QFX.replace("4111111111110886", ""))
    assert parse_ofx(path)["account_key"] is None
