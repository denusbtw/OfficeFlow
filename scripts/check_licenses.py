"""Fail when a dependency is not under a licence the project accepts.

    uv run --project services/platform-api python scripts/check_licenses.py python
    uv run --project services/ai-agent python scripts/check_licenses.py python
    python3 scripts/check_licenses.py npm apps/web/package-lock.json

`python` reads the packages installed in the running interpreter, `npm` reads a lockfile.
n8n (Sustainable Use License, not OSI-approved) is an optional separate runtime and not a
dependency of the code: see docs/n8n-licensing.md.
"""

import importlib.metadata
import json
import re
import sys
from pathlib import Path

ALLOWED = {
    "0BSD",
    "APACHE 2.0",
    "APACHE LICENSE, VERSION 2.0",
    "APACHE-2.0",
    "BLUEOAK-1.0.0",
    "BSD LICENSE",
    "BSD-2-CLAUSE",
    "BSD-3-CLAUSE",
    "CC-BY-4.0",
    "CC0-1.0",
    "CNRI-PYTHON",
    "HPND",
    "ISC",
    "LGPL-2.1-ONLY",
    "LGPL-2.1-OR-LATER",
    "LGPL-3.0-ONLY",
    "LGPL-3.0-OR-LATER",
    "MIT",
    "MIT LICENSE",
    "MIT-0",
    "MPL-2.0",
    "PSF-2.0",
    "PYTHON-2.0",
    "UNLICENSE",
    "ZLIB",
}
DENIED = ("AGPL", "SSPL", "BSL", "SUL", "PROPRIETARY")
COPYLEFT_CLASSIFIER = ("AGPL", "GPLV3", "GENERAL PUBLIC LICENSE (GPL)")


def accepted(expression: str) -> bool:
    """`A OR B` needs one accepted licence, `A AND B` needs both."""
    text = expression.upper()
    if any(re.search(rf"\b{d}", text) for d in DENIED):
        return False
    options = re.split(r"\bOR\b", text.replace("(", " ").replace(")", " "))
    return any(all(t.strip() in ALLOWED for t in re.split(r"\bAND\b", o)) for o in options)


def python_packages() -> dict[str, tuple[str, bool]]:
    found = {}
    for dist in importlib.metadata.distributions():
        meta = dist.metadata
        declared = (meta.get("License-Expression") or meta.get("License") or "").strip()
        expression = declared.splitlines()[0].strip() if declared else ""
        # Older packages put the licence text, or nothing, there and rely on the classifier.
        osi = any(
            "OSI Approved" in c and not any(x in c.upper() for x in COPYLEFT_CLASSIFIER)
            for c in meta.get_all("Classifier") or []
        )
        denied = any(re.search(rf"\b{d}", expression.upper()) for d in DENIED)
        found[meta["Name"]] = (expression, accepted(expression) or (osi and not denied))
    return found


def npm_packages(lockfile: Path) -> dict[str, tuple[str, bool]]:
    packages = json.loads(lockfile.read_text(encoding="utf-8"))["packages"]
    licences = {name: str(info.get("license") or "") for name, info in packages.items() if name}
    return {name: (licence, accepted(licence)) for name, licence in licences.items()}


def main(argv: list[str]) -> int:
    if argv == ["python"]:
        packages = python_packages()
    elif len(argv) == 2 and argv[0] == "npm":
        packages = npm_packages(Path(argv[1]))
    else:
        sys.exit(__doc__)
    refused = {name: licence for name, (licence, ok) in packages.items() if not ok}
    for name, licence in sorted(refused.items()):
        print(f"not accepted: {name}: {licence or 'no licence declared'}", file=sys.stderr)
    print(f"{len(packages)} packages checked, {len(refused)} not accepted")
    return 1 if refused or not packages else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
