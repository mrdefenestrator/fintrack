"""Sign-in in the browser (#175): the login page, sign-out, and an htmx
request whose session has gone."""

import re

import pytest
from playwright.sync_api import expect

from tests.e2e.auth import PASSWORD, USERNAME, sign_in

pytestmark = pytest.mark.e2e


@pytest.fixture
def anon_page(browser):
    context = browser.new_context()
    page = context.new_page()
    page.set_default_timeout(5000)
    yield page
    context.close()


def test_sign_in_returns_to_the_page_asked_for(anon_page, flask_server):
    page = anon_page
    page.goto(f"{flask_server}/s/test_finances/holdings")
    expect(page).to_have_url(re.compile(r"/login\?next=/s/test_finances/holdings$"))
    expect(page.locator("[data-login-form]")).to_be_visible()

    page.fill("input[name=username]", USERNAME)
    page.fill("input[name=password]", "not the password")
    page.locator("[data-login-submit]").click()
    expect(page.locator("[data-login-error]")).to_have_text(
        "Wrong username or password."
    )
    # The name typed is kept; the password isn't.
    expect(page.locator("input[name=username]")).to_have_value(USERNAME)

    page.fill("input[name=password]", PASSWORD)
    page.locator("[data-login-submit]").click()
    expect(page).to_have_url(f"{flask_server}/s/test_finances/holdings")
    expect(page.locator("tr[id^='holding-row-']").first).to_be_visible()


def test_sign_out_from_the_file_menu(anon_page, flask_server):
    page = anon_page
    sign_in(page.context)
    page.goto(f"{flask_server}/s/test_finances")
    page.locator("[data-file-picker]").click()
    sign_out = page.locator("[data-sign-out] button")
    expect(sign_out).to_contain_text(f"Sign out {USERNAME}")
    sign_out.click()
    expect(page).to_have_url(f"{flask_server}/login")
    page.goto(f"{flask_server}/s/test_finances")
    expect(page).to_have_url(re.compile(r"/login\?next=/s/test_finances$"))


def test_htmx_request_after_sign_out_goes_to_sign_in(anon_page, flask_server):
    page = anon_page
    sign_in(page.context)
    page.goto(f"{flask_server}/s/test_finances/budget")
    expect(page.locator("tr[id^='budget-row-']").first).to_be_visible()
    page.context.clear_cookies()
    page.evaluate("htmx.ajax('GET', location.pathname, {target: 'body'})")
    expect(page).to_have_url(re.compile(r"/login\?next=/s/test_finances/budget"))
    expect(page.locator("[data-login-form]")).to_be_visible()
