#!/usr/bin/env python3
"""
Dedicated Runner for Fifth QA Task (Subscriptions & Stripe Test-Mode Checkout).

Usage:
    # Run the full 10-task lifecycle in order (Free -> Checkout -> Pay -> Cancel -> Free)
    python run_task5_subscriptions.py --part all

    # Run by section
    python run_task5_subscriptions.py --part starting     # TC01
    python run_task5_subscriptions.py --part checkout     # TC02-TC05
    python run_task5_subscriptions.py --part paying       # TC06-TC08
    python run_task5_subscriptions.py --part cancelling   # TC09-TC10

    # Run a single test case by ID (e.g. tc01, tc02, tc06, tc07, tc10)
    python run_task5_subscriptions.py --tc tc02 --headed
"""

import argparse
import os
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).parent.resolve()
VENV_PYTEST = PROJECT_ROOT / ".venv" / "Scripts" / "pytest.exe"
if not VENV_PYTEST.exists():
    VENV_PYTEST = PROJECT_ROOT / ".venv" / "bin" / "pytest"
if not VENV_PYTEST.exists():
    VENV_PYTEST = Path("pytest")

PART_FILTERS = {
    "all": ("", "All 10 Subscription Test Tasks (TC01-TC10)"),
    "starting": ("test_tc01", "Part 1: Starting Point — Free Plan Check (TC01)"),
    "checkout": (
        "test_tc02 or test_tc03 or test_tc04 or test_tc05",
        "Part 2: Opening Stripe Test-Mode Checkout (TC02-TC05)",
    ),
    "paying": (
        "test_tc06 or test_tc07 or test_tc08",
        "Part 3: Declined & Successful Stripe Test Payments (TC06-TC08)",
    ),
    "cancelling": (
        "test_tc09 or test_tc10",
        "Part 4: Keeping & Cancelling Subscription (TC09-TC10)",
    ),
}


def main():
    parser = argparse.ArgumentParser(description="Run Task 5 (Subscriptions) test suite")
    parser.add_argument(
        "--part", "-p",
        choices=list(PART_FILTERS.keys()),
        default="all",
        help="Section to run (default: all)",
    )
    parser.add_argument(
        "--tc",
        type=str,
        default="",
        help="Optional single test case ID (e.g. tc01, tc02, tc07, tc10)",
    )
    parser.add_argument("--headed", action="store_true", help="Run browser in visible UI mode")
    parser.add_argument("--no-html", dest="html", action="store_false", default=True, help="Skip HTML report")

    args = parser.parse_args()

    if args.tc:
        filter_expr = f"test_{args.tc.lower()}"
        description = f"Single Test Case: {args.tc.upper()}"
    else:
        filter_expr, description = PART_FILTERS[args.part]

    print("\n" + "=" * 72)
    print(f"  RUNNING FIFTH QA TASK (SUBSCRIPTIONS): {description}")
    print(f"  Mode   : {'HEADED (Visible UI)' if args.headed else 'HEADLESS (Background)'}")
    print(f"  Target : https://pgx-dev.datum.bio/clinical (Stripe TEST MODE only)")
    print("=" * 72 + "\n")

    cmd = [str(VENV_PYTEST), "tests/test_task5_subscriptions.py", "-v", "-s"]
    if filter_expr:
        cmd.extend(["-k", filter_expr])

    report_path = PROJECT_ROOT / "artifacts" / "fifth-qa-task-report.html"
    if args.html:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        cmd.extend([f"--html={report_path}", "--self-contained-html"])

    env = os.environ.copy()
    env["HEADLESS"] = "false" if args.headed else "true"

    proc = subprocess.run(cmd, cwd=str(PROJECT_ROOT), env=env)

    print("\n" + "=" * 72)
    print(f"  RESULT: {'PASSED' if proc.returncode == 0 else 'FAILED'} (Exit code: {proc.returncode})")
    if args.html:
        print(f"  Report: {report_path}")
    print("=" * 72 + "\n")

    sys.exit(proc.returncode)


if __name__ == "__main__":
    main()
