"""Shows the measured test coverage on the GitHub Actions run page.

    pytest --cov=app --cov-branch --cov-report=json && python coverage_notice.py coverage.json

Prints a table and one `::notice` line with the totals and one with the least covered files.
"""

import json
import sys


def percent(summary: dict, what: str) -> float:
    total = summary["num_statements" if what == "lines" else "num_branches"]
    return 100 * summary[f"covered_{what}"] / total if total else 100.0


def main(path: str) -> None:
    with open(path, encoding="utf-8") as f:
        report = json.load(f)
    rows = sorted(
        (percent(d["summary"], "lines"), percent(d["summary"], "branches"), name)
        for name, d in report["files"].items()
    )
    for lines, branches, name in rows:
        print(f"{lines:6.1f} {branches:6.1f}  {name}")
    totals = report["totals"]
    print(
        f"::notice title=Coverage::lines {percent(totals, 'lines'):.1f} %, "
        f"branches {percent(totals, 'branches'):.1f} %, {len(rows)} files"
    )
    worst = "; ".join(f"{name} {lines:.0f}/{branches:.0f}" for lines, branches, name in rows[:25])
    print(f"::notice title=Least covered (lines/branches)::{worst}")


if __name__ == "__main__":
    main(sys.argv[1])
