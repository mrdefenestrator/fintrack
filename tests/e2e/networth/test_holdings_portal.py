"""Holdings' Portal column (issue #155): an institution's sign-in link, set
once from any of its holdings and shown as a new-tab link on all of them."""

import pytest
from playwright.sync_api import expect

pytestmark = pytest.mark.e2e

HOUSE = "#holdings-asset tr[data-reorder-index]:has-text('Primary Residence')"
MORTGAGE = "#holdings-loan tr[data-reorder-index]:has-text('Mortgage')"


def _portal_cell(page, row: str):
    """A row's Portal cell: the last spine column (before the actions cell)."""
    index = page.locator(
        "#holdings-asset .sheet-group-header > th", has_text="Portal"
    ).evaluate("th => [...th.parentElement.children].indexOf(th)")
    return page.locator(f"{row} > td").nth(index)


def test_portal_set_on_one_holding_links_its_institution(page, flask_server):
    page.set_viewport_size({"width": 1800, "height": 900})
    page.goto(f"{flask_server}/s/test_finances/holdings?edit=1")
    _portal_cell(page, HOUSE).click()
    editor = page.locator(f"{HOUSE} .cell-editing input[name=value]")
    editor.wait_for()
    editor.fill("testmortgage.example/login")
    editor.press("Enter")
    expect(_portal_cell(page, HOUSE)).to_contain_text("testmortgage.example")

    page.goto(f"{flask_server}/s/test_finances/holdings")
    for row in (HOUSE, MORTGAGE):  # both at Test Mortgage Co
        link = page.locator(f"{row} a[data-portal-link]")
        expect(link).to_have_attribute("href", "https://testmortgage.example/login")
        expect(link).to_have_attribute("target", "_blank")
        expect(link).to_contain_text("testmortgage.example")
    # Other institutions have none.
    savings = "#holdings-asset tr[data-reorder-index]:has-text('Savings Bonds')"
    expect(page.locator(f"{savings} a[data-portal-link]")).to_have_count(0)
