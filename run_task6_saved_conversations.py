#!/usr/bin/env python3
"""
Dedicated Runner for Sixth QA Task (Resume a Saved Clinical Case).

Usage:
    python run_task6_saved_conversations.py --part all
    python run_task6_saved_conversations.py --part 1       # Part 1: Open Both Saved Cases
    python run_task6_saved_conversations.py --part 2       # Part 2: Ask a Follow-up in Case B
    python run_task6_saved_conversations.py --part 3       # Part 3: Reload & Open Out of Order
    python run_task6_saved_conversations.py --part 1 --headed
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
    "all": ("", "All 3 Parts (Steps 1-11)"),
    "1": ("test_part1_open_both_saved_cases", "Part 1 (Steps 1-2): Open Both Saved Cases"),
    "part1": ("test_part1_open_both_saved_cases", "Part 1 (Steps 1-2): Open Both Saved Cases"),
    "2": ("test_part2_ask_followup_in_case_b", "Part 2 (Steps 3-7): Ask a Follow-up in Case B"),
    "part2": ("test_part2_ask_followup_in_case_b", "Part 2 (Steps 3-7): Ask a Follow-up in Case B"),
    "3": ("test_part3_reload_and_open_out_of_order", "Part 3 (Steps 8-11): Reload & Open Out of Order"),
    "part3": ("test_part3_reload_and_open_out_of_order", "Part 3 (Steps 8-11): Reload & Open Out of Order"),
}


def main():
    parser = argparse.ArgumentParser(description="Run Sixth QA Task (Resume a Saved Clinical Case)")
    parser.add_argument(
        "--part", "-p",
        choices=list(PART_FILTERS.keys()),
        default="all",
        help="Part to run (1, 2, 3, part1, part2, part3, or all). Default: all",
    )
    parser.add_argument("--headed", action="store_true", help="Run browser in visible UI mode")
    parser.add_argument(
        "--slow-mo",
        type=int,
        default=800,
        help="Slow-motion delay in ms between actions when --headed is used (default: 800ms; 0 in headless)",
    )
    parser.add_argument("--no-html", dest="html", action="store_false", default=True, help="Skip HTML report")
    args = parser.parse_args()

    filter_expr, description = PART_FILTERS[args.part]

    print("\n" + "=" * 74)
    print(f"  RUNNING SIXTH QA TASK: {description}")
    print(f"  Mode   : {'HEADED (Visible UI)' if args.headed else 'HEADLESS (Background)'}")
    print("  Target : https://pgx-dev.datum.bio/clinical (Mocked /get-chat, /save-chat, /followupchat)")
    print("=" * 74 + "\n")

    cmd = [str(VENV_PYTEST), "tests/test_task6_saved_conversations.py", "-v", "-s"]
    if filter_expr:
        cmd.extend(["-k", filter_expr])

    report_path = PROJECT_ROOT / "artifacts" / "sixth-qa-task-report.html"
    if args.html:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        cmd.extend([f"--html={report_path}", "--self-contained-html"])

    env = os.environ.copy()
    env["HEADLESS"] = "false" if args.headed else "true"
    env["SLOW_MO_MS"] = str(args.slow_mo if args.headed else 0)

    proc = subprocess.run(cmd, cwd=str(PROJECT_ROOT), env=env)

    print("\n" + "=" * 74)
    print(f"  RESULT: {'PASSED' if proc.returncode == 0 else 'FAILED'} (Exit code: {proc.returncode})")
    if args.html:
        print(f"  Report: {report_path}")
    print("=" * 74 + "\n")

    sys.exit(proc.returncode)


if __name__ == "__main__":
    main()
