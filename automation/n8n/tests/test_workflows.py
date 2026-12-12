"""Checks for the n8n workflow definitions (ADR-0016).

Run from services/platform-api (uses its venv and app code for real signatures):
    .venv/bin/pytest ../../automation/n8n/tests -q
Needs `node` on PATH for the Code-node tests.
"""

import base64
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
WORKFLOWS = sorted((ROOT / "workflows").glob("*.json"))
HARNESS = pathlib.Path(__file__).with_name("harness.js")
# The real OfficeFlow signer is used to produce test signatures.
sys.path.insert(0, str(ROOT.parents[1] / "services" / "platform-api"))
KNOWN_TYPES = {
    "n8n-nodes-base.webhook",
    "n8n-nodes-base.code",
    "n8n-nodes-base.if",
    "n8n-nodes-base.httpRequest",
    "n8n-nodes-base.respondToWebhook",
    "n8n-nodes-base.scheduleTrigger",
    "n8n-nodes-base.emailSend",
}
SECRET_PATTERNS = [
    r"oft_[A-Za-z0-9]",
    r"whsec_[A-Za-z0-9+/]{8}",
    r"Bearer [A-Za-z0-9]",
    r"\"password\"\s*:",
    r"\d{6,}:[A-Za-z0-9_-]{20,}",
]


def load(p):
    return json.loads(p.read_text())


def code_of(wf, name):
    return next(n for n in wf["nodes"] if n["name"] == name)["parameters"]["jsCode"]


def run_js(code, **spec):
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump({"code": code, **spec}, f)
    try:
        out = subprocess.run(
            ["node", str(HARNESS), f.name],
            capture_output=True,
            text=True,  # noqa: S603, S607
            timeout=30,
            check=True,
        ).stdout
    finally:
        os.unlink(f.name)
    return json.loads(out)


def test_there_are_workflows():
    assert len(WORKFLOWS) == 5


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.stem)
def test_structure(path):
    wf = load(path)
    names = [n["name"] for n in wf["nodes"]]
    assert len(names) == len(set(names)), "node names must be unique"
    assert len({n["id"] for n in wf["nodes"]}) == len(names)
    assert {n["type"] for n in wf["nodes"]} <= KNOWN_TYPES
    for src, c in wf["connections"].items():
        assert src in names
        for branch in c["main"]:
            for target in branch:
                assert target["node"] in names
    triggers = [n for n in wf["nodes"] if n["type"].endswith(("webhook", "scheduleTrigger"))]
    assert len(triggers) == 1
    reachable, todo = set(), [triggers[0]["name"]]
    while todo:
        n = todo.pop()
        if n in reachable:
            continue
        reachable.add(n)
        for branch in wf["connections"].get(n, {}).get("main", []):
            todo += [t["node"] for t in branch]
    assert reachable == set(names), f"unreachable nodes: {set(names) - reachable}"
    assert wf["active"] is False  # activated per environment, after credentials exist
    assert wf["settings"]["saveDataSuccessExecution"] == "none"


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.stem)
def test_no_hardcoded_credentials_or_hosts(path):
    raw = path.read_text()
    for pat in SECRET_PATTERNS:
        assert not re.search(pat, raw), pat
    wf = load(path)
    for n in wf["nodes"]:
        url = n["parameters"].get("url", "")
        if url:
            assert url.startswith("={{ $env."), f"{n['name']}: URL must come from env"
        if n["type"] == "n8n-nodes-base.httpRequest" and "OFFICEFLOW_API_URL" in url:
            assert n["credentials"]["httpHeaderAuth"]["name"] == "OfficeFlow API token"


def test_env_vars_are_documented():
    used = set()
    for p in WORKFLOWS:
        used |= set(re.findall(r"\$env\.([A-Z0-9_]+)", p.read_text()))
    readme = (ROOT / "README.md").read_text()
    missing = {v for v in used if v not in readme}
    assert not missing, missing


def test_webhook_workflows_use_raw_body_and_verify_first():
    for p in WORKFLOWS:
        wf = load(p)
        hooks = [n for n in wf["nodes"] if n["type"] == "n8n-nodes-base.webhook"]
        if not hooks:
            continue
        assert hooks[0]["parameters"]["options"]["rawBody"] is True
        assert hooks[0]["parameters"]["responseMode"] == "responseNode"
        first = wf["connections"][hooks[0]["name"]]["main"][0][0]["node"]
        assert first == "Verify signature"


# ------------------------------------------------------------------ Code nodes


def _signed(secret, body: bytes, ts=None, msg_id="msg_1"):
    from app.core.webhooks import sign

    ts = ts or int(time.time())
    return {
        "webhook-id": msg_id,
        "webhook-timestamp": str(ts),
        "webhook-signature": "v1,AAAA " + sign(secret, msg_id, ts, body),
    }


@pytest.fixture
def verify_code():
    return code_of(load(ROOT / "workflows" / "event-announcement.json"), "Verify signature")


SECRET = "whsec_" + base64.b64encode(b"k" * 32).decode()
BODY = json.dumps(
    {"data": {"event_id": "e1"}, "id": "msg_1", "type": "events.event_published"},
    separators=(",", ":"),
    sort_keys=True,
).encode()


def test_signature_verification_accepts_officeflow_signature(verify_code):
    r = run_js(
        verify_code,
        input=[{"headers": _signed(SECRET, BODY)}],
        binary=base64.b64encode(BODY).decode(),
        env={"OFFICEFLOW_WEBHOOK_SECRET": SECRET},
    )
    assert r["ok"], r
    assert r["out"][0]["json"]["type"] == "events.event_published"
    assert r["out"][0]["json"]["duplicate"] is False


@pytest.mark.parametrize(
    "case", ["tampered", "wrong_secret", "stale", "no_secret_env", "missing_headers"]
)
def test_signature_verification_rejects(verify_code, case):
    headers = _signed(SECRET, BODY)
    body, env = BODY, {"OFFICEFLOW_WEBHOOK_SECRET": SECRET}
    if case == "tampered":
        body = BODY.replace(b"e1", b"e2")
    elif case == "wrong_secret":
        env = {"OFFICEFLOW_WEBHOOK_SECRET": "whsec_" + base64.b64encode(b"x" * 32).decode()}
    elif case == "stale":
        headers = _signed(SECRET, BODY, ts=int(time.time()) - 3600)
    elif case == "no_secret_env":
        env = {}
    else:
        headers = {}
    r = run_js(
        verify_code, input=[{"headers": headers}], binary=base64.b64encode(body).decode(), env=env
    )
    assert not r["ok"]


def test_duplicate_detection(verify_code):
    wf = load(ROOT / "workflows" / "event-announcement.json")
    remember = code_of(wf, "Remember delivery")
    store = {}
    r = run_js(remember, nodes={"Verify signature": {"webhook_id": "msg_1"}}, static=store)
    store = r["static"]
    assert store["seenWebhookIds"] == ["msg_1"]
    r = run_js(
        verify_code,
        input=[{"headers": _signed(SECRET, BODY)}],
        static=store,
        binary=base64.b64encode(BODY).decode(),
        env={"OFFICEFLOW_WEBHOOK_SECRET": SECRET},
    )
    assert r["out"][0]["json"]["duplicate"] is True


def test_food_reminder_selects_each_session_once():
    code = code_of(load(ROOT / "workflows" / "food-deadline-reminder.json"), "Closing soon")
    now = time.time()

    def iso(s):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + s))

    sessions = [
        {"id": "a", "title": "Lunch", "status": "OPEN", "deadline_at": iso(1800)},
        {"id": "b", "title": "Later", "status": "OPEN", "deadline_at": iso(7200)},
        {"id": "c", "title": "Closed", "status": "LOCKED", "deadline_at": iso(600)},
    ]
    r = run_js(code, input=sessions)
    assert [o["json"]["id"] for o in r["out"]] == ["a"]
    r = run_js(code, input=sessions, static=r["static"])
    assert r["out"] == []


def test_approval_reminder_counts_without_amounts():
    code = code_of(load(ROOT / "workflows" / "approval-reminder.json"), "Count overdue")
    old = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 2 * 86400))
    new = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 3600))
    page = {"items": [{"submitted_at": old, "amount_minor": 9}, {"submitted_at": new}]}
    r = run_js(code, input=[page])
    assert r["out"] == [{"json": {"waiting": 1}}]


def test_failure_digest_summarizes_counts_only():
    code = code_of(load(ROOT / "workflows" / "integration-failure-digest.json"), "Summarize")
    r = run_js(
        code,
        nodes={
            "Dead outbox deliveries": {
                "total": 2,
                "items": [{"event_type": "a.b", "payload": {"secret": "x"}}, {"event_type": "a.b"}],
            },
            "Open calendar issues": {"total": 1, "items": []},
        },
    )
    out = r["out"][0]["json"]
    assert out["total"] == 3 and "a.b: 2" in out["text"] and "secret" not in out["text"]
