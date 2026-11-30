import json
import os
import re
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

import pytest
from playwright.sync_api import Page, Route, expect, sync_playwright

from config import BASE_URL, HEADLESS, TEST_PASSWORD, TEST_USERNAME
from pages.login_page import LoginPage
from pages.navigation_page import NavigationPage

"""
Task 4: Rename, Delete (Move to Trash), and Trash Management Test Suite
=======================================================================
Covers:
  - Part 1 (TC01-TC02): Opening/closing Thread Options menu & unsaved thread guard
  - Part 2 (TC03-TC11): Rename via Enter/Save/Blur, Cancel via Escape/Button,
                        invalid/trimmed titles, 200-char limit, optimistic UI, 500 rollback
  - Part 3 (TC12-TC17): Delete confirmation popup & focus, cancel, Move to Trash (2s delay),
                        Undo restore, deleting active thread, 500 error & retry recovery
  - Part 4 (TC18-TC24): Trash view, 25/1/0 days-left countdown, Restore, Restore 500,
                        Permanent delete (2s delay), Cancel permanent delete, Purge 500
  - Part 5 (TC25-TC32): Exploratory & missing test cases (whitespace-only rename,
                        XSS/special chars, plural Trash badge, Search integration,
                        Undo 500 failure, Permanent delete focus/Escape, >30 days boundary,
                        duplicate thread titles)

Rules enforced:
  - Uses dev test account (aadilshakya) for auth only.
  - 100% synthetic clinical data; zero real patient data.
  - All /pgx_threads/* endpoints mocked via page.route(); zero real server mutations.
  - Interactive elements located via get_by_role() / get_by_text() / get_by_placeholder().
"""

DAY_MS = 24 * 60 * 60 * 1000


class StepValidator:
    """Tracks and prints explicit [PASS] / [FAIL] checkpoints for each test case."""

    def __init__(self, task_name: str):
        self.task_name = task_name
        self.checks: List[Dict[str, Any]] = []
        print(f"\n{'=' * 70}")
        print(f"  {self.task_name}")
        print(f"{'=' * 70}")

    def check(self, description: str, condition: bool, failure_msg: str = ""):
        mark = "[PASS]" if condition else "[FAIL]"
        print(f"  {mark} {description}")
        if not condition and failure_msg:
            print(f"         Reason: {failure_msg}")
        self.checks.append({"description": description, "passed": bool(condition), "error": failure_msg})

    def assert_all_passed(self):
        failed = [c for c in self.checks if not c["passed"]]
        print(f"{'-' * 70}")
        print(f"  Summary: {len(self.checks) - len(failed)}/{len(self.checks)} validations PASSED.")
        print(f"{'=' * 70}\n")
        assert len(failed) == 0, f"{len(failed)} validation(s) FAILED in {self.task_name}: {failed}"


class ThreadMockController:
    """
    Intercepts all /pgx_threads/* API calls on a Playwright Page so tests run
    deterministically against synthetic data with zero real backend mutations.
    """

    def __init__(
        self,
        available_threads: Optional[List[Dict[str, Any]]] = None,
        deleted_threads: Optional[List[Dict[str, Any]]] = None,
    ):
        now_ms = int(time.time() * 1000)
        self.available_threads: List[Dict[str, Any]] = (
            list(available_threads)
            if available_threads is not None
            else [
                {"thread_id": "t_warfarin", "title": "Warfarin case", "date": now_ms - 10_000},
                {"thread_id": "t_statin", "title": "Statin review", "date": now_ms - 20_000},
                {"thread_id": "t_clopidogrel", "title": "Clopidogrel check", "date": now_ms - 30_000},
            ]
        )
        self.deleted_threads: List[Dict[str, Any]] = list(deleted_threads) if deleted_threads is not None else []

        # Per-endpoint mock configuration: {status, body, hold}
        # Note: Use hold=True (deferred fulfillment) instead of time.sleep() inside sync route handlers,
        # because time.sleep() blocks Playwright's sync event loop and prevents checking pending UI states.
        self.rename_config: Dict[str, Any] = {"status": 200, "hold": False, "body": None}
        self.delete_config: Dict[str, Any] = {"status": 200, "hold": False, "body": None}
        self.restore_config: Dict[str, Any] = {"status": 200, "hold": False, "body": None}
        self.purge_config: Dict[str, Any] = {"status": 200, "hold": False, "body": None}

        # Held routes waiting for explicit release_*() calls
        self._held_rename: List[Any] = []
        self._held_delete: List[Any] = []
        self._held_purge: List[Any] = []

        # Recorded outgoing mutation requests
        self.rename_requests: List[Dict[str, Any]] = []
        self.delete_requests: List[Dict[str, Any]] = []
        self.restore_requests: List[Dict[str, Any]] = []
        self.purge_requests: List[Dict[str, Any]] = []

    def release_rename(self):
        while self._held_rename:
            fn = self._held_rename.pop(0)
            fn()

    def release_delete(self):
        while self._held_delete:
            fn = self._held_delete.pop(0)
            fn()

    def release_purge(self):
        while self._held_purge:
            fn = self._held_purge.pop(0)
            fn()

    def _parse_body(self, route: Route) -> Dict[str, Any]:
        raw = route.request.post_data or ""
        try:
            return json.loads(raw) if raw else {}
        except Exception:
            return {"raw": raw}

    def install(self, page: Page):
        def handle_get_threads(route: Route):
            payload = {
                "availableThreads": self.available_threads,
                "deletedThreads": self.deleted_threads,
            }
            route.fulfill(status=200, content_type="application/json", body=json.dumps(payload))

        def handle_get_data(route: Route):
            try:
                resp = route.fetch()
                data = resp.json()
            except Exception:
                data = {
                    "_id": "mock_user_doc",
                    "folderList": [{"folder_id": "fid1", "title": "Folder Sample", "threads": []}],
                    "userInfo": {
                        "isAuthenticated": True,
                        "userId": "mock-user-id",
                        "userProfile": {"email": "testuser@example.com", "firstName": "Test", "lastName": "User"},
                        "userThreads": [],
                    },
                }
            if "userInfo" in data:
                data["userInfo"]["userThreads"] = self.available_threads
            if data.get("folderList"):
                data["folderList"][0]["threads"] = [t["thread_id"] for t in self.available_threads]
            route.fulfill(status=200, content_type="application/json", body=json.dumps(data))

        def handle_get_thread(route: Route):
            url = route.request.url
            matched = next((t for t in self.available_threads if t["thread_id"] in url), None)
            title = matched["title"] if matched else "Warfarin case"
            tid = matched["thread_id"] if matched else "t_warfarin"
            payload = {
                "thread_id": tid,
                "title": title,
                "messages": [
                    {"role": "user", "content": f"Synthetic clinical query for {title} (CYP2C9 *2/*3)."},
                    {"role": "assistant", "content": f"Pharmacogenomic recommendation summary for {title}."},
                ],
                "chatHistory": [
                    {"role": "user", "content": f"Synthetic clinical query for {title} (CYP2C9 *2/*3)."},
                    {"role": "assistant", "content": f"Pharmacogenomic recommendation summary for {title}."},
                ],
            }
            route.fulfill(status=200, content_type="application/json", body=json.dumps(payload))

        def handle_rename(route: Route):
            body = self._parse_body(route)
            self.rename_requests.append({"url": route.request.url, "method": route.request.method, "body": body})

            def _fulfill():
                status = self.rename_config["status"]
                if status == 200:
                    tid = body.get("thread_id") or body.get("threadId") or body.get("id")
                    new_title = body.get("title") or body.get("newTitle") or body.get("new_title")
                    for t in self.available_threads:
                        if t["thread_id"] == tid and new_title is not None:
                            t["title"] = new_title
                    resp_body = self.rename_config["body"] or {"success": True, "thread_id": tid, "title": new_title}
                else:
                    resp_body = self.rename_config["body"] or {"error": "Database is unavailable."}
                route.fulfill(status=status, content_type="application/json", body=json.dumps(resp_body))

            if self.rename_config.get("hold"):
                self._held_rename.append(_fulfill)
            else:
                _fulfill()

        def handle_delete(route: Route):
            body = self._parse_body(route)
            self.delete_requests.append({"url": route.request.url, "method": route.request.method, "body": body})

            def _fulfill():
                status = self.delete_config["status"]
                if status == 200:
                    tid = body.get("thread_id") or body.get("threadId") or body.get("id")
                    moved = [t for t in self.available_threads if t["thread_id"] == tid]
                    self.available_threads = [t for t in self.available_threads if t["thread_id"] != tid]
                    for t in moved:
                        t_copy = dict(t)
                        t_copy["deleted_at"] = int(time.time() * 1000)
                        self.deleted_threads.insert(0, t_copy)
                    resp_body = self.delete_config["body"] or {"success": True, "thread_id": tid}
                else:
                    resp_body = self.delete_config["body"] or {"error": "Database is unavailable."}
                route.fulfill(status=status, content_type="application/json", body=json.dumps(resp_body))

            if self.delete_config.get("hold"):
                self._held_delete.append(_fulfill)
            else:
                _fulfill()

        def handle_restore(route: Route):
            body = self._parse_body(route)
            self.restore_requests.append({"url": route.request.url, "method": route.request.method, "body": body})
            status = self.restore_config["status"]
            if status == 200:
                tid = body.get("thread_id") or body.get("threadId") or body.get("id")
                restored = [t for t in self.deleted_threads if t["thread_id"] == tid]
                self.deleted_threads = [t for t in self.deleted_threads if t["thread_id"] != tid]
                for t in restored:
                    t_copy = {k: v for k, v in t.items() if k != "deleted_at"}
                    self.available_threads.insert(0, t_copy)
                resp_body = self.restore_config["body"] or {"success": True, "thread_id": tid}
            else:
                resp_body = self.restore_config["body"] or {"error": "Database is unavailable."}
            route.fulfill(status=status, content_type="application/json", body=json.dumps(resp_body))

        def handle_purge(route: Route):
            body = self._parse_body(route)
            self.purge_requests.append({"url": route.request.url, "method": route.request.method, "body": body})

            def _fulfill():
                status = self.purge_config["status"]
                if status == 200:
                    tid = body.get("thread_id") or body.get("threadId") or body.get("id")
                    self.deleted_threads = [t for t in self.deleted_threads if t["thread_id"] != tid]
                    resp_body = self.purge_config["body"] or {"success": True, "thread_id": tid}
                else:
                    resp_body = self.purge_config["body"] or {"error": "Database is unavailable."}
                route.fulfill(status=status, content_type="application/json", body=json.dumps(resp_body))

            if self.purge_config.get("hold"):
                self._held_purge.append(_fulfill)
            else:
                _fulfill()

        page.route("**/pgx_threads/get-threads**", handle_get_threads)
        page.route("**/pgx_threads/get-data**", handle_get_data)
        page.route("**/pgx_threads/get-thread/**", handle_get_thread)
        page.route("**/pgx_threads/get-thread", handle_get_thread)
        page.route("**/pgx_threads/rename-thread**", handle_rename)
        page.route("**/pgx_threads/delete-thread**", handle_delete)
        page.route("**/pgx_threads/restore-thread**", handle_restore)
        page.route("**/pgx_threads/purge-thread**", handle_purge)


# --- Fixtures & UI Helpers (Rule 4: get_by_role / get_by_text only) ---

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


def open_mocked_clinical(page: Page, mock: ThreadMockController):
    """Installs route mocks, ensures authentication, and navigates to /clinical."""
    if not TEST_USERNAME or not TEST_PASSWORD:
        pytest.skip("Test credentials not configured in .env.")

    mock.install(page)
    lp = LoginPage(page, BASE_URL)
    lp.navigate()
    if lp.is_login_page_displayed():
        lp.login(TEST_USERNAME, TEST_PASSWORD)

    nav = NavigationPage(page, BASE_URL)
    nav.dismiss_modal_if_present()
    nav.navigate_to_clinical()
    nav.dismiss_modal_if_present()
    # Wait for mocked threads or Trash button to appear
    if mock.available_threads:
        expect(page.get_by_text(mock.available_threads[0]["title"]).first).to_be_visible(timeout=15000)


def open_options_for_thread(page: Page, thread_title: str):
    """Scrolls a thread row into view near the top of the sidebar, hovers it, and clicks 'Thread options'."""
    row_text = page.get_by_text(thread_title, exact=True).first
    expect(row_text).to_be_visible()
    # Scroll the sidebar container to top first, then ensure the row is visible near the top
    row_text.evaluate("""el => {
        let p = el.parentElement;
        while (p) {
            const style = getComputedStyle(p);
            if ((style.overflowY === 'auto' || style.overflowY === 'scroll') && p.scrollHeight > p.clientHeight) {
                p.scrollTop = 0;
                break;
            }
            p = p.parentElement;
        }
        el.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    }""")
    row_text.hover()
    # Walk up to nearest list/row ancestor containing the Thread options button
    row_container = row_text.locator("xpath=ancestor::*[.//button[@aria-label='Thread options']][1]")
    options_btn = row_container.get_by_role("button", name="Thread options").first
    options_btn.click()
    # Ensure the opened menu items are visible (Share appears on all threads)
    share_item = page.get_by_text("Share", exact=True).first
    expect(share_item).to_be_visible()


def click_menu_action(page: Page, action_name: str):
    """Clicks Rename / Share / Delete in the open Thread options menu."""
    item = page.get_by_role("menuitem", name=action_name)
    if item.count() == 0:
        item = page.get_by_role("button", name=action_name)
    if item.count() == 0:
        item = page.get_by_text(action_name, exact=True)
    expect(item.first).to_be_visible()
    item.first.scroll_into_view_if_needed()
    # Click menu item; if main-pane react-select intercepts pointer events, invoke native click directly
    try:
        item.first.click(timeout=3000)
    except Exception:
        item.first.evaluate("el => el.click()")


def get_rename_textbox(page: Page):
    return page.get_by_role("textbox", name="Thread title")


# =============================================================================
# PART 1: THREAD OPTIONS MENU (Tasks 1–2)
# =============================================================================

def test_tc01_open_and_close_thread_options_menu(page: Page):
    """[Positive] Task 1: Hover, open Thread options menu, verify items & date, close via Escape & outside click."""
    v = StepValidator("TC01 [Positive] Task 1: Opening & Closing Thread Options Menu")
    mock = ThreadMockController()
    open_mocked_clinical(page, mock)

    open_options_for_thread(page, "Warfarin case")

    # Verify Rename, Share, Delete and "Thread created on <today>"
    has_rename = page.get_by_text("Rename", exact=True).first.is_visible()
    has_share = page.get_by_text("Share", exact=True).first.is_visible()
    has_delete = page.get_by_text("Delete", exact=True).first.is_visible()
    created_line = page.get_by_text(re.compile(r"Thread created on", re.I))
    has_created = created_line.count() > 0 and created_line.first.is_visible()

    v.check("Menu shows 'Rename'", has_rename)
    v.check("Menu shows 'Share'", has_share)
    v.check("Menu shows 'Delete'", has_delete)
    v.check("Menu shows 'Thread created on <date>'", has_created)

    # Press Escape -> menu closes
    page.keyboard.press("Escape")
    expect(page.get_by_text("Rename", exact=True)).to_have_count(0)
    v.check("Pressing Escape closes the Thread options menu", True)

    # Reopen and click empty area -> menu closes
    open_options_for_thread(page, "Warfarin case")
    expect(page.get_by_text("Rename", exact=True).first).to_be_visible()
    page.get_by_role("main").first.click(position={"x": 20, "y": 20})
    expect(page.get_by_text("Rename", exact=True)).to_have_count(0)
    v.check("Clicking an empty part of the page closes the Thread options menu", True)

    v.assert_all_passed()


def test_tc02_unsaved_new_thread_cannot_rename_or_delete(page: Page):
    """[Negative / Guard] Task 2: Unsaved new thread shows only 'Share'; 'Rename' and 'Delete' are hidden."""
    v = StepValidator("TC02 [Negative] Task 2: Unsaved New Thread Guard")
    mock = ThreadMockController()
    open_mocked_clinical(page, mock)

    page.get_by_text("Navigate to Home").first.click()
    open_options_for_thread(page, "New thread")

    share_visible = page.get_by_text("Share", exact=True).first.is_visible()
    rename_absent = page.get_by_text("Rename", exact=True).count() == 0
    delete_absent = page.get_by_text("Delete", exact=True).count() == 0

    v.check("New unsaved thread menu shows 'Share'", share_visible)
    v.check("New unsaved thread menu hides 'Rename'", rename_absent)
    v.check("New unsaved thread menu hides 'Delete'", delete_absent)

    v.assert_all_passed()


# =============================================================================
# PART 2: RENAME THREAD (Tasks 3–11)
# =============================================================================

def test_tc03_rename_with_enter_key_and_reload(page: Page):
    """[Positive] Task 3: Rename with Enter key, verify 1 API request & payload, verify persistence after reload."""
    v = StepValidator("TC03 [Positive] Task 3: Rename with Enter Key & Reload Persistence")
    mock = ThreadMockController()
    open_mocked_clinical(page, mock)

    open_options_for_thread(page, "Warfarin case")
    click_menu_action(page, "Rename")

    textbox = get_rename_textbox(page)
    expect(textbox).to_be_visible()
    v.check("Textbox 'Thread title' opens pre-filled with 'Warfarin case'", textbox.input_value() == "Warfarin case")

    textbox.fill("Warfarin dosing 68M")
    textbox.press("Enter")

    expect(textbox).to_have_count(0)
    expect(page.get_by_text("Warfarin dosing 68M", exact=True).first).to_be_visible()
    v.check("Textbox closes and row shows 'Warfarin dosing 68M'", True)

    v.check("Exactly 1 request sent to /pgx_threads/rename-thread", len(mock.rename_requests) == 1)
    if mock.rename_requests:
        body_str = json.dumps(mock.rename_requests[0]["body"])
        v.check("Request body contains thread id 't_warfarin'", "t_warfarin" in body_str)
        v.check("Request body contains title 'Warfarin dosing 68M'", "Warfarin dosing 68M" in body_str)

    # Reload with mock now returning updated title
    page.reload(wait_until="networkidle")
    nav = NavigationPage(page, BASE_URL)
    nav.dismiss_modal_if_present()
    if "/clinical" not in page.url:
        nav.navigate_to_clinical()
    expect(page.get_by_text("Warfarin dosing 68M", exact=True).first).to_be_visible()
    v.check("New title persists after page reload", True)

    v.assert_all_passed()


def test_tc04_rename_with_save_button(page: Page):
    """[Positive] Task 4: Rename 'Statin review' via 'Save title' button."""
    v = StepValidator("TC04 [Positive] Task 4: Rename with Save Button")
    mock = ThreadMockController()
    open_mocked_clinical(page, mock)

    open_options_for_thread(page, "Statin review")
    click_menu_action(page, "Rename")

    textbox = get_rename_textbox(page)
    textbox.fill("Statin SLCO1B1 review")
    page.get_by_role("button", name="Save title").click()

    expect(page.get_by_text("Statin SLCO1B1 review", exact=True).first).to_be_visible()
    v.check("Row updates to 'Statin SLCO1B1 review'", True)
    v.check("Exactly 1 rename request sent", len(mock.rename_requests) == 1)

    v.assert_all_passed()


def test_tc05_rename_by_clicking_away(page: Page):
    """[Positive / Edge] Task 5: Clicking outside commits the rename and sends 1 request."""
    v = StepValidator("TC05 [Positive/Edge] Task 5: Rename by Clicking Away (Blur)")
    mock = ThreadMockController()
    open_mocked_clinical(page, mock)

    open_options_for_thread(page, "Statin review")
    click_menu_action(page, "Rename")

    textbox = get_rename_textbox(page)
    textbox.fill("Statin myopathy check")
    page.get_by_role("main").first.click(position={"x": 30, "y": 30})

    expect(page.get_by_text("Statin myopathy check", exact=True).first).to_be_visible()
    v.check("Row updates to 'Statin myopathy check' on blur", True)
    v.check("Exactly 1 rename request sent", len(mock.rename_requests) == 1)

    v.assert_all_passed()


def test_tc06_cancel_rename_with_escape(page: Page):
    """[Negative / Cancel] Task 6: Escape cancels rename with 0 requests."""
    v = StepValidator("TC06 [Negative] Task 6: Cancel Rename with Escape Key")
    mock = ThreadMockController()
    open_mocked_clinical(page, mock)

    open_options_for_thread(page, "Clopidogrel check")
    click_menu_action(page, "Rename")

    textbox = get_rename_textbox(page)
    textbox.fill("Unsaved Clopidogrel edit")
    textbox.press("Escape")

    expect(textbox).to_have_count(0)
    expect(page.get_by_text("Clopidogrel check", exact=True).first).to_be_visible()
    v.check("Row reverts to 'Clopidogrel check'", True)
    v.check("Zero rename requests sent", len(mock.rename_requests) == 0)

    v.assert_all_passed()


def test_tc07_cancel_rename_with_cancel_button(page: Page):
    """[Negative / Cancel] Task 7: 'Cancel rename' button reverts title with 0 requests."""
    v = StepValidator("TC07 [Negative] Task 7: Cancel Rename with Cancel Button")
    mock = ThreadMockController()
    open_mocked_clinical(page, mock)

    open_options_for_thread(page, "Clopidogrel check")
    click_menu_action(page, "Rename")

    textbox = get_rename_textbox(page)
    textbox.fill("Temporary discarded title")
    page.get_by_role("button", name="Cancel rename").click()

    expect(textbox).to_have_count(0)
    expect(page.get_by_text("Clopidogrel check", exact=True).first).to_be_visible()
    v.check("Old title 'Clopidogrel check' is restored", True)
    v.check("Zero rename requests sent", len(mock.rename_requests) == 0)

    v.assert_all_passed()


def test_tc08_titles_that_should_not_be_saved_and_trimming(page: Page):
    """[Negative / Edge] Task 8: Empty title, unchanged title, and trimming surrounding spaces."""
    v = StepValidator("TC08 [Negative/Edge] Task 8: Invalid Titles & Trimming")
    mock = ThreadMockController()
    open_mocked_clinical(page, mock)

    # 1. Empty title -> old title stays, 0 requests
    open_options_for_thread(page, "Statin review")
    click_menu_action(page, "Rename")
    tb = get_rename_textbox(page)
    tb.fill("")
    tb.press("Enter")
    expect(page.get_by_text("Statin review", exact=True).first).to_be_visible()
    v.check("Clearing box + Enter keeps 'Statin review' with 0 requests", len(mock.rename_requests) == 0)

    # 2. Unchanged title -> 0 requests
    open_options_for_thread(page, "Statin review")
    click_menu_action(page, "Rename")
    tb = get_rename_textbox(page)
    tb.press("Enter")
    v.check("Unchanged title + Enter sends 0 requests", len(mock.rename_requests) == 0)

    # 3. Leading & trailing spaces -> trimmed in UI & request body
    open_options_for_thread(page, "Statin review")
    click_menu_action(page, "Rename")
    tb = get_rename_textbox(page)
    tb.fill("   Statin follow-up   ")
    tb.press("Enter")
    expect(page.get_by_text("Statin follow-up", exact=True).first).to_be_visible()
    v.check("Row displays trimmed title 'Statin follow-up'", True)
    v.check("Exactly 1 rename request sent", len(mock.rename_requests) == 1)
    if mock.rename_requests:
        sent_title = (
            mock.rename_requests[0]["body"].get("title")
            or mock.rename_requests[0]["body"].get("newTitle")
            or mock.rename_requests[0]["body"].get("new_title")
            or ""
        )
        v.check("Request body title has surrounding spaces stripped", sent_title == "Statin follow-up", f"got {sent_title!r}")

    v.assert_all_passed()


def test_tc09_very_long_title_capped_at_200_chars(page: Page):
    """[Edge / Boundary] Task 9: Typing a 250-character title is capped at 200 characters."""
    v = StepValidator("TC09 [Edge] Task 9: 250-Char Title Capped at 200 Chars")
    mock = ThreadMockController()
    open_mocked_clinical(page, mock)

    open_options_for_thread(page, "Warfarin case")
    click_menu_action(page, "Rename")

    long_title = "W" * 250
    tb = get_rename_textbox(page)
    tb.fill("")
    tb.type(long_title)
    actual = tb.input_value()

    v.check("Textbox holds at most 200 characters", len(actual) == 200, f"actual length={len(actual)}")
    v.check("Textbox holds the exact first 200 characters", actual == long_title[:200])

    v.assert_all_passed()


def test_tc10_optimistic_title_and_saving_indicator(page: Page):
    """[Edge / Optimistic UI] Task 10: Delayed rename shows new title + 'Saving title' indicator, then clears."""
    v = StepValidator("TC10 [Edge] Task 10: Optimistic Title & Saving Indicator")
    mock = ThreadMockController()
    mock.rename_config = {"status": 200, "hold": True, "body": None}
    open_mocked_clinical(page, mock)

    open_options_for_thread(page, "Warfarin case")
    click_menu_action(page, "Rename")

    tb = get_rename_textbox(page)
    tb.fill("Warfarin INR review")
    tb.press("Enter")

    # Immediately while request is held in flight: new title + Saving title indicator
    expect(page.get_by_text("Warfarin INR review", exact=True).first).to_be_visible()
    saving_indicator = (
        page.get_by_text("Saving title")
        .or_(page.get_by_role("status", name="Saving title"))
        .or_(page.locator("[aria-label='Saving title'], [title='Saving title']"))
    )
    expect(saving_indicator.first).to_be_visible()
    v.check("Optimistic title and 'Saving title' indicator visible while saving", True)

    # Release the held rename response -> indicator disappears, title stays
    mock.release_rename()
    expect(saving_indicator).to_have_count(0, timeout=10000)
    expect(page.get_by_text("Warfarin INR review", exact=True).first).to_be_visible()
    v.check("'Saving title' indicator disappears and new title stays after response", True)

    v.assert_all_passed()


def test_tc11_rename_server_error_rolls_back(page: Page):
    """[Negative / Error] Task 11: HTTP 500 reverts title to 'Warfarin case' and displays error message."""
    v = StepValidator("TC11 [Negative] Task 11: Rename Server 500 Rollback")
    mock = ThreadMockController()
    mock.rename_config = {"status": 500, "delay_s": 0.0, "body": {"error": "Database is unavailable."}}
    open_mocked_clinical(page, mock)

    open_options_for_thread(page, "Warfarin case")
    click_menu_action(page, "Rename")

    tb = get_rename_textbox(page)
    tb.fill("Warfarin failed rename")
    tb.press("Enter")

    expect(page.get_by_text("Warfarin case", exact=True).first).to_be_visible()
    v.check("Row rolls back to 'Warfarin case' after 500 error", True)

    err_msg = "Couldn't rename the thread. Database is unavailable. Try again."
    expect(page.get_by_text(err_msg).first).to_be_visible()
    v.check(f"Error message shown: '{err_msg}'", True)

    v.assert_all_passed()


# =============================================================================
# PART 3: DELETE / MOVE TO TRASH (Tasks 12–17)
# =============================================================================

def test_tc12_delete_confirmation_popup_and_focus(page: Page):
    """[Positive / A11y] Task 12: Confirmation dialog text, buttons, and initial focus on 'Cancel'."""
    v = StepValidator("TC12 [Positive/A11y] Task 12: Delete Confirmation Popup & Focus")
    mock = ThreadMockController()
    open_mocked_clinical(page, mock)

    open_options_for_thread(page, "Statin review")
    click_menu_action(page, "Delete")

    dialog = page.get_by_role("dialog")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_text("Move to Trash?")).to_be_visible()
    expect(
        dialog.get_by_text(
            "This thread will move to Trash. You can restore it for 30 days; after that it's deleted permanently."
        )
    ).to_be_visible()

    cancel_btn = dialog.get_by_role("button", name="Cancel")
    confirm_btn = dialog.get_by_role("button", name="Move to Trash")
    expect(cancel_btn).to_be_visible()
    expect(confirm_btn).to_be_visible()
    expect(cancel_btn).to_be_focused()

    v.check("Popup shows 'Move to Trash?' heading and 30-day description", True)
    v.check("Popup has 'Cancel' and 'Move to Trash' buttons", True)
    v.check("Initial keyboard focus starts on 'Cancel'", True)

    v.assert_all_passed()


def test_tc13_cancelling_delete_via_button_and_escape(page: Page):
    """[Negative / Cancel] Task 13: Cancel button and Escape both abort delete with 0 requests."""
    v = StepValidator("TC13 [Negative] Task 13: Cancelling Delete")
    mock = ThreadMockController()
    open_mocked_clinical(page, mock)

    # Cancel button
    open_options_for_thread(page, "Statin review")
    click_menu_action(page, "Delete")
    page.get_by_role("dialog").get_by_role("button", name="Cancel").click()
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(page.get_by_text("Statin review", exact=True).first).to_be_visible()
    v.check("Clicking 'Cancel' closes popup and keeps 'Statin review'", True)

    # Escape key
    open_options_for_thread(page, "Statin review")
    click_menu_action(page, "Delete")
    expect(page.get_by_role("dialog")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(page.get_by_text("Statin review", exact=True).first).to_be_visible()
    v.check("Pressing Escape closes popup and keeps 'Statin review'", True)
    v.check("Zero requests sent to /pgx_threads/delete-thread", len(mock.delete_requests) == 0)

    v.assert_all_passed()


def test_tc14_moving_thread_to_trash_with_delay(page: Page):
    """[Positive / Async] Task 14: Held delete shows 'Moving…' & disables buttons, then updates UI & Trash badge."""
    v = StepValidator("TC14 [Positive/Async] Task 14: Move to Trash (Pending State)")
    mock = ThreadMockController()
    mock.delete_config = {"status": 200, "hold": True, "body": None}
    open_mocked_clinical(page, mock)

    open_options_for_thread(page, "Statin review")
    click_menu_action(page, "Delete")

    dialog = page.get_by_role("dialog")
    cancel_btn = dialog.get_by_role("button", name="Cancel")
    move_btn = dialog.get_by_role("button", name="Move to Trash")
    move_btn.click()

    moving_btn = dialog.get_by_role("button", name=re.compile(r"Moving", re.I))
    expect(moving_btn).to_be_visible()
    expect(moving_btn).to_be_disabled()
    expect(cancel_btn).to_be_disabled()
    v.check("While waiting, button reads 'Moving…' and both buttons are disabled", True)

    mock.release_delete()
    expect(dialog).to_have_count(0, timeout=10000)
    expect(page.get_by_text("Statin review", exact=True)).to_have_count(0)
    expect(page.get_by_text("Moved to Trash").first).to_be_visible()
    expect(page.get_by_role("button", name="Undo").first).to_be_visible()
    expect(page.get_by_role("button", name="Trash, 1 thread")).to_be_visible()

    v.check("Popup closes and 'Statin review' is removed from list", True)
    v.check("Toast 'Moved to Trash' with 'Undo' button appears", True)
    v.check("Trash button 'Trash, 1 thread' appears at top of list", True)
    v.check("Exactly 1 request sent to /pgx_threads/delete-thread with 't_statin'", (
        len(mock.delete_requests) == 1 and "t_statin" in json.dumps(mock.delete_requests[0]["body"])
    ))

    v.assert_all_passed()


def test_tc15_undo_right_after_deleting(page: Page):
    """[Positive] Task 15: Clicking 'Undo' restores thread and hides Trash button."""
    v = StepValidator("TC15 [Positive] Task 15: Undo Right After Deleting")
    mock = ThreadMockController()
    open_mocked_clinical(page, mock)

    open_options_for_thread(page, "Statin review")
    click_menu_action(page, "Delete")
    page.get_by_role("dialog").get_by_role("button", name="Move to Trash").click()

    expect(page.get_by_text("Moved to Trash").first).to_be_visible()
    page.get_by_role("button", name="Undo").first.click()

    expect(page.get_by_text("Statin review", exact=True).first).to_be_visible()
    expect(page.get_by_role("button", name="Trash, 1 thread")).to_have_count(0)
    v.check("Exactly 1 restore request sent with 't_statin'", (
        len(mock.restore_requests) == 1 and "t_statin" in json.dumps(mock.restore_requests[0]["body"])
    ))
    v.check("'Statin review' returns to list and Trash button disappears", True)

    v.assert_all_passed()


def test_tc16_deleting_currently_open_thread_and_undo(page: Page):
    """[Edge / Active State] Task 16: Deleting open thread resets main chat; Undo re-opens it."""
    v = StepValidator("TC16 [Edge] Task 16: Deleting Currently Open Thread & Undo")
    mock = ThreadMockController()
    open_mocked_clinical(page, mock)

    # Open 'Warfarin case'
    page.get_by_text("Warfarin case", exact=True).first.click()
    expect(page.get_by_text(re.compile(r"Warfarin case", re.I)).first).to_be_visible()

    open_options_for_thread(page, "Warfarin case")
    click_menu_action(page, "Delete")
    page.get_by_role("dialog").get_by_role("button", name="Move to Trash").click()

    expect(page.get_by_text("Warfarin case", exact=True)).to_have_count(0)
    v.check("Active thread 'Warfarin case' removed from sidebar and main chat reset", True)

    page.get_by_role("button", name="Undo").first.click()
    expect(page.get_by_text("Warfarin case", exact=True).first).to_be_visible()
    v.check("Clicking 'Undo' restores 'Warfarin case' and re-opens it", True)

    v.assert_all_passed()


def test_tc17_delete_server_error_and_retry_recovery(page: Page):
    """[Negative / Recovery] Task 17: HTTP 500 keeps popup open with error; retry after 200 succeeds."""
    v = StepValidator("TC17 [Negative/Recovery] Task 17: Delete 500 Error & Retry")
    mock = ThreadMockController()
    mock.delete_config = {"status": 500, "delay_s": 0.0, "body": {"error": "Database is unavailable."}}
    open_mocked_clinical(page, mock)

    open_options_for_thread(page, "Statin review")
    click_menu_action(page, "Delete")

    dialog = page.get_by_role("dialog")
    dialog.get_by_role("button", name="Move to Trash").click()

    err_msg = "Couldn't move the thread to Trash. Database is unavailable. Try again."
    expect(dialog).to_be_visible()
    expect(dialog.get_by_text(err_msg)).to_be_visible()
    expect(page.get_by_text("Statin review", exact=True).first).to_be_visible()
    v.check("Popup stays open with 500 error message and thread stays in list", True)

    # Switch mock to 200 and retry
    mock.delete_config = {"status": 200, "delay_s": 0.0, "body": None}
    dialog.get_by_role("button", name="Move to Trash").click()

    expect(dialog).to_have_count(0)
    expect(page.get_by_text("Statin review", exact=True)).to_have_count(0)
    v.check("Retrying 'Move to Trash' succeeds after server recovers", True)

    v.assert_all_passed()


# =============================================================================
# PART 4: TRASH MANAGEMENT (Tasks 18–24)
# =============================================================================

def _make_trash_mock(days_ago: int = 5) -> ThreadMockController:
    now_ms = int(time.time() * 1000)
    return ThreadMockController(
        deleted_threads=[
            {
                "thread_id": "t_lithium",
                "title": "Old lithium case",
                "date": now_ms - (10 * DAY_MS),
                "deleted_at": now_ms - (days_ago * DAY_MS),
            }
        ]
    )


def visual_pause(page: Page, default_seconds: float = 5.0):
    """Pauses ONLY in headed mode (--headed) so a human can visually inspect the screen; zero wait in headless/CI."""
    if not HEADLESS:
        sec = float(os.environ.get("VISUAL_PAUSE_SECONDS", str(default_seconds)))
        if sec > 0:
            page.wait_for_timeout(int(sec * 1000))


def test_tc18_opening_trash_and_back_to_threads(page: Page):
    """[Positive] Task 18: Open Trash, verify 'Old lithium case' + '25 days left', return via 'Back to threads'."""
    v = StepValidator("TC18 [Positive] Task 18: Opening Trash & Returning")
    mock = _make_trash_mock(days_ago=5)
    open_mocked_clinical(page, mock)

    trash_btn = page.get_by_role("button", name="Trash, 1 thread")
    expect(trash_btn).to_be_visible()
    trash_btn.click()

    expect(page.get_by_text("Trash", exact=True).first).to_be_visible()
    expect(page.get_by_text("Old lithium case", exact=True).first).to_be_visible()
    expect(page.get_by_text("25 days left").first).to_be_visible()
    v.check("Trash view shows 'Old lithium case' with '25 days left'", True)

    # Pause in headed mode so you can visually verify the thread name and days-left date
    visual_pause(page, 5.0)

    page.get_by_role("button", name="Back to threads").click()
    expect(page.get_by_text("Warfarin case", exact=True).first).to_be_visible()
    v.check("'Back to threads' returns to normal thread list", True)

    v.assert_all_passed()


def test_tc19_days_left_countdown_boundaries(page: Page):
    """[Edge / Boundary] Task 19: 29 days ago -> '1 day left'; 30 days ago -> 'Deleting soon'."""
    v = StepValidator("TC19 [Edge] Task 19: Days-Left Countdown Boundaries")
    now_ms = int(time.time() * 1000)
    mock = ThreadMockController(
        deleted_threads=[
            {"thread_id": "t_day1", "title": "Lithium 29d case", "date": now_ms - 40 * DAY_MS, "deleted_at": now_ms - 29 * DAY_MS},
            {"thread_id": "t_soon", "title": "Lithium 30d case", "date": now_ms - 40 * DAY_MS, "deleted_at": now_ms - 30 * DAY_MS},
        ]
    )
    open_mocked_clinical(page, mock)

    page.get_by_role("button", name=re.compile(r"Trash, 2 threads", re.I)).click()
    expect(page.get_by_text("1 day left").first).to_be_visible()
    expect(page.get_by_text("Deleting soon").first).to_be_visible()
    v.check("29 days ago renders singular '1 day left'", True)
    v.check("30 days ago renders 'Deleting soon'", True)

    visual_pause(page, 5.0)

    v.assert_all_passed()


def test_tc20_restoring_thread_from_trash(page: Page):
    """[Positive] Task 20: Restore 'Old lithium case' -> 'Trash is empty' -> back in list, no toast."""
    v = StepValidator("TC20 [Positive] Task 20: Restoring Thread from Trash")
    mock = _make_trash_mock(days_ago=5)
    open_mocked_clinical(page, mock)

    page.get_by_role("button", name="Trash, 1 thread").click()
    page.get_by_role("button", name="Restore Old lithium case").click()

    expect(page.get_by_text("Trash is empty").first).to_be_visible()
    v.check("1 restore request sent with 't_lithium'", (
        len(mock.restore_requests) == 1 and "t_lithium" in json.dumps(mock.restore_requests[0]["body"])
    ))
    v.check("Row leaves Trash and 'Trash is empty' is shown", True)

    page.get_by_role("button", name="Back to threads").click()
    expect(page.get_by_text("Old lithium case", exact=True).first).to_be_visible()
    v.check("'Old lithium case' is back in the normal thread list", True)

    v.assert_all_passed()


def test_tc21_restore_fails_with_500(page: Page):
    """[Negative / Error] Task 21: Restore 500 displays error and keeps row in Trash."""
    v = StepValidator("TC21 [Negative] Task 21: Restore Fails (HTTP 500)")
    mock = _make_trash_mock(days_ago=5)
    mock.restore_config = {"status": 500, "delay_s": 0.0, "body": {"error": "Database is unavailable."}}
    open_mocked_clinical(page, mock)

    page.get_by_role("button", name="Trash, 1 thread").click()
    page.get_by_role("button", name="Restore Old lithium case").click()

    err_msg = "Couldn't restore the thread. Database is unavailable. Try again."
    expect(page.get_by_text(err_msg).first).to_be_visible()
    expect(page.get_by_text("Old lithium case", exact=True).first).to_be_visible()
    v.check("Error message shown and 'Old lithium case' stays in Trash", True)

    v.assert_all_passed()


def test_tc22_deleting_permanently_with_delay(page: Page):
    """[Positive / Async] Task 22: Permanent delete popup, 'Deleting…' disabled state, 'Trash is empty'."""
    v = StepValidator("TC22 [Positive/Async] Task 22: Deleting Permanently (Pending State)")
    mock = _make_trash_mock(days_ago=5)
    mock.purge_config = {"status": 200, "hold": True, "body": None}
    open_mocked_clinical(page, mock)

    page.get_by_role("button", name="Trash, 1 thread").click()
    page.get_by_role("button", name="Delete Old lithium case permanently").click()

    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_text("Delete permanently?")).to_be_visible()
    expect(
        dialog.get_by_text("This thread and its chat, notes and results will be deleted. This can't be undone.")
    ).to_be_visible()

    cancel_btn = dialog.get_by_role("button", name="Cancel")
    purge_btn = dialog.get_by_role("button", name="Delete permanently")
    purge_btn.click()

    deleting_btn = dialog.get_by_role("button", name=re.compile(r"Deleting", re.I))
    expect(deleting_btn).to_be_visible()
    expect(deleting_btn).to_be_disabled()
    expect(cancel_btn).to_be_disabled()
    v.check("While waiting, button reads 'Deleting…' and both buttons are disabled", True)

    mock.release_purge()
    expect(dialog).to_have_count(0, timeout=10000)
    expect(page.get_by_text("Old lithium case", exact=True)).to_have_count(0)
    expect(page.get_by_text("Trash is empty").first).to_be_visible()
    v.check("Popup closes, row removed, 'Trash is empty' shown", True)
    v.check("Exactly 1 request sent to /pgx_threads/purge-thread with 't_lithium'", (
        len(mock.purge_requests) == 1 and "t_lithium" in json.dumps(mock.purge_requests[0]["body"])
    ))

    v.assert_all_passed()


def test_tc23_cancelling_permanent_delete(page: Page):
    """[Negative / Cancel] Task 23: Cancel permanent delete keeps row in Trash with 0 purge requests."""
    v = StepValidator("TC23 [Negative] Task 23: Cancelling Permanent Delete")
    mock = _make_trash_mock(days_ago=5)
    open_mocked_clinical(page, mock)

    page.get_by_role("button", name="Trash, 1 thread").click()
    page.get_by_role("button", name="Delete Old lithium case permanently").click()
    page.get_by_role("dialog").get_by_role("button", name="Cancel").click()

    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(page.get_by_text("Old lithium case", exact=True).first).to_be_visible()
    v.check("Row stays in Trash and 0 purge requests sent", len(mock.purge_requests) == 0)

    v.assert_all_passed()


def test_tc24_permanent_delete_fails_with_500(page: Page):
    """[Negative / Error] Task 24: Purge 500 keeps popup open with error and keeps row in Trash."""
    v = StepValidator("TC24 [Negative] Task 24: Permanent Delete Fails (HTTP 500)")
    mock = _make_trash_mock(days_ago=5)
    mock.purge_config = {"status": 500, "delay_s": 0.0, "body": {"error": "Database is unavailable."}}
    open_mocked_clinical(page, mock)

    page.get_by_role("button", name="Trash, 1 thread").click()
    page.get_by_role("button", name="Delete Old lithium case permanently").click()

    dialog = page.get_by_role("dialog")
    dialog.get_by_role("button", name="Delete permanently").click()

    err_msg = "Couldn't delete the thread. Database is unavailable. Try again."
    expect(dialog).to_be_visible()
    expect(dialog.get_by_text(err_msg)).to_be_visible()
    expect(page.get_by_text("Old lithium case", exact=True).first).to_be_visible()
    v.check("Popup stays open with 500 error and row stays in Trash", True)

    v.assert_all_passed()


# =============================================================================
# PART 5: EXPLORATORY & MISSING TEST CASES (TC25–TC32)
# =============================================================================

def test_tc25_whitespace_only_rename_rejected(page: Page):
    """[Negative / Edge] Missing Case: Spaces-only rename ('     ') reverts and sends 0 requests."""
    v = StepValidator("TC25 [Negative/Edge] Exploratory: Whitespace-Only Rename")
    mock = ThreadMockController()
    open_mocked_clinical(page, mock)

    open_options_for_thread(page, "Statin review")
    click_menu_action(page, "Rename")

    tb = get_rename_textbox(page)
    tb.fill("     ")
    tb.press("Enter")

    expect(page.get_by_text("Statin review", exact=True).first).to_be_visible()
    v.check("Whitespace-only rename reverts to 'Statin review' with 0 requests", len(mock.rename_requests) == 0)

    v.assert_all_passed()


def test_tc26_xss_and_special_chars_in_rename(page: Page):
    """[Negative / Security] Missing Case: Script/HTML payload in rename renders safely without executing JS."""
    v = StepValidator("TC26 [Security] Exploratory: XSS & Special Characters in Rename")
    mock = ThreadMockController()
    open_mocked_clinical(page, mock)

    xss_executed = []
    page.on("dialog", lambda d: (xss_executed.append(d.message), d.dismiss()))

    payload = "<img src=x onerror=alert('xss')> CYP2C19 & *2/*3"
    open_options_for_thread(page, "Warfarin case")
    click_menu_action(page, "Rename")

    tb = get_rename_textbox(page)
    tb.fill(payload)
    tb.press("Enter")

    expect(page.get_by_text(payload, exact=True).first).to_be_visible()
    v.check("Special characters / HTML payload rendered safely as literal text", True)
    v.check("Zero XSS alert dialogs executed", len(xss_executed) == 0)

    v.assert_all_passed()


def test_tc27_multiple_deleted_threads_plural_badge_and_decrement(page: Page):
    """[Edge / Pluralization] Missing Case: 'Trash, 2 threads' decrements to 'Trash, 1 thread' on restore."""
    v = StepValidator("TC27 [Edge] Exploratory: Multiple Trash Items Pluralization")
    now_ms = int(time.time() * 1000)
    mock = ThreadMockController(
        deleted_threads=[
            {"thread_id": "t_lithium", "title": "Old lithium case", "date": now_ms - 10 * DAY_MS, "deleted_at": now_ms - 5 * DAY_MS},
            {"thread_id": "t_codeine", "title": "Old codeine case", "date": now_ms - 12 * DAY_MS, "deleted_at": now_ms - 3 * DAY_MS},
        ]
    )
    open_mocked_clinical(page, mock)

    trash_btn_2 = page.get_by_role("button", name="Trash, 2 threads")
    expect(trash_btn_2).to_be_visible()
    v.check("Trash button uses plural label 'Trash, 2 threads'", True)

    trash_btn_2.click()
    page.get_by_role("button", name="Restore Old lithium case").click()
    page.get_by_role("button", name="Back to threads").click()

    expect(page.get_by_role("button", name="Trash, 1 thread")).to_be_visible()
    v.check("After restoring 1 of 2, Trash button decrements to singular 'Trash, 1 thread'", True)

    v.assert_all_passed()


def test_tc28_sidebar_search_reflects_rename_and_excludes_trashed(page: Page):
    """[Edge / Search] Missing Case: Sidebar search finds renamed thread and hides trashed thread."""
    v = StepValidator("TC28 [Edge] Exploratory: Sidebar Search After Rename & Delete")
    mock = ThreadMockController()
    open_mocked_clinical(page, mock)

    # Rename Warfarin case -> Apixaban check
    open_options_for_thread(page, "Warfarin case")
    click_menu_action(page, "Rename")
    tb = get_rename_textbox(page)
    tb.fill("Apixaban check")
    tb.press("Enter")
    expect(page.get_by_text("Apixaban check", exact=True).first).to_be_visible()

    # Delete Statin review
    open_options_for_thread(page, "Statin review")
    click_menu_action(page, "Delete")
    page.get_by_role("dialog").get_by_role("button", name="Move to Trash").click()
    expect(page.get_by_text("Statin review", exact=True)).to_have_count(0)

    # Search is a React-Select combobox with placeholder div "Search your sessions..."
    search_placeholder = page.get_by_text("Search your sessions...", exact=True).first
    expect(search_placeholder).to_be_visible()
    search_placeholder.click(force=True)

    # 1. Search for newly renamed thread 'Apixaban'
    page.keyboard.type("Apixaban", delay=30)
    apixaban_opt = page.get_by_role("option", name=re.compile(r"Apixaban check", re.I))
    expect(apixaban_opt.first).to_be_visible()
    v.check("Search dropdown finds thread by its newly renamed title 'Apixaban check'", True)

    # 2. Clear and search for trashed thread 'Statin' -> must NOT appear in options
    page.keyboard.press("Control+A")
    page.keyboard.press("Backspace")
    page.keyboard.type("Statin", delay=30)
    statin_opt = page.get_by_role("option", name=re.compile(r"Statin review", re.I))
    expect(statin_opt).to_have_count(0)
    v.check("Search dropdown excludes trashed thread 'Statin review'", True)

    v.assert_all_passed()


def test_tc29_undo_toast_restore_failure_handling(page: Page):
    """[Negative / Error] Missing Case: Clicking Undo when restore-thread returns 500 shows error & keeps Trash."""
    v = StepValidator("TC29 [Negative] Exploratory: Undo Restore Failure (HTTP 500)")
    mock = ThreadMockController()
    mock.restore_config = {"status": 500, "delay_s": 0.0, "body": {"error": "Database is unavailable."}}
    open_mocked_clinical(page, mock)

    open_options_for_thread(page, "Statin review")
    click_menu_action(page, "Delete")
    page.get_by_role("dialog").get_by_role("button", name="Move to Trash").click()

    page.get_by_role("button", name="Undo").first.click()
    expect(
        page.get_by_text("Couldn't undo. Database is unavailable. You can still restore it from Trash.").first
    ).to_be_visible()
    expect(page.get_by_text("Statin review", exact=True)).to_have_count(0)
    expect(page.get_by_role("button", name="Trash, 1 thread")).to_be_visible()
    v.check("Undo failure displays error message and keeps thread in Trash", True)

    v.assert_all_passed()


def test_tc30_permanent_delete_popup_focus_and_escape(page: Page):
    """[Edge / A11y] Missing Case: Permanent delete popup focuses 'Cancel' initially and closes on Escape."""
    v = StepValidator("TC30 [Edge/A11y] Exploratory: Permanent Delete Focus & Escape")
    mock = _make_trash_mock(days_ago=5)
    open_mocked_clinical(page, mock)

    page.get_by_role("button", name="Trash, 1 thread").click()
    page.get_by_role("button", name="Delete Old lithium case permanently").click()

    dialog = page.get_by_role("dialog")
    cancel_btn = dialog.get_by_role("button", name="Cancel")
    expect(cancel_btn).to_be_focused()
    v.check("Permanent delete popup focuses 'Cancel' by default", True)

    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    expect(page.get_by_text("Old lithium case", exact=True).first).to_be_visible()
    v.check("Pressing Escape closes permanent-delete popup with 0 purge requests", len(mock.purge_requests) == 0)

    v.assert_all_passed()


def test_tc31_overdue_deleted_thread_never_shows_negative_days(page: Page):
    """[Edge / Boundary] Missing Case: deleted_at 35 days ago shows 'Deleting soon' (never negative days)."""
    v = StepValidator("TC31 [Edge] Exploratory: Overdue (>30 Days) Countdown Clamping")
    mock = _make_trash_mock(days_ago=35)
    open_mocked_clinical(page, mock)

    page.get_by_role("button", name="Trash, 1 thread").click()
    expect(page.get_by_text("Deleting soon").first).to_be_visible()
    expect(page.get_by_text(re.compile(r"-\d+\s+day", re.I))).to_have_count(0)
    v.check("35-day-old trashed thread shows 'Deleting soon' and no negative day count", True)

    v.assert_all_passed()


def test_tc32_renaming_to_duplicate_existing_title(page: Page):
    """[Edge / State] Missing Case: Renaming 'Statin review' to 'Warfarin case' does not crash or corrupt rows."""
    v = StepValidator("TC32 [Edge] Exploratory: Duplicate Thread Titles on Rename")
    mock = ThreadMockController()
    open_mocked_clinical(page, mock)

    open_options_for_thread(page, "Statin review")
    click_menu_action(page, "Rename")

    tb = get_rename_textbox(page)
    tb.fill("Warfarin case")
    tb.press("Enter")

    expect(page.get_by_text("Warfarin case", exact=True)).to_have_count(2)
    v.check("Renaming to an existing title succeeds cleanly with 2 visible rows", True)
    v.check("Exactly 1 rename request sent", len(mock.rename_requests) == 1)

    v.assert_all_passed()
