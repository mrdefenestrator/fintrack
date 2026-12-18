import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from flask import Blueprint, abort, current_app, g, render_template, request
from sqlalchemy.exc import IntegrityError

from fintrack.core.types import ACCOUNT_TYPE_VALUES
from fintrack.insights.alerts import get_import_alerts
from fintrack.ledger.classifier import classify_and_cache
from fintrack.ledger.duplicate_scan import scan_for_duplicates
from fintrack.ledger.importer import run_import
from fintrack.ledger.importer.match import match_files
from fintrack.ledger.repository.accounts import add_account, list_accounts
from fintrack.ledger.repository.duplicates import (
    DUPLICATE_STATUSES,
    list_duplicates,
    resolve_duplicate,
)
from fintrack.ledger.repository.imports import (
    confirm_import,
    get_staging_imports,
    get_staging_transactions,
    reject_import,
)
from web.routes.common import snapshot_scoped

bp = snapshot_scoped(Blueprint("imports", __name__, url_prefix="/s/<filename>"))


@bp.route("/import")
def index():
    engine = current_app.config["engine"]
    with engine.connect() as conn:
        staging = get_staging_imports(conn, g.snapshot_id)
        accounts = list_accounts(conn, g.snapshot_id)

    template = (
        "partials/import_content.html"
        if request.headers.get("HX-Request")
        else "import.html"
    )
    return render_template(
        template,
        active_tab="import",
        staging=staging,
        accounts=accounts,
    )


@contextmanager
def saved_uploads(files) -> Iterator[list[tuple[str, str]]]:
    """Save uploaded files to temp paths; yields [(tmp_path, filename)] and
    removes the copies afterwards."""
    saved: list[tuple[str, str]] = []
    try:
        for f in files:
            with tempfile.NamedTemporaryFile(
                delete=False, suffix=Path(f.filename).suffix
            ) as tmp:
                saved.append((tmp.name, f.filename))
                f.save(tmp.name)
        yield saved
    finally:
        for path, _ in saved:
            os.unlink(path)


def _int_or_none(value: str | None) -> int | None:
    try:
        return int(value) if value not in (None, "") else None
    except ValueError:
        return None


def _per_file(values: list, count: int) -> list:
    """Spread form values over `count` files: one value per file, or a single
    value for every file (a lone select, or a script naming one account)."""
    if len(values) == count:
        return values
    if len(values) == 1:
        return values * count
    return [None] * count


def import_files(
    conn, saved: list[tuple[str, str]], account_ids: list[int]
) -> tuple[list[dict], tuple[int, str | None]]:
    """Import each saved (path, filename) into its account, then classify the
    new merchants. Returns one result dict per file (with its filename and
    account_id) and the classifier's (count, warning)."""
    results = []
    new_merchants: set[str] = set()
    for (path, name), account_id in zip(saved, account_ids):
        if os.path.getsize(path) == 0:
            result = {
                "error": "file arrived empty — the browser couldn't "
                "read it. Re-select the file and try again."
            }
        else:
            result = run_import(conn, path, account_id, filename=name)
        result["filename"] = name
        result["account_id"] = account_id
        results.append(result)
        if not result.get("error"):
            new_merchants.update(result.get("new_merchants", []))
    classified = (0, None)
    if new_merchants:
        classified = classify_and_cache(conn, list(new_merchants))
    return results, classified


@bp.route("/import/upload", methods=["POST"])
def upload():
    files = [f for f in request.files.getlist("files") if f.filename]
    account_ids = _per_file(
        [_int_or_none(v) for v in request.form.getlist("account_id")], len(files)
    )

    missing = [
        label
        for label, ok in (
            ("a statement file", files),
            ("an account", files and any(account_ids)),
        )
        if not ok
    ]
    if missing:
        # Log what actually arrived: a browser that silently drops the file
        # body (e.g. iPadOS Safari losing access to a Files-app file) looks
        # identical to a user who skipped a field.
        current_app.logger.warning(
            "Import upload rejected (missing %s): content_type=%r "
            "content_length=%r form_keys=%r file_keys=%r",
            " and ".join(missing),
            request.content_type,
            request.content_length,
            sorted(request.form.keys()),
            sorted(request.files.keys()),
        )
        return _render_upload_error(
            f"The upload didn't include {' or '.join(missing)}. "
            "Please re-select the file and account, then import again."
        )
    if not all(account_ids):
        return _render_upload_error("Choose an account for each file.")

    engine = current_app.config["engine"]
    with engine.connect() as conn:
        accounts = list_accounts(conn, g.snapshot_id)
        known = {a["id"] for a in accounts}
        if not set(account_ids) <= known:
            return _render_upload_error(
                "One of the chosen accounts isn't in this snapshot. "
                "Reload the page and choose again."
            )
        with saved_uploads(files) as saved:
            results, (classified_count, classify_warning) = import_files(
                conn, saved, account_ids
            )
        staging = get_staging_imports(conn, g.snapshot_id)

    names = {a["id"]: a["name"] for a in accounts}
    for r in results:
        r["account_name"] = names.get(r["account_id"])

    template = (
        "partials/import_content.html"
        if request.headers.get("HX-Request")
        else "import.html"
    )
    return render_template(
        template,
        active_tab="import",
        staging=staging,
        accounts=accounts,
        results=results,
        classified_count=classified_count,
        classify_warning=classify_warning,
    )


def _render_upload_error(message: str):
    """Re-render the import page with an upload error, as a 422.

    base.html swaps non-empty 422 bodies (htmx ignores 4xx bodies by default),
    so the message actually reaches the user instead of failing silently.
    """
    engine = current_app.config["engine"]
    with engine.connect() as conn:
        staging = get_staging_imports(conn, g.snapshot_id)
        accounts = list_accounts(conn, g.snapshot_id)
    template = (
        "partials/import_content.html"
        if request.headers.get("HX-Request")
        else "import.html"
    )
    return (
        render_template(
            template,
            active_tab="import",
            staging=staging,
            accounts=accounts,
            upload_error=message,
        ),
        422,
    )


def _render_panel(
    accounts,
    file_rows=None,
    *,
    meta=None,
    selected_account_id=None,
    show_create=False,
    error=None,
):
    return render_template(
        "partials/account_panel.html",
        accounts=accounts,
        file_rows=file_rows or [],
        meta=meta,
        selected_account_id=selected_account_id,
        show_create=show_create,
        error=error,
    )


@bp.route("/import/detect-account", methods=["POST"])
def detect_account():
    """Pick an account for each picked file (#145), keeping the user's current
    choice for any file without a single clear match."""
    files = [f for f in request.files.getlist("files") if f.filename]
    prev = _per_file(
        [_int_or_none(v) for v in request.form.getlist("account_id")], len(files)
    )
    engine = current_app.config["engine"]
    with engine.connect() as conn, saved_uploads(files) as saved:
        accounts = list_accounts(conn, g.snapshot_id)
        matches = match_files(conn, g.snapshot_id, saved)

    known = {a["id"] for a in accounts}
    rows = []
    for (facts, match), prev_id in zip(matches, prev):
        rows.append(
            {
                "filename": facts["filename"],
                "account_id": match.account_id
                or (prev_id if prev_id in known else None),
                "reason": match.reason if match.account_id else None,
                "meta": facts["meta"],
            }
        )
    # Prefill a new account from the first file nothing matched.
    unmatched = [r["meta"] for r in rows if r["meta"] and not r["account_id"]]
    metas = [r["meta"] for r in rows if r["meta"]]
    meta = (unmatched or metas or [None])[0]
    return _render_panel(accounts, rows, meta=meta, show_create=(len(accounts) == 0))


def _render_batch(conn, import_id):
    txns = get_staging_transactions(conn, import_id)
    flags = {
        d["transaction_id"]: d
        for d in list_duplicates(
            conn, g.snapshot_id, statuses=DUPLICATE_STATUSES, import_id=import_id
        )
    }
    return render_template(
        "partials/import_batch.html",
        transactions=txns,
        import_id=import_id,
        duplicates=flags,
    )


@bp.route("/import/<int:import_id>/review")
def review(import_id):
    engine = current_app.config["engine"]
    with engine.connect() as conn:
        return _render_batch(conn, import_id)


@bp.route("/import/<int:import_id>/duplicate/<int:txn_id>", methods=["POST"])
def resolve(import_id, txn_id):
    """Resolve (or undo) a staged row's possible-duplicate flag (issue #82)."""
    status = request.form.get("status", "")
    if status not in DUPLICATE_STATUSES:
        abort(400)
    engine = current_app.config["engine"]
    with engine.connect() as conn:
        try:
            resolve_duplicate(conn, txn_id, status, snapshot_id=g.snapshot_id)
        except LookupError:
            abort(404)
        return _render_batch(conn, import_id)


@bp.route("/import/<int:import_id>/confirm", methods=["POST"])
def confirm(import_id):
    engine = current_app.config["engine"]
    with engine.connect() as conn:
        confirm_import(conn, import_id)
        # Spending alerts on the rows just confirmed (issue #101).
        import_alerts = get_import_alerts(
            conn, g.snapshot_id, import_id, datetime.now().astimezone().date()
        )
        staging = get_staging_imports(conn, g.snapshot_id)
        accounts = list_accounts(conn, g.snapshot_id)
    return render_template(
        "partials/import_content.html",
        active_tab="import",
        staging=staging,
        accounts=accounts,
        import_alert_count=len(import_alerts),
    )


@bp.route("/import/<int:import_id>/reject", methods=["POST"])
def do_reject(import_id):
    engine = current_app.config["engine"]
    with engine.connect() as conn:
        reject_import(conn, import_id)
        staging = get_staging_imports(conn, g.snapshot_id)
        accounts = list_accounts(conn, g.snapshot_id)
    return render_template(
        "partials/import_content.html",
        active_tab="import",
        staging=staging,
        accounts=accounts,
    )


@bp.route("/import/scan", methods=["POST"])
def scan():
    """Flag possible duplicates among confirmed transactions (issue #82)."""
    engine = current_app.config["engine"]
    with engine.connect() as conn:
        found = scan_for_duplicates(conn, g.snapshot_id, apply=True)
        staging = get_staging_imports(conn, g.snapshot_id)
        accounts = list_accounts(conn, g.snapshot_id)
    return render_template(
        "partials/import_content.html",
        active_tab="import",
        staging=staging,
        accounts=accounts,
        scan_found=len(found),
    )


# Single source of truth for valid account types: fintrack.core.types.
VALID_ACCOUNT_TYPES = set(ACCOUNT_TYPE_VALUES)


@bp.route("/import/accounts", methods=["POST"])
def create_account():
    """Create an account from the import page's account panel.

    The panel's per-file rows come along (file_name / account_id /
    match_reason, in order) so they survive the re-render; the new account
    goes to every file without one (or to the only file).
    """
    name = request.form.get("acct_name", "").strip()
    institution = request.form.get("acct_institution", "").strip()
    account_type = request.form.get("acct_type", "checking")
    if account_type not in VALID_ACCOUNT_TYPES:
        account_type = "checking"

    file_names = request.form.getlist("file_name")
    picks = _per_file(
        [_int_or_none(v) for v in request.form.getlist("account_id")],
        len(file_names),
    )
    reasons = _per_file(request.form.getlist("match_reason"), len(file_names))
    rows = [
        {"filename": f, "account_id": a, "reason": r or None}
        for f, a, r in zip(file_names, picks, reasons)
    ]

    engine = current_app.config["engine"]
    with engine.connect() as conn:
        error = None
        new_id = None
        if not name or not institution:
            error = "Name and institution are required."
        else:
            try:
                new_id = add_account(
                    conn,
                    name=name,
                    institution=institution,
                    account_type=account_type,
                    snapshot_id=g.snapshot_id,
                )
            except IntegrityError:
                conn.rollback()
                error = (
                    f'An account named "{name}" already exists for '
                    f'institution "{institution}".'
                )
        accounts = list_accounts(conn, g.snapshot_id)

    if error:
        return _render_panel(accounts, rows, show_create=True, error=error)
    for row in rows:
        if row["account_id"] is None or len(rows) == 1:
            row["account_id"], row["reason"] = new_id, None
    return _render_panel(accounts, rows, selected_account_id=new_id)
