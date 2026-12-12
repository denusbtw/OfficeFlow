"""Write (or --check) the OpenAPI documents in packages/api-contracts from the FastAPI apps.

Run once per service from its uv project, e.g.
    uv run --project services/platform-api python scripts/export_openapi.py platform [--check]
    uv run --project services/ai-agent     python scripts/export_openapi.py ai [--check]
--check exits 1 when the committed file differs (contract drift), which CI enforces.
"""

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGETS = {
    "platform": ("services/platform-api", "openapi.json"),
    "ai": ("services/ai-agent", "ai-openapi.json"),
}


def main() -> int:
    which, check = sys.argv[1], "--check" in sys.argv[2:]
    service, name = TARGETS[which]
    sys.path.insert(0, str(ROOT / service))
    os.environ.setdefault("LLM_PROVIDER", "fake")
    os.environ.setdefault("EMBEDDING_PROVIDER", "fake")
    from app.main import create_app  # noqa: PLC0415 - import after sys.path setup

    doc = json.dumps(create_app().openapi(), indent=2, ensure_ascii=False) + "\n"
    path = ROOT / "packages/api-contracts" / name
    if check:
        if path.read_text(encoding="utf-8") != doc:
            print(f"{path.relative_to(ROOT)} is out of date: run without --check and commit it")
            return 1
        print(f"{path.relative_to(ROOT)} is up to date")
        return 0
    path.write_text(doc, encoding="utf-8")
    print(f"wrote {path.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
