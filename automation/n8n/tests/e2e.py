"""End-to-end: the real n8n service exactly as docker-compose.yml ships it
(secret files, env-access setting, memory and CPU limits) runs the two webhook
workflows against mock OfficeFlow and Mailpit. Needs Docker. Run from
services/platform-api:

    uv run python ../../automation/n8n/tests/e2e.py

Starts a throwaway Compose project (postgres, n8n, mailpit), imports the
credentials and workflows, publishes them and sends signed webhooks:
announcement: valid -> 204 and one chat post; same id again -> 204, no second
post; bad signature -> 401. Vendor order: valid -> 204 and one e-mail; same id
again -> no second e-mail. Removes the project. Exit code 0 on success.
"""

import base64
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / "services" / "platform-api"))
from app.core.webhooks import sign  # noqa: E402

PROJECT = f"officeflow-n8ne2e-{uuid.uuid4().hex[:6]}"
MOCK_PORT = 9920
SECRET = "whsec_" + base64.b64encode(b"e" * 32).decode()
TOKEN = "oft_e2e"


def override(tmp: pathlib.Path) -> str:
    """Only addresses and published ports differ from the shipped service."""
    return f"""
services:
  postgres:
    ports: !override []
  n8n:
    ports: !override ["127.0.0.1::5678"]
    extra_hosts: ["host.docker.internal:host-gateway"]
    environment:
      OFFICEFLOW_API_URL: http://host.docker.internal:{MOCK_PORT}/api/v1
      OFFICEFLOW_CHAT_WEBHOOK_URL: http://host.docker.internal:{MOCK_PORT}/chat
    volumes:
      - {tmp.as_posix()}:/e2e:ro
  mailpit:
    ports: !override ["127.0.0.1::8025"]
"""


def environment() -> dict:
    env = dict(os.environ)
    # The shell wins over infrastructure/compose/.env, so a developer's own
    # settings cannot leak into the test.
    env.update(
        POSTGRES_USER="officeflow",
        POSTGRES_PASSWORD="e2e-postgres",  # noqa: S106
        AI_DB_PASSWORD="e2e-ai",  # noqa: S106
        N8N_DB_PASSWORD="e2e-n8n",  # noqa: S106
        N8N_ENCRYPTION_KEY="e2e-only-key-0123456789",
        N8N_BLOCK_ENV_ACCESS_IN_NODE="",
        OFFICEFLOW_N8N_WEBHOOK_SECRET="",
        OFFICEFLOW_EVENTS_WEBHOOK_SECRET=SECRET,
        OFFICEFLOW_FOOD_WEBHOOK_SECRET=SECRET,
        OFFICEFLOW_TIMEZONE="Europe/Kyiv",
        OFFICEFLOW_AUTOMATION_FROM_EMAIL="automation@example.com",
        OFFICEFLOW_PROCUREMENT_EMAIL="procurement@example.com",
        OFFICEFLOW_OPS_EMAIL="ops@example.com",
    )
    return env


def run(cmd, env=None, check=True, timeout=600):
    r = subprocess.run(  # noqa: S603
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env,
        timeout=timeout, check=False,
    )  # fmt: skip
    if check and r.returncode != 0:
        raise SystemExit(f"{' '.join(cmd)} failed:\n{r.stdout}\n{r.stderr}")
    return r


def get_json(url):
    with urllib.request.urlopen(url, timeout=10) as r:  # noqa: S310
        return json.loads(r.read())


def post(url: str, body: bytes, headers: dict) -> int:
    req = urllib.request.Request(  # noqa: S310
        url, data=body, headers={"Content-Type": "application/json", **headers}
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def signed(msg_id: str, kind: str, data: dict) -> tuple[bytes, dict]:
    body = json.dumps(
        {"data": data, "id": msg_id, "type": kind}, separators=(",", ":"), sort_keys=True
    ).encode()
    ts = int(time.time())
    return body, {
        "webhook-id": msg_id,
        "webhook-timestamp": str(ts),
        "webhook-signature": sign(SECRET, msg_id, ts, body),
    }


def prepare_probes(tmp: pathlib.Path) -> None:
    """Only test copies get manual webhook entrypoints instead of waiting for cron."""
    folder = tmp / "probes"
    folder.mkdir()
    for name in ("approval-reminder", "food-deadline-reminder", "integration-failure-digest"):
        workflow = json.loads(
            (HERE.parent / "workflows" / f"{name}.json").read_text(encoding="utf8")
        )
        trigger = next(n for n in workflow["nodes"] if n["type"].endswith(".scheduleTrigger"))
        trigger.update(
            type="n8n-nodes-base.webhook",
            typeVersion=2,
            webhookId=str(uuid.uuid4()),
            parameters={
                "httpMethod": "POST",
                "path": name,
                "responseMode": "onReceived",
                "options": {},
            },
        )
        (folder / f"{name}.json").write_text(json.dumps(workflow))
    # A separate failing workflow invokes the original error trigger via n8n itself.
    trigger = {
        "type": "n8n-nodes-base.webhook",
        "typeVersion": 2,
        "webhookId": str(uuid.uuid4()),
        "parameters": {
            "httpMethod": "POST",
            "path": "probe-error",
            "responseMode": "onReceived",
            "options": {},
        },
        "name": "Probe",
        "position": [0, 0],
        "id": str(uuid.uuid4()),
    }
    fail = {
        "type": "n8n-nodes-base.stopAndError",
        "typeVersion": 1,
        "name": "Fail",
        "position": [300, 0],
        "id": str(uuid.uuid4()),
        "parameters": {"errorType": "errorMessage", "errorMessage": "Controlled failure"},
    }
    handler = json.loads(
        (HERE.parent / "workflows/error-dlq-handler.json").read_text(encoding="utf8")
    )
    fixture = {
        "name": "OfficeFlow - probe failure",
        "id": "0000testerror123",
        "nodes": [trigger, fail],
        "settings": {"executionOrder": "v1", "errorWorkflow": handler["id"]},
        "active": False,
        "connections": {"Probe": {"main": [[{"node": "Fail", "type": "main", "index": 0}]]}},
    }
    (folder / "failure.json").write_text(json.dumps(fixture))


def main() -> int:
    env = environment()
    mock = subprocess.Popen(  # noqa: S603
        [sys.executable, str(HERE / "mock_officeflow.py")],
        env=dict(os.environ, MOCK_PORT=str(MOCK_PORT), MOCK_HOST="0.0.0.0"),  # noqa: S104
    )
    tmp = pathlib.Path(tempfile.mkdtemp())
    (tmp / "creds.json").write_text(
        json.dumps(
            [
                {
                    "id": "officeflow-api",
                    "name": "OfficeFlow API token",
                    "type": "httpHeaderAuth",
                    "data": {"name": "Authorization", "value": f"Bearer {TOKEN}"},
                },
                {
                    "id": "officeflow-smtp",
                    "name": "OfficeFlow SMTP",
                    "type": "smtp",
                    "data": {
                        "host": "mailpit",
                        "port": 1025,
                        "secure": False,
                        "disableStartTls": True,
                        "user": "",
                        "password": "",
                    },
                },
            ]
        )
    )
    tmp.chmod(0o755)
    (tmp / "creds.json").chmod(0o644)
    (tmp / "override.yml").write_text(override(tmp))
    extended = "--extended" in sys.argv
    if extended:
        prepare_probes(tmp)
    compose = [
        "docker", "compose", "-p", PROJECT,
        "-f", str(ROOT / "infrastructure/compose/docker-compose.yml"),
        "-f", str(tmp / "override.yml"),
        "--profile", "automation", "--profile", "mail",
    ]  # fmt: skip

    def n8n(*args, check=True):
        return run([*compose, "exec", "-T", "n8n", "n8n", *args], env, check)

    def port(service, container_port):
        out = run([*compose, "port", service, str(container_port)], env).stdout.strip()
        return int(out.rsplit(":", 1)[1])

    def wait_ready():
        for _ in range(120):
            try:
                url = f"http://127.0.0.1:{port('n8n', 5678)}/healthz/readiness"
                urllib.request.urlopen(url, timeout=3)  # noqa: S310
                return
            except Exception:  # noqa: BLE001
                time.sleep(2)
        raise SystemExit("n8n did not become ready")

    try:
        run([*compose, "up", "-d", "--wait", "postgres", "n8n", "mailpit"], env)
        wait_ready()
        print(n8n("import:credentials", "--input=/e2e/creds.json").stdout.strip()[-200:])
        print(n8n("import:workflow", "--separate", "--input=/workflows").stdout.strip()[-200:])
        names = ["event announcement", "vendor order"]
        if extended:
            n8n("import:workflow", "--separate", "--input=/e2e/probes")
            names += [
                "approval reminder",
                "food deadline",
                "integration failure",
                "error dlq",
                "probe failure",
            ]
        listed = n8n("list:workflow").stdout
        for name in names:
            wid = next(line.split("|")[0] for line in listed.splitlines() if name in line.lower())
            n8n("publish:workflow", f"--id={wid}")
        run([*compose, "restart", "n8n"], env)
        wait_ready()
        time.sleep(5)
        base = f"http://127.0.0.1:{port('n8n', 5678)}/webhook"
        mail = f"http://127.0.0.1:{port('mailpit', 8025)}/api/v1/messages"
        results = {}

        event_id = "11111111-1111-4111-8111-111111111111"
        body, good = signed("m1", "events.event_published", {"event_id": event_id})
        results["valid"] = post(f"{base}/officeflow-events", body, good)
        time.sleep(1)
        results["duplicate"] = post(f"{base}/officeflow-events", body, good)
        bad = dict(good, **{"webhook-signature": "v1," + base64.b64encode(b"x" * 32).decode()})
        results["bad_signature"] = post(f"{base}/officeflow-events", body, bad)

        group = "33333333-3333-4333-8333-333333333333"
        body, good = signed("f1", "food.group_submitted", {"group_id": group})
        results["food"] = post(f"{base}/officeflow-food", body, good)
        time.sleep(1)
        results["food_duplicate"] = post(f"{base}/officeflow-food", body, good)
        time.sleep(2)

        rec = get_json(f"http://127.0.0.1:{MOCK_PORT}/_received")
        chats = [r["chat"]["text"] for r in rec if "chat" in r]
        subjects = [m["Subject"] for m in get_json(mail)["messages"]]
        print("statuses:", results)
        print("mock received:", rec)
        print("e-mails:", subjects)
        ok = (
            results
            == {
                "valid": 204,
                "duplicate": 204,
                "bad_signature": 401,
                "food": 204,
                "food_duplicate": 204,
            }
            and chats == ["New event: Summer party (2026-07-01 18:00)"]
            and subjects == [f"OfficeFlow food order {group}"]
            and not any("unauthorized" in r for r in rec)
        )
        if ok and extended:
            for route in (
                "approval-reminder",
                "food-deadline-reminder",
                "integration-failure-digest",
                "probe-error",
            ):
                if post(f"{base}/{route}", b"{}", {}) not in (200, 204):
                    raise RuntimeError(f"Failed to trigger {route}")
            for _ in range(30):
                rec = get_json(f"http://127.0.0.1:{MOCK_PORT}/_received")
                chats = [r["chat"]["text"] for r in rec if "chat" in r]
                subjects = [m["Subject"] for m in get_json(mail)["messages"]]
                if len(chats) >= 3 and len(subjects) >= 3:
                    break
                time.sleep(1)
            print("Extended chat and mail:", chats, subjects)
            ok = (
                len(chats) == 3
                and len(subjects) == 3
                and any("1 finance request" in c for c in chats)
                and any("Probe lunch" in c for c in chats)
                and any("3 integration failures" in s for s in subjects)
                and any("DLQ alert" in s for s in subjects)
                and not any("unauthorized" in r for r in rec)
            )
        if not ok:
            print(run([*compose, "logs", "--tail=80", "n8n"], env, check=False).stdout)
        print("E2E", "PASSED" if ok else "FAILED")
        return 0 if ok else 1
    finally:
        run([*compose, "down", "-v", "--remove-orphans"], env, check=False)
        mock.terminate()


if __name__ == "__main__":
    sys.exit(main())
