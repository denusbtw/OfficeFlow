"""End-to-end: the real n8n image runs the event-announcement workflow against
mock services. Needs Docker. Run from services/platform-api:

    .venv/bin/python ../../automation/n8n/tests/e2e.py

Steps: start mock_officeflow.py, start n8n (host network, throwaway SQLite),
import credentials + workflows, activate, then send signed webhooks:
valid -> 204 and one chat post; same id again -> 204, no second post;
bad signature -> error status, no post. Exit code 0 on success.
"""

import base64
import json
import pathlib
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
WF_DIR = HERE.parent / "workflows"
sys.path.insert(0, str(HERE.parents[2] / "services" / "platform-api"))
from app.core.webhooks import sign  # noqa: E402

IMAGE = "n8nio/n8n:3.5.6"
NAME = "officeflow-n8n-e2e"
SECRET = "whsec_" + base64.b64encode(b"e" * 32).decode()
TOKEN = "oft_e2e"


def sh(*args, check=True):
    r = subprocess.run(args, capture_output=True, text=True)  # noqa: S603
    if check and r.returncode != 0:
        raise SystemExit(f"{' '.join(args)} failed:\n{r.stdout}\n{r.stderr}")
    return r


def n8n(*args, check=True):
    return sh("docker", "exec", NAME, "n8n", *args, check=check)


def post(body: bytes, headers: dict) -> int:
    req = urllib.request.Request(
        "http://127.0.0.1:5678/webhook/officeflow-events",
        data=body,
        headers={"Content-Type": "application/json", **headers},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def received():
    with urllib.request.urlopen("http://127.0.0.1:9920/_received", timeout=5) as r:  # noqa: S310
        return json.loads(r.read())


def start_and_wait() -> bool:
    sh("docker", "exec", "-d", NAME, "sh", "-c", "n8n start > /tmp/n8n.log 2>&1")
    for _ in range(90):
        try:
            urllib.request.urlopen("http://127.0.0.1:5678/healthz/readiness", timeout=2)  # noqa: S310
            return True
        except Exception:  # noqa: BLE001
            time.sleep(2)
    print(sh("docker", "exec", NAME, "tail", "-50", "/tmp/n8n.log").stdout)
    return False


def stop() -> None:
    sh("docker", "exec", NAME, "sh", "-c", "kill $(pgrep -f 'n8n start') ; sleep 3", check=False)
    for _ in range(30):
        try:
            urllib.request.urlopen("http://127.0.0.1:5678/healthz", timeout=1)  # noqa: S310
            time.sleep(1)
        except Exception:  # noqa: BLE001
            return


def main() -> int:
    mock = subprocess.Popen([sys.executable, str(HERE / "mock_officeflow.py")])  # noqa: S603
    tmp = pathlib.Path(tempfile.mkdtemp())
    (tmp / "creds.json").write_text(
        json.dumps(
            [
                {
                    "id": "officeflow-api",
                    "name": "OfficeFlow API token",
                    "type": "httpHeaderAuth",
                    "data": {"name": "Authorization", "value": f"Bearer {TOKEN}"},
                }
            ]
        )
    )
    tmp.chmod(0o755)
    (tmp / "creds.json").chmod(0o644)
    sh("docker", "rm", "-f", NAME, check=False)
    try:
        sh(
            "docker",
            "run",
            "-d",
            "--name",
            NAME,
            "--network",
            "host",
            "-e",
            "N8N_ENCRYPTION_KEY=e2e-only-key-0123456789",
            "-e",
            "NODE_FUNCTION_ALLOW_BUILTIN=crypto",
            "-e",
            "N8N_BLOCK_ENV_ACCESS_IN_NODE=false",
            "-e",
            "N8N_DIAGNOSTICS_ENABLED=false",
            "-e",
            "N8N_LISTEN_ADDRESS=127.0.0.1",
            "-e",
            "OFFICEFLOW_API_URL=http://127.0.0.1:9920/api/v1",
            "-e",
            f"OFFICEFLOW_WEBHOOK_SECRET={SECRET}",
            "-e",
            "OFFICEFLOW_CHAT_WEBHOOK_URL=http://127.0.0.1:9920/chat",
            "-e",
            "OFFICEFLOW_TIMEZONE=Europe/Kyiv",
            "-v",
            f"{WF_DIR}:/workflows:ro",
            "-v",
            f"{tmp}:/e2e:ro",
            "--entrypoint",
            "sh",
            IMAGE,
            "-c",
            "sleep 3600",
        )
        # First start bootstraps n8n's own encryption keys in its database.
        if not start_and_wait():
            return 1
        stop()
        print(n8n("import:credentials", "--input=/e2e/creds.json").stdout.strip()[-200:])
        print(n8n("import:workflow", "--separate", "--input=/workflows").stdout.strip()[-200:])
        listed = n8n("list:workflow").stdout
        print(listed.strip())
        wid = next(
            line.split("|")[0] for line in listed.splitlines() if "event announcement" in line
        )
        act = n8n("publish:workflow", f"--id={wid}", check=False)
        if act.returncode != 0:
            act = n8n("update:workflow", f"--id={wid}", "--active=true")
        print("activate:", (act.stdout + act.stderr).strip()[-300:])
        if not start_and_wait():
            return 1
        time.sleep(3)
        event_id = "11111111-1111-4111-8111-111111111111"
        body = json.dumps(
            {"data": {"event_id": event_id}, "id": "m1", "type": "events.event_published"},
            separators=(",", ":"),
            sort_keys=True,
        ).encode()
        ts = int(time.time())
        good = {
            "webhook-id": "m1",
            "webhook-timestamp": str(ts),
            "webhook-signature": sign(SECRET, "m1", ts, body),
        }
        results = {"valid": post(body, good)}
        time.sleep(1)
        results["duplicate"] = post(body, good)
        bad = dict(good, **{"webhook-signature": "v1," + base64.b64encode(b"x" * 32).decode()})
        other_id = b"22222222-2222-4222-8222-222222222222"
        results["bad_signature"] = post(body.replace(event_id.encode(), other_id), bad)
        time.sleep(1)
        rec = received()
        chats = [r["chat"]["text"] for r in rec if "chat" in r]
        print("statuses:", results)
        print("mock received:", rec)
        ok = (
            results["valid"] == 204
            and results["duplicate"] == 204
            and results["bad_signature"] == 401
            and chats == ["New event: Summer party (2026-07-01 18:00)"]
            and not any("unauthorized" in r for r in rec)
        )
        if not ok:
            print(sh("docker", "exec", NAME, "tail", "-80", "/tmp/n8n.log").stdout)
        print("E2E", "PASSED" if ok else "FAILED")
        return 0 if ok else 1
    finally:
        sh("docker", "rm", "-f", NAME, check=False)
        mock.terminate()


if __name__ == "__main__":
    sys.exit(main())
