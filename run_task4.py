#!/usr/bin/env python3
"""
Dedicated Runner for Fourth QA Task (Rename, Delete / Move to Trash, & Trash Management).

Usage:
    # Run all 32 test cases (Tasks 1-24 + Exploratory TC25-TC32)
    python run_task4.py --part all

    # Run by section
    python run_task4.py --part menu         # TC01-TC02
    python run_task4.py --part rename       # TC03-TC11
    python run_task4.py --part delete       # TC12-TC17
    python run_task4.py --part trash        # TC18-TC24
    python run_task4.py --part exploratory  # TC25-TC32

    # Run a single test case by ID (e.g. tc03, tc14, tc26)
    python run_task4.py --tc tc03

    # Run with visible browser
    python run_task4.py --tc tc03 --headed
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
    "all": ("", "All 32 Task 4 Test Cases (Tasks 1-24 + Exploratory TC25-TC32)"),
    "menu": ("test_tc01 or test_tc02", "Part 1: Thread Options Menu (TC01-TC02)"),
    "rename": (
        " or ".join(f"test_tc{i:02d}" for i in range(3, 12)),
        "Part 2: Rename Thread (TC03-TC11)",
    ),
    "delete": (
        " or ".join(f"test_tc{i:02d}" for i in range(12, 18)),
        "Part 3: Delete / Move to Trash (TC12-TC17)",
    ),
    "trash": (
        " or ".join(f"test_tc{i:02d}" for i in range(18, 25)),
        "Part 4: Trash Management (TC18-TC24)",
    ),
    "exploratory": (
        " or ".join(f"test_tc{i:02d}" for i in range(25, 33)),
        "Part 5: Exploratory & Missing Cases (TC25-TC32)",
    ),
}


def main():
    parser = argparse.ArgumentParser(description="Run Task 4 (Rename & Delete) test suite")
    parser.add_argument(
        "--part", "-p",
        choices=list(PART_FILTERS.keys()),
        default="all",
        help="Section of Task 4 to run (default: all)",
    )
    parser.add_argument(
        "--tc",
        type=str,
        default="",
        help="Optional specific test case ID (e.g. tc01, tc14, tc26)",
    )
    parser.add_argument("--headed", action="store_true", help="Run browser in visible UI mode")
    parser.add_argument("--pause", type=float, default=5.0, help="Seconds to pause for visual inspection in --headed mode (default: 5)")
    parser.add_argument("--no-html", dest="html", action="store_false", default=True, help="Skip HTML report")

    args = parser.parse_args()

    if args.tc:
        filter_expr = f"test_{args.tc.lower()}"
        description = f"Single Test Case: {args.tc.upper()}"
    else:
        filter_expr, description = PART_FILTERS[args.part]

    print("\n" + "=" * 70)
    print(f"  RUNNING FOURTH QA TASK: {description}")
    print(f"  Mode   : {'HEADED (Visible UI)' if args.headed else 'HEADLESS (Background)'}")
    print(f"  Target : https://pgx-dev.datum.bio/clinical (Mocked /pgx_threads/*)")
    print("=" * 70 + "\n")

    cmd = [str(VENV_PYTEST), "tests/test_task4_rename_delete.py", "-v", "-s"]
    if filter_expr:
        cmd.extend(["-k", filter_expr])

    report_path = PROJECT_ROOT / "artifacts" / "fourth-qa-task-report.html"
    if args.html:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        cmd.extend([f"--html={report_path}", "--self-contained-html"])

    env = os.environ.copy()
    env["HEADLESS"] = "false" if args.headed else "true"
    env["VISUAL_PAUSE_SECONDS"] = str(args.pause)

    proc = subprocess.run(cmd, cwd=str(PROJECT_ROOT), env=env)

    print("\n" + "=" * 70)
    print(f"  RESULT: {'PASSED' if proc.returncode == 0 else 'FAILED'} (Exit code: {proc.returncode})")
    if args.html:
        print(f"  Report: {report_path}")
    print("=" * 70 + "\n")

    sys.exit(proc.returncode)


if __name__ == "__main__":
    main()
