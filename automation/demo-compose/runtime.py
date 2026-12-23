"""Private opt-in sidecars. Compose exposes secret file paths, not secret values."""

import json
import os
import socket
import sys
from pathlib import Path
from uuid import UUID

MODES = {
    "sheet-mock": ("workbook:factory", 18487),
    "sheet-bridge": ("bridge:factory", 18488),
    "catering-mock": ("catering_mock:factory", 8761),
    "catering-bridge": ("catering_bridge:factory", 8762),
}


def read(name):
    return json.loads((Path("/run/secrets") / name).read_text())


def run():
    mode = os.environ["MODE"]
    entry, port = MODES[mode]
    if sys.argv[1:] == ["probe"]:
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            return
    if sys.argv[1:]:
        import httpx

        action = sys.argv[1]
        if (
            action in ("status", "history", "reconcile")
            and mode == "sheet-bridge"
            and len(sys.argv) == 2
        ):
            s = read(mode)
            org = str(UUID(s["SHEET_ORG_ID"]))
            with httpx.Client(timeout=60, trust_env=False) as client:
                if action == "reconcile":
                    r = client.post(
                        "http://127.0.0.1:18488/reconcile",
                        headers={
                            "Authorization": "Bearer " + s["SHEET_RECONCILE_TOKEN"]
                        },
                    )
                else:
                    suffix = "/status" if action == "status" else ""
                    r = client.get(
                        f"http://sheet-mock:18487/workbooks/{org}{suffix}",
                        headers={
                            "Authorization": "Bearer " + s["SHEET_PROVIDER_TOKEN"]
                        },
                    )
                r.raise_for_status()
                data = r.json()
                if action == "history":
                    data = {
                        "mode": data["mode"],
                        "history": [
                            {k: row.get(k) for k in ("result", "recorded_at")}
                            for row in data["history"][:20]
                        ],
                    }
                print(json.dumps(data))
                return
        if mode == "catering-bridge" and action == "history" and len(sys.argv) == 3:
            s = read(mode)
            org, group = str(UUID(s["organization_id"])), str(UUID(sys.argv[2]))
            with httpx.Client(timeout=5, trust_env=False) as client:
                r = client.get(
                    f"http://catering-mock:8761/v1/organizations/{org}/orders/{group}/history",
                    headers={"Authorization": "Bearer " + s["provider_submit_token"]},
                )
                r.raise_for_status()
                print(json.dumps(r.json()))
                return
        raise ValueError("Unsupported operator action for this service")
    os.umask(0o077)
    if mode.startswith("sheet-"):
        s = read("sheet-provider" if mode == "sheet-mock" else mode)
        keys = {"SHEET_ORG_ID", "SHEET_PROVIDER_TOKEN"}
        if mode == "sheet-bridge":
            keys |= {
                "SHEET_RECONCILE_TOKEN",
                "SHEET_OFFICEFLOW_TOKEN",
                "SHEET_WEBHOOK_SECRET",
            }
            os.environ.update(
                SHEET_OFFICEFLOW_API="http://platform-api:8000/api/v1",
                SHEET_PROVIDER_URL="http://sheet-mock:18487",
            )
        else:
            os.environ["SHEET_MOCK_DB"] = "/var/tmp/officeflow-sheet.sqlite3"
        if set(s) != keys:
            raise ValueError("Invalid secret-file keys")
        os.environ.update({key: s[key] for key in keys})
    import uvicorn

    sys.path.insert(0, "/opt/adapter")
    uvicorn.run(
        entry,
        factory=True,
        host="0.0.0.0",
        port=port,
        access_log=False,
        proxy_headers=False,
        log_level="warning",
    )


if __name__ == "__main__":
    try:
        run()
    except Exception as error:  # noqa: BLE001 - redact exception paths/bodies at the CLI boundary
        print("Operation failed:", type(error).__name__, file=sys.stderr)
        raise SystemExit(1) from None
