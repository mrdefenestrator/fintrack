"""Endpoints for bank userscripts (#145): send a statement file, or a balance
read off a bank's site, without opening the Import page.

Both take `Authorization: Bearer <FINTRACK_API_TOKEN>`; with no token set
they are off. Imports still stage for review, and exact duplicates are
skipped (file hash, bank transaction id) while near-duplicates are flagged,
so re-sending an overlapping date range is safe. Answers are JSON.
"""

import hmac
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from flask import Blueprint, abort, current_app, g, jsonify, request
from werkzeug.exceptions import HTTPException

from fintrack.accounts.balance_history import record_balance
from fintrack.ledger.importer.match import match_files
from fintrack.ledger.repository.accounts import list_accounts
from web.routes.common import validate_snapshot
from web.routes.imports import import_files, saved_uploads

bp = Blueprint("api", __name__, url_prefix="/s/<filename>/api")


@bp.url_value_preprocessor
def _pull_filename(endpoint, values):
    # Resolved in _check_token, after the token: errors there answer JSON,
    # and an unauthenticated caller learns nothing about snapshot names.
    g.filename = values.pop("filename")


def _json_error(e: HTTPException):
    return jsonify(ok=False, error=e.description), e.code


# By code too: the app's own 404 handler (an HTML page) would otherwise win.
for _code in (400, 401, 403, 404, 405, 413, 422):
    bp.register_error_handler(_code, _json_error)
bp.register_error_handler(HTTPException, _json_error)


@bp.before_request
def _check_token():
    token = current_app.config.get("API_TOKEN")
    if not token:
        abort(403, description="Script endpoints are off: set FINTRACK_API_TOKEN.")
    sent = request.headers.get("Authorization", "")
    scheme, _, value = sent.partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(
        value.strip().encode(), token.encode()
    ):
        abort(401, description="Missing or wrong token.")
    g.snapshot_id = validate_snapshot(g.filename)


def _find_account(accounts: list[dict], ref: str, institution: str | None) -> dict:
    """An importable holding by id or (case-insensitive) name, narrowed by
    institution when given. Aborts 422 unless exactly one matches."""
    ref = (ref or "").strip()
    if not ref:
        abort(422, description="Name the account (its id or name).")
    found = [a for a in accounts if str(a["id"]) == ref]
    if not found:
        found = [a for a in accounts if a["name"].strip().lower() == ref.lower()]
        if institution:
            found = [
                a
                for a in found
                if (a.get("institution") or "").strip().lower()
                == institution.strip().lower()
            ]
    if not found:
        abort(422, description=f"No cash, card or loan account matches {ref!r}.")
    if len(found) > 1:
        banks = ", ".join(sorted(a.get("institution") or "-" for a in found))
        abort(
            422,
            description=f"{len(found)} accounts are named {ref!r} ({banks}): "
            "add institution, or send the id.",
        )
    return found[0]


@bp.route("/import", methods=["POST"])
def import_statement():
    """Stage statement files (multipart field `file` or `files`).

    Each file goes to the account it matches (#145), or to `account` (id or
    name) when given. A file with no single clear match is refused rather than
    guessed. 200 when every file was staged or already on file, else 422.
    """
    files = [
        f
        for f in request.files.getlist("files") + request.files.getlist("file")
        if f.filename
    ]
    if not files:
        abort(400, description="Send the statement as multipart field 'file'.")
    engine = current_app.config["engine"]
    with engine.connect() as conn, saved_uploads(files) as saved:
        accounts = list_accounts(conn, g.snapshot_id)
        names = {a["id"]: a["name"] for a in accounts}
        if request.form.get("account"):
            chosen = _find_account(
                accounts, request.form["account"], request.form.get("institution")
            )
            picks = [(chosen["id"], "named in the request")] * len(saved)
        else:
            picks = [
                (m.account_id, m.reason)
                for _, m in match_files(conn, g.snapshot_id, saved)
            ]

        out: list[dict] = [{} for _ in saved]
        to_import = []
        for i, ((_, name), (account_id, reason)) in enumerate(zip(saved, picks)):
            out[i] = {"filename": name, "account_id": account_id, "reason": reason}
            if account_id is None:
                out[i].update(
                    status="unmatched",
                    message="No single account matches this file; send "
                    "'account' with its id or name.",
                )
            else:
                out[i]["account"] = names[account_id]
                to_import.append(i)
        results, (classified, warning) = import_files(
            conn, [saved[i] for i in to_import], [picks[i][0] for i in to_import]
        )

    for i, r in zip(to_import, results):
        if r.get("duplicate_file"):
            out[i].update(status="already_imported", message=r["error"])
        elif r.get("error"):
            out[i].update(status="error", message=r["error"])
        else:
            out[i].update(
                status="staged",
                import_id=r["import_id"],
                new=r["new_count"],
                skipped=r["skipped_count"],
                flagged=r["flagged_count"],
            )
    ok = all(f["status"] in ("staged", "already_imported") for f in out)
    body = {"ok": ok, "files": out, "classified": classified}
    if warning:
        body["warning"] = warning
    return jsonify(body), 200 if ok else 422


def _decimal(value, field: str) -> Decimal:
    try:
        return Decimal(str(value).replace(",", "").replace("$", "").strip())
    except (InvalidOperation, ValueError):
        abort(422, description=f"{field} isn't a number: {value!r}")


@bp.route("/balance", methods=["POST"])
def balance():
    """Record a balance read off a bank's site (JSON or form fields).

    Fields: `account` (id or name), optional `institution`, `balance`,
    optional `available`, `as_of` (YYYY-MM-DD, default today) and `note`.
    Send the balance as the site shows it: for credit cards and loans, the
    amount owed as a positive number. It is stored as the canonical signed
    balance (negative = owed) with source 'sync'.
    """
    data = request.get_json(silent=True) or request.form
    if data.get("balance") in (None, ""):
        abort(422, description="Send 'balance'.")
    amount = _decimal(data["balance"], "balance")
    available = (
        _decimal(data["available"], "available")
        if data.get("available") not in (None, "")
        else None
    )
    try:
        as_of = date.fromisoformat(data["as_of"]) if data.get("as_of") else None
    except (TypeError, ValueError):
        abort(422, description=f"as_of isn't a YYYY-MM-DD date: {data['as_of']!r}")
    as_of = as_of or datetime.now().astimezone().date()

    engine = current_app.config["engine"]
    with engine.connect() as conn:
        account = _find_account(
            list_accounts(conn, g.snapshot_id),
            str(data.get("account") or ""),
            data.get("institution"),
        )
        if account["group_key"] == "loan":
            amount = -abs(amount)
        elif account["group_key"] == "credit_card":
            amount = -amount
        record_balance(
            conn,
            account_id=account["id"],
            balance=amount,
            as_of=as_of,
            source="sync",
            available=available,
            note=data.get("note") or None,
        )
    return jsonify(
        ok=True,
        account=account["name"],
        account_id=account["id"],
        balance=str(amount),
        as_of=as_of.isoformat(),
    )
