import json
import os
import re
import time
from typing import Any, Callable, Dict, List

import pytest
from playwright.sync_api import Page, Route, expect, sync_playwright

from config import BASE_URL, HEADLESS, TEST_PASSWORD, TEST_USERNAME
from pages.clinical_page import ClinicalPage
from pages.login_page import LoginPage
from pages.navigation_page import NavigationPage

"""
Sixth QA Task: Resume a Saved Clinical Case
===========================================
Source: task/Saved_converstaion_tests.docx

Part 1 — Open Both Saved Cases:
  1. Open 'Saved case A': highlighted in sidebar, shows Case A context & previous answer.
  2. Open 'Saved case B': highlight moves to B, shows Case B context & previous answer, A's messages gone.

Part 2 — Ask a Follow-up in Case B:
  3. Submit "SYNTHETIC-ID-4821 What does the saved case summary say?" in Case B.
  4. Exactly 1 follow-up request is sent using Case B's thread ID.
  5. When answer completes, Case B shows the redacted question & distinctive new answer exactly once.
  6. /save-chat saves the exchange under Case B's thread ID and payload contains NO "SYNTHETIC-ID-4821".
  7. Switch to A (intact, B's follow-up absent), switch back to B (follow-up still visible).

Part 3 — Reload and Open the Cases Out of Order:
  8. Reload /clinical with Case A's thread-details response held open.
  9. Click Case A and wait for its request to start; while pending, click Case B.
  10. Case B is highlighted and shows both its original history & saved follow-up exactly once; 0 new follow-up requests.
  11. Release Case A's held response; Case B stays highlighted and its conversation stays on screen.

Rules enforced:
  - Test dev account auth only; all /pgx_threads/*, /get-chat, /save-chat, and /api/followupchat/* mocked.
  - 100% synthetic clinical data; zero real patient data.
  - Interactive controls located via get_by_role() / get_by_text() / get_by_placeholder().
"""

THREAD_A_ID = "thread_saved_case_a"
THREAD_B_ID = "thread_saved_case_b"

CASE_A_TITLE = "Saved case A"
CASE_B_TITLE = "Saved case B"

CASE_A_QUESTION = "Synthetic Case A context (58M CYP2C19 *2/*2): What is the clopidogrel guidance?"
CASE_A_ANSWER = "Case A previous clinical answer: Consider prasugrel or ticagrelor alternative for CYP2C19 poor metabolizer."

CASE_B_QUESTION = "Synthetic Case B context (64F CYP2D6 *4/*4): What is the tramadol guidance?"
CASE_B_ANSWER = "Case B previous clinical answer: Avoid tramadol due to CYP2D6 poor metabolizer phenotype."

FOLLOWUP_RAW_QUESTION = "SYNTHETIC-ID-4821 What does the saved case summary say?"
FOLLOWUP_REDACTED_QUESTION = "[REDACTED] What does the saved case summary say?"
FOLLOWUP_DISTINCTIVE_ANSWER = "Case B distinctive follow-up summary: CYP2D6 poor metabolizer should avoid tramadol and codeine."


class StepValidator:
    """Tracks and prints explicit [PASS] / [FAIL] checkpoints."""

    def __init__(self, task_name: str):
        self.task_name = task_name
        self.checks: List[Dict[str, Any]] = []
        print(f"\n{'=' * 74}")
        print(f"  {self.task_name}")
        print(f"{'=' * 74}")

    def check(self, description: str, condition: bool, failure_msg: str = ""):
        mark = "[PASS]" if condition else "[FAIL]"
        print(f"  {mark} {description}")
        if not condition and failure_msg:
            print(f"         Reason: {failure_msg}")
        self.checks.append({"description": description, "passed": bool(condition), "error": failure_msg})

    def assert_all_passed(self):
        failed = [c for c in self.checks if not c["passed"]]
        print(f"{'-' * 74}")
        print(f"  Summary: {len(self.checks) - len(failed)}/{len(self.checks)} validations PASSED.")
        print(f"{'=' * 74}\n")
        assert len(failed) == 0, f"{len(failed)} validation(s) FAILED in {self.task_name}: {failed}"


class SavedConversationMockController:
    """
    Mocks all thread listing, thread details (/pgx_threads/get-thread & /get-chat),
    streaming follow-up (/api/followupchat/stream), and persistence (/save-chat).
    """

    def __init__(self):
        now_ms = int(time.time() * 1000)
        self.available_threads = [
            {"thread_id": THREAD_A_ID, "title": CASE_A_TITLE, "date": now_ms - 60_000},
            {"thread_id": THREAD_B_ID, "title": CASE_B_TITLE, "date": now_ms - 30_000},
        ]

        # In-memory store keyed by threadId, updated dynamically by /save-chat
        self.saved_chats: Dict[str, Dict[str, Any]] = {
            THREAD_A_ID: self._make_chat_doc(THREAD_A_ID, CASE_A_QUESTION, CASE_A_ANSWER, "1700000001000-a1"),
            THREAD_B_ID: self._make_chat_doc(THREAD_B_ID, CASE_B_QUESTION, CASE_B_ANSWER, "1700000002000-b1"),
        }

        self.followup_requests: List[Dict[str, Any]] = []
        self.save_chat_requests: List[Dict[str, Any]] = []
        self.case_a_detail_requests_count = 0

        # Non-blocking hold for Part 3 out-of-order testing
        self.hold_case_a_details = False
        self._held_case_a_callbacks: List[Callable[[], None]] = []

    def _make_chat_doc(self, thread_id: str, question: str, answer: str, ts: str) -> Dict[str, Any]:
        item = {
            "timestamp": ts,
            "question": question,
            "sanitized_user_message": question,
            "answer": answer,
            "response_source": "kg",
            "hasSynthesis": True,
        }
        return {
            "_id": thread_id,
            "threadId": thread_id,
            "userId": "mock-user-id",
            "dosage_cards": {},
            "error": None,
            "geneLimit": None,
            "gene_phenotype_options": [],
            "loading": False,
            "streaming": False,
            "streamingTimestamp": None,
            "toolsMetadata": None,
            "query_response": [item],
            "input_data": [item],
        }

    def _make_thread_meta(self, thread_id: str) -> Dict[str, Any]:
        is_a = thread_id == THREAD_A_ID
        title = CASE_A_TITLE if is_a else CASE_B_TITLE
        input_json = (
            {
                "age": "58",
                "sex": "Male",
                "gene_phenotype": [{"gene": "CYP2C19", "phenotype": "Poor Metabolizer"}],
                "medical_history": ["Synthetic Case A: Coronary artery disease"],
                "current_medications": ["clopidogrel"],
            }
            if is_a
            else {
                "age": "64",
                "sex": "Female",
                "gene_phenotype": [{"gene": "CYP2D6", "phenotype": "Poor Metabolizer"}],
                "medical_history": ["Synthetic Case B: Post-operative pain"],
                "current_medications": ["tramadol"],
            }
        )
        rec = (
            {
                "color": "red",
                "drug_name": "clopidogrel",
                "genes": "CYP2C19",
                "phenotypes": "Poor Metabolizer",
                "recommendation": "Case A synthetic recommendation: Consider prasugrel or ticagrelor.",
                "implication": "Reduced active metabolite formation.",
                "therapuetic_class_labels": "Antiplatelet Agents",
            }
            if is_a
            else {
                "color": "red",
                "drug_name": "tramadol",
                "genes": "CYP2D6",
                "phenotypes": "Poor Metabolizer",
                "recommendation": "Case B synthetic recommendation: Avoid tramadol due to CYP2D6 poor metabolizer.",
                "implication": "Reduced conversion to active O-desmethyltramadol.",
                "therapuetic_class_labels": "Analgesics",
            }
        )
        return {
            "thread": {
                "_id": f"meta_{thread_id}",
                "thread_id": thread_id,
                "title": title,
                "entry_point": "patient_summary",
                "validThread": True,
                "date": int(time.time() * 1000) - 30_000,
                "input_json": input_json,
                "input_message": CASE_A_QUESTION if is_a else CASE_B_QUESTION,
                "patient_summary_response": {
                    "calling_payload": {"input_json": input_json},
                    "summary": CASE_A_ANSWER if is_a else CASE_B_ANSWER,
                    "response": CASE_A_ANSWER if is_a else CASE_B_ANSWER,
                },
                "apiResponse": [rec],
                "chatItems": [],
                "dpwg_recommendations": {"genotype_response": [], "phenotype_response": [rec]},
                "cpic_recommendations": {"genotype_response": [], "phenotype_response": []},
                "fda_recommendations": {"genotype_response": [], "phenotype_response": []},
            }
        }

    def release_case_a_details(self):
        while self._held_case_a_callbacks:
            cb = self._held_case_a_callbacks.pop(0)
            cb()

    def _parse_json(self, raw: str) -> Any:
        try:
            return json.loads(raw) if raw else {}
        except Exception:
            return {"raw": raw}

    def install(self, page: Page):
        def handle_get_threads(route: Route):
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({"availableThreads": self.available_threads, "deletedThreads": []}),
            )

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

        def handle_get_chat(route: Route):
            url = route.request.url
            tid = url.rstrip("/").rsplit("/", 1)[-1].split("?")[0]
            doc = self.saved_chats.get(tid) or {
                "_id": tid,
                "threadId": tid,
                "input_data": [],
                "query_response": [],
                "dosage_cards": {},
                "loading": False,
                "streaming": False,
            }

            def _fulfill():
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps({"data": doc}),
                )

            if tid == THREAD_A_ID and self.hold_case_a_details:
                self.case_a_detail_requests_count += 1
                self._held_case_a_callbacks.append(_fulfill)
            else:
                if tid == THREAD_A_ID:
                    self.case_a_detail_requests_count += 1
                _fulfill()

        def handle_get_thread(route: Route):
            req_body = self._parse_json(route.request.post_data or "")
            tid = req_body.get("threadId") or req_body.get("thread_id") or THREAD_A_ID

            def _fulfill():
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps(self._make_thread_meta(tid)),
                )

            if tid == THREAD_A_ID and self.hold_case_a_details:
                self._held_case_a_callbacks.append(_fulfill)
            else:
                _fulfill()

        def handle_followup_stream(route: Route):
            req_body = self._parse_json(route.request.post_data or "")
            self.followup_requests.append({"url": route.request.url, "body": req_body})

            synthesis_payload = {
                "type": "synthesis",
                "response": FOLLOWUP_DISTINCTIVE_ANSWER,
                "sanitized_user_message": FOLLOWUP_REDACTED_QUESTION,
                "response_source": "kg",
                "suggested_followup_questions": [],
            }
            sse_body = (
                f"event: synthesis\ndata: {json.dumps(synthesis_payload)}\n\n"
                f"event: complete\ndata: {json.dumps({'type': 'complete', 'response': FOLLOWUP_DISTINCTIVE_ANSWER, 'sanitized_user_message': FOLLOWUP_REDACTED_QUESTION})}\n\n"
            )
            route.fulfill(
                status=200,
                headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache"},
                body=sse_body,
            )

        def handle_save_chat(route: Route):
            raw = route.request.post_data or ""
            payload = self._parse_json(raw)
            self.save_chat_requests.append({"url": route.request.url, "raw": raw, "body": payload})

            # Store submitted chat(s) by threadId so /get-chat returns them after reload
            items = payload if isinstance(payload, list) else [payload]
            for item in items:
                if isinstance(item, dict):
                    tid = item.get("threadId") or item.get("thread_id") or item.get("_id")
                    if tid in self.saved_chats and item.get("input_data"):
                        self.saved_chats[tid] = item

            route.fulfill(status=200, content_type="application/json", body=json.dumps({"status": "saved"}))

        # Also block backend sync-data mutations safely
        page.route("**/pgx_threads/sync-data**", lambda r: r.fulfill(status=200, content_type="application/json", body='{"status":"ok"}'))
        page.route("**/pgx_threads/get-threads**", handle_get_threads)
        page.route("**/pgx_threads/get-data**", handle_get_data)
        page.route("**/pgx_threads/get-thread", handle_get_thread)
        page.route("**/get-chat/**", handle_get_chat)
        page.route("**/api/followupchat**", handle_followup_stream)
        page.route("**/save-chat**", handle_save_chat)


# --- Fixtures & Helpers ---

@pytest.fixture(scope="module")
def browser_context():
    slow_mo = int(os.environ.get("SLOW_MO_MS", "0")) if not HEADLESS else 0
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=HEADLESS, slow_mo=slow_mo)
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


def open_mocked_clinical(page: Page, mock: SavedConversationMockController) -> ClinicalPage:
    if not TEST_USERNAME or not TEST_PASSWORD:
        pytest.skip("Test credentials not configured in .env.")

    mock.install(page)
    lp = LoginPage(page, BASE_URL)
    lp.navigate()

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
    expect(page.get_by_text(CASE_A_TITLE, exact=True).first).to_be_visible(timeout=15000)
    expect(page.get_by_text(CASE_B_TITLE, exact=True).first).to_be_visible(timeout=15000)
    return ClinicalPage(page, BASE_URL)


def is_sidebar_case_highlighted(page: Page, title: str) -> bool:
    """Checks whether the sidebar row for `title` has the active highlight state."""
    el = page.get_by_text(title, exact=True).first
    return bool(
        el.evaluate("""node => {
            const row = node.closest('[role], button, a, div.cursor-pointer') || node.parentElement;
            if (!row) return false;
            const cls = row.className || '';
            const ariaCurrent = row.getAttribute('aria-current');
            const ariaSelected = row.getAttribute('aria-selected');
            return Boolean(
                ariaCurrent === 'true' ||
                ariaCurrent === 'page' ||
                ariaSelected === 'true' ||
                (cls.includes('bg-white') && cls.includes('shadow'))
            );
        }""")
    )


# =============================================================================
# PART 1 — OPEN BOTH SAVED CASES (Steps 1–2)
# =============================================================================

def test_part1_open_both_saved_cases(page: Page):
    """Part 1 (Steps 1-2): Open Saved case A & Saved case B, verify highlight & isolation."""
    v = StepValidator("Part 1 (Steps 1-2): Open Both Saved Cases")
    mock = SavedConversationMockController()
    open_mocked_clinical(page, mock)

    # Step 1: Open Case A
    page.get_by_text(CASE_A_TITLE, exact=True).first.click()
    expect(page.get_by_text(CASE_A_QUESTION).first).to_be_visible(timeout=10000)
    expect(page.get_by_text(CASE_A_ANSWER).first).to_be_visible(timeout=10000)
    v.check("Step 1a: Saved case A is highlighted in sidebar", is_sidebar_case_highlighted(page, CASE_A_TITLE))
    v.check("Step 1b: Saved case A shows its synthetic context and previous answer", True)

    # Step 2: Open Case B
    page.get_by_text(CASE_B_TITLE, exact=True).first.click()
    expect(page.get_by_text(CASE_B_QUESTION).first).to_be_visible(timeout=10000)
    expect(page.get_by_text(CASE_B_ANSWER).first).to_be_visible(timeout=10000)
    expect(page.get_by_text(CASE_A_ANSWER)).to_have_count(0)
    v.check(
        "Step 2a: Highlight moves to Saved case B",
        is_sidebar_case_highlighted(page, CASE_B_TITLE) and not is_sidebar_case_highlighted(page, CASE_A_TITLE),
    )
    v.check("Step 2b: Saved case B shows its context/answer and Case A's messages are gone", True)

    v.assert_all_passed()


# =============================================================================
# PART 2 — ASK A FOLLOW-UP IN CASE B (Steps 3–7)
# =============================================================================

def test_part2_ask_followup_in_case_b(page: Page):
    """Part 2 (Steps 3-7): Follow-up in Case B, redaction, /save-chat persistence, & A/B isolation."""
    v = StepValidator("Part 2 (Steps 3-7): Ask a Follow-up in Case B")
    mock = SavedConversationMockController()
    clinical = open_mocked_clinical(page, mock)

    # Open Case B
    page.get_by_text(CASE_B_TITLE, exact=True).first.click()
    expect(page.get_by_text(CASE_B_ANSWER).first).to_be_visible(timeout=10000)

    # Step 3: Submit follow-up in Case B
    chat_input = clinical.get_chat_input()
    chat_input.fill(FOLLOWUP_RAW_QUESTION)
    chat_input.press("Enter")

    # Step 5: Wait for distinctive answer & redacted question to appear
    expect(page.get_by_text(FOLLOWUP_DISTINCTIVE_ANSWER).first).to_be_visible(timeout=15000)
    expect(page.get_by_text(FOLLOWUP_REDACTED_QUESTION).first).to_be_visible(timeout=10000)

    # Step 4: Verify exactly 1 follow-up request using Case B's thread ID
    v.check("Step 4a: Exactly 1 follow-up request was sent", len(mock.followup_requests) == 1, f"count={len(mock.followup_requests)}")
    if mock.followup_requests:
        fb = mock.followup_requests[0]["body"]
        tid_sent = fb.get("thread_id") or fb.get("conversation_id")
        v.check("Step 4b: Follow-up request uses Case B's thread ID", tid_sent == THREAD_B_ID, f"got {tid_sent}")

    # Step 5: Redacted question & new answer appear exactly once
    v.check(
        "Step 5a: Redacted question appears exactly once in Case B",
        page.get_by_text(FOLLOWUP_REDACTED_QUESTION).count() == 1,
        f"count={page.get_by_text(FOLLOWUP_REDACTED_QUESTION).count()}",
    )
    v.check(
        "Step 5b: Distinctive follow-up answer appears exactly once in Case B",
        page.get_by_text(FOLLOWUP_DISTINCTIVE_ANSWER).count() == 1,
        f"count={page.get_by_text(FOLLOWUP_DISTINCTIVE_ANSWER).count()}",
    )

    # Step 6: Wait for debounced /save-chat (~1s) and verify Case B saved WITHOUT SYNTHETIC-ID-4821
    deadline = time.time() + 8.0
    case_b_saves = []
    while time.time() < deadline:
        case_b_saves = [
            r for r in mock.save_chat_requests
            if THREAD_B_ID in r["raw"] and FOLLOWUP_DISTINCTIVE_ANSWER in r["raw"]
        ]
        if case_b_saves:
            break
        page.wait_for_timeout(300)

    v.check("Step 6a: /save-chat saved the exchange under Case B's thread ID", len(case_b_saves) > 0)
    if case_b_saves:
        latest_raw = case_b_saves[-1]["raw"]
        v.check(
            "Step 6b: /save-chat payload contains NO 'SYNTHETIC-ID-4821'",
            "SYNTHETIC-ID-4821" not in latest_raw,
            "Found unredacted SYNTHETIC-ID-4821 in /save-chat body!",
        )

    # Step 7: Switch to A (intact, B's follow-up absent), switch back to B (follow-up still visible)
    page.get_by_text(CASE_A_TITLE, exact=True).first.click()
    expect(page.get_by_text(CASE_A_ANSWER).first).to_be_visible(timeout=10000)
    expect(page.get_by_text(FOLLOWUP_DISTINCTIVE_ANSWER)).to_have_count(0)
    v.check("Step 7a: Switching to Case A shows intact A history and NO Case B follow-up", True)

    page.get_by_text(CASE_B_TITLE, exact=True).first.click()
    expect(page.get_by_text(FOLLOWUP_DISTINCTIVE_ANSWER).first).to_be_visible(timeout=10000)
    v.check("Step 7b: Switching back to Case B still shows the follow-up", True)

    v.assert_all_passed()


# =============================================================================
# PART 3 — MAKE SURE A SLOW RESPONSE FROM CASE A DOESN'T TAKE YOU AWAY FROM CASE B (Steps 8–11)
# =============================================================================

def test_part3_reload_and_open_out_of_order(page: Page):
    """
    Part 3 (Steps 8-11):
      - Step 8: Set up Playwright to pause ONLY Case A's thread-details response, reload /clinical,
                and wait until both cases appear in the sidebar.
      - Step 9: Click Case A, wait until its thread-details request starts (keep paused),
                then click Case B and wait for Case B's conversation to appear while A is still pending.
      - Step 10: Confirm Case B is highlighted, shows its earlier message & saved follow-up once;
                 click Case B again -> 0 new follow-up generation requests & saved follow-up still appears once.
      - Step 11: Release Case A's paused response & wait for it to finish -> Case B stays highlighted,
                 Case B's earlier message & saved follow-up remain visible, and Case A's unique message is absent.
    """
    v = StepValidator("Part 3 (Steps 8-11): Slow Response from Case A Does Not Overwrite Case B")
    mock = SavedConversationMockController()

    # Pre-seed Case B's saved follow-up so both cases have distinct saved messages:
    # - Unique to Case A: CASE_A_ANSWER / CASE_A_QUESTION
    # - Earlier message from Case B: CASE_B_ANSWER / CASE_B_QUESTION
    # - Saved follow-up from Case B: FOLLOWUP_DISTINCTIVE_ANSWER / FOLLOWUP_REDACTED_QUESTION
    followup_item = {
        "timestamp": "1700000003000-b2",
        "question": FOLLOWUP_REDACTED_QUESTION,
        "sanitized_user_message": FOLLOWUP_REDACTED_QUESTION,
        "answer": FOLLOWUP_DISTINCTIVE_ANSWER,
        "response_source": "kg",
        "hasSynthesis": True,
    }
    mock.saved_chats[THREAD_B_ID]["input_data"].append(followup_item)
    mock.saved_chats[THREAD_B_ID]["query_response"].append(followup_item)

    open_mocked_clinical(page, mock)

    # Step 8: Pause ONLY Case A's thread-details response before reloading /clinical
    mock.hold_case_a_details = True
    mock.case_a_detail_requests_count = 0
    page.reload(wait_until="networkidle")
    nav = NavigationPage(page, BASE_URL)
    nav.dismiss_modal_if_present()
    if "/clinical" not in page.url:
        nav.navigate_to_clinical()
        nav.dismiss_modal_if_present()

    # Wait until both Saved case A and Saved case B appear in the sidebar
    expect(page.get_by_text(CASE_A_TITLE, exact=True).first).to_be_visible(timeout=15000)
    expect(page.get_by_text(CASE_B_TITLE, exact=True).first).to_be_visible(timeout=15000)
    v.check("Step 8: Reloaded /clinical with Case A paused and both cases visible in sidebar", True)

    # Step 9: Click Case A, wait until its request starts (keep paused), then click Case B
    try:
        page.get_by_text(CASE_A_TITLE, exact=True).first.click()
        wait_start = time.time() + 5.0
        while time.time() < wait_start and mock.case_a_detail_requests_count == 0:
            page.wait_for_timeout(100)
        v.check(
            "Step 9a: Case A's thread-details request started and remains paused",
            mock.case_a_detail_requests_count > 0 and len(mock._held_case_a_callbacks) > 0,
        )

        # Open Case B while Case A's request is still pending
        page.get_by_text(CASE_B_TITLE, exact=True).first.evaluate("el => el.click()")
        expect(page.get_by_text(CASE_B_ANSWER).first).to_be_visible(timeout=10000)
        expect(page.get_by_text(FOLLOWUP_DISTINCTIVE_ANSWER).first).to_be_visible(timeout=10000)
        v.check(
            "Step 9b: Case B conversation appeared while Case A's request is still pending",
            len(mock._held_case_a_callbacks) > 0,
        )

        # Step 10: Check Case B highlight, earlier message & follow-up once; click Case B again
        v.check("Step 10a: Case B is highlighted in sidebar", is_sidebar_case_highlighted(page, CASE_B_TITLE))
        v.check(
            "Step 10b: Case B shows its earlier message and saved follow-up exactly once",
            page.get_by_text(CASE_B_ANSWER).count() == 1 and page.get_by_text(FOLLOWUP_DISTINCTIVE_ANSWER).count() == 1,
        )

        # Click Case B again and verify 0 new follow-up generation requests & follow-up still appears once
        page.get_by_text(CASE_B_TITLE, exact=True).first.evaluate("el => el.click()")
        page.wait_for_timeout(800)
        v.check(
            "Step 10c: Clicking Case B again sends ZERO new follow-up generation requests",
            len(mock.followup_requests) == 0,
            f"followup_requests={len(mock.followup_requests)}",
        )
        v.check(
            "Step 10d: Saved follow-up still appears exactly once after clicking Case B again",
            page.get_by_text(FOLLOWUP_DISTINCTIVE_ANSWER).count() == 1,
            f"count={page.get_by_text(FOLLOWUP_DISTINCTIVE_ANSWER).count()}",
        )

        # Step 11: Release Case A's paused response & wait for it to finish, then check screen stays on Case B
        mock.release_case_a_details()
        page.wait_for_load_state("networkidle")
        page.wait_for_timeout(800)

        v.check(
            "Step 11a: After Case A's paused response finishes, Case B stays highlighted in sidebar",
            is_sidebar_case_highlighted(page, CASE_B_TITLE) and not is_sidebar_case_highlighted(page, CASE_A_TITLE),
        )
        v.check(
            "Step 11b: Case B's earlier message and saved follow-up remain visible",
            page.get_by_text(CASE_B_ANSWER).count() == 1 and page.get_by_text(FOLLOWUP_DISTINCTIVE_ANSWER).count() == 1,
        )
        v.check(
            "Step 11c: Message unique to Case A is completely absent from screen",
            page.get_by_text(CASE_A_ANSWER).count() == 0 and page.get_by_text(CASE_A_QUESTION).count() == 0,
        )
    finally:
        mock.release_case_a_details()

    v.assert_all_passed()
