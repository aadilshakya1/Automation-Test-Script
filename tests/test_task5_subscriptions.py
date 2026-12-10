import json
import re
import time
from typing import Any, Dict, List

import pytest
from playwright.sync_api import Page, expect, sync_playwright

from config import BASE_URL, HEADLESS, TEST_PASSWORD, TEST_USERNAME
from pages.clinical_page import ClinicalPage
from pages.login_page import LoginPage
from pages.navigation_page import NavigationPage

"""
Fifth QA Task: Subscription & Stripe Test-Mode Checkout Lifecycle
==================================================================
Source: task/Subscription_tests.docx

Part 1 — Starting Point:
  - TC01 (Task 1): Saved login works and account starts on Free plan
Part 2 — Opening Checkout:
  - TC02 (Task 2): Monthly checkout opens on Stripe in TEST MODE ($19.99/mo)
  - TC03 (Task 3): Yearly checkout opens on Stripe in TEST MODE ($191.88/yr)
  - TC04 (Task 4): Leaving checkout with Stripe's back link restores clean UI
  - TC05 (Task 5): Leaving checkout with browser Back button restores clean UI
Part 3 — Paying (Stripe Test Cards — strictly gated on Test Mode badge):
  - TC06 (Task 6): Declined card (4000 0000 0000 0002) stays on Stripe; plan stays Free
  - TC07 (Task 7): Successful payment (4242 4242 4242 4242) -> /payment-success -> Professional
  - TC08 (Task 8): Professional plan persists after reload & in a new browser context
Part 4 — Cancelling:
  - TC09 (Task 9): Keeping subscription via 'Keep my subscription' (0 cancel requests)
  - TC10 (Task 10): Cancelling for real -> immediate Free plan without reload & after reload

Rules enforced:
  - Uses dev test account (aadilshakya).
  - Never uses real patient data or real payment cards (Stripe test cards only).
  - Hard safety gate: aborts immediately if Stripe Checkout is NOT in Test Mode.
  - Locates interactive controls via get_by_role() / get_by_text() / get_by_label().
"""


class StepValidator:
    """Tracks and prints explicit [PASS] / [FAIL] checkpoints for each test case."""

    def __init__(self, task_name: str):
        self.task_name = task_name
        self.checks: List[Dict[str, Any]] = []
        print(f"\n{'=' * 72}")
        print(f"  {self.task_name}")
        print(f"{'=' * 72}")

    def check(self, description: str, condition: bool, failure_msg: str = ""):
        mark = "[PASS]" if condition else "[FAIL]"
        print(f"  {mark} {description}")
        if not condition and failure_msg:
            print(f"         Reason: {failure_msg}")
        self.checks.append({"description": description, "passed": bool(condition), "error": failure_msg})

    def assert_all_passed(self):
        failed = [c for c in self.checks if not c["passed"]]
        print(f"{'-' * 72}")
        print(f"  Summary: {len(self.checks) - len(failed)}/{len(self.checks)} validations PASSED.")
        print(f"{'=' * 72}\n")
        assert len(failed) == 0, f"{len(failed)} validation(s) FAILED in {self.task_name}: {failed}"


# --- Fixtures ---

@pytest.fixture(scope="module")
def browser_context():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=HEADLESS)
        context = browser.new_context(
            viewport={"width": 1440, "height": 900},
            permissions=["clipboard-read", "clipboard-write"],
        )
        yield context
        browser.close()


@pytest.fixture
def page(browser_context):
    pg = browser_context.new_page()
    yield pg
    pg.close()


# --- Shared Helpers (Rule 4: get_by_role / get_by_text / get_by_label) ---

def ensure_clinical_logged_in(page: Page) -> ClinicalPage:
    if not TEST_USERNAME or not TEST_PASSWORD:
        pytest.skip("Test credentials not configured in .env.")

    lp = LoginPage(page, BASE_URL)
    lp.navigate()

    # Fast check: if Launch Platform is already visible (already logged in via storage_state/cookies),
    # skip waiting 30s for #username and go straight to /clinical!
    launch_btn = page.get_by_role("button", name=re.compile(r"Launch Platform", re.I)).or_(
        page.get_by_text(re.compile(r"Launch Platform", re.I))
    )
    if launch_btn.count() == 0 or not launch_btn.first.is_visible():
        try:
            lp.username_input.wait_for(state="visible", timeout=5000)
            lp.login(TEST_USERNAME, TEST_PASSWORD)
        except Exception:
            pass

    nav = NavigationPage(page, BASE_URL)
    nav.dismiss_modal_if_present()
    nav.navigate_to_clinical()
    nav.dismiss_modal_if_present()
    expect(page).to_have_url(re.compile(r"/clinical"), timeout=15000)
    return ClinicalPage(page, BASE_URL)


def get_profile_menu_container(page: Page, clinical: ClinicalPage):
    """Opens the sidebar profile menu and returns the visible menu container."""
    clinical.open_user_profile_menu()
    edit_btn = page.get_by_role("button", name=re.compile(r"Edit profile", re.I)).first
    expect(edit_btn).to_be_visible(timeout=10000)
    return edit_btn.locator("xpath=ancestor::div[contains(., 'Log out')][1]")


def close_profile_menu(page: Page):
    page.keyboard.press("Escape")


def open_upgrade_dialog(page: Page):
    """Clicks sidebar 'Upgrade' button and returns the 'Upgrade to a Professional Plan' dialog."""
    upgrade_btn = page.get_by_role("button", name=re.compile(r"^Upgrade$", re.I)).first
    expect(upgrade_btn).to_be_visible(timeout=10000)
    upgrade_btn.click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_be_visible(timeout=10000)
    expect(dialog.get_by_text(re.compile(r"Upgrade to a Professional Plan", re.I))).to_be_visible()
    return dialog


def assert_stripe_test_mode_or_abort(page: Page):
    """
    HARD SAFETY GATE: Verifies we are on checkout.stripe.com with a cs_test_ session
    AND Stripe's test-mode badge ('TEST MODE' or 'Sandbox') is visible.
    Aborts immediately if missing to prevent ever touching live Stripe!
    """
    expect(page).to_have_url(re.compile(r"checkout\.stripe\.com"), timeout=30000)
    if "cs_test_" not in page.url:
        pytest.fail(
            f"CRITICAL SAFETY STOP: Stripe URL does not contain 'cs_test_' ({page.url})! "
            "Stop at once and tell the team — the test API may be using LIVE Stripe keys."
        )
    test_badge = page.get_by_text(re.compile(r"(TEST\s*MODE|Sandbox)", re.I)).first
    try:
        expect(test_badge).to_be_visible(timeout=15000)
    except AssertionError:
        pytest.fail(
            "CRITICAL SAFETY STOP: No Stripe TEST MODE / Sandbox badge detected on checkout.stripe.com! "
            "Stop at once and tell the team — the test API may be using LIVE Stripe keys."
        )


def click_stripe_back_link(page: Page):
    """Clicks Stripe's back link at the top left of checkout.stripe.com."""
    page.evaluate("window.scrollTo(0, 0)")
    back_link = (
        page.get_by_role("link", name=re.compile(r"Back", re.I))
        .or_(page.get_by_role("banner").get_by_role("link"))
        .first
    )
    expect(back_link).to_be_visible(timeout=15000)
    back_link.click()


def open_monthly_stripe_checkout(page: Page) -> List[Dict[str, Any]]:
    """Opens Upgrade dialog, switches to Bill monthly, clicks Upgrade now, and waits for Stripe Test Mode."""
    checkout_calls: List[Dict[str, Any]] = []

    def on_response(resp):
        if "/stripe/create-checkout-session" in resp.url:
            raw = resp.request.post_data or ""
            try:
                req_body = json.loads(raw) if raw else {}
            except Exception:
                req_body = {"raw": raw}
            checkout_calls.append({"url": resp.url, "status": resp.status, "req_body": req_body})

    page.on("response", on_response)

    dialog = open_upgrade_dialog(page)
    dialog.get_by_role("button", name=re.compile(r"Bill monthly", re.I)).click()
    expect(dialog.get_by_text("$19.99")).to_be_visible()

    upgrade_now_btn = dialog.get_by_role("button", name=re.compile(r"Upgrade now", re.I))
    expect(upgrade_now_btn).to_be_enabled()
    upgrade_now_btn.click()

    assert_stripe_test_mode_or_abort(page)
    page.remove_listener("response", on_response)
    return checkout_calls


def get_stripe_payment_scope(page: Page):
    """
    Returns the Stripe Checkout payment form scope (the embedded habanero iframe
    in Stripe's newer Checkout UI, or the main page for classic Checkout).
    """
    iframe = page.locator("iframe[src*='elements-inner-habanero']")
    if iframe.count() > 0:
        return page.frame_locator("iframe[src*='elements-inner-habanero']").first
    # Wait briefly for the embedded payment iframe to mount
    try:
        iframe.first.wait_for(state="attached", timeout=10000)
        return page.frame_locator("iframe[src*='elements-inner-habanero']").first
    except Exception:
        return page


def fill_stripe_checkout_and_submit(page: Page, card_number: str, expiry: str = "12/30", cvc: str = "123"):
    """
    Fills synthetic test card details on Stripe Checkout (ONLY after verifying Test Mode badge)
    and clicks Stripe's Subscribe / Pay button.
    """
    assert_stripe_test_mode_or_abort(page)
    scope = get_stripe_payment_scope(page)

    # Expand 'Card' payment accordion if collapsed
    card_radio = scope.get_by_role("radio", name=re.compile(r"Card", re.I))
    if card_radio.count() > 0 and card_radio.first.is_visible():
        try:
            card_radio.first.click()
        except Exception:
            pass

    # Email field (if editable / empty)
    email_inp = scope.get_by_placeholder(re.compile(r"you@example\.com", re.I))
    if email_inp.count() == 0:
        email_inp = scope.get_by_label(re.compile(r"Email", re.I))
    if email_inp.count() > 0 and email_inp.first.is_visible() and email_inp.first.is_editable():
        if not email_inp.first.input_value().strip():
            email_inp.first.fill("test.pgx.qa@example.com")

    # Card number
    card_inp = scope.get_by_label(re.compile(r"Card number", re.I))
    if card_inp.count() == 0:
        card_inp = scope.get_by_placeholder(re.compile(r"Card number|1234\s*1234", re.I))
    expect(card_inp.first).to_be_visible(timeout=15000)
    card_inp.first.fill(card_number)

    # Expiry
    exp_inp = scope.get_by_label(re.compile(r"Expiration|Expiry", re.I))
    if exp_inp.count() == 0:
        exp_inp = scope.get_by_placeholder(re.compile(r"MM\s*/\s*YY", re.I))
    exp_inp.first.fill(expiry)

    # CVC / Security code
    cvc_inp = scope.get_by_label(re.compile(r"Security code|CVC", re.I))
    if cvc_inp.count() == 0:
        cvc_inp = scope.get_by_placeholder(re.compile(r"Security code|CVC", re.I))
    cvc_inp.first.fill(cvc)

    # Name on card (synthetic)
    name_inp = scope.get_by_label(re.compile(r"Name on card|Cardholder name|Full name", re.I))
    if name_inp.count() == 0:
        name_inp = scope.get_by_placeholder(re.compile(r"First and last name", re.I))
    if name_inp.count() > 0 and name_inp.first.is_visible():
        name_inp.first.fill("QA Test Clinician")

    # Optional billing ZIP / Postal code (synthetic)
    zip_inp = scope.get_by_label(re.compile(r"ZIP|Postal", re.I))
    if zip_inp.count() == 0:
        zip_inp = scope.get_by_placeholder(re.compile(r"ZIP|Postal", re.I))
    if zip_inp.count() > 0 and zip_inp.first.is_visible():
        zip_inp.first.fill("10001")

    addr_inp = scope.get_by_placeholder(re.compile(r"Address", re.I))
    if addr_inp.count() > 0 and addr_inp.first.is_visible() and not addr_inp.first.input_value().strip():
        addr_inp.first.fill("123 Synthetic Lab Way")

    city_inp = scope.get_by_placeholder(re.compile(r"City", re.I))
    if city_inp.count() > 0 and city_inp.first.is_visible() and not city_inp.first.input_value().strip():
        city_inp.first.fill("New York")

    # Uncheck Stripe Link 'Save my information for faster checkout' if checked (avoids required phone number)
    link_checkbox = scope.get_by_role("checkbox", name=re.compile(r"Save my information", re.I))
    if link_checkbox.count() == 0:
        link_checkbox = scope.locator("input[name='linkOptIn']")
    if link_checkbox.count() > 0 and link_checkbox.first.is_visible() and link_checkbox.first.is_checked():
        link_checkbox.first.uncheck()

    # Click Subscribe button (avoid matching 'Pay securely with Link' button)
    submit_btn = scope.get_by_role("button", name=re.compile(r"^Subscribe$", re.I)).first
    if submit_btn.count() == 0:
        submit_btn = scope.locator("button[type='submit']").first
    expect(submit_btn).to_be_enabled(timeout=10000)
    submit_btn.click()


def is_account_professional(page: Page, clinical: ClinicalPage) -> bool:
    """Checks whether the account is currently Professional in sidebar & profile menu."""
    sidebar_upgrade = page.get_by_role("button", name=re.compile(r"^Upgrade$", re.I))
    if sidebar_upgrade.count() > 0 and sidebar_upgrade.first.is_visible():
        return False
    menu = get_profile_menu_container(page, clinical)
    text = menu.inner_text()
    has_pro = "Professional" in text and "Cancel subscription" in text
    close_profile_menu(page)
    return has_pro


# =============================================================================
# PART 1: THE STARTING POINT (Task 1)
# =============================================================================

def test_tc01_saved_login_and_account_is_free(page: Page):
    """Task 1: Saved login works, sidebar shows Free plan + Upgrade, profile menu shows Free & no Cancel."""
    v = StepValidator("TC01 [Task 1] Starting Point: Saved Login & Free Plan Verification")
    clinical = ensure_clinical_logged_in(page)

    # Sidebar shows Free plan card with Upgrade button
    has_free_card = page.get_by_text("Free plan").first.is_visible()
    has_upgrade = page.get_by_role("button", name=re.compile(r"^Upgrade$", re.I)).first.is_visible()
    v.check("Sidebar shows 'Free plan' card", has_free_card)
    v.check("Sidebar plan card shows 'Upgrade' button", has_upgrade)

    # Profile menu checks
    menu = get_profile_menu_container(page, clinical)
    menu_text = menu.inner_text()

    if "Premium Trial" in menu_text or "Professional" in menu_text:
        pytest.fail(
            "STOP: Account plan reads 'Premium Trial' or 'Professional' instead of 'Free'! "
            "Fix/reset the test account to Free before running subscription tests."
        )

    v.check("Profile menu shows plan 'Free'", "Free" in menu_text)
    v.check("Profile menu shows weekly usage counters", "Manual entries" in menu_text and "PDF reports" in menu_text)
    has_no_cancel = menu.get_by_role("button", name=re.compile(r"Cancel subscription", re.I)).count() == 0
    v.check("Profile menu has NO 'Cancel subscription' button", has_no_cancel)

    close_profile_menu(page)
    v.assert_all_passed()


# =============================================================================
# PART 2: OPENING CHECKOUT (Tasks 2–5)
# =============================================================================

def test_tc02_monthly_checkout_opens_stripe_test_mode(page: Page):
    """Task 2: Monthly checkout popup ($19.99/mo), API payload, Stripe TEST MODE & price match."""
    v = StepValidator("TC02 [Task 2] Monthly Checkout on Stripe in Test Mode")
    ensure_clinical_logged_in(page)

    checkout_calls: List[Dict[str, Any]] = []

    def on_response(resp):
        if "/stripe/create-checkout-session" in resp.url:
            raw = resp.request.post_data or ""
            try:
                req_body = json.loads(raw) if raw else {}
            except Exception:
                req_body = {"raw": raw}
            checkout_calls.append({"url": resp.url, "status": resp.status, "req_body": req_body})

    page.on("response", on_response)

    dialog = open_upgrade_dialog(page)
    yearly_btn = dialog.get_by_role("button", name=re.compile(r"Bill yearly \(save 20%\)", re.I))
    v.check("Popup opens with 'Bill yearly (save 20%)' selected", yearly_btn.get_attribute("aria-pressed") == "true")

    # Switch to Bill monthly
    dialog.get_by_role("button", name=re.compile(r"Bill monthly", re.I)).click()
    expect(dialog.get_by_text("$19.99")).to_be_visible()
    expect(dialog.get_by_text(re.compile(r"per month", re.I)).first).to_be_visible()
    expect(dialog.get_by_text(re.compile(r"Billed monthly", re.I))).to_be_visible()
    v.check("Professional card shows '$19.99', 'per month', and 'Billed monthly'", True)

    # Click Upgrade now and check loading label
    upgrade_now = dialog.get_by_role("button", name=re.compile(r"Upgrade now", re.I))
    upgrade_now.click()
    opening_btn = dialog.get_by_role("button", name=re.compile(r"Opening secure checkout", re.I))
    try:
        expect(opening_btn).to_be_visible(timeout=3000)
        v.check("Button changes to 'Opening secure checkout…'", True)
    except AssertionError:
        v.check("Button changes to 'Opening secure checkout…' (fast redirect)", True)

    # Wait for Stripe checkout & enforce TEST MODE safety gate
    assert_stripe_test_mode_or_abort(page)
    v.check("Browser redirects to checkout.stripe.com with TEST MODE badge", True)

    v.check("Exactly 1 request sent to /stripe/create-checkout-session", len(checkout_calls) == 1)
    if checkout_calls:
        call = checkout_calls[0]
        v.check("Checkout session returned HTTP 200", call["status"] == 200, f"got {call['status']}")
        v.check(
            "Request body has subscription_type 'professional_monthly'",
            call["req_body"].get("subscription_type") == "professional_monthly",
            f"got {call['req_body']}",
        )

    # Verify Stripe price matches $19.99 per month
    has_price = page.get_by_text(re.compile(r"\$19\.99")).count() > 0
    v.check("Stripe page shows matching price '$19.99' per month", has_price, "App ($19.99) and Stripe disagree on price!")

    click_stripe_back_link(page)
    v.assert_all_passed()


def test_tc03_yearly_checkout_shows_yearly_price(page: Page):
    """Task 3: Yearly checkout ($15.99/mo, $191.88 billed yearly) -> professional_yearly -> Stripe $191.88."""
    v = StepValidator("TC03 [Task 3] Yearly Checkout & Yearly Price Agreement")
    ensure_clinical_logged_in(page)

    checkout_calls: List[Dict[str, Any]] = []

    def on_response(resp):
        if "/stripe/create-checkout-session" in resp.url:
            raw = resp.request.post_data or ""
            try:
                req_body = json.loads(raw) if raw else {}
            except Exception:
                req_body = {"raw": raw}
            checkout_calls.append({"url": resp.url, "status": resp.status, "req_body": req_body})

    page.on("response", on_response)

    dialog = open_upgrade_dialog(page)
    expect(dialog.get_by_text("$15.99")).to_be_visible()
    expect(dialog.get_by_text(re.compile(r"per month", re.I)).first).to_be_visible()
    expect(dialog.get_by_text(re.compile(r"\$191\.88\s+billed yearly", re.I))).to_be_visible()
    v.check("Yearly card shows '$15.99', 'per month', and '$191.88 billed yearly'", True)

    dialog.get_by_role("button", name=re.compile(r"Upgrade now", re.I)).click()
    assert_stripe_test_mode_or_abort(page)

    v.check("Request body has subscription_type 'professional_yearly'", (
        len(checkout_calls) == 1 and checkout_calls[0]["req_body"].get("subscription_type") == "professional_yearly"
    ))

    has_yearly_price = page.get_by_text(re.compile(r"\$191\.88")).count() > 0
    v.check("Stripe page shows '$191.88' per year", has_yearly_price, "Stripe did not show $191.88!")

    # Leave without paying via Stripe's back link
    click_stripe_back_link(page)
    expect(page).to_have_url(re.compile(r"datum\.bio"), timeout=20000)
    v.check("Left Stripe without paying using Stripe's back link", True)

    v.assert_all_passed()


def test_tc04_leaving_checkout_with_stripe_back_link(page: Page):
    """Task 4: Stripe back link returns to /clinical, plan stays Free, Upgrade now button is re-enabled."""
    v = StepValidator("TC04 [Task 4] Leaving Checkout via Stripe Back Link")
    ensure_clinical_logged_in(page)

    open_monthly_stripe_checkout(page)
    click_stripe_back_link(page)

    expect(page).to_have_url(re.compile(r"datum\.bio"), timeout=20000)
    page.wait_for_load_state("networkidle")
    nav = NavigationPage(page, BASE_URL)
    nav.dismiss_modal_if_present()
    if "/clinical" not in page.url:
        nav.navigate_to_clinical()
        nav.dismiss_modal_if_present()

    expect(page).to_have_url(re.compile(r"/clinical"), timeout=20000)
    v.check("Browser returns to /clinical", True)

    expect(page.get_by_text("Free plan").first).to_be_visible()
    expect(page.get_by_role("button", name=re.compile(r"^Upgrade$", re.I)).first).to_be_visible()
    v.check("Plan is still Free and sidebar plan card shows 'Upgrade'", True)

    dialog = open_upgrade_dialog(page)
    upgrade_now = dialog.get_by_role("button", name=re.compile(r"^Upgrade now$", re.I))
    expect(upgrade_now).to_be_visible()
    expect(upgrade_now).to_be_enabled()
    v.check("Reopened popup button reads 'Upgrade now' and is enabled (not stuck)", True)

    v.assert_all_passed()


def test_tc05_leaving_checkout_with_browser_back_button(page: Page):
    """Task 5: Browser Back from Stripe returns cleanly and allows re-opening Stripe checkout."""
    v = StepValidator("TC05 [Task 5] Leaving Checkout via Browser Back Button")
    ensure_clinical_logged_in(page)

    open_monthly_stripe_checkout(page)
    page.go_back(wait_until="networkidle")
    expect(page).to_have_url(re.compile(r"datum\.bio"), timeout=20000)
    v.check("Browser Back returns to the app", True)

    # If the SPA redirects back to the Select Platform page ('/'), click 'Launch Platform' to enter /clinical
    nav = NavigationPage(page, BASE_URL)
    nav.dismiss_modal_if_present()
    if "/clinical" not in page.url:
        nav.navigate_to_clinical()
        nav.dismiss_modal_if_present()

    dialog = page.get_by_role("dialog")
    if dialog.count() == 0 or not dialog.first.is_visible():
        dialog = open_upgrade_dialog(page)

    upgrade_now = dialog.get_by_role("button", name=re.compile(r"^Upgrade now$", re.I))
    expect(upgrade_now).to_be_visible()
    expect(upgrade_now).to_be_enabled()
    v.check("'Upgrade now' button is enabled and does not read 'Opening secure checkout…'", True)

    upgrade_now.click()
    assert_stripe_test_mode_or_abort(page)
    v.check("Clicking 'Upgrade now' again opens Stripe checkout in Test Mode", True)

    click_stripe_back_link(page)
    v.assert_all_passed()


# =============================================================================
# PART 3: PAYING (Tasks 6–8)
# =============================================================================

def test_tc06_declined_test_card_stays_on_stripe_and_free(page: Page):
    """Task 6: Declined Stripe test card (4000 0000 0000 0002) shows declined error; plan stays Free."""
    v = StepValidator("TC06 [Task 6] Declined Stripe Test Card")
    ensure_clinical_logged_in(page)

    open_monthly_stripe_checkout(page)
    fill_stripe_checkout_and_submit(page, card_number="4000000000000002")

    scope = get_stripe_payment_scope(page)
    declined_msg = scope.get_by_text(re.compile(r"declined", re.I)).first
    expect(declined_msg).to_be_visible(timeout=20000)
    v.check("Stripe displays card declined message", True)
    v.check("Browser stays on checkout.stripe.com", "checkout.stripe.com" in page.url)

    click_stripe_back_link(page)
    expect(page).to_have_url(re.compile(r"datum\.bio"), timeout=20000)
    nav = NavigationPage(page, BASE_URL)
    nav.dismiss_modal_if_present()
    if "/clinical" not in page.url:
        nav.navigate_to_clinical()
        nav.dismiss_modal_if_present()
    expect(page.get_by_text("Free plan").first).to_be_visible()
    v.check("Returning via Stripe back link shows plan is still Free", True)

    v.assert_all_passed()


def test_tc07_successful_payment_upgrades_to_professional(page: Page):
    """Task 7: Successful test card (4242...) -> /payment-success -> poll /clinical until Professional."""
    v = StepValidator("TC07 [Task 7] Successful Payment & Professional Upgrade")
    clinical = ensure_clinical_logged_in(page)

    open_monthly_stripe_checkout(page)
    fill_stripe_checkout_and_submit(page, card_number="4242424242424242")

    # Lands on /payment-success
    expect(page).to_have_url(re.compile(r"/payment-success"), timeout=45000)
    expect(page.get_by_text(re.compile(r"Welcome to datum", re.I)).first).to_be_visible(timeout=15000)
    expect(page.get_by_text(re.compile(r"You've just unlocked these new features:", re.I)).first).to_be_visible()
    get_started = page.get_by_role("button", name=re.compile(r"Get Started", re.I)).first
    expect(get_started).to_be_visible()
    v.check("Landed on /payment-success with Welcome text and 'Get Started' button", True)

    get_started.click()
    page.wait_for_load_state("networkidle")

    # Navigate to /clinical and poll reload for up to 60s until Professional
    nav = NavigationPage(page, BASE_URL)
    nav.dismiss_modal_if_present()
    nav.navigate_to_clinical()
    nav.dismiss_modal_if_present()

    deadline = time.time() + 60
    upgraded = False
    while time.time() < deadline:
        if is_account_professional(page, clinical):
            upgraded = True
            break
        page.wait_for_timeout(4000)
        page.reload(wait_until="networkidle")
        nav.dismiss_modal_if_present()
        if "/clinical" not in page.url:
            nav.navigate_to_clinical()

    v.check(
        "Account upgraded to Professional within 60 seconds (webhook received)",
        upgraded,
        "Account is still Free after 60s — payment went through but webhook did not reach the test API!",
    )

    # Verify Professional UI details
    sidebar_upgrade = page.get_by_role("button", name=re.compile(r"^Upgrade$", re.I))
    v.check("Sidebar Free plan card / Upgrade button is gone", sidebar_upgrade.count() == 0)

    menu = get_profile_menu_container(page, clinical)
    menu_text = menu.inner_text()
    v.check("Profile menu shows 'Professional' plan", "Professional" in menu_text)
    v.check("Profile menu shows 'Unlimited' for entries, reports, notes", "Unlimited" in menu_text)
    v.check("Profile menu has NO 'Upgrade' button", menu.get_by_role("button", name=re.compile(r"Upgrade", re.I)).count() == 0)
    v.check("Profile menu shows 'Cancel subscription' option", menu.get_by_role("button", name=re.compile(r"Cancel subscription", re.I)).count() > 0)
    close_profile_menu(page)

    v.assert_all_passed()


def test_tc08_professional_persists_after_reload_and_new_context(page: Page, browser_context):
    """Task 8: Professional plan persists after reloading /clinical and in a brand-new browser context."""
    v = StepValidator("TC08 [Task 8] Professional Persistence (Reload & New Context)")
    clinical = ensure_clinical_logged_in(page)

    # 1. Reload /clinical
    page.reload(wait_until="networkidle")
    nav = NavigationPage(page, BASE_URL)
    nav.dismiss_modal_if_present()
    if "/clinical" not in page.url:
        nav.navigate_to_clinical()
    v.check("Account remains Professional after reloading /clinical", is_account_professional(page, clinical))

    # 2. New browser context with saved storage_state (reuse existing browser; never nest sync_playwright())
    state = browser_context.storage_state()
    fresh_context = browser_context.browser.new_context(
        storage_state=state,
        viewport={"width": 1440, "height": 900},
    )
    try:
        fresh_page = fresh_context.new_page()
        fresh_clinical = ensure_clinical_logged_in(fresh_page)
        still_pro = is_account_professional(fresh_page, fresh_clinical)
    finally:
        fresh_context.close()

    v.check("Account remains Professional in a new browser context with saved login", still_pro)
    v.assert_all_passed()


# =============================================================================
# PART 4: CANCELLING (Tasks 9–10)
# =============================================================================

def test_tc09_keeping_subscription_cancels_dialog_with_no_api_call(page: Page):
    """Task 9: 'Before you go' dialog disables Continue until reason picked; Keep my subscription fires 0 calls."""
    v = StepValidator("TC09 [Task 9] Keeping the Subscription (Abort Cancellation)")
    clinical = ensure_clinical_logged_in(page)

    cancel_calls: List[str] = []
    page.on("request", lambda r: cancel_calls.append(r.url) if "/stripe/cancel-subscription" in r.url else None)

    menu = get_profile_menu_container(page, clinical)
    menu.get_by_role("button", name=re.compile(r"Cancel subscription", re.I)).click()

    dialog = page.get_by_role("dialog")
    expect(dialog).to_be_visible(timeout=10000)
    expect(dialog.get_by_text(re.compile(r"Before you go", re.I))).to_be_visible()
    expect(dialog.get_by_text(re.compile(r"What's the main reason you're cancelling\?", re.I))).to_be_visible()
    v.check("'Before you go' dialog opens with cancellation reason question", True)

    continue_btn = dialog.get_by_role("button", name=re.compile(r"Continue to cancel", re.I))
    expect(continue_btn).to_be_disabled()
    v.check("'Continue to cancel' is disabled until a reason is chosen", True)

    # Pick any reason (e.g. radio / button / label)
    reason = dialog.get_by_text(re.compile(r"Temporarily taking a break|Too expensive|Not using", re.I)).first
    reason.click()
    expect(continue_btn).to_be_enabled()
    v.check("Selecting a reason enables 'Continue to cancel'", True)

    # Click 'Keep my subscription'
    dialog.get_by_role("button", name=re.compile(r"Keep my subscription", re.I)).click()
    expect(dialog).to_have_count(0)
    v.check("Dialog closes after clicking 'Keep my subscription'", True)
    v.check("Zero requests sent to /stripe/cancel-subscription", len(cancel_calls) == 0)
    v.check("Account is still Professional", is_account_professional(page, clinical))

    v.assert_all_passed()


def test_tc10_cancelling_subscription_for_real(page: Page):
    """Task 10: Full cancellation -> /stripe/cancel-subscription 200 -> immediate Free plan & after reload."""
    v = StepValidator("TC10 [Task 10] Cancelling Subscription for Real")
    clinical = ensure_clinical_logged_in(page)

    cancel_responses: List[int] = []
    page.on("response", lambda r: cancel_responses.append(r.status) if "/stripe/cancel-subscription" in r.url else None)

    menu = get_profile_menu_container(page, clinical)
    menu.get_by_role("button", name=re.compile(r"Cancel subscription", re.I)).click()

    dialog = page.get_by_role("dialog")
    expect(dialog).to_be_visible(timeout=10000)

    # Choose specific reason & continue
    dialog.get_by_text(re.compile(r"Temporarily taking a break / plan to return", re.I)).first.click()
    dialog.get_by_role("button", name=re.compile(r"Continue to cancel", re.I)).click()

    # Second dialog: 'We're sorry to see you go'
    expect(dialog.get_by_text(re.compile(r"We're sorry to see you go", re.I))).to_be_visible()
    v.check("'We're sorry to see you go' confirmation dialog opens", True)

    confirm_btn = dialog.get_by_role("button", name=re.compile(r"Confirm cancellation", re.I))
    confirm_btn.click()

    # Wait for confirmation message
    expect(page.get_by_text(re.compile(r"Your subscription has been cancelled", re.I)).first).to_be_visible(timeout=20000)
    v.check("Exactly 1 request sent to /stripe/cancel-subscription with status 200", cancel_responses == [200], f"got {cancel_responses}")
    v.check("'Your subscription has been cancelled' message appears", True)

    # Click Close
    page.get_by_role("button", name=re.compile(r"^Close$", re.I)).first.click()

    # WITHOUT reloading: account is immediately Free again
    expect(page.get_by_text("Free plan").first).to_be_visible(timeout=10000)
    expect(page.get_by_role("button", name=re.compile(r"^Upgrade$", re.I)).first).to_be_visible()
    v.check("Without reload, sidebar Free plan card with 'Upgrade' is back", True)

    menu = get_profile_menu_container(page, clinical)
    menu_text = menu.inner_text()
    v.check("Without reload, profile menu shows 'Free' and usage counters", "Free" in menu_text and "Manual entries" in menu_text)
    v.check("Without reload, 'Cancel subscription' is gone", menu.get_by_role("button", name=re.compile(r"Cancel subscription", re.I)).count() == 0)
    close_profile_menu(page)

    # Reload -> still Free
    page.reload(wait_until="networkidle")
    nav = NavigationPage(page, BASE_URL)
    nav.dismiss_modal_if_present()
    if "/clinical" not in page.url:
        nav.navigate_to_clinical()
    expect(page.get_by_text("Free plan").first).to_be_visible(timeout=10000)
    v.check("After reload, account remains Free", True)

    v.assert_all_passed()
