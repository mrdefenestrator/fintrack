#!/usr/bin/env python3
"""Unified fintrack web application.

One Flask app serving both domains: the net-worth pages (accounts, budget,
assets, projections — finances-style explicit filename views with spreadsheet
editing) and the ledger pages (transactions, trends, merchants, import —
snapshot-scoped HTMX partial swaps). URL scheme: / is the snapshot picker;
everything else lives under /s/<snapshot>/<section>. Navigation is two-tier:
Finances (accounts, budget, assets, projections) and Spending (transactions,
trends, merchants) group tabs plus a sub-tab row; import is a header icon.
"""

import os

# Add project root for direct-execution mode (python web/app.py)
import sys
from decimal import Decimal
from pathlib import Path

from flask import Flask, g, render_template, request

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fintrack.auth import UserStore, init_auth
from fintrack.core import formatting
from fintrack.core.config import CATEGORIES_CONFIG
from fintrack.core.db import get_engine, init_db
from fintrack.core.models import auth_schema
from fintrack.core.types import ACCOUNT_TYPE_OPTIONS
from fintrack.ledger.repository.categories import seed_categories

try:
    from .routes import register_blueprints
    from .routes.access import allowed_snapshots
except ImportError:
    from routes import register_blueprints
    from routes.access import allowed_snapshots

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Built by `npm run build` (mise run assets); gitignored, never committed.
COMPILED_CSS = Path(__file__).resolve().parent / "static" / "dist" / "tailwind.css"

# Static files that stay on the app's own origin even when FINTRACK_STATIC_URL
# is set: the manifest's start_url and scope ("/") resolve against the
# manifest's URL, so serving it from another host would point an installed
# app at that host.
_SAME_ORIGIN_STATIC = frozenset({"manifest.webmanifest"})


class FintrackFlask(Flask):
    """Flask with an optional separate origin for static files.

    When ``static_host`` is set (from FINTRACK_STATIC_URL), every
    ``url_for('static', ...)`` — in Python and in templates — is built on that
    host instead of the app's. Only the PR preview sets it: its app Lambda
    answers one request at a time and returns 429 for the rest, so the page's
    parallel script/CSS requests go to a second, stateless function instead.
    """

    static_host: str | None = None

    def url_for(self, endpoint: str, *args, **values) -> str:
        url = super().url_for(endpoint, *args, **values)
        if (
            self.static_host
            and endpoint == "static"
            and not values.get("_external")
            and values.get("filename") not in _SAME_ORIGIN_STATIC
        ):
            return self.static_host + url
        return url


def _warn_if_assets_missing(app: Flask) -> None:
    """Log loudly when the front-end build hasn't run.

    Without it every page renders unstyled and Alpine/htmx controls are dead,
    which looks like an app bug. A warning (not an error) so CLI-only and
    test setups that never render pages aren't blocked.
    """
    if not COMPILED_CSS.exists():
        app.logger.warning(
            "Front-end assets not built: %s is missing. Pages will render "
            "unstyled. Run `mise run assets` (or `npm ci && npm run build`).",
            COMPILED_CSS.relative_to(PROJECT_ROOT),
        )


def _display_is_negative(value):
    """True if value is a number < 0 or a string that looks like a negative (e.g. ($1.00) or -1)."""
    if isinstance(value, (int, float, Decimal)):
        return value < 0
    if isinstance(value, str):
        s = value.strip()
        return s.startswith("(") or (s.startswith("-") and len(s) > 1)
    return False


def _fmt_money_header(x):
    """Format money for the page header: accounting parens for negatives, no trailing spaces."""
    if x is None:
        return ""
    if x == 0:
        return "$0.00"
    if x < 0:
        return f"(${abs(x):,.2f})"
    return f"${x:,.2f}"


def _fmt_change(x):
    """Format a signed change for prose: +$1,234.00 / -$1,234.00 / $0.00."""
    if x is None:
        return ""
    if x == 0:
        return "$0.00"
    sign = "+" if x > 0 else "-"
    return f"{sign}${abs(x):,.2f}"


def _register_filters(app: Flask) -> None:
    app.jinja_env.filters["fmt_money"] = lambda x: (
        formatting.fmt_money(x) if x is not None else "-"
    )
    app.jinja_env.filters["fmt_money_header"] = _fmt_money_header
    app.jinja_env.filters["fmt_change"] = _fmt_change
    app.jinja_env.filters["fmt_money_whole"] = formatting.fmt_money_whole
    app.jinja_env.filters["fmt_change_whole"] = formatting.fmt_change_whole
    app.jinja_env.filters["fmt_qty"] = formatting.fmt_qty
    app.jinja_env.filters["display_is_negative"] = lambda x: _display_is_negative(x)
    app.jinja_env.filters["format_type"] = lambda x: formatting.fmt_type_display(x)
    app.jinja_env.filters["format_recurrence"] = lambda x: (
        formatting.fmt_recurrence_display(x)
    )
    app.jinja_env.filters["format_month"] = lambda x: formatting.fmt_month_short(x)
    app.jinja_env.filters["account_label"] = formatting.fmt_account_label

    @app.template_filter("money")
    def money_filter(value, decimals=2):
        return f"{float(value):,.{decimals}f}"


def create_app(db_path: str | None = None) -> Flask:
    """Application factory. Creates the engine, initialises the schema, and
    wires up filters, blueprints, and error handlers."""
    app = FintrackFlask(__name__)
    app.static_host = os.environ.get("FINTRACK_STATIC_URL", "").rstrip("/") or None
    # Shared secret for the script endpoints (web/routes/api.py, #145); unset
    # turns them off.
    app.config["API_TOKEN"] = os.environ.get("FINTRACK_API_TOKEN") or None
    _warn_if_assets_missing(app)

    if db_path is None:
        db_path = os.environ.get("FINTRACK_DB") or str(PROJECT_ROOT / "fintrack.db")

    engine = get_engine(db_path)
    init_db(engine)
    app.config["engine"] = engine

    with engine.connect() as conn:
        seed_categories(conn, CATEGORIES_CONFIG)

    _register_filters(app)
    register_blueprints(app)
    # Sign-in (#175): every page needs a signed-in user except static files
    # and the script endpoints, which carry their own bearer token.
    init_auth(
        app,
        UserStore(engine, auth_schema),
        exempt_blueprints=("api",),
        cookie_name="fintrack_session",
        secret_key=os.environ.get("FINTRACK_SECRET_KEY") or None,
        setup_hint="Create one with: fintrack user add <name>",
    )

    @app.context_processor
    def _base_defaults():
        """Chrome defaults for pages that don't build the finances context.

        The snapshot-scoped ledger blueprints populate g; explicit
        render_template kwargs always win over these. Quick totals (n2/n3/n6)
        are computed for full-page renders so the nav tabs show them on every
        page; HTMX partial responses never include the header, so they skip
        the extra load.
        """
        filename = getattr(g, "filename", None)
        if filename is None:
            return {}
        with engine.connect() as conn:
            available_files = allowed_snapshots(conn)
        defaults = {
            "filename": filename,
            "active_file": filename,
            "available_files": available_files,
            "edit_mode": False,
            "n2": None,
            "n3": None,
            "n6": None,
        }
        snapshot_id = getattr(g, "snapshot_id", None)
        if snapshot_id is not None and not request.headers.get("HX-Request"):
            from fintrack.core.loader import load_finances_from_db
            from web.routes.common import quick_totals

            with engine.connect() as conn:
                data = load_finances_from_db(conn, snapshot_id)
            defaults.update(quick_totals(data))
        return defaults

    @app.context_processor
    def _account_type_options():
        """Canonical account-type (value, label) list, available to every
        template that renders an account-type select (import quick-create,
        accounts page type editor)."""
        return {"account_type_options": ACCOUNT_TYPE_OPTIONS}

    @app.errorhandler(404)
    def not_found(e):
        """Render 404 with message."""
        return render_template(
            "404.html", message=e.description, n2=None, n3=None, n6=None
        ), 404

    return app


if __name__ == "__main__":
    app = create_app()
    port = int(os.environ.get("FINTRACK_PORT", "5003"))
    debug = os.environ.get("FLASK_DEBUG", "1") != "0"
    app.run(debug=debug, host="0.0.0.0", port=port)
