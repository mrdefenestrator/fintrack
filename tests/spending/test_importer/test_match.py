"""Picking the account for an imported file (#145)."""

import pytest

from fintrack.ledger.importer.match import (
    NO_MATCH,
    filename_pattern,
    inspect_file,
    load_aliases,
    match_account,
)

ALIASES = load_aliases()

ACCOUNTS = [
    {"id": 1, "name": "Chase Checking", "institution": "Chase", "group_key": "cash"},
    {
        "id": 2,
        "name": "Sapphire [0886]",
        "institution": "Chase",
        "group_key": "credit_card",
    },
    {
        "id": 3,
        "name": "Personal Savings",
        "institution": "U.S. Bank",
        "group_key": "cash",
    },
    {"id": 4, "name": "Everyday", "institution": "U.S. Bank", "group_key": "cash"},
    {
        "id": 5,
        "name": "Apple Card",
        "institution": "Apple",
        "group_key": "credit_card",
    },
    {
        "id": 6,
        "name": "Mortgage",
        "institution": "Rocket Mortgage",
        "group_key": "loan",
    },
    {"id": 7, "name": "Venmo", "institution": "Venmo", "group_key": "cash"},
    {
        "id": 8,
        "name": "Quicksilver",
        "institution": "Capital One",
        "group_key": "credit_card",
    },
    {
        "id": 9,
        "name": "Venture",
        "institution": "Capital One",
        "group_key": "credit_card",
    },
]


def _ofx(filename, account_type="checking", institution="", last4="", key=None):
    return {
        "filename": filename,
        "kind": "ofx",
        "meta": {
            "institution": institution,
            "account_type": account_type,
            "suggested_name": "",
            "last4": last4,
            "account_key": key,
        },
        "csv_institution": None,
    }


def _csv(filename, institution=None):
    return {
        "filename": filename,
        "kind": "csv",
        "meta": None,
        "csv_institution": institution,
    }


def _match(facts, history=()):
    return match_account(facts, ACCOUNTS, list(history), ALIASES)


@pytest.mark.parametrize(
    ("name", "pattern"),
    [
        ("Chase0886_Activity_20261110.QFX", "chase0886_activity_*.qfx"),
        ("Chase0886_Activity_20261110 (1).QFX", "chase0886_activity_*.qfx"),
        (
            "Personal Savings - 4332_10-10-2026_11-14-2026.qfx",
            "personal savings - 4332_*_*.qfx",
        ),
        (
            "Apple Card Transactions Oct 10 2026 - Nov 10 2026.qfx",
            "apple card transactions * - *.qfx",
        ),
        ("RKT-PaymentActivity-111026.csv", "rkt-paymentactivity-*.csv"),
        ("VenmoStatement_Nov_2026.csv", "venmostatement_*.csv"),
        ("2026-11-10_transaction_download.qfx", "*_transaction_download.qfx"),
        ("2026-11-10T19_47_02.607Z.QFX", "*.qfx"),
    ],
)
def test_filename_pattern_wildcards_dates(name, pattern):
    assert filename_pattern(name) == pattern


def test_remembered_account_number_wins():
    history = [{"account_id": 9, "filename": "a.qfx", "account_key": "k1"}]
    m = _match(
        _ofx("2026-11-10_transaction_download.qfx", "credit_card", key="k1"), history
    )
    assert (m.account_id, m.how) == (9, "account_number")
    assert "account number" in m.reason


def test_latest_import_wins_for_an_account_number():
    """A correction is just the next import: history is newest first."""
    history = [
        {"account_id": 8, "filename": "b.qfx", "account_key": "k1"},
        {"account_id": 9, "filename": "a.qfx", "account_key": "k1"},
    ]
    assert _match(_ofx("x.qfx", "credit_card", key="k1"), history).account_id == 8


def test_account_number_of_a_holding_not_in_the_list_is_ignored():
    history = [{"account_id": 99, "filename": "a.qfx", "account_key": "k1"}]
    assert _match(_ofx("2026-11-10T19_47_02.607Z.QFX", key="k1"), history) == NO_MATCH


def test_csv_format_with_one_holding_at_that_bank():
    m = _match(_csv("VenmoStatement_Nov_2026.csv", "Venmo"))
    assert (m.account_id, m.how) == (7, "csv_format")


def test_csv_format_uses_aliases():
    accounts = [{"id": 6, "name": "Home", "institution": "Rocket", "group_key": "loan"}]
    m = match_account(_csv("x.csv", "Rocket Mortgage"), accounts, [], ALIASES)
    assert m.account_id == 6


def test_learned_filename_pattern():
    history = [
        {
            "account_id": 4,
            "filename": "Statement_10-10-2026.csv",
            "account_key": None,
        }
    ]
    m = _match(_csv("Statement_11-10-2026.csv"), history)
    assert (m.account_id, m.how) == (4, "filename_pattern")
    assert "Statement_10-10-2026.csv" in m.reason


def test_filename_pattern_used_for_two_accounts_is_ambiguous():
    history = [
        {"account_id": 8, "filename": "2026-10-10_transaction_download.qfx"},
        {"account_id": 9, "filename": "2026-09-10_transaction_download.qfx"},
    ]
    m = _match(_ofx("2026-11-10_transaction_download.qfx", "credit_card"), history)
    assert m == NO_MATCH


def test_timestamp_only_names_are_not_learned():
    history = [{"account_id": 8, "filename": "2026-10-10T19_47_02.607Z.QFX"}]
    assert (
        _match(_ofx("2026-11-10T19_47_02.607Z.QFX", "credit_card"), history) == NO_MATCH
    )


def test_chase_card_by_bank_and_last4():
    m = _match(_ofx("Chase0886_Activity_20261110.QFX", "credit_card", "B1", "0886"))
    assert (m.account_id, m.how) == (2, "clues")
    assert "0886" in m.reason


def test_card_file_never_goes_to_a_cash_account():
    """The old bug (#145): card QFX files were read as checking."""
    m = _match(_ofx("Chase_Activity_20261110.QFX", "credit_card"))
    assert m.account_id == 2


def test_us_bank_by_account_name():
    m = _match(_ofx("Personal Savings - 4332_10-10-2026_11-14-2026.qfx", "savings"))
    assert m.account_id == 3
    assert "account name" in m.reason


def test_apple_card_by_bank_name():
    m = _match(
        _ofx("Apple Card Transactions Oct 10 2026 - Nov 10 2026.qfx", "credit_card")
    )
    assert m.account_id == 5


def test_rocket_mortgage_by_alias():
    m = _match(_csv("RKT-PaymentActivity-111026.csv"))
    assert m.account_id == 6


def test_tie_is_no_match():
    m = _match(
        _ofx("2026-11-10_transaction_download.qfx", "credit_card", "Capital One")
    )
    assert m == NO_MATCH


def test_nothing_to_go_on_is_no_match():
    assert _match(_ofx("2026-11-10T19_47_02.607Z.QFX", "checking")) == NO_MATCH


def test_inspect_csv_names_its_bank(tmp_path):
    path = tmp_path / "upload.csv"
    path.write_text(
        "Date,Date Due,Principal,Interest,Escrow,Total,Transaction Type\n"
        "11/01/2026,11/01/2026,$1,$1,$1,$3,Monthly Payment\n"
    )
    facts = inspect_file(path, "RKT-PaymentActivity-111026.csv")
    assert facts["kind"] == "csv"
    assert facts["csv_institution"] == "Rocket Mortgage"
    assert facts["filename"] == "RKT-PaymentActivity-111026.csv"


def test_inspect_unreadable_files_degrade(tmp_path):
    path = tmp_path / "x.csv"
    path.write_bytes(b"\xff\xfe\x00garbage")
    assert inspect_file(path)["csv_institution"] is None
    bad = tmp_path / "x.ofx"
    bad.write_text("nope")
    assert inspect_file(bad)["meta"] is None
