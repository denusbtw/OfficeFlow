"""Check acceptance evidence against JUnit and Playwright list logs. Does not run the tests."""

import argparse
import json
import re
from pathlib import Path
from xml.etree import ElementTree  # noqa: S405 - local trusted pytest JUnit reports


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--junit", type=Path, nargs="+", required=True)
    parser.add_argument("--browser", type=Path, nargs="+", required=True)
    parser.add_argument("--evidence", type=Path, default=Path("audit/final-release"))
    args = parser.parse_args()
    results = json.loads((args.evidence / "E2E_RESULTS.json").read_text(encoding="utf8"))
    scenarios = results["scenarios"]
    if [row["id"] for row in scenarios] != list(range(1, 41)):
        raise ValueError("Expected ordered scenarios 1 to 40")
    tests = set()
    for path in args.junit:
        root = ElementTree.parse(path)  # noqa: S314 - trusted local test results only
        for case in root.iter("testcase"):
            if len(case) and any(
                case.find(tag) is not None for tag in ("error", "failure", "skipped")
            ):
                raise ValueError(f"Non-passing test in {path}: {case.get('name')}")
            tests.add(f"{case.get('classname')}.{case.get('name')}")
    specs = set()
    for path in args.browser:
        text = path.read_text(encoding="utf8", errors="replace")
        if not re.search(r"\d+ passed \(", text) or re.search(r"\d+ (failed|skipped)", text):
            raise ValueError(f"Browser report not clean: {path}")
        specs.update(re.findall(r"(?:ok|✓)\s+\d+\s+specs[\\/]([\w-]+\.spec\.ts)", text))
    failures = 0
    for row in scenarios:
        missing = (set(row["pytest"]) - tests) | (set(row["browser"]) - specs)
        for artifact in row["artifacts"]:
            report = json.loads((args.evidence / artifact).read_text(encoding="utf8"))
            if artifact == "DATABASE_MIGRATION_RESULTS.json":
                if not report["scenarios"] or any(
                    s["status"] != "PASS" for s in report["scenarios"]
                ):
                    missing.add(artifact)
            elif report["status"] != "PASS":
                missing.add(artifact)
        ok = (
            not missing
            and row["status"] == "PASS"
            and any(row[key] for key in ("pytest", "browser", "artifacts"))
        )
        if not ok:
            failures += 1
        print(row["id"], row["scenario"], "PASS" if ok else "INCOMPLETE", sorted(missing))
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
