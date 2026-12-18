"""E2E tests for the Import tab.

All tests share a single module-scoped ``import_server`` (empty DB at start).
They run in document order and progressively build state:

  1–3   Empty-DB / account-panel structure
  4     Inline account creation via HTMX form
  5–6   Dropzone (tap opens the picker) and "no pending" empty state
  7–9   File upload → staging review
  10    Confirm clears staging
  11–12 Second upload → reject removes from staging
  13    Duplicate-file detection
  14    OFX detect-account pre-fills institution field
  15–16 Upload failures are surfaced in the UI (#74)
  17    Upload survives the picked file becoming unreadable (#74)
  18    A batch from two accounts: one auto-picked account per file (#145)
"""

import pytest

pytestmark = pytest.mark.e2e


# ---------------------------------------------------------------------------
# 1–3  Empty-DB: create-account form is shown
# ---------------------------------------------------------------------------


def test_import_empty_db_shows_no_accounts_message(page, import_server):
    """With an empty database the account panel shows 'No accounts yet'."""
    page.goto(f"{import_server}/s/ledger/import")
    assert page.locator("#account-panel").is_visible()
    assert page.locator("text=No accounts yet").is_visible()


def test_import_create_form_has_name_field(page, import_server):
    """The inline create-account form has a name input."""
    page.goto(f"{import_server}/s/ledger/import")
    assert page.locator("input[name='acct_name']").is_visible()


def test_import_create_form_has_institution_and_type_fields(page, import_server):
    """The inline create-account form has institution and account-type inputs."""
    page.goto(f"{import_server}/s/ledger/import")
    assert page.locator("input[name='acct_institution']").is_visible()
    assert page.locator("select[name='acct_type']").is_visible()


# ---------------------------------------------------------------------------
# 4  Inline account creation
# ---------------------------------------------------------------------------


def test_import_create_account_via_htmx_form(page, import_server):
    """Filling the create-account form and clicking 'Create Account' replaces
    the panel with an account <select> that has the new account pre-selected."""
    page.goto(f"{import_server}/s/ledger/import")

    page.fill("input[name='acct_name']", "Test Checking")
    page.fill("input[name='acct_institution']", "Test Bank")
    page.select_option("select[name='acct_type']", "checking")

    with page.expect_response(
        lambda r: r.url.endswith("/accounts") and r.status == 200
    ):
        page.click("button:has-text('Create Account')")

    page.wait_for_selector("select[name='account_id']")
    select = page.locator("select[name='account_id']")
    assert select.is_visible()
    options = select.locator("option").all_inner_texts()
    assert any("Test Checking" in o for o in options)


# ---------------------------------------------------------------------------
# 5–6  Dropzone and empty staging state (account now exists)
# ---------------------------------------------------------------------------


def test_import_dropzone_is_visible(page, import_server):
    """Upload dropzone is visible after an account exists."""
    page.goto(f"{import_server}/s/ledger/import")
    assert page.locator("#dropzone").is_visible()


def test_import_dropzone_tap_hits_file_input(page, import_server):
    """A tap anywhere on the dropzone lands on the (transparent) file input
    itself — not on a script that calls .click() on a hidden input, which iOS
    WebKit hosts ignore — and opens the file chooser."""
    page.goto(f"{import_server}/s/ledger/import")
    box = page.locator("#dropzone").bounding_box()
    center = (box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    hit = page.evaluate("([x, y]) => document.elementFromPoint(x, y).id", list(center))
    assert hit == "file-input"
    with page.expect_file_chooser() as fc:
        page.mouse.click(*center)
    assert fc.value.is_multiple()


def test_import_file_input_has_no_accept_filter(page, import_server):
    """iOS greys out .ofx/.qfx files when the input has an `accept` list, so
    the input must not restrict types (#74)."""
    page.goto(f"{import_server}/s/ledger/import")
    assert page.get_attribute("#file-input", "accept") is None


def test_import_unsupported_file_type_is_rejected(page, import_server, tmp_path):
    """Without an `accept` filter, a non-statement file is caught client-side:
    an error is shown and Import stays disabled."""
    bad = tmp_path / "notes.txt"
    bad.write_text("hello")
    page.goto(f"{import_server}/s/ledger/import")
    page.set_input_files("#file-input", str(bad))
    error = page.locator("#import-error")
    error.wait_for(state="visible")
    assert "Unsupported file type: notes.txt" in error.inner_text()
    assert page.locator("#import-submit").is_disabled()


def test_import_no_pending_imports_message(page, import_server):
    """Before any uploads the staging column shows 'No pending imports'."""
    page.goto(f"{import_server}/s/ledger/import")
    assert page.locator("text=No pending imports").is_visible()


# ---------------------------------------------------------------------------
# 7–9  File upload → staging review
# ---------------------------------------------------------------------------


def test_import_upload_ofx_creates_staging_batch(page, import_server, ofx_file):
    """Uploading an OFX file creates a staging batch in the right column."""
    page.goto(f"{import_server}/s/ledger/import")

    # Selecting the file triggers detectAccount() which replaces #account-panel
    with page.expect_response(lambda r: "detect-account" in r.url):
        page.set_input_files("#file-input", str(ofx_file))

    # Re-select account after detect-account replaces the panel (loses prior selection)
    page.select_option("select[name='account_id']", label="Test Bank Test Checking")

    # Submit the import form (hx-post /import/upload)
    with page.expect_response(lambda r: "/import/upload" in r.url and r.status == 200):
        page.click("#import-submit")

    page.wait_for_selector('[id^="batch-"]')


def test_import_staging_shows_content(page, import_server):
    """The staging area is non-empty after an upload."""
    page.goto(f"{import_server}/s/ledger/import")
    content_text = page.locator("#content").inner_text()
    assert "No pending imports" not in content_text


def test_import_staging_review_table_loads(page, import_server):
    """The batch review table loads via HTMX (hx-trigger='load') and shows
    transaction rows for the staged import."""
    page.goto(f"{import_server}/s/ledger/import")
    # The review table inside the batch div is loaded automatically on page load
    page.wait_for_selector('[id^="batch-"] table')
    rows = page.locator('[id^="batch-"] table tbody tr')
    assert rows.count() >= 1


# ---------------------------------------------------------------------------
# 10  Confirm clears staging
# ---------------------------------------------------------------------------


def test_import_confirm_removes_batch_from_staging(page, import_server):
    """Clicking 'Confirm' finalises the import and clears the staging panel."""
    page.goto(f"{import_server}/s/ledger/import")

    with page.expect_response(lambda r: "/confirm" in r.url and r.status == 200):
        page.locator("button:has-text('Confirm')").first.click()

    page.wait_for_selector("text=No pending imports")


# ---------------------------------------------------------------------------
# 11–12  Second upload → reject
# ---------------------------------------------------------------------------


def test_import_second_upload_creates_new_staging(page, import_server, ofx_file_2):
    """Uploading a second, distinct OFX file creates a new staging batch."""
    page.goto(f"{import_server}/s/ledger/import")

    with page.expect_response(lambda r: "detect-account" in r.url):
        page.set_input_files("#file-input", str(ofx_file_2))

    page.select_option("select[name='account_id']", label="Test Bank Test Checking")

    with page.expect_response(lambda r: "/import/upload" in r.url and r.status == 200):
        page.click("#import-submit")

    page.wait_for_selector('[id^="batch-"]')


def test_import_reject_removes_batch_from_staging(page, import_server):
    """Clicking 'Reject' discards the import and removes it from staging."""
    page.goto(f"{import_server}/s/ledger/import")

    with page.expect_response(lambda r: "/reject" in r.url and r.status == 200):
        page.locator("button:has-text('Reject')").first.click()

    page.wait_for_selector("text=No pending imports")


# ---------------------------------------------------------------------------
# 12b  Re-import the rejected file — should be accepted, not blocked
# ---------------------------------------------------------------------------


def test_import_rejected_file_can_be_reimported(page, import_server, ofx_file_2):
    """After rejection, uploading the same file again creates a new staging batch
    instead of showing 'already imported'."""
    page.goto(f"{import_server}/s/ledger/import")

    with page.expect_response(lambda r: "detect-account" in r.url):
        page.set_input_files("#file-input", str(ofx_file_2))

    page.select_option("select[name='account_id']", label="Test Bank Test Checking")

    with page.expect_response(lambda r: "/import/upload" in r.url and r.status == 200):
        page.click("#import-submit")

    content = page.locator("#content").inner_text().lower()
    assert "already imported" not in content
    page.wait_for_selector('[id^="batch-"]')

    # Clean up: reject again so staging is clear for subsequent tests
    with page.expect_response(lambda r: "/reject" in r.url and r.status == 200):
        page.locator("button:has-text('Reject')").first.click()
    page.wait_for_selector("text=No pending imports")


# ---------------------------------------------------------------------------
# 13  Duplicate-file detection
# ---------------------------------------------------------------------------


def test_import_duplicate_file_shows_already_imported(page, import_server, ofx_file):
    """Re-uploading the first OFX file (already confirmed) shows an error
    rather than creating a second staging batch."""
    page.goto(f"{import_server}/s/ledger/import")

    with page.expect_response(lambda r: "detect-account" in r.url):
        page.set_input_files("#file-input", str(ofx_file))

    page.select_option("select[name='account_id']", label="Test Bank Test Checking")

    with page.expect_response(lambda r: "/import/upload" in r.url and r.status == 200):
        page.click("#import-submit")

    content = page.locator("#content").inner_text().lower()
    # Import result shows "already imported" or "0 new, N skipped"
    assert "already imported" in content or "skipped" in content or "0 new" in content


# ---------------------------------------------------------------------------
# 14  OFX detect-account pre-fills the create-account form
# ---------------------------------------------------------------------------


def test_import_ofx_detect_account_prefills_institution(
    page, import_server, ofx_file_with_institution
):
    """Selecting an OFX file with institution metadata pre-fills the account
    panel with the institution name ('Chase')."""
    page.goto(f"{import_server}/s/ledger/import")

    with page.expect_response(lambda r: "detect-account" in r.url and r.status == 200):
        page.set_input_files("#file-input", str(ofx_file_with_institution))

    page.wait_for_selector("#account-panel")
    panel_html = page.locator("#account-panel").inner_html()
    assert "Chase" in panel_html


# ---------------------------------------------------------------------------
# 15–17  Upload failures are surfaced; picked bytes survive (#74)
# ---------------------------------------------------------------------------


def _select_file_and_account(page, import_server, ofx_file):
    page.goto(f"{import_server}/s/ledger/import")
    with page.expect_response(lambda r: "detect-account" in r.url):
        page.set_input_files("#file-input", str(ofx_file))
    page.select_option("select[name='account_id']", label="Test Bank Test Checking")


def test_import_upload_server_error_is_shown(page, import_server, ofx_file):
    """A non-422 error response shows a message instead of failing silently,
    and the request still carried the (in-memory copied) file body."""
    bodies = []

    def fail(route):
        bodies.append(route.request.post_data_buffer or b"")
        route.fulfill(status=500, body="boom")

    page.route("**/import/upload", fail)
    _select_file_and_account(page, import_server, ofx_file)
    page.click("#import-submit")

    error = page.locator("#import-error")
    error.wait_for(state="visible")
    assert "server error 500" in error.inner_text()
    assert b'filename="' + ofx_file.name.encode() + b'"' in bodies[0]
    assert b"<OFX>" in bodies[0]


def test_import_upload_network_error_is_shown(page, import_server, ofx_file):
    page.route("**/import/upload", lambda route: route.abort())
    _select_file_and_account(page, import_server, ofx_file)
    page.click("#import-submit")

    error = page.locator("#import-error")
    error.wait_for(state="visible")
    assert "could not reach the server" in error.inner_text()


def test_import_upload_survives_source_file_becoming_unreadable(
    page, import_server, ofx_file, tmp_path
):
    """The upload sends the bytes read at pick time, not the live File. iPadOS
    Safari can lose access to a Files-app/iCloud file after it is first read,
    and the upload then went out without its body (#74). Deleting the picked
    file from disk before Import reproduces that in Chromium: a live disk-backed
    File can no longer be read, while the in-memory copy still uploads."""
    # New FITIDs and dates so the real importer doesn't skip it as a duplicate.
    src = tmp_path / "vanishing.ofx"
    src.write_text(
        ofx_file.read_text()
        .replace("<FITID>E2E", "<FITID>VANISH")
        .replace("<DTPOSTED>202604", "<DTPOSTED>202503")
    )
    _select_file_and_account(page, import_server, src)
    src.unlink()

    with page.expect_response(lambda r: "/import/upload" in r.url) as resp:
        page.click("#import-submit")
    assert resp.value.status == 200
    # The server parsed all 4 transactions, so the file body arrived intact.
    page.get_by_text("vanishing.ofx: 4 new").wait_for()


# ---------------------------------------------------------------------------
# 18  One account per file, auto-picked (#145)
# ---------------------------------------------------------------------------


def test_import_batch_picks_an_account_per_file(
    page, import_server, ofx_file, ofx_file_with_institution, tmp_path
):
    """Dropping files from two accounts at once gives each its own account:
    the Chase file by its bank and last 4 digits, the other by the account
    number an earlier import into Test Checking remembered."""
    from tests.e2e.ledger.conftest import _form_post

    html = _form_post(
        f"{import_server}/s/ledger/import/accounts",
        {
            "acct_name": "Chase Checking ...7890",
            "acct_institution": "Chase",
            "acct_type": "checking",
        },
    )
    assert "Chase Checking ...7890" in html
    later = tmp_path / "2026-05-01T08_00_00.000Z.ofx"
    later.write_text(
        ofx_file.read_text()
        .replace("<FITID>E2E", "<FITID>LATER")
        .replace("<DTPOSTED>202604", "<DTPOSTED>202605")
    )

    page.goto(f"{import_server}/s/ledger/import")
    with page.expect_response(lambda r: "detect-account" in r.url):
        page.set_input_files(
            "#file-input", [str(ofx_file_with_institution), str(later)]
        )

    rows = page.locator(".import-file-row")
    assert rows.count() == 2
    chase, other = rows.nth(0), rows.nth(1)
    assert (
        "Chase Checking ...7890" in chase.locator("select option:checked").inner_text()
    )
    assert "bank name, last 4 digits 7890" in chase.inner_text()
    assert "Test Checking" in other.locator("select option:checked").inner_text()
    assert "same account number" in other.inner_text()

    # Choosing another account drops the note that no longer holds.
    other.locator("select").select_option(index=0)
    assert other.locator(".match-reason").count() == 0
    assert page.locator("#import-submit").is_disabled()
    other.locator("select").select_option(label="Test Bank Test Checking")

    with page.expect_response(lambda r: "/import/upload" in r.url and r.status == 200):
        page.click("#import-submit")
    page.get_by_text(
        "chase.ofx: 1 new, 0 skipped, 0 flagged → Chase Checking ...7890"
    ).wait_for()
    page.get_by_text(
        f"{later.name}: 4 new, 0 skipped, 0 flagged → Test Checking"
    ).wait_for()
