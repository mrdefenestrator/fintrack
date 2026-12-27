#!/usr/bin/env python3
"""Seed demo households into the database for demo / preview / dev environments.

Seeds three throwaway snapshots that exist to exercise the UI at three very
different data densities:

  - **Dense Household**  — many accounts, cards, loans, assets, budget lines and
    several months of transactions; deliberately overflows every sheet so we can
    check scrolling, sticky rows/footers and dense-table rendering.
  - **Sparse Household** — a handful of records (one of most things); the
    minimal-but-nonempty case.
  - **Empty Household**  — a snapshot with no data at all; the empty-state case.

Idempotent per snapshot: each is created only if a snapshot of that name does
not already exist, so it is safe to run on every container boot. Intended for
throwaway PR-preview instances (see the "PR preview environments" section of the
README) and for kicking the tyres locally:

    FINTRACK_DB=preview.db FINTRACK_PREVIEW_PASSWORD=... uv run python scripts/seed_example.py

It only ever writes these demo snapshots, plus the ``demo`` user when
FINTRACK_PREVIEW_PASSWORD is set; it never touches other snapshots or users.
"""

import hashlib
import os
from calendar import monthrange
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from fintrack.accounts.balance_history import latest_point, record_balance
from fintrack.accounts.portals import set_portal
from fintrack.accounts.repository import add_account, get_accounts
from fintrack.auth import AuthError, UserStore
from fintrack.budget.reconcile import link_transaction
from fintrack.budget.repository import (
    add_budget_entry,
    end_budget_entry,
    get_budget_entries,
    update_budget_entry_by_id,
)
from fintrack.core.db import get_engine, init_db
from fintrack.core.models import auth_schema
from fintrack.ledger.repository.imports import (
    confirm_import,
    create_import,
    insert_transactions,
)
from fintrack.ledger.repository.merchants import set_merchant_category
from fintrack.ledger.repository.transactions import get_transactions
from fintrack.networth.repository import add_asset_entry, get_asset_entries
from fintrack.snapshots.repository import create_snapshot, get_snapshot_id

# Merchants whose recurring transactions are linked to a budget entry in the
# dense demo (issue #53), so the Budget column, the budget-vs-actual panel, and
# projection true-up all have data. Several grocery merchants map to the one
# "Groceries" line (one entry ↔ many transactions); "Spotify" is deliberately
# left out so `transactions suggest` has a clean high-confidence proposal to
# demonstrate, and the many unlinked entries (Gym, Internet, Cell Phone, …)
# show up as missing/upcoming.
_DENSE_MERCHANT_TO_ENTRY = {
    "Employer Direct Deposit": "Salary",
    "Landlord Properties LLC": "Rent",
    "Electric Utility Co": "Electric",
    "City Water Dept": "Water & Sewer",
    "Netflix": "Netflix",
    "Costco Wholesale": "Groceries",
    "Whole Foods Market": "Groceries",
    "Safeway": "Groceries",
    "Trader Joes": "Groceries",
}

DENSE_SNAPSHOT = "Dense Household"
SPARSE_SNAPSHOT = "Sparse Household"
EMPTY_SNAPSHOT = "Empty Household"

# The demo households, densest first, so the app has something to show on first
# load and every render density has a fixture.
SNAPSHOT_NAMES = [DENSE_SNAPSHOT, SPARSE_SNAPSHOT, EMPTY_SNAPSHOT]


# ---------------------------------------------------------------------------
# Dense household — deliberately overflows every sheet
# ---------------------------------------------------------------------------
# Sign-in pages for the dense household's institutions (#155). Fictional
# banks get reserved .example addresses; the rest are left blank on purpose.
_DENSE_PORTALS = [
    ("Anytown Bank", "https://online.anytownbank.example/login"),
    ("Fidelity", "https://www.fidelity.com"),
    ("Vanguard", "https://investor.vanguard.com"),
    ("Marcus", "https://www.marcus.com"),
    ("Home Loan Bank", "https://my.homeloanbank.example"),
]


def seed_dense(conn) -> bool:
    """Create the dense demo snapshot. Returns True if it seeded, False if it
    already existed (and was left untouched)."""
    if get_snapshot_id(conn, DENSE_SNAPSHOT) is not None:
        print(f"Seed snapshot {DENSE_SNAPSHOT!r} already present; skipping.")
        return False

    sid = create_snapshot(conn, DENSE_SNAPSHOT)
    today = date.today()
    iso = today.isoformat()

    # --- Cash accounts -------------------------------------------------------
    checking = add_account(
        conn,
        sid,
        {
            "name": "Everyday Checking",
            "type": "checking",
            "institution": "Anytown Bank",
            "balance": Decimal("4210.55"),
            "asOfDate": iso,
        },
        today=today,
    )
    add_account(
        conn,
        sid,
        {
            "name": "Joint Checking",
            "type": "checking",
            "institution": "Anytown Bank",
            "balance": Decimal("2875.30"),
            "asOfDate": iso,
        },
        today=today,
    )
    add_account(
        conn,
        sid,
        {
            "name": "Emergency Fund",
            "type": "savings",
            "institution": "Anytown Bank",
            "balance": Decimal("15000.00"),
            "minimum_balance": Decimal("10000.00"),
            "asOfDate": iso,
        },
        today=today,
    )
    add_account(
        conn,
        sid,
        {
            "name": "Vacation Savings",
            "type": "savings",
            "institution": "Anytown Bank",
            "balance": Decimal("3200.00"),
            "asOfDate": iso,
        },
        today=today,
    )
    add_account(
        conn,
        sid,
        {
            "name": "Home Down Payment",
            "type": "savings",
            "institution": "Marcus",
            "balance": Decimal("22500.00"),
            "minimum_balance": Decimal("20000.00"),
            "asOfDate": iso,
        },
        today=today,
    )
    add_account(
        conn,
        sid,
        {
            "name": "Cash on Hand",
            "type": "wallet",
            "balance": Decimal("340.00"),
            "asOfDate": iso,
        },
        today=today,
    )
    add_account(
        conn,
        sid,
        {
            "name": "Venmo Balance",
            "type": "digital_wallet",
            "institution": "PayPal",
            "balance": Decimal("128.44"),
            "asOfDate": iso,
        },
        today=today,
    )
    add_account(
        conn,
        sid,
        {
            "name": "Amazon Gift Card",
            "type": "gift_card",
            "institution": "Amazon",
            "balance": Decimal("75.00"),
            "asOfDate": _as_of("Amazon Gift Card", today),
        },
        today=today,
    )

    # --- Credit cards (all autopay from Everyday Checking) -------------------
    credit_cards = [
        ("Travel Rewards Card", "Big Card Co", "-842.17", "8000.00", 15),
        ("Cashback Everyday", "Big Card Co", "-312.90", "12000.00", 3),
        ("Grocery Rewards", "Anytown Bank", "-128.45", "5000.00", 20),
        # Over 30% of its limit: the card-usage highlight (#102).
        ("Warehouse Store Card", "Warehouse Club", "-1400.00", "3500.00", 10),
        ("Airline Miles Card", "Sky Bank", "-1580.22", "15000.00", 25),
    ]
    for name, institution, balance, limit, due in credit_cards:
        add_account(
            conn,
            sid,
            {
                "name": name,
                "type": "credit_card",
                "institution": institution,
                # Canonical signed balance: negative == owed.
                "balance": Decimal(balance),
                "limit": Decimal(limit),
                "statement_due_day_of_month": due,
                "paymentAccountRef": checking,
                "asOfDate": _as_of(name, today),
            },
            today=today,
        )

    # --- Assets (needed before the loans that secure them) ------------------
    add_asset_entry(
        conn,
        sid,
        {
            "kind": "asset",
            "type": "retirement",
            "name": "401(k)",
            "institution": "Fidelity",
            "value": Decimal("82000.00"),
            "annualReturnRate": Decimal("0.07"),
            "monthlyContribution": Decimal("500.00"),
        },
    )
    add_asset_entry(
        conn,
        sid,
        {
            "kind": "asset",
            "type": "retirement",
            "name": "Roth IRA",
            "institution": "Vanguard",
            "value": Decimal("34500.00"),
            "annualReturnRate": Decimal("0.07"),
            "monthlyContribution": Decimal("500.00"),
        },
    )
    add_asset_entry(
        conn,
        sid,
        {
            "kind": "asset",
            "type": "hsa",
            "name": "Health Savings Account",
            "institution": "Optum Bank",
            "value": Decimal("6800.00"),
            "annualReturnRate": Decimal("0.05"),
            "monthlyContribution": Decimal("200.00"),
        },
    )
    home_id = add_asset_entry(
        conn,
        sid,
        {
            "kind": "asset",
            "type": "real_estate",
            "name": "Primary Residence",
            "value": Decimal("420000.00"),
            "annualReturnRate": Decimal("0.03"),
        },
    )
    add_asset_entry(
        conn,
        sid,
        {
            "kind": "asset",
            "type": "real_estate",
            "name": "Rental Property",
            "institution": "Anytown",
            "value": Decimal("285000.00"),
            "annualReturnRate": Decimal("0.03"),
            "asOfDate": _as_of("Rental Property", today),
        },
        today=today,
    )
    car_id = add_asset_entry(
        conn,
        sid,
        {
            "kind": "asset",
            "type": "vehicle",
            "name": "2022 Sedan",
            "value": Decimal("24000.00"),
            "annualReturnRate": Decimal("-0.10"),
        },
    )
    add_asset_entry(
        conn,
        sid,
        {
            "kind": "asset",
            "type": "vehicle",
            "name": "Family SUV",
            "value": Decimal("38000.00"),
            "annualReturnRate": Decimal("-0.10"),
            "asOfDate": _as_of("Family SUV", today),
        },
        today=today,
    )

    # Brokerage / crypto holdings (prices fetched from external APIs at render).
    brokerage = [
        ("Bitcoin", "Coinbase", "BTC", "0.45", "60000.00"),
        ("Ethereum", "Coinbase", "ETH", "3.2", "3500.00"),
        ("Apple Inc", "Schwab", "AAPL", "50", "175.00"),
        ("Microsoft", "Schwab", "MSFT", "30", "415.00"),
        ("NVIDIA", "Schwab", "NVDA", "15", "128.00"),
        ("Vanguard S&P 500 ETF", "Schwab", "VOO", "25", "480.00"),
        ("Vanguard Total Bond ETF", "Schwab", "BND", "100", "72.00"),
    ]
    for name, institution, unit, quantity, value in brokerage:
        add_asset_entry(
            conn,
            sid,
            {
                "kind": "asset",
                "type": "brokerage",
                "name": name,
                "institution": institution,
                "unit": unit,
                "quantity": Decimal(quantity),
                "value": Decimal(value),
            },
        )

    # --- Loans (debt entries; the mortgage/auto loan secure their assets) ---
    add_asset_entry(
        conn,
        sid,
        {
            "kind": "debt",
            "type": "loan",
            "name": "Mortgage",
            "institution": "Home Loan Bank",
            "balance": Decimal("268000.00"),
            "interestRate": Decimal("0.0625"),
            "originalPrincipal": Decimal("340000.00"),
            "termMonths": 360,
            "originationDate": "2019-06-01",
            "statement_due_day_of_month": 1,
            "assetRef": home_id,
        },
    )
    add_asset_entry(
        conn,
        sid,
        {
            "kind": "debt",
            "type": "loan",
            "name": "Auto Loan",
            "institution": "Anytown Bank",
            "balance": Decimal("18450.00"),
            "interestRate": Decimal("0.049"),
            "originalPrincipal": Decimal("32000.00"),
            "termMonths": 60,
            "originationDate": "2023-03-15",
            "statement_due_day_of_month": 5,
            "assetRef": car_id,
        },
    )
    add_asset_entry(
        conn,
        sid,
        {
            "kind": "debt",
            "type": "loan",
            "name": "Student Loan",
            "institution": "Federal Servicer",
            "balance": Decimal("22300.00"),
            "interestRate": Decimal("0.055"),
            "originalPrincipal": Decimal("45000.00"),
            "termMonths": 120,
            "originationDate": "2016-09-01",
            "statement_due_day_of_month": 21,
        },
    )
    add_asset_entry(
        conn,
        sid,
        {
            "kind": "debt",
            "type": "loan",
            "name": "Personal Loan",
            "institution": "Lending Co",
            "balance": Decimal("4800.00"),
            "interestRate": Decimal("0.099"),
            "originalPrincipal": Decimal("10000.00"),
            "termMonths": 36,
            "originationDate": "2024-11-01",
            "statement_due_day_of_month": 12,
        },
    )

    # --- Budget (recurring income + a wide spread of expenses) --------------
    budget_entries = [
        {
            "kind": "income",
            "description": "Salary",
            "amount": "5200.00",
            "recurrence": "monthly",
            "dayOfMonth": 1,
            "category": "Income",
        },
        {
            "kind": "income",
            "description": "Partner Salary",
            "amount": "3800.00",
            "recurrence": "monthly",
            "dayOfMonth": 1,
            "category": "Income",
        },
        {
            "kind": "income",
            "description": "Rental Income",
            "amount": "1650.00",
            "recurrence": "monthly",
            "dayOfMonth": 5,
            "category": "Income",
        },
        {
            "kind": "income",
            "description": "Brokerage Dividends",
            "amount": "450.00",
            "recurrence": "quarterly",
            "dayOfMonth": 15,
            "month": 3,
            "category": "Income",
        },
        {
            "kind": "expense",
            "description": "Rent",
            "amount": "1800.00",
            "recurrence": "monthly",
            "dayOfMonth": 1,
            "category": "Housing",
        },
        {
            "kind": "expense",
            "description": "Groceries",
            "amount": "600.00",
            "recurrence": "monthly",
            "continuous": True,
            "category": "Groceries",
        },
        {
            "kind": "expense",
            "description": "Dining Out",
            "amount": "350.00",
            "recurrence": "monthly",
            "continuous": True,
            "category": "Dining",
        },
        {
            "kind": "expense",
            "description": "Gas & Fuel",
            "amount": "180.00",
            "recurrence": "monthly",
            "continuous": True,
            "category": "Transport",
        },
        {
            "kind": "expense",
            "description": "Electric",
            "amount": "95.00",
            "recurrence": "monthly",
            "dayOfMonth": 20,
            "category": "Utilities",
        },
        {
            "kind": "expense",
            "description": "Water & Sewer",
            "amount": "55.00",
            "recurrence": "monthly",
            "dayOfMonth": 18,
            "category": "Utilities",
        },
        {
            "kind": "expense",
            "description": "Internet",
            "amount": "75.00",
            "recurrence": "monthly",
            "dayOfMonth": 8,
            "category": "Utilities",
        },
        {
            "kind": "expense",
            "description": "Cell Phone",
            "amount": "120.00",
            "recurrence": "monthly",
            "dayOfMonth": 12,
            "category": "Utilities",
        },
        {
            "kind": "expense",
            "description": "Netflix",
            "amount": "15.99",
            "recurrence": "monthly",
            "dayOfMonth": 12,
            "category": "Subscriptions",
        },
        {
            "kind": "expense",
            "description": "Spotify",
            "amount": "11.99",
            "recurrence": "monthly",
            "dayOfMonth": 14,
            "category": "Subscriptions",
        },
        {
            "kind": "expense",
            "description": "Gym Membership",
            "amount": "45.00",
            "recurrence": "monthly",
            "dayOfMonth": 2,
            "category": "Healthcare",
        },
        {
            "kind": "expense",
            "description": "Auto Insurance",
            "amount": "145.00",
            "recurrence": "monthly",
            "dayOfMonth": 6,
            "category": "Insurance",
        },
        {
            "kind": "expense",
            "description": "Health Insurance",
            "amount": "320.00",
            "recurrence": "monthly",
            "dayOfMonth": 1,
            "category": "Insurance",
        },
        {
            "kind": "expense",
            "description": "Childcare",
            "amount": "1100.00",
            "recurrence": "monthly",
            "dayOfMonth": 1,
            "category": "Other",
        },
        {
            "kind": "expense",
            "description": "Property Tax",
            "amount": "6400.00",
            "recurrence": "annual",
            "dayOfMonth": 15,
            "month": 11,
            "category": "Taxes",
        },
        {
            "kind": "expense",
            "description": "Amazon Prime",
            "amount": "139.00",
            "recurrence": "annual",
            "dayOfMonth": 3,
            "month": 7,
            "category": "Subscriptions",
        },
    ]
    for entry in budget_entries:
        entry = dict(entry)
        entry["amount"] = Decimal(entry["amount"])
        add_budget_entry(conn, sid, entry)

    # --- Budget history (issue #136) ---------------------------------------
    _seed_dense_budget_history(conn, sid, today)

    # --- Older balance points (issue #106) ----------------------------------
    _seed_dense_history(conn, sid, today)
    # --- A year of month-end history for the Projections timeline (#98) -----
    _seed_dense_timeline(conn, sid, today)

    # --- Transactions (several months of realistic spending) ----------------
    _seed_dense_transactions(conn, checking, today)

    # --- Transaction ↔ budget links (issue #53) -----------------------------
    _link_dense_budget(conn, sid)

    # --- A statement import gone stale (issue #102) -------------------------
    _seed_dense_overdue_import(conn, sid, today)

    # --- The same months a year earlier, for Trends' year in review (#102) ---
    _seed_dense_last_year(conn, sid, checking, today)

    # --- Portal links for some institutions, not all (issue #155) ----------
    for institution, url in _DENSE_PORTALS:
        set_portal(conn, sid, institution, url)

    print(f"Seeded example snapshot {DENSE_SNAPSHOT!r} (id={sid}).")
    return True


# ---------------------------------------------------------------------------
# Sparse household — a handful of records; the minimal-but-nonempty case
# ---------------------------------------------------------------------------
def seed_sparse(conn) -> bool:
    """Create the sparse demo snapshot. Returns True if it seeded, False if it
    already existed (and was left untouched)."""
    if get_snapshot_id(conn, SPARSE_SNAPSHOT) is not None:
        print(f"Seed snapshot {SPARSE_SNAPSHOT!r} already present; skipping.")
        return False

    sid = create_snapshot(conn, SPARSE_SNAPSHOT)
    today = date.today()
    iso = today.isoformat()

    checking = add_account(
        conn,
        sid,
        {
            "name": "Checking",
            "type": "checking",
            "institution": "Anytown Bank",
            "balance": Decimal("1200.00"),
            "asOfDate": iso,
        },
        today=today,
    )
    add_account(
        conn,
        sid,
        {
            "name": "Credit Card",
            "type": "credit_card",
            "institution": "Big Card Co",
            "balance": Decimal("-95.00"),
            "limit": Decimal("2000.00"),
            "statement_due_day_of_month": 15,
            "paymentAccountRef": checking,
            "asOfDate": iso,
        },
        today=today,
    )
    add_budget_entry(
        conn,
        sid,
        {
            "kind": "income",
            "description": "Paycheck",
            "amount": Decimal("2500.00"),
            "recurrence": "monthly",
            "dayOfMonth": 1,
            "category": "Income",
        },
    )
    add_asset_entry(
        conn,
        sid,
        {
            "kind": "asset",
            "type": "retirement",
            "name": "IRA",
            "institution": "Vanguard",
            "value": Decimal("12000.00"),
            "annualReturnRate": Decimal("0.07"),
        },
    )

    # A couple of transactions so the ledger/trends pages aren't empty either.
    set_merchant_category(conn, "Corner Store", "Groceries", source="seed")
    import_id = create_import(
        conn,
        account_id=checking,
        filename="seed_sparse_transactions.ofx",
        file_hash=hashlib.sha256(b"seed-sparse-preview").hexdigest(),
    )
    first = today.replace(day=1)
    txns = [
        (first, "-24.15", "Corner Store", "CORNER STORE #12"),
        (first, "-8.40", "Corner Store", "CORNER STORE #12"),
    ]
    all_txns = []
    for txn_date, amount, merchant, raw_desc in txns:
        all_txns.append(
            {
                "date": txn_date,
                "amount": Decimal(amount),
                "raw_description": raw_desc,
                "normalized_merchant": merchant,
                "fingerprint": _fingerprint(checking, txn_date, amount, raw_desc),
            }
        )
    insert_transactions(
        conn, import_id=import_id, account_id=checking, transactions_data=all_txns
    )
    confirm_import(conn, import_id)

    print(f"Seeded example snapshot {SPARSE_SNAPSHOT!r} (id={sid}).")
    return True


# ---------------------------------------------------------------------------
# Empty household — a snapshot with no data at all
# ---------------------------------------------------------------------------
def seed_empty(conn) -> bool:
    """Create the empty demo snapshot (no data). Returns True if it seeded,
    False if it already existed."""
    if get_snapshot_id(conn, EMPTY_SNAPSHOT) is not None:
        print(f"Seed snapshot {EMPTY_SNAPSHOT!r} already present; skipping.")
        return False
    sid = create_snapshot(conn, EMPTY_SNAPSHOT)
    print(f"Seeded example snapshot {EMPTY_SNAPSHOT!r} (id={sid}).")
    return True


def _fingerprint(
    account_id: int, txn_date: date, amount: str, desc: str, seq: int = 0
) -> str:
    """Deterministic fingerprint matching the importer's dedup scheme."""
    key = f"{txn_date.isoformat()}|{amount}|{desc}|{account_id}|{seq}"
    return hashlib.sha256(key.encode()).hexdigest()


def _seed_dense_transactions(conn, checking_id: int, today: date) -> None:
    """Insert several months of categorized transactions into the checking
    account, spread wide enough to overflow the Transactions and Trends pages."""

    # Merchant → category mappings (seeded into merchant_cache so Trends resolves them).
    merchant_categories = {
        "Whole Foods Market": "Groceries",
        "Trader Joes": "Groceries",
        "Safeway": "Groceries",
        "Costco Wholesale": "Groceries",
        "Chipotle": "Dining",
        "Starbucks": "Dining",
        "Panera Bread": "Dining",
        "Local Thai Kitchen": "Dining",
        "Shell Oil": "Transport",
        "Chevron": "Transport",
        "Uber": "Transport",
        "Lyft": "Transport",
        "Landlord Properties LLC": "Housing",
        "Electric Utility Co": "Utilities",
        "City Water Dept": "Utilities",
        "Netflix": "Subscriptions",
        "Spotify": "Subscriptions",
        "Disney Plus": "Subscriptions",
        "Amazon": "Shopping",
        "Target": "Shopping",
        "Best Buy": "Shopping",
        "CVS Pharmacy": "Healthcare",
        "Delta Air Lines": "Travel",
        "Employer Direct Deposit": "Income",
    }
    for merchant, category in merchant_categories.items():
        set_merchant_category(conn, merchant, category, source="seed")

    # Build several months of transactions ending in the CURRENT month, so the
    # data always includes recent activity no matter when the seed is run (the
    # Transactions table opens on fresh rows, the Trends columns stay populated).
    # The current month is partial: future-dated transactions are skipped below.
    first_of_current = today.replace(day=1)
    months_back = 6
    month_starts = []
    for i in range(months_back - 1, -1, -1):
        # Walk backwards i months from the 1st of the current month (i=0 == now)
        m = first_of_current.month - i
        y = first_of_current.year
        while m < 1:
            m += 12
            y -= 1
        month_starts.append(date(y, m, 1))

    # Recurring monthly transactions (appear every month).
    monthly_txns = [
        # (day-of-month, amount, merchant, raw_description)
        (1, "5200.00", "Employer Direct Deposit", "DIRECT DEP EMPLOYER PAYROLL"),
        (1, "-1800.00", "Landlord Properties LLC", "ONLINE PMT LANDLORD PROPERTIES"),
        (2, "-52.30", "Costco Wholesale", "COSTCO WHSE #0417"),
        (3, "-125.50", "Whole Foods Market", "WHOLE FOODS MKT #10847"),
        (4, "-9.75", "Panera Bread", "PANERA BREAD #601"),
        (5, "-6.50", "Starbucks", "STARBUCKS STORE #4821"),
        (7, "-58.00", "Chevron", "CHEVRON 00291"),
        (8, "-42.00", "Shell Oil", "SHELL SERVICE STATION"),
        (10, "-89.95", "Safeway", "SAFEWAY STORE #3127"),
        (11, "-22.40", "CVS Pharmacy", "CVS/PHARMACY #8842"),
        (12, "-15.99", "Netflix", "NETFLIX.COM"),
        (13, "-7.99", "Disney Plus", "DISNEY PLUS"),
        (14, "-11.99", "Spotify", "SPOTIFY USA"),
        (15, "-68.00", "Trader Joes", "TRADER JOE'S #192"),
        (17, "-31.20", "Local Thai Kitchen", "LOCAL THAI KITCHEN"),
        (18, "-14.50", "Chipotle", "CHIPOTLE ONLINE ORD"),
        (19, "-18.75", "Lyft", "LYFT *RIDE"),
        (20, "-95.00", "Electric Utility Co", "ELECTRIC UTILITY CO AUTOPAY"),
        (21, "-46.10", "City Water Dept", "CITY WATER DEPT AUTOPAY"),
        (22, "-35.00", "Uber", "UBER *TRIP"),
        (25, "-48.75", "Target", "TARGET T-2847"),
    ]

    # Per-month variations to make the data less uniform.
    extras_by_month = [
        # month 0 (oldest): a big Amazon order + electronics
        [
            (7, "-189.99", "Amazon", "AMZN MKTP US*RT4K29Z"),
            (24, "-329.00", "Best Buy", "BEST BUY #1187"),
        ],
        # month 1: grocery run + extra dining
        [
            (16, "-72.40", "Whole Foods Market", "WHOLE FOODS MKT #10847"),
            (19, "-32.00", "Chipotle", "CHIPOTLE ONLINE ORD"),
        ],
        # month 2: a flight
        [
            (9, "-64.50", "Amazon", "AMZN MKTP US*AH2M41P"),
            (14, "-412.60", "Delta Air Lines", "DELTA AIR LINES"),
        ],
        # month 3: extra groceries + rideshare
        [
            (11, "-55.20", "Safeway", "SAFEWAY STORE #3127"),
            (23, "-28.00", "Uber", "UBER *TRIP"),
        ],
        # month 4: pharmacy + coffee run
        [
            (6, "-63.80", "CVS Pharmacy", "CVS/PHARMACY #8842"),
            (21, "-18.25", "Starbucks", "STARBUCKS STORE #4821"),
        ],
        # month 5 (current, partial): warehouse haul + dining. Late-day rows are
        # skipped when they fall after today, so early in the month this band is
        # naturally short.
        [
            (13, "-142.15", "Costco Wholesale", "COSTCO WHSE #0417"),
            (27, "-44.90", "Panera Bread", "PANERA BREAD #601"),
        ],
    ]

    # Recurring rows skipped in one month, so Trends' "unusual months" shows
    # some lighter-than-usual (green) months next to the spikes: Shopping with
    # no Target run, a cheaper grocery month, a month with one fewer fill-up.
    skipped_by_month = {
        1: {"Chevron"},
        3: {"Target"},
        4: {"Whole Foods Market"},
    }

    # Create a confirmed import and insert all transactions.
    import_id = create_import(
        conn,
        account_id=checking_id,
        filename="seed_dense_transactions.ofx",
        file_hash=hashlib.sha256(b"seed-dense-preview").hexdigest(),
    )

    all_txns = []
    for month_idx, month_start in enumerate(month_starts):
        txns_for_month = monthly_txns + extras_by_month[month_idx]
        for day, amount, merchant, raw_desc in txns_for_month:
            if merchant in skipped_by_month.get(month_idx, ()):
                continue
            # Netflix raised its price mid-year: the two most recent months post
            # $17.99 against the $15.99 budget line, so the linked entry shows
            # price drift in budget-vs-actual (issue #53).
            if merchant == "Netflix" and month_idx >= months_back - 2:
                amount = "-17.99"
            # Clamp day to valid range for this month.
            _, last_day = monthrange(month_start.year, month_start.month)
            txn_date = date(month_start.year, month_start.month, min(day, last_day))
            # Skip future-dated rows in the current (partial) month.
            if txn_date > today:
                continue
            fp = _fingerprint(checking_id, txn_date, amount, raw_desc)
            all_txns.append(
                {
                    "date": txn_date,
                    "amount": Decimal(amount),
                    "raw_description": raw_desc,
                    "normalized_merchant": merchant,
                    "fingerprint": fp,
                }
            )

    insert_transactions(
        conn, import_id=import_id, account_id=checking_id, transactions_data=all_txns
    )
    confirm_import(conn, import_id)


# Stale data (issue #102): a few holdings last updated this many days ago, so
# Overview > Needs attention and the amber/red Holdings As Of cells have
# something to show. Thresholds (configs/insights.yaml): cash and cards go
# amber past 35 days and red past 95; loans and assets amber past 90 and red
# past 180. Kept short so every finding fits the Overview card's five lines.
_DENSE_STALE_DAYS = {
    "Amazon Gift Card": 100,  # cash: red
    "Rental Property": 101,  # asset: amber
    "Family SUV": 60,  # asset: still fresh (it would be amber as cash)
}

# An account whose last confirmed statement import is this old, though its
# balance is current: the "no statement imported" reminder (past 35 days).
_DENSE_OVERDUE_IMPORT = ("Joint Checking", 50)


# Year in review (#102) compares a year with the one before, so the dense
# snapshot gets last year's copy of the same months, scaled per category so
# the comparison has a story: a raise since last year, groceries and shopping
# up, dining and travel down, fixed bills unchanged. A little per-transaction
# jitter keeps it from looking copied.
_LAST_YEAR_FACTORS = {
    "Income": Decimal("0.92"),
    "Groceries": Decimal("0.85"),
    "Shopping": Decimal("0.70"),
    "Dining": Decimal("1.35"),
    "Travel": Decimal("1.60"),
    "Transport": Decimal("1.10"),
}
_LAST_YEAR_FIXED = {"Housing", "Income", "Subscriptions", "Utilities"}


def _seed_dense_last_year(conn, sid, checking_id: int, today: date) -> None:
    rows = []
    for txn in get_transactions(conn, snapshot_id=sid):
        when = txn["date"]
        try:
            earlier = when.replace(year=when.year - 1)
        except ValueError:  # Feb 29
            earlier = date(when.year - 1, 2, 28)
        factor = _LAST_YEAR_FACTORS.get(txn["category"], Decimal(1))
        if txn["category"] not in _LAST_YEAR_FIXED:
            step = int(hashlib.sha256(str(txn["id"]).encode()).hexdigest(), 16) % 11
            factor *= Decimal("0.95") + Decimal(step) / 100  # ±5%
        amount = (Decimal(txn["amount"]) * factor).quantize(Decimal("0.01"))
        desc = txn["raw_description"]
        rows.append(
            {
                "date": earlier,
                "amount": amount,
                "raw_description": desc,
                "normalized_merchant": txn["merchant"],
                "fingerprint": _fingerprint(checking_id, earlier, str(amount), desc),
            }
        )
    import_id = create_import(
        conn,
        account_id=checking_id,
        filename="seed_dense_last_year.ofx",
        file_hash=hashlib.sha256(b"seed-dense-last-year").hexdigest(),
    )
    insert_transactions(
        conn, import_id=import_id, account_id=checking_id, transactions_data=rows
    )
    confirm_import(conn, import_id)


def _as_of(name: str, today: date) -> str:
    return (today - timedelta(days=_DENSE_STALE_DAYS.get(name, 0))).isoformat()


def _seed_dense_overdue_import(conn, sid, today: date) -> None:
    name, days = _DENSE_OVERDUE_IMPORT
    account_id = next(a["id"] for a in get_accounts(conn, sid) if a["name"] == name)
    when = today - timedelta(days=days)
    import_id = create_import(
        conn,
        account_id=account_id,
        filename="seed_joint_checking.ofx",
        file_hash=hashlib.sha256(b"seed-dense-overdue-import").hexdigest(),
        imported_at=datetime(when.year, when.month, when.day, 12, tzinfo=UTC),
    )
    confirm_import(conn, import_id)


# Balances six weeks back for a few liquid accounts, so Holdings' Liquid footer
# has a "since last month" change to show. The rest have no point that old and
# count at today's value (the tooltip says so).
#
# Every loan and asset also gets a value six weeks back (#107): loans owed a bit
# more, assets worth a bit less. That gives most holdings a point that old, so
# the Net worth footer note shows too (it waits until more than half do).
_DENSE_PAST_BALANCES = {
    "Everyday Checking": "3180.20",
    "Emergency Fund": "14500.00",
    "Travel Rewards Card": "-1210.40",
}


def _seed_dense_history(conn, sid, today: date) -> None:
    ids = {a["name"]: a["id"] for a in get_accounts(conn, sid)}
    back = today - timedelta(days=45)
    for name, balance in _DENSE_PAST_BALANCES.items():
        record_balance(
            conn,
            account_id=ids[name],
            balance=Decimal(balance),
            as_of=today - timedelta(days=45),
        )
    for entry in get_asset_entries(conn, sid):
        now = latest_point(conn, entry["id"])
        # A backdated (stale) holding keeps its As Of: no newer points.
        if now is None or back >= now["as_of"]:
            continue
        # Stored signed: a loan's point is negative, so * 1.02 owes more.
        factor = Decimal("1.02") if entry["kind"] == "debt" else Decimal("0.97")
        record_balance(
            conn,
            account_id=entry["id"],
            balance=(Decimal(now["balance"]) * factor).quantize(Decimal("0.01")),
            as_of=today - timedelta(days=45),
        )


# Timeline history (#98): most holdings get a point on the 10th of each of the
# 12 months before last month, drifting toward today's value. A few show the
# timeline's edge cases: points only every third month (carried forward),
# history that starts later (blank, partial totals), and no history at all.
_TIMELINE_EVERY_THIRD = {"Vacation Savings", "Rental Property", "Student Loan"}
_TIMELINE_STARTS = {"Home Down Payment": 5, "Personal Loan": 7, "Amazon Gift Card": 4}
_TIMELINE_NONE = {"Cash on Hand"}


def _seed_dense_timeline(conn, sid, today: date) -> None:
    holdings = [(a["id"], a["name"]) for a in get_accounts(conn, sid)] + [
        (e["id"], e["name"]) for e in get_asset_entries(conn, sid)
    ]
    for holding_id, name in holdings:
        point = latest_point(conn, holding_id)
        if point is None or name in _TIMELINE_NONE:
            continue
        now = Decimal(point["balance"])
        for back in range(2, 14):
            if back > _TIMELINE_STARTS.get(name, 13):
                continue
            if name in _TIMELINE_EVERY_THIRD and back % 3:
                continue
            total = today.year * 12 + today.month - 1 - back
            when = date(total // 12, total % 12 + 1, 10)
            if when >= point["as_of"]:
                continue  # never newer than a stale holding's As Of (#102)
            # Owned values were smaller, owed balances larger, with a little
            # month-to-month wobble so the Changes view has something to show.
            wobble = Decimal((holding_id * 7 + back * 13) % 9 - 4) / 400
            drift = Decimal("0.012") * back
            factor = 1 - drift + wobble if now >= 0 else 1 + drift / 2 + wobble
            record_balance(
                conn,
                account_id=holding_id,
                balance=(now * factor).quantize(Decimal("0.01")),
                as_of=when,
            )


def _months_ago(today: date, n: int) -> date:
    """The 1st of the month ``n`` months before today's (negative: ahead)."""
    i = today.year * 12 + today.month - 1 - n
    return date(i // 12, i % 12 + 1, 1)


def _seed_dense_budget_history(conn, sid, today: date) -> None:
    """Give the plan some history to page through (issue #136). Each case is on
    a line no transaction links to, so the transaction-backed demos (Netflix's
    price drift in Budget vs Actual) are unchanged:

    - past change: the gym raised its fee three months ago ($45 -> $49);
    - ended line: a meal kit was planned for a few months, then cancelled
      (ends two months ago);
    - scheduled change: a salary raise two months from now ($5,200 -> $5,500),
      which Projections picks up in its month;
    - future start: pet insurance joins the plan next month.
    """
    by_desc = {e["description"]: e["_db_id"] for e in get_budget_entries(conn, sid)}
    update_budget_entry_by_id(
        conn,
        sid,
        by_desc["Gym Membership"],
        {"amount": Decimal("49.00")},
        effective=_months_ago(today, 3),
    )
    update_budget_entry_by_id(
        conn,
        sid,
        by_desc["Salary"],
        {"amount": Decimal("5500.00")},
        effective=_months_ago(today, -2),
    )
    add_budget_entry(
        conn,
        sid,
        {
            "kind": "expense",
            "description": "Meal Kit",
            "amount": Decimal("60.00"),
            "recurrence": "monthly",
            "dayOfMonth": 20,
            "category": "Groceries",
            "startMonth": _months_ago(today, 7).isoformat(),
        },
    )
    last = len(get_budget_entries(conn, sid)) - 1  # the entry just added
    end_budget_entry(conn, sid, last, _months_ago(today, 2))
    add_budget_entry(
        conn,
        sid,
        {
            "kind": "expense",
            "description": "Pet Insurance",
            "amount": Decimal("38.00"),
            "recurrence": "monthly",
            "dayOfMonth": 6,
            "category": "Healthcare",
            "startMonth": _months_ago(today, -1).isoformat(),
        },
    )


def _link_dense_budget(conn, sid) -> None:
    """Link the dense snapshot's recurring transactions to their budget entries
    so the association feature (issue #53) has data to show."""
    by_desc = {e["description"]: e["_db_id"] for e in get_budget_entries(conn, sid)}
    for txn in get_transactions(conn, snapshot_id=sid):
        entry_desc = _DENSE_MERCHANT_TO_ENTRY.get(txn["merchant"])
        entry_ref = by_desc.get(entry_desc) if entry_desc else None
        if entry_ref is not None:
            link_transaction(conn, sid, txn["id"], entry_ref)


def main() -> None:
    db_path = os.environ.get("FINTRACK_DB", "fintrack.db")
    engine = get_engine(db_path)
    # Safe no-op when the schema already exists (e.g. after `alembic upgrade
    # head` in the container entrypoint); creates it when run standalone.
    init_db(engine)
    with engine.connect() as conn:
        seed_dense(conn)
        seed_sparse(conn)
        seed_empty(conn)
    seed_demo_user(UserStore(engine, auth_schema))


DEMO_USER = "demo"


def seed_demo_user(store: UserStore) -> None:
    """The preview's sign-in (#175): user ``demo`` with the password in
    FINTRACK_PREVIEW_PASSWORD (the PR preview passes its PREVIEW_PASSWORD
    secret). Without it no user is made; add one with `fintrack user add`."""
    password = os.environ.get("FINTRACK_PREVIEW_PASSWORD")
    if not password:
        print("FINTRACK_PREVIEW_PASSWORD unset; no demo user created.")
        return
    try:
        store.add_user(DEMO_USER, password)
    except AuthError:
        store.set_password(DEMO_USER, password)
    print(f"Demo user '{DEMO_USER}' can sign in.")


if __name__ == "__main__":
    main()
