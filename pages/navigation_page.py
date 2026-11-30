import re
from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError
from config import BASE_URL, DEFAULT_TIMEOUT


def register_got_it_modal_handler(page: Page):
    """
    Registers a Playwright locator handler for the 'Got it, thanks!' modal.
    Whenever this popup appears (immediately after login or a few seconds later)
    and blocks any action, Playwright automatically clicks 'Got it, thanks!'
    and resumes the blocked action seamlessly.
    Rule 4: Uses get_by_role(), never CSS classes.
    """
    if getattr(page, "_got_it_handler_registered", False):
        return

    got_it_btn = page.get_by_role("button", name=re.compile(r"Got it,\s*thanks!?", re.I))

    def _handle_got_it(locator):
        try:
            locator.first.click(force=True)
        except Exception:
            pass

    try:
        page.add_locator_handler(got_it_btn, _handle_got_it)
        setattr(page, "_got_it_handler_registered", True)
    except Exception:
        pass


class NavigationPage:
    """
    Page Object for 'Pages and Navigation' tasks.
    Follows Rule 4: Buttons/links are located using get_by_role() or get_by_text(), NEVER CSS classes.
    """

    def __init__(self, page: Page, base_url: str = BASE_URL):
        self.page = page
        self.base_url = base_url.rstrip("/")
        register_got_it_modal_handler(page)

    def dismiss_modal_if_present(self, wait_ms: int = 1500):
        """Dismisses the 'Got it, thanks!' Quick Mode Switch modal if it appears (even with a short delay)."""
        try:
            got_it_btn = self.page.get_by_role("button", name=re.compile(r"Got it,\s*thanks!?", re.I))
            if got_it_btn.count() == 0:
                got_it_btn = self.page.get_by_text(re.compile(r"Got it,\s*thanks!?", re.I))
            try:
                got_it_btn.first.wait_for(state="visible", timeout=wait_ms)
                got_it_btn.first.click(force=True)
                got_it_btn.first.wait_for(state="hidden", timeout=3000)
                return
            except PlaywrightTimeoutError:
                pass

            # Check for close 'X' button on modal if Got It button isn't found
            close_btn = self.page.get_by_role("button", name=re.compile(r"close", re.I))
            if close_btn.count() > 0 and close_btn.first.is_visible():
                close_btn.first.click(force=True)
                self.page.wait_for_timeout(400)
        except Exception:
            pass

    # ----------------------------------------------------
    # Task 1 & 2: Landing Page Locators & Actions
    # ----------------------------------------------------

    def get_launch_platform_btn(self):
        """Locates 'Launch Platform' button (Rule 4: get_by_role / get_by_text)."""
        btn = self.page.get_by_role("button", name=re.compile(r"Launch Platform", re.I))
        if btn.count() == 0:
            btn = self.page.get_by_text(re.compile(r"Launch Platform", re.I))
        return btn

    def get_start_learning_btn(self):
        """Locates 'Start Learning' button (Rule 4: get_by_role / get_by_text)."""
        btn = self.page.get_by_role("button", name=re.compile(r"Start Learning", re.I))
        if btn.count() == 0:
            btn = self.page.get_by_text(re.compile(r"Start Learning", re.I))
        return btn

    def navigate_to_education(self):
        """
        Navigates to /education cleanly.
        Direct URL navigation via page.goto('/education') triggers a server/SPA redirect back to '/',
        refreshing the page. Therefore, if not already on /education, we navigate via 'Start Learning'.
        """
        if self.page.url.rstrip("/").endswith("/education"):
            return

        # Ensure we are on the landing page first
        if not self.page.url.rstrip("/") == self.base_url.rstrip("/"):
            self.page.goto(self.base_url, wait_until="networkidle", timeout=DEFAULT_TIMEOUT)

        self.dismiss_modal_if_present()

        start_btn = self.get_start_learning_btn()
        start_btn.first.wait_for(state="visible", timeout=DEFAULT_TIMEOUT)
        start_btn.first.click()
        self.page.wait_for_load_state("networkidle", timeout=DEFAULT_TIMEOUT)
        self.dismiss_modal_if_present()

    def navigate_to_clinical(self):
        """
        Navigates to /clinical cleanly.
        Direct URL navigation via page.goto('/clinical') redirects back to '/'.
        Therefore, if not already on /clinical, we navigate via 'Launch Platform'.
        """
        if self.page.url.rstrip("/").endswith("/clinical"):
            return

        if not self.page.url.rstrip("/") == self.base_url.rstrip("/"):
            self.page.goto(self.base_url, wait_until="networkidle", timeout=DEFAULT_TIMEOUT)

        self.dismiss_modal_if_present()

        launch_btn = self.get_launch_platform_btn()
        launch_btn.first.wait_for(state="visible", timeout=DEFAULT_TIMEOUT)
        launch_btn.first.click()
        self.page.wait_for_load_state("networkidle", timeout=DEFAULT_TIMEOUT)
        self.dismiss_modal_if_present()

    def navigate_to_terms_of_use(self):
        """
        Navigates to /terms-of-use via the 'Terms of Use' link on /clinical,
        since direct URL navigation redirects back to '/'.
        """
        if self.page.url.rstrip("/").endswith("/terms-of-use"):
            return

        self.navigate_to_clinical()
        terms_link = self.page.get_by_role("link", name=re.compile(r"Terms of Use", re.I))
        if terms_link.count() == 0:
            terms_link = self.page.get_by_text(re.compile(r"Terms of Use", re.I))
        terms_link.first.wait_for(state="visible", timeout=DEFAULT_TIMEOUT)
        terms_link.first.click()
        self.page.wait_for_load_state("networkidle", timeout=DEFAULT_TIMEOUT)
        self.page.wait_for_timeout(500)

    def click_education_tab(self):
        """Clicks the 'Education' tab in responsive/phone view (Rule 4)."""
        tab = self.page.get_by_role("tab", name=re.compile(r"^Education", re.I))
        if tab.count() == 0:
            tab = self.page.get_by_role("button", name=re.compile(r"^Education", re.I))
        if tab.count() == 0:
            tab = self.page.get_by_text(re.compile(r"^Education", re.I))
        tab.first.wait_for(state="visible", timeout=DEFAULT_TIMEOUT)
        tab.first.click()
        self.page.wait_for_timeout(400)

    def click_clinical_tab(self):
        """Clicks the 'Clinical' tab in responsive/phone view (Rule 4)."""
        tab = self.page.get_by_role("tab", name=re.compile(r"^Clinical", re.I))
        if tab.count() == 0:
            tab = self.page.get_by_role("button", name=re.compile(r"^Clinical", re.I))
        if tab.count() == 0:
            tab = self.page.get_by_text(re.compile(r"^Clinical", re.I))
        tab.first.wait_for(state="visible", timeout=DEFAULT_TIMEOUT)
        tab.first.click()
        self.page.wait_for_timeout(400)

    # ----------------------------------------------------
    # Task 3: Education Cards Locators & Actions
    # ----------------------------------------------------

    def click_take_quiz(self):
        """Clicks 'Take Quiz' button on /education (Rule 4)."""
        btn = self.page.get_by_role("button", name=re.compile(r"Take Quiz", re.I))
        if btn.count() == 0:
            btn = self.page.get_by_text(re.compile(r"Take Quiz", re.I))
        btn.first.wait_for(state="visible", timeout=DEFAULT_TIMEOUT)
        btn.first.click()
        self.page.wait_for_load_state("networkidle", timeout=DEFAULT_TIMEOUT)

    def click_education_card(self, card_name: str):
        """Clicks an educational card by name (e.g. Drug Monograph, Lectures, Patient Case Simulation)."""
        card = self.page.get_by_role("button", name=re.compile(rf"{re.escape(card_name)}", re.I))
        if card.count() == 0:
            card = self.page.get_by_text(re.compile(rf"{re.escape(card_name)}", re.I))
        card.first.wait_for(state="visible", timeout=DEFAULT_TIMEOUT)
        card.first.click()
        self.page.wait_for_timeout(500)

    # ----------------------------------------------------
    # Task 4: Floating Mode Switch Locators & Actions
    # ----------------------------------------------------

    def get_floating_mode_switch_btn(self):
        """
        Locates the floating mode switch button via its accessible name (aria-label).
        Rule 4: Uses get_by_role() / get_by_text(), never CSS classes.
        """
        btn = self.page.get_by_role("button", name=re.compile(r"Switch to (education|clinical) mode", re.I))
        if btn.count() == 0:
            btn = self.page.get_by_text(re.compile(r"Switch to (education|clinical) mode", re.I))
        return btn

    def click_switch_to_education_mode(self):
        """Clicks 'Switch to education mode' floating button (Rule 4)."""
        btn = self.page.get_by_role("button", name=re.compile(r"Switch to education mode", re.I))
        if btn.count() == 0:
            btn = self.page.get_by_text(re.compile(r"Switch to education mode", re.I))
        btn.first.wait_for(state="visible", timeout=DEFAULT_TIMEOUT)
        btn.first.click()
        self.page.wait_for_load_state("networkidle", timeout=DEFAULT_TIMEOUT)
        self.page.wait_for_timeout(500)

    def click_switch_to_clinical_mode(self):
        """Clicks 'Switch to clinical mode' floating button (Rule 4)."""
        btn = self.page.get_by_role("button", name=re.compile(r"Switch to clinical mode", re.I))
        if btn.count() == 0:
            btn = self.page.get_by_text(re.compile(r"Switch to clinical mode", re.I))
        btn.first.wait_for(state="visible", timeout=DEFAULT_TIMEOUT)
        btn.first.click()
        self.page.wait_for_load_state("networkidle", timeout=DEFAULT_TIMEOUT)
        self.page.wait_for_timeout(500)

    # ----------------------------------------------------
    # Task 5: Learn More Link
    # ----------------------------------------------------

    def click_learn_more(self) -> Page:
        """
        Clicks 'Learn more' in the sidebar on /clinical.
        Handles both current tab navigation and new tab targets.
        """
        link = self.page.get_by_role("link", name=re.compile(r"Learn more", re.I))
        if link.count() == 0:
            link = self.page.get_by_text(re.compile(r"Learn more", re.I))

        link.first.wait_for(state="visible", timeout=DEFAULT_TIMEOUT)
        is_new_tab = link.first.get_attribute("target") == "_blank"

        if is_new_tab:
            with self.page.context.expect_page() as new_page_info:
                link.first.click()
            new_page = new_page_info.value
            new_page.wait_for_load_state("networkidle", timeout=DEFAULT_TIMEOUT)
            return new_page
        else:
            link.first.click()
            self.page.wait_for_load_state("networkidle", timeout=DEFAULT_TIMEOUT)
            return self.page
