"""Holdings blueprint - unified view of accounts + assets/debts.

Renders ONE table split into four type-based domain groups:

    Cash · Credit Cards · Loans · Assets

Cash and Credit Cards are two type slices of the `accounts` table (credit cards
split out from spendable cash); Loans and Assets are the `kind=debt` / `kind=asset`
slices of the `asset_entries` table. So the split is purely a display grouping —
there is no data migration, and the debt↔asset equity/LTV pairing is untouched.

The leading columns — Institution · Type · Name · Amount — and the trailing
Due · Linked · As Of · Portal slots sit in the same slot positions in every
group so they align down the whole table; each group fills the middle slots
with its own columns (blank slots pad the shorter groups). Each group carries
its own header row and shows its subtotal in its heading band; a master footer
closes the table with the two totals that matter — Liquid and Net worth
(`calculations.tiered_totals`).

Inline editing mirrors the Accounts/Assets pages (click a cell -> cell_edit
swaps the tbody with that cell in edit mode -> the input posts to update ->
tbody re-renders). Each row carries a `source` (account/asset) + `ref` so the
single update/delete routes dispatch to the right repository. Credit-card
Available is a computed, read-only column (Limit + owed balance), so it never
drifts from the imported balance. The actions column (delete) sticks to the
right edge.
"""

import calendar
import re
from datetime import UTC, date, datetime
from decimal import Decimal

from flask import Blueprint, abort, current_app, render_template, request

from fintrack.accounts.balance_history import balances_on
from fintrack.accounts.portals import (
    get_portal_urls,
    normalize_url,
    portal_label,
    portal_url,
    set_portal,
)
from fintrack.accounts.repository import (
    add_account,
    delete_account,
    get_accounts,
    reorder_accounts,
    update_account,
)
from fintrack.core.formatting import fmt_day_ordinal, fmt_money
from fintrack.core.names import name_key
from fintrack.core.types import (
    ACCOUNT_TYPE_OPTIONS,
    ASSET_TYPE_OPTIONS,
    HOLDING_TYPE_LABELS,
    HOLDING_TYPE_VALUES,
)
from fintrack.insights import debt, stale
from fintrack.insights.settings import load_insights_config
from fintrack.networth import calculations
from fintrack.networth.amortization import payoff_progress, scheduled_payment
from fintrack.networth.prices import STALENESS_THRESHOLD, refresh_units
from fintrack.networth.repository import (
    add_asset_entry,
    delete_asset_entry,
    get_asset_entries,
    reorder_asset_entries,
    update_asset_entry,
)

from .common import account_field_editable, get_common_context, validate_snapshot
from .crud import ACCOUNTS_COERCION, ASSETS_COERCION, coerce_value
from .grouped_sheet import (
    SubField,
    compound_column,
    fit_track_widths,
    group_columns,
    parse_order,
    remap_group_order,
)
from .holding_filters import read_filters

holdings_bp = Blueprint("holdings", __name__, url_prefix="/s")


def _client_today() -> date | None:
    """The browser's local date, sent on every htmx request as X-Local-Date
    (base.html). Used to stamp a manual balance edit's As Of with the user's
    day rather than the server's timezone (QA #6). None if absent/malformed,
    in which case the repository falls back to the server's local date."""
    raw = request.headers.get("X-Local-Date")
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


# The one holding-type vocabulary drives the Type labels.
_TYPE_LABELS: dict[str, str] = HOLDING_TYPE_LABELS

# ---------------------------------------------------------------------------
# Column layouts (issue #142). Every band shares one spine of real columns,
# each tuple (key, header, right_align, span):
#
#   Institution · Type · Name · Amount · Details · Due · Linked · As Of · Portal
#
# so Due, Linked, As Of, and Portal line up across bands (a band they don't
# apply to shows "-"). Details is a compound column: each band's own fields on
# one line of a CSS grid (grouped_sheet.compound_column), labeled by the
# band's header on the same template. Its track widths are sized from the values
# shown on each render (grouped_sheet.fit_track_widths), so nothing clips.
# ---------------------------------------------------------------------------
_SPINE: list[tuple[str, str, bool, int]] = [
    ("institution", "Institution", False, 1),
    ("type", "Type", False, 1),
    ("name", "Name", False, 1),
    ("amount", "Amount", True, 1),
    ("details", "Details", False, 1),
    ("due", "Due", False, 1),
    ("linked", "Linked", False, 1),
    ("as_of", "As Of", False, 1),
    ("portal", "Portal", False, 1),
]
_AMOUNT_POS = 3


def _f(key: str, label: str, right_align: bool = True) -> SubField:
    return SubField(key, label, right_align)


# Each band's Details fields, in order, on one line (CLAUDE.md: width is
# cheap, and one field per column keeps each one scannable down the band).
_DETAILS: dict[str, list[SubField]] = {
    "cash": [_f("reserve", "Reserve"), _f("funding", "Funding")],
    "credit": [
        _f("limit", "Limit"),
        _f("available", "Available"),
        _f("usage", "Used"),
        _f("rewards", "Rewards"),
        _f("statement", "Statement"),
    ],
    # Payment and payoff, then origination, then the secured pair.
    "loan": [
        _f("interest", "Interest"),
        _f("month_interest", "Mo. Interest"),
        _f("payment", "P&I"),
        _f("progress", "Paid"),
        _f("payoff", "Payoff", False),
        _f("original", "Original"),
        _f("term", "Term"),
        _f("originated", "Originated", False),
        _f("equity", "Equity"),
        _f("ltv", "LTV"),
    ],
    "asset": [
        _f("unit_price", "Unit Price"),
        _f("qty", "Qty"),
        _f("source", "Source", False),
        _f("est_return", "Est. Return"),
        _f("contribution", "Mo. Contrib."),
    ],
}
# Room for the price-refresh button beside a symbol's price.
_DETAILS_EXTRA_CH = {"unit_price": 2.5}


_COL_TOOLTIPS: dict[str, str] = {
    "institution": "Financial institution or brokerage",
    "type": "Account or holding type",
    "name": "Account or holding name",
    "amount": "Current balance or market value",
    "reserve": "Target cash reserve",
    "funding": "Monthly amount needed to reach reserve",
    "as_of": "Date of last balance update",
    "portal": "The institution's sign-in page, shared by every holding there",
    "limit": "Credit limit",
    "available": "Available credit (limit minus owed)",
    "usage": "Share of the credit limit in use (owed ÷ limit)",
    "rewards": "Rewards balance",
    "statement": "Last statement balance",
    "due": "Payment due day of month (cards and loans)",
    "linked": "A card's payment account, a loan's secured asset, or the loans"
    " secured against an asset",
    "details": "Each band's own fields",
    "interest": "Annual interest rate",
    "equity": "Current equity (asset value minus owed)",
    "ltv": "Loan-to-value ratio",
    "original": "Original loan principal",
    "term": "Loan term in months",
    "originated": "Loan origination date",
    "payment": "Monthly principal and interest payment",
    "progress": "Percentage of principal paid off",
    "month_interest": "Interest part of this month's payment (owed × rate ÷ 12)",
    "payoff": "When the balance reaches zero at the scheduled payment",
    "unit_price": "Price per unit or share",
    "qty": "Number of units or shares held",
    "source": "Price data source",
    "est_return": "Estimated annual return rate",
    "contribution": "Monthly contribution amount",
}

# Group definitions: key -> (label, source, singular noun for the add button).
# Order here is the top-to-bottom render order.
_GROUPS: list[tuple[str, str, str, str]] = [
    ("cash", "Cash", "account", "account"),
    ("credit", "Credit Cards", "account", "credit card"),
    ("loan", "Loans", "asset", "loan"),
    ("asset", "Assets", "asset", "asset"),
]


def _details_layout(key: str, rows: list[dict]) -> dict:
    """A band's Details layout for the header and rows to render from, its
    tracks sized to the values these rows show."""
    lines = [_DETAILS[key]]
    values = {
        f.key: [r["details"][f.key]["value"] for r in rows] for f in _DETAILS[key]
    }
    widths = fit_track_widths(lines, values, _DETAILS_EXTRA_CH)
    return compound_column(lines, widths, _COL_TOOLTIPS)


# Band tone (partials/grouped_sheet.css palette), temperature-coded: cool = you own it,
# warm = you owe it.
_GROUP_TONES = {"cash": "emerald", "credit": "rose", "loan": "amber", "asset": "blue"}
# Every band has the same spine, so every row spans exactly these columns.
_MAX_COLS = len(_SPINE)


def _account_group_key(a: dict) -> str:
    """Which group an account row belongs to. get_accounts returns only the
    cash and credit-card bands (loans live in their own band, served as debt
    entries), so an account is a credit card or cash."""
    return "credit" if a.get("type") == "credit_card" else "cash"


def _asset_group_key(e: dict) -> str:
    """Which group an asset/debt entry belongs to (by kind)."""
    return "loan" if e.get("kind") == "debt" else "asset"


def _entity_group_key(source: str, entity: dict) -> str:
    return (
        _account_group_key(entity) if source == "account" else _asset_group_key(entity)
    )


# Editable columns per account group, mapping the display column key to the
# underlying repository field. Available is deliberately absent: it is a
# computed, read-only column (Limit + owed balance), so it can never drift from
# the imported balance. Identity/classification fields are always editable; the
# money/detail fields are gated per row (below).
_CASH_COL_FIELD = [
    ("institution", "institution"),
    ("type", "type"),
    ("name", "name"),
    ("amount", "balance"),
    ("reserve", "minimum_balance"),
]
_CREDIT_COL_FIELD = [
    ("institution", "institution"),
    ("type", "type"),
    ("name", "name"),
    ("amount", "balance"),
    ("limit", "limit"),
    ("rewards", "rewards_balance"),
    ("statement", "statement_balance"),
    ("due", "statement_due_day_of_month"),
    ("linked", "paymentAccountRef"),
]
_ALWAYS_EDITABLE = ("institution", "type", "name")
# Portal's edit field: not a holding field — it sets the institution's link.
_PORTAL_FIELD = "portal_url"


def _account_col_fields(a: dict) -> dict:
    """Column key -> account field, gated by account_field_editable (CC vs cash,
    reserve types), so Holdings matches the Accounts page's editability. The map
    depends on the account's group (cash vs credit)."""
    is_credit = _account_group_key(a) == "credit"
    # Credit cards edit the balance directly (Amount), since Available is the
    # computed column now (QA #10) — so `balance` is always editable for them,
    # overriding account_field_editable's rule that treats a credit-card balance
    # as derived/read-only.
    col_field = _CREDIT_COL_FIELD if is_credit else _CASH_COL_FIELD
    always = _ALWAYS_EDITABLE + ("balance",) if is_credit else _ALWAYS_EDITABLE
    return {
        col_key: field
        for col_key, field in col_field
        if field in always or account_field_editable(a, field)
    } | _portal_col_field(a)


def _portal_col_field(entity: dict) -> dict:
    """Portal edits the link of the holding's institution (#155), so it is
    editable only once the holding names one that a link can be keyed by."""
    return {"portal": _PORTAL_FIELD} if name_key(entity.get("institution")) else {}


def _asset_col_fields(e: dict) -> dict:
    """Column key -> asset/debt field. `value`/`balance` are editable through
    the Amount cell only when the row is a single USD unit (amount == the stored
    value); otherwise Amount is computed (edit qty, or the future price feed)."""
    is_debt = e.get("kind") == "debt"
    qty = e.get("quantity")
    single_unit = qty is None or qty == 1
    m = {
        "institution": "institution",
        "name": "name",
    }
    # An asset's type is user-chosen; a loan's is fixed at "loan" (its band),
    # so only assets get an editable Type cell.
    if not is_debt:
        m["type"] = "type"
    if is_debt:
        m["interest"] = "interestRate"
        m["due"] = "statement_due_day_of_month"
        m["linked"] = "assetRef"  # the asset this debt is secured by
        if e.get("type") == "loan":
            m["original"] = "originalPrincipal"
            m["term"] = "termMonths"
            m["originated"] = "originationDate"
        if single_unit:
            m["amount"] = "balance"
    else:
        m["unit_price"] = "unit"
        m["qty"] = "quantity"
        m["source"] = "source"
        m["est_return"] = "annualReturnRate"
        m["contribution"] = "monthlyContribution"
        if single_unit and (e.get("unit") or "USD") == "USD":
            m["amount"] = "value"
    return m | _portal_col_field(e)


# As-of staleness colors; the per-group thresholds are in configs/insights.yaml.
_STALENESS_CLASSES = {
    "stale": "text-amber-600 dark:text-amber-400",
    "very_stale": "text-red-600 dark:text-red-400",
}

# Holdings band key -> holding group (the config's keys).
_BAND_GROUP = {
    "cash": "cash",
    "credit": "credit_card",
    "loan": "loan",
    "asset": "asset",
}

# Blank-cell marker (plain dash, as the Accounts/Assets tables use) and the
# muted color that de-emphasizes it so populated cells stand out.
_BLANK = "-"
_MUTED = "text-gray-300 dark:text-gray-600"


def _is_display_negative(value: str) -> bool:
    s = str(value).strip()
    return s.startswith("(") or (s.startswith("-") and len(s) > 1)


def _type_label(value: str | None) -> str:
    if not value:
        return ""
    return _TYPE_LABELS.get(value, value)


def _fmt_qty(qty) -> str:
    """Plain quantity for the holdings sheet (coin/share counts)."""
    if qty is None:
        return _BLANK
    d = Decimal(str(qty))
    if d == d.to_integral_value():
        return f"{int(d):,}"
    return format(d.normalize(), "f")


def _fmt_ltv(ltv: Decimal | None) -> str:
    return f"{ltv * 100:.1f}%" if ltv is not None else _BLANK


def _fmt_pct(rate) -> str:
    if rate is None:
        return _BLANK
    pct = (Decimal(str(rate)) * 100).normalize()
    s = format(pct, "f")
    if pct < 0:
        return f"({s.lstrip('-')}%)"
    return f"{s}%"


def _money(x) -> str:
    return fmt_money(x) if x is not None else _BLANK


def _unit_price(unit: str, price, *, live: bool = False) -> str:
    """Combined unit + per-unit price cell — only meaningful for symbol units.

    When *live* is True the price came from an external API (or its cache);
    otherwise it is the manually-entered per-row value (fallback).
    """
    if not unit or unit == "USD":
        return _BLANK
    if price is None:
        return unit
    tag = fmt_money(price)
    return f"{unit} {tag}" if not live else f"{unit} {tag} ✓"


def _fmt_age(delta) -> str:
    """A compact 'how long ago' phrase for a cached price's fetch time."""
    secs = int(delta.total_seconds())
    if secs < 90:
        return "just now"
    mins = secs // 60
    if mins < 90:
        return f"{mins}m ago"
    hours = mins // 60
    if hours < 36:
        return f"{hours}h ago"
    return f"{hours // 24}d ago"


def _price_freshness(unit: str, fetched_at, now: datetime) -> tuple[str, bool]:
    """(tooltip, is_stale) for a symbol's cached price.

    Stale means older than the shared 24h staleness gate, or never fetched.
    The tooltip narrates the age and always invites a refresh, so the hover
    button reads the same whether the price is fresh, stale, or missing.
    """
    if fetched_at is None:
        return f"{unit} price not cached yet — click to fetch", True
    if fetched_at.tzinfo is None:
        fetched_at = fetched_at.replace(tzinfo=UTC)
    age = now - fetched_at
    stale = age > STALENESS_THRESHOLD
    return f"{unit} price updated {_fmt_age(age)} — click to refresh", stale


def _cc_available(a: dict) -> str:
    """Computed, read-only credit available = credit limit + owed balance (QA
    #10). Blank when no limit is set. Rewards don't affect the credit line, so
    this uses the signed owed balance, not the net Amount."""
    limit = a.get("limit")
    if limit is None:
        return _BLANK
    owed = calculations._credit_card_balance_owed(a)  # signed (negative = owed)
    return fmt_money(_money_dec(limit) + owed)


def _usage_values(a: dict) -> dict:
    """A card's Used cell: owed ÷ limit, amber past the configured highlight."""
    usage = debt.card_usage(a) if a.get("type") == "credit_card" else None
    if usage is None:
        return {"usage": _BLANK}
    return {
        "usage": f"{usage['usage'] * 100:.0f}%",
        "usage_class": "text-amber-600 dark:text-amber-400" if usage["high"] else "",
    }


def _loan_values(e: dict, today: date, is_debt: bool) -> dict:
    """A loan's Mo. Interest and Payoff cells (issue #102)."""
    if not is_debt:
        return {"month_interest": _BLANK, "payoff": _BLANK}
    loan = debt.loan_summary(e, today)
    return {
        "month_interest": _money(loan["interest"]),
        "payoff": f"{loan['payoff']:%b %Y}" if loan["payoff"] else _BLANK,
        # "Mar 2029" doesn't sort as text; sort a Details field by its date.
        "payoff_sort": loan["payoff"].isoformat() if loan["payoff"] else None,
    }


def _money_dec(x) -> Decimal:
    return Decimal(str(x)) if x is not None else Decimal(0)


def _staleness_class(as_of_iso: str | None, group_key: str, today: date) -> str:
    """Color the As-of cell by age for its band: amber once stale, red once
    very stale (thresholds per group in configs/insights.yaml), else none."""
    level = stale.staleness(
        as_of_iso, _BAND_GROUP[group_key], today, load_insights_config()
    )
    return _STALENESS_CLASSES.get(level, "") if level else ""


def _raw(v) -> str:
    """Raw scalar as a string for prefilling an edit input (None -> '')."""
    return "" if v is None else str(v)


def _cell_class(values: dict, key: str, value: str) -> str:
    """A cell's color: its own "<key>_class" (a stale As Of, a card used past
    the highlight), else muted when blank, red when negative, else none."""
    if values.get(f"{key}_class"):
        return values[f"{key}_class"]
    if value == _BLANK:
        return _MUTED
    if _is_display_negative(value):
        return "text-red-600 dark:text-red-400"
    return ""


def _make_row(
    values,
    amount,
    type_value,
    institution,
    source,
    ref,
    group_key,
    col_fields,
    edit_raw,
    liability,
):
    """Assemble a row record: display cells, per-cell classes, edit metadata.

    Every spine column becomes a real <td> (`cells`, `cell_classes`, `fields`,
    by position along the spine — the template still maps them by the group's
    `col_keys`). The Details cell's fields come keyed in `details` (field key
    -> {value, cls, field}), so the template places each by key. The left
    accent encodes the asset/liability split by the holding's *group* — Credit
    Cards and Loans are liabilities (red) even at a zero balance; Cash and
    Assets are green — rather than by the sign of the current amount.
    """
    keys = [k for k, _, _, _ in _SPINE]
    cells = ["" if k == "details" else values.get(k, _BLANK) for k in keys]
    details = {}
    for k in (f.key for f in _DETAILS[group_key]):
        v = values.get(k, _BLANK)
        details[k] = {
            "value": v,
            "cls": _cell_class(values, k, v),
            "field": col_fields.get(k),
            "sort": values.get(f"{k}_sort"),
        }
    return {
        "source": source,
        "ref": ref,
        "institution": institution,
        "portal_url": values.get("portal_url"),
        "type_value": type_value,
        "balance_side": "liability" if liability else "asset",
        "amount": amount,
        "cells": cells,
        "cell_classes": [
            "" if k == "details" else _cell_class(values, k, v)
            for k, v in zip(keys, cells)
        ],
        "fields": [col_fields.get(k) for k in keys],
        "details": details,
        "edit_raw": edit_raw,
        "accent_side": "liability" if liability else "asset",
    }


def _portal_values(entity: dict, portal_urls: dict[str, str]) -> dict:
    """The Portal cell's text (the link's host) and the link itself."""
    url = portal_url(portal_urls, entity.get("institution"))
    return {"portal": portal_label(url) if url else _BLANK, "portal_url": url}


def _account_row(
    a: dict,
    funding_by_id: dict,
    account_display: dict,
    today: date,
    portal_urls: dict[str, str],
):
    amount = calculations.account_contribution(a)
    due_day = a.get("statement_due_day_of_month")
    pay_ref = a.get("paymentAccountRef")
    funding = funding_by_id.get(a.get("id"))
    group_key = _account_group_key(a)
    is_credit = group_key == "credit"
    values = {
        "institution": a.get("institution") or _BLANK,
        "type": _type_label(a.get("type")) or _BLANK,
        "name": a.get("name") or _BLANK,
        "amount": fmt_money(amount),
        "rewards": _money(a.get("rewards_balance")),
        "limit": _money(a.get("limit")),
        "available": _cc_available(a),  # computed, read-only (QA #10)
        **_usage_values(a),
        "statement": _money(a.get("statement_balance")),
        # Due and Linked are card fields; cash rows show "-" in them.
        "due": fmt_day_ordinal(due_day) if due_day and is_credit else _BLANK,
        # Linked holding: for a credit card, the account that pays it.
        "linked": (
            account_display.get(pay_ref, _BLANK) if pay_ref and is_credit else _BLANK
        ),
        "reserve": _money(a.get("minimum_balance")),
        "funding": fmt_money(funding) if funding else _BLANK,  # None/0 -> blank
        "as_of": a.get("asOfDate") or _BLANK,
        "as_of_iso": a.get("asOfDate"),
        "as_of_class": _staleness_class(a.get("asOfDate"), group_key, today),
        **_portal_values(a, portal_urls),
    }
    edit_raw = {
        "institution": a.get("institution") or "",
        "type": a.get("type") or "",
        "name": a.get("name") or "",
        "balance": _raw(a.get("balance")),
        "rewards_balance": _raw(a.get("rewards_balance")),
        "limit": _raw(a.get("limit")),
        "statement_balance": _raw(a.get("statement_balance")),
        "statement_due_day_of_month": _raw(a.get("statement_due_day_of_month")),
        "paymentAccountRef": _raw(a.get("paymentAccountRef")),
        "minimum_balance": _raw(a.get("minimum_balance")),
        _PORTAL_FIELD: values["portal_url"] or "",
    }
    return group_key, _make_row(
        values,
        amount,
        a.get("type"),
        a.get("institution") or "",
        "account",
        a.get("id"),
        group_key,
        _account_col_fields(a),
        edit_raw,
        liability=group_key in ("credit", "loan"),
    )


def _asset_row(
    e: dict,
    pair: dict | None,
    linked: str,
    today: date,
    portal_urls: dict[str, str],
    rates: dict | None = None,
    rate_meta: dict | None = None,
    now: datetime | None = None,
):
    is_debt = e.get("kind") == "debt"
    per_row_price = e.get("balance") if is_debt else e.get("value")
    unit = e.get("unit") or "USD"
    has_live_rate = bool(rates and unit != "USD" and unit in rates)
    price = rates[unit] if has_live_rate else per_row_price
    amount = calculations.asset_contribution(e, rates=rates)
    group_key = _asset_group_key(e)
    has_amortization = is_debt and e.get("type") == "loan"
    payment = (
        scheduled_payment(
            e.get("originalPrincipal"), e.get("interestRate"), e.get("termMonths")
        )
        if has_amortization
        else None
    )
    progress = (
        payoff_progress(e.get("originalPrincipal"), e.get("balance"))
        if has_amortization
        else None
    )
    due_day = e.get("statement_due_day_of_month")
    values = {
        "institution": e.get("institution") or _BLANK,
        "type": _type_label(e.get("type")) or _BLANK,
        "name": e.get("name") or _BLANK,
        "unit_price": _unit_price(e.get("unit") or "USD", price, live=has_live_rate),
        "qty": _fmt_qty(e.get("quantity")),
        "amount": fmt_money(amount),
        "due": fmt_day_ordinal(due_day) if is_debt and due_day else _BLANK,
        # Linked: for a loan, the asset it is secured by; for an asset, the
        # loan(s) secured against it.
        "linked": linked,
        "interest": _fmt_pct(e.get("interestRate")),
        "original": (
            _money(e.get("originalPrincipal")) if has_amortization else _BLANK
        ),
        "term": (
            f"{e['termMonths']} mo"
            if has_amortization and e.get("termMonths")
            else _BLANK
        ),
        "originated": (
            e.get("originationDate") or _BLANK if has_amortization else _BLANK
        ),
        "payment": _money(payment),
        **_loan_values(e, today, is_debt),
        "progress": _fmt_ltv(progress),
        "source": _BLANK if is_debt else (e.get("source") or _BLANK),
        "est_return": _fmt_pct(e.get("annualReturnRate")) if not is_debt else _BLANK,
        "contribution": _money(e.get("monthlyContribution")) if not is_debt else _BLANK,
        "as_of": e.get("asOfDate") or _BLANK,
        "as_of_iso": e.get("asOfDate"),
        "as_of_class": _staleness_class(e.get("asOfDate"), group_key, today),
        **_portal_values(e, portal_urls),
    }
    if pair is not None:
        values["equity"] = fmt_money(pair["equity"])
        values["ltv"] = _fmt_ltv(pair["ltv"])
    edit_raw = {
        "institution": e.get("institution") or "",
        "type": e.get("type") or "",
        "name": e.get("name") or "",
        "unit": e.get("unit") or "USD",
        "quantity": _raw(e.get("quantity")),
        "value": _raw(e.get("value")),
        "balance": _raw(e.get("balance")),
        "interestRate": _raw(e.get("interestRate")),
        "originalPrincipal": _raw(e.get("originalPrincipal")),
        "termMonths": _raw(e.get("termMonths")),
        "originationDate": e.get("originationDate") or "",
        "statement_due_day_of_month": _raw(e.get("statement_due_day_of_month")),
        "assetRef": _raw(e.get("assetRef")),
        "source": e.get("source") or "",
        "annualReturnRate": _raw(e.get("annualReturnRate")),
        "monthlyContribution": _raw(e.get("monthlyContribution")),
        _PORTAL_FIELD: values["portal_url"] or "",
    }
    row = _make_row(
        values,
        amount,
        e.get("type"),
        e.get("institution") or "",
        "asset",
        e["id"],  # the holding id is the edit/delete handle
        group_key,
        _asset_col_fields(e),
        edit_raw,
        liability=group_key == "loan",
    )
    # On-demand price refresh: any non-USD symbol gets a hover button (even one
    # whose last fetch failed, so it can be retried), plus a freshness tooltip
    # and a stale flag driven by the cached fetch time (rate_meta).
    if unit != "USD":
        fetched_at = (rate_meta or {}).get(unit)
        title, stale = _price_freshness(unit, fetched_at, now or datetime.now(UTC))
        row["refresh_unit"] = unit
        row["price_title"] = title
        row["price_stale"] = stale
    return group_key, row


def _all_rows(ctx: dict, today: date) -> dict[str, list[dict]]:
    """Build every holding row, bucketed by group key."""
    accounts = ctx["accounts"]
    assets = ctx["assets"]
    budget = ctx["budget"]
    rates = ctx.get("rates")
    rate_meta = ctx.get("rate_meta")
    now = datetime.now(UTC)
    account_display = ctx["account_display_by_id"]
    portal_urls = ctx["portal_urls"]

    # Funding needed for cash (liquid) accounts only, matching the Accounts page.
    funding_by_id = {
        a["id"]: calculations.account_funding_needed(
            a, accounts, budget, today, default_reserve=0
        )["funding_needed"]
        for a in accounts
        if calculations._ACCOUNT_TYPE_TO_CALCULATION.get(a.get("type")) == "liquid"
    }

    # Equity/LTV for secured debts, keyed by the debt entry's identity so we can
    # fold it into that loan's row (per design: equity shows on the loan row).
    equity_by_debt = {
        id(p["debt"]): p for p in calculations.equity_pairs(assets, rates=rates)
    }

    # Asset ↔ loan links (via asset_ref) for the "Linked" column, both ways.
    asset_name_by_id = {
        e["id"]: e.get("name") or _BLANK
        for e in assets
        if e.get("kind") == "asset" and e.get("id") is not None
    }
    loans_by_asset_id: dict[int, list[str]] = {}
    for e in assets:
        ref = e.get("assetRef")
        if e.get("kind") == "debt" and ref is not None:
            loans_by_asset_id.setdefault(ref, []).append(e.get("name") or _BLANK)

    def _linked(e: dict) -> str:
        if e.get("kind") == "debt":
            ref = e.get("assetRef")
            return asset_name_by_id.get(ref, _BLANK) if ref is not None else _BLANK
        names = loans_by_asset_id.get(e.get("id"), [])
        return ", ".join(names) if names else _BLANK

    rows: dict[str, list[dict]] = {key: [] for key, *_ in _GROUPS}
    for a in accounts:
        key, row = _account_row(a, funding_by_id, account_display, today, portal_urls)
        rows[key].append(row)
    for e in assets:
        key, row = _asset_row(
            e,
            equity_by_debt.get(id(e)),
            _linked(e),
            today,
            portal_urls,
            rates=rates,
            rate_meta=rate_meta,
            now=now,
        )
        rows[key].append(row)
    return rows


def _groups_ctx(
    rows_by_group: dict[str, list[dict]], accounts, assets, rates=None, prior=None
):
    """The four domain groups (headers, rows, group total, reorder wiring) + the
    master footer (Liquid + Net worth).

    Each band now draws from exactly one source table (Cash/Credit from
    accounts; Loans/Assets from asset_entries — loans no longer straddle both),
    so every band is drag-reorderable.
    """
    groups = []
    for key, label, source, add_noun in _GROUPS:
        grp_rows = rows_by_group.get(key, [])
        total = sum((r["amount"] for r in grp_rows), Decimal(0))
        # Distinct non-USD symbols in this group, for the band-level "refresh
        # all prices" control (only the Assets band carries priced symbols).
        refreshable_units = sorted(
            {r["refresh_unit"] for r in grp_rows if r.get("refresh_unit")}
        )
        groups.append(
            {
                "key": key,
                "label": label,
                "tone": _GROUP_TONES[key],
                "source": source,
                "add_noun": add_noun,
                **group_columns(
                    _SPINE, _COL_TOOLTIPS, {"details": _details_layout(key, grp_rows)}
                ),
                "rows": grp_rows,
                "total": fmt_money(total),
                "reorderable": True,
                "refreshable_units": refreshable_units,
            }
        )

    totals = calculations.tiered_totals(accounts, assets, rates=rates)
    master = []
    for label, key in (("Liquid", "liquid"), ("Net worth", "net_worth")):
        cells = [""] * _MAX_COLS
        cells[2] = label
        cells[_AMOUNT_POS] = fmt_money(totals[key])
        if prior and _shows_change(key, prior):
            before = _prior_totals(accounts, assets, rates, prior["balances"])
            cells = (
                cells[: _AMOUNT_POS + 1]
                + [_change_cell(totals[key] - before[key], prior, key)]
                + [""] * (_MAX_COLS - _AMOUNT_POS - 1 - _CHANGE_SPAN)
            )
        master.append(cells)
    return groups, master


# How many columns the footer's "since last month" note spans after Amount:
# just Details, which is wide enough for it.
_CHANGE_SPAN = 1


def _shows_change(key: str, prior: dict) -> bool:
    """Liquid notes its change once any liquid account has a point that old.
    Net worth waits until most of its holdings do (#107): until then the
    change would mostly be holdings counted at today's value."""
    covered, total = prior[key]
    if key == "liquid":
        return covered > 0
    return covered * 2 > total


def _prior_totals(accounts, assets, rates, balances: dict[int, Decimal]):
    """Totals as of the comparison date: each holding's value swapped for its
    history point on that day, where it has one; the rest at today's value.

    Points are stored signed (negative = owed), so a loan's point flips back
    to the dict API's positive amount owed. An asset's point is its whole
    value, so it stands in as one USD unit."""
    then_accounts = [
        {**a, "balance": balances[a["id"]]} if a.get("id") in balances else a
        for a in accounts
    ]
    then_assets = []
    for e in assets:
        point = balances.get(e.get("id"))
        if point is None:
            then_assets.append(e)
        elif e.get("kind") == "debt":
            then_assets.append({**e, "balance": -point})
        else:
            then_assets.append({**e, "value": point, "quantity": 1, "unit": "USD"})
    return calculations.tiered_totals(then_accounts, then_assets, rates=rates)


_CHANGE_NOUNS = {"liquid": "liquid accounts", "net_worth": "holdings"}


def _change_cell(delta: Decimal, prior: dict, key: str = "liquid") -> dict:
    """Footer note: signed change since the comparison date, green up / red
    down, with the history coverage in its tooltip."""
    on = prior["on"]
    if delta == 0:
        arrow, tone = "", "text-gray-500 dark:text-gray-400 font-normal"
    elif delta > 0:
        arrow, tone = "▲ ", "text-green-600 dark:text-green-400 font-normal"
    else:
        arrow, tone = "▼ ", "text-red-600 dark:text-red-400 font-normal"
    title = f"Change since {on:%b} {on.day}, from balance history"
    covered, total = prior[key]
    if covered < total:
        title += (
            f" for {covered} of {total} {_CHANGE_NOUNS[key]};"
            " the rest are counted at today's value"
        )
    return {
        "value": f"{arrow}{fmt_money(abs(delta)).strip()} since {on:%b} {on.day}",
        "span": _CHANGE_SPAN,
        "extra": tone,
        "title": title + ".",
    }


def _month_ago(today: date) -> date:
    """The same day last month, clamped to that month's last day."""
    year, month = (
        (today.year - 1, 12) if today.month == 1 else (today.year, today.month - 1)
    )
    return date(year, month, min(today.day, calendar.monthrange(year, month)[1]))


def _prior_ctx(ctx: dict, today: date) -> dict:
    """Every holding's value one month back, for the footer change notes, and
    how many liquid accounts / net-worth holdings have a point that old."""
    on = _month_ago(today)
    liquid_ids = [
        a["id"]
        for a in ctx["accounts"]
        if a.get("id") is not None and calculations.account_tier(a) == "liquid"
    ]
    all_ids = [
        h["id"] for h in [*ctx["accounts"], *ctx["assets"]] if h.get("id") is not None
    ]
    with current_app.config["engine"].connect() as conn:
        balances = balances_on(conn, all_ids, on)
    return {
        "on": on,
        "balances": balances,
        "liquid": (sum(i in balances for i in liquid_ids), len(liquid_ids)),
        "net_worth": (len(balances), len(all_ids)),
    }


def _ref_options(ctx: dict) -> tuple[list, list]:
    """(account, asset) picker options for the Linked column: a credit card's
    payment account, and a loan's secured asset."""
    account_display = ctx["account_display_by_id"]
    account_ref_options = [
        (a["id"], account_display.get(a["id"], a.get("name") or _BLANK))
        for a in ctx["accounts"]
        if a.get("id") is not None
    ]
    asset_ref_options = [
        (e["id"], e.get("name") or _BLANK)
        for e in ctx["assets"]
        if e.get("kind") == "asset" and e.get("id") is not None
    ]
    return account_ref_options, asset_ref_options


def _tbody_ctx(rows_by_group, ctx: dict, filters_active=False, **editing) -> dict:
    """Shared context for the tbody partial (page render and edit swaps)."""
    account_ref_options, asset_ref_options = _ref_options(ctx)
    groups, master_total = _groups_ctx(
        rows_by_group,
        ctx["accounts"],
        ctx["assets"],
        rates=ctx.get("rates"),
        prior=_prior_ctx(ctx, datetime.now().astimezone().date()),
    )
    return {
        "groups": groups,
        "master_total": master_total,
        "filters_active": filters_active,
        "max_cols": _MAX_COLS,
        "amount_pos": _AMOUNT_POS,
        "account_type_options": ACCOUNT_TYPE_OPTIONS,
        "asset_type_options": ASSET_TYPE_OPTIONS,
        "account_ref_options": account_ref_options,
        "asset_ref_options": asset_ref_options,
        **editing,
    }


def _holdings_context(snapshot_id: int, filename: str, edit_mode: bool) -> dict:
    """The shared page context plus what only Holdings shows: the
    institutions' portal links (#155)."""
    ctx = get_common_context(snapshot_id, filename, edit_mode)
    with current_app.config["engine"].connect() as conn:
        ctx["portal_urls"] = get_portal_urls(conn, snapshot_id)
    return ctx


def _render_tbody(snapshot_id, filename, error=None, edit_mode=True, **editing):
    """Render just the tbody (for cell_edit / update / price-refresh HTMX swaps).

    Defaults to edit mode (the cell-edit callers are always mid-edit); the
    refresh routes pass the page's real edit state so the swapped-in tbody keeps
    (or omits) its edit affordances to match.
    """
    ctx = _holdings_context(snapshot_id, filename, edit_mode)
    rows_by_group = _all_rows(ctx, datetime.now().astimezone().date())
    tbody = _tbody_ctx(
        rows_by_group,
        ctx,
        edit_mode=edit_mode,
        filename=filename,
        error=error,
        **editing,
    )
    return render_template("partials/holdings_tbody.html", **tbody)


def _edit_mode_flag() -> bool:
    """Whether the page is currently in edit mode, per the request (the refresh
    buttons post `edit=1`/`0`), so the re-rendered tbody matches the page."""
    return request.values.get("edit") == "1"


@holdings_bp.route("/<filename>/holdings")
def holdings_view(filename):
    snapshot_id = validate_snapshot(filename)
    edit_mode = request.args.get("edit") == "1"
    ctx = _holdings_context(snapshot_id, filename, edit_mode)
    ctx["active_tab"] = "holdings"

    rows_by_group = _all_rows(ctx, datetime.now().astimezone().date())
    # Type / Balance / Institution (multi-select, form-submit), shared with
    # Projections (web/routes/holding_filters.py).
    flt = read_filters(
        (r for rows in rows_by_group.values() for r in rows), request.args
    )
    filtered = {key: flt.apply(rows) for key, rows in rows_by_group.items()}
    ctx.update(
        _tbody_ctx(
            filtered,
            ctx,
            filters_active=flt.active,
            edit_mode=edit_mode,
        )
    )
    ctx.update(flt.context())
    return render_template("holdings.html", **ctx)


def _load_entity(snapshot_id: int, source: str, ref: int):
    """The account or asset entry with holding id == ref (both address by id)."""
    engine = current_app.config["engine"]
    with engine.connect() as conn:
        rows = (
            get_accounts(conn, snapshot_id)
            if source == "account"
            else get_asset_entries(conn, snapshot_id)
        )
        return next((r for r in rows if r.get("id") == ref), None)


def _field_editable(source: str, entity: dict | None, field: str) -> bool:
    """Whether `field` is editable for this specific row (same gating as the
    per-row column map that drives the sheet's edit cells)."""
    if entity is None:
        return False
    col_fields = _account_col_fields if source == "account" else _asset_col_fields
    return field in col_fields(entity).values()


@holdings_bp.route("/<filename>/holdings/cell/<source>/<int:ref>")
def cell_edit(filename: str, source: str, ref: int):
    """Return the tbody with one cell in edit mode (or reverted on display=1)."""
    snapshot_id = validate_snapshot(filename)
    if source not in ("account", "asset"):
        abort(404)
    if request.args.get("display") == "1":
        return _render_tbody(snapshot_id, filename)
    field = request.args.get("field", "")
    if not _field_editable(source, _load_entity(snapshot_id, source, ref), field):
        return _render_tbody(snapshot_id, filename)
    return _render_tbody(
        snapshot_id,
        filename,
        editing_source=source,
        editing_ref=ref,
        editing_field=field,
    )


def _coerce(source: str, field: str, value_raw: str) -> tuple:
    """Validate/normalize an edit value. Returns (value, error)."""
    if field == "type":
        if value_raw == "":
            return None, None  # clear -> unclassified
        if value_raw not in HOLDING_TYPE_VALUES:
            return None, "Invalid type"
        return value_raw, None
    if field == "name":
        if not value_raw:
            return None, "Name is required"
        return value_raw, None
    if field == "unit":
        return (value_raw.upper() or "USD"), None
    if field == _PORTAL_FIELD:
        try:
            return normalize_url(value_raw), None
        except ValueError as e:
            return None, str(e)
    if field in ("institution", "source", "originationDate"):
        return (value_raw or None), None
    cmap = ACCOUNTS_COERCION if source == "account" else ASSETS_COERCION
    value, error = coerce_value(field, value_raw, cmap)
    if error:
        return value, error
    if (
        field == "statement_due_day_of_month"
        and value is not None
        and not 1 <= value <= 31
    ):
        return None, "Due day must be between 1 and 31"
    if field == "termMonths" and value is not None and value <= 0:
        return None, "Term must be greater than zero"
    if field == "originalPrincipal" and value is not None and value <= 0:
        return None, "Original principal must be greater than zero"
    return value, None


@holdings_bp.route("/<filename>/holdings/update/<source>/<int:ref>", methods=["POST"])
def update(filename: str, source: str, ref: int):
    snapshot_id = validate_snapshot(filename)
    if source not in ("account", "asset"):
        abort(404)
    field = request.form.get("field", "").strip()
    value_raw = request.form.get("value", "").strip()
    entity = _load_entity(snapshot_id, source, ref)
    if not _field_editable(source, entity, field):
        return _render_tbody(snapshot_id, filename), 422

    value, error = _coerce(source, field, value_raw)
    if error:
        return _render_tbody(snapshot_id, filename, error=error), 422

    engine = current_app.config["engine"]
    try:
        with engine.connect() as conn:
            if field == _PORTAL_FIELD:
                set_portal(conn, snapshot_id, entity["institution"], value)
            elif source == "account":
                update_account(
                    conn, snapshot_id, ref, {field: value}, today=_client_today()
                )
            else:
                update_asset_entry(
                    conn, snapshot_id, ref, {field: value}, today=_client_today()
                )
    except ValueError:
        return _render_tbody(snapshot_id, filename, error="Could not save"), 422

    return _render_tbody(
        snapshot_id,
        filename,
        updated_source=source,
        updated_ref=ref,
        updated_field=field,
    )


@holdings_bp.route("/<filename>/holdings/delete-btn/<source>/<int:ref>")
def delete_btn(filename: str, source: str, ref: int):
    """Restore the actions cell (cancel of a delete confirm)."""
    validate_snapshot(filename)
    if source not in ("account", "asset"):
        abort(404)
    return render_template(
        "partials/holdings_actions_cell.html",
        filename=filename,
        source=source,
        ref=ref,
        edit_mode=True,
    )


@holdings_bp.route("/<filename>/holdings/delete-confirm/<source>/<int:ref>")
def delete_confirm(filename: str, source: str, ref: int):
    """Swap the actions cell for a Yes/No delete confirmation."""
    validate_snapshot(filename)
    if source not in ("account", "asset"):
        abort(404)
    return render_template(
        "partials/holdings_delete_confirm.html",
        filename=filename,
        source=source,
        ref=ref,
    )


@holdings_bp.route("/<filename>/holdings/delete/<source>/<int:ref>", methods=["POST"])
def delete(filename: str, source: str, ref: int):
    snapshot_id = validate_snapshot(filename)
    if source not in ("account", "asset"):
        abort(404)
    engine = current_app.config["engine"]
    try:
        with engine.connect() as conn:
            if source == "account":
                delete_account(conn, snapshot_id, ref)
            else:
                delete_asset_entry(conn, snapshot_id, ref)
    except ValueError as e:
        # Blocked (still linked from a card, loan, or budget entry) or gone:
        # re-render the sheet with the reason in its error row (#157); an
        # empty 422 left the confirm sitting there with no feedback.
        return _render_tbody(snapshot_id, filename, error=str(e)), 422
    resp = current_app.make_response("")
    resp.headers["HX-Refresh"] = "true"
    return resp


@holdings_bp.route("/<filename>/holdings/reorder/<group>", methods=["POST"])
def reorder(filename: str, group: str):
    """Persist a within-group drag reorder.

    The posted `order` is a permutation of the group's own 0-based row positions
    (local to the group). Because two groups can share one table (Cash/Credit in
    `accounts`; Loans/Assets in `asset_entries`), the local permutation is mapped
    onto the group's *global* slots in that table, leaving the other group's rows
    fixed, then persisted as a full table permutation.
    """
    snapshot_id = validate_snapshot(filename)
    if group not in _GROUP_TONES:
        abort(404)
    source = "account" if group in ("cash", "credit") else "asset"
    local_order = parse_order(request.form.get("order", ""))
    if local_order is None:
        return "", 400

    engine = current_app.config["engine"]
    with engine.connect() as conn:
        entities = (
            get_accounts(conn, snapshot_id)
            if source == "account"
            else get_asset_entries(conn, snapshot_id)
        )
        full = remap_group_order(
            entities, lambda ent: _entity_group_key(source, ent) == group, local_order
        )
        if full is None:
            return "", 400
        try:
            if source == "account":
                reorder_accounts(conn, snapshot_id, full)
            else:
                reorder_asset_entries(conn, snapshot_id, full)
        except ValueError:
            return "", 400
    return "", 204


@holdings_bp.route("/<filename>/holdings/add/<group>", methods=["POST"])
def add(filename: str, group: str):
    """Add a blank holding to a group; the user then edits it inline."""
    snapshot_id = validate_snapshot(filename)
    if group not in _GROUP_TONES:
        abort(404)
    engine = current_app.config["engine"]
    today = _client_today()
    with engine.connect() as conn:
        if group == "cash":
            add_account(
                conn,
                snapshot_id,
                {"name": "New account", "type": "checking"},
                today=today,
            )
        elif group == "credit":
            add_account(
                conn,
                snapshot_id,
                {"name": "New card", "type": "credit_card"},
                today=today,
            )
        elif group == "loan":
            add_asset_entry(
                conn,
                snapshot_id,
                {"kind": "debt", "type": "loan", "name": "New loan"},
                today=today,
            )
        else:
            add_asset_entry(
                conn, snapshot_id, {"kind": "asset", "name": "New asset"}, today=today
            )
    resp = current_app.make_response("")
    resp.headers["HX-Refresh"] = "true"
    return resp


# Symbols are short alphanumerics (BTC, AAPL, BRK-B); reject anything else
# before it reaches the price fetchers.
_SYMBOL_RE = re.compile(r"^[A-Za-z0-9.\-]{1,12}$")


def _snapshot_units(snapshot_id: int) -> set[str]:
    """Every non-USD symbol held in this snapshot's assets."""
    engine = current_app.config["engine"]
    with engine.connect() as conn:
        assets = get_asset_entries(conn, snapshot_id)
    return {e["unit"] for e in assets if e.get("unit") and e["unit"] != "USD"}


def _refresh_and_render(snapshot_id: int, filename: str, units: set[str]):
    """Force-refresh *units*, then re-render the tbody in the page's edit mode.

    The whole tbody is swapped (target `#holdings-table`) because a symbol can
    back several rows and every refresh moves the Liquid / Net-worth footer, so
    re-rendering is both the correct scope and the same path edits already use.
    External fetch failures are swallowed by refresh_units — the swap then just
    shows the last-known cached values (and the stale flag stays on).
    """
    if units:
        engine = current_app.config["engine"]
        with engine.connect() as conn:
            refresh_units(conn, units)
    return _render_tbody(snapshot_id, filename, edit_mode=_edit_mode_flag())


@holdings_bp.route("/<filename>/holdings/refresh/<unit>", methods=["POST"])
def refresh_price(filename: str, unit: str):
    """Force-refresh a single symbol's price on demand, then re-render the tbody."""
    snapshot_id = validate_snapshot(filename)
    unit = unit.upper()
    if not _SYMBOL_RE.match(unit) or unit == "USD":
        abort(404)
    # Only refresh a symbol actually held here (avoids arbitrary API lookups).
    if unit not in _snapshot_units(snapshot_id):
        abort(404)
    return _refresh_and_render(snapshot_id, filename, {unit})


@holdings_bp.route("/<filename>/holdings/refresh-all", methods=["POST"])
def refresh_all_prices(filename: str):
    """Force-refresh every non-USD symbol held in the snapshot, then re-render."""
    snapshot_id = validate_snapshot(filename)
    return _refresh_and_render(snapshot_id, filename, _snapshot_units(snapshot_id))
