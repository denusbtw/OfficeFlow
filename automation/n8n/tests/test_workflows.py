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
    "n8n-nodes-base.errorTrigger",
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
    assert len(WORKFLOWS) == 6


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
    triggers = [
        n for n in wf["nodes"] if n["type"].endswith(("webhook", "scheduleTrigger", "errorTrigger"))
    ]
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
    assert wf["meta"]["officeflow"]["version"] == "1.1.0"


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


def test_webhook_workflows_use_raw_body_verify_first_and_stay_within_timeout():
    for p in WORKFLOWS:
        wf = load(p)
        hooks = [n for n in wf["nodes"] if n["type"] == "n8n-nodes-base.webhook"]
        if not hooks:
            continue
        assert hooks[0]["parameters"]["options"]["rawBody"] is True
        assert hooks[0]["parameters"]["responseMode"] == "responseNode"
        first = wf["connections"][hooks[0]["name"]]["main"][0][0]["node"]
        assert first == "Verify signature"
        # Bad signature must route to an explicit error responder instead of returning 500.
        assert "Signature valid?" in wf["connections"]
        assert "Respond error" in {n["name"] for n in wf["nodes"]}
        # Outbound sync HTTP & SMTP calls inside webhook handlers must not retry and must stay
        # bounded so worst-case execution stays within the 5s webhook delivery timeout.
        total_timeout_ms = 0
        for n in wf["nodes"]:
            if n["type"] in ("n8n-nodes-base.httpRequest", "n8n-nodes-base.emailSend"):
                assert n.get("retryOnFail") is False, f"{p.stem}/{n['name']} must not retry"
                timeout = n["parameters"].get("options", {}).get("timeout")
                assert isinstance(timeout, int) and 0 < timeout <= 2500, (
                    f"{p.stem}/{n['name']} missing bounded timeout <= 2500ms"
                )
                total_timeout_ms += timeout
        assert total_timeout_ms <= 5000, (
            f"{p.stem}: total worst-case timeout {total_timeout_ms}ms > 5000ms"
        )


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.stem)
def test_all_http_and_email_nodes_have_bounded_timeouts(path):
    wf = load(path)
    for n in wf["nodes"]:
        if n["type"] in ("n8n-nodes-base.httpRequest", "n8n-nodes-base.emailSend"):
            timeout = n["parameters"].get("options", {}).get("timeout")
            assert isinstance(timeout, int) and 0 < timeout <= 15000, (
                f"{path.stem}/{n['name']} must declare an explicit bounded options.timeout"
            )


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
def verify_events_code():
    return code_of(load(ROOT / "workflows" / "event-announcement.json"), "Verify signature")


@pytest.fixture
def verify_food_code():
    return code_of(load(ROOT / "workflows" / "vendor-order-preparation.json"), "Verify signature")


SECRET = "whsec_" + base64.b64encode(b"k" * 32).decode()
SECRET_NEW = "whsec_" + base64.b64encode(b"n" * 32).decode()
EVENT_ID = "11111111-1111-4111-8111-111111111111"
GROUP_ID = "22222222-2222-4222-8222-222222222222"
BODY = json.dumps(
    {"data": {"event_id": EVENT_ID}, "id": "msg_1", "type": "events.event_published"},
    separators=(",", ":"),
    sort_keys=True,
).encode()
FOOD_BODY = json.dumps(
    {"data": {"group_id": GROUP_ID}, "id": "msg_2", "type": "food.group_submitted"},
    separators=(",", ":"),
    sort_keys=True,
).encode()


def test_signature_verification_accepts_officeflow_signature(verify_events_code):
    r = run_js(
        verify_events_code,
        input=[{"headers": _signed(SECRET, BODY)}],
        binary=base64.b64encode(BODY).decode(),
        env={"OFFICEFLOW_WEBHOOK_SECRET": SECRET},
    )
    assert r["ok"], r
    out = r["out"][0]["json"]
    assert out["valid"] is True
    assert out["type"] == "events.event_published"
    assert out["duplicate"] is False


def test_per_workflow_secret_and_dual_secret_rotation(verify_events_code, verify_food_code):
    # Per-workflow secret takes precedence and supports comma-separated dual-secret rotation.
    r_old = run_js(
        verify_events_code,
        input=[{"headers": _signed(SECRET, BODY)}],
        binary=base64.b64encode(BODY).decode(),
        env={"OFFICEFLOW_EVENTS_WEBHOOK_SECRET": f"{SECRET_NEW}, {SECRET}"},
    )
    assert r_old["ok"] and r_old["out"][0]["json"]["valid"] is True

    r_new = run_js(
        verify_food_code,
        input=[{"headers": _signed(SECRET_NEW, FOOD_BODY, msg_id="msg_2")}],
        binary=base64.b64encode(FOOD_BODY).decode(),
        env={"OFFICEFLOW_FOOD_WEBHOOK_SECRET": f"{SECRET_NEW},{SECRET}"},
    )
    assert r_new["ok"] and r_new["out"][0]["json"]["valid"] is True


@pytest.mark.parametrize(
    "case",
    ["tampered", "wrong_secret", "stale", "no_secret_env", "missing_headers", "bad_version_prefix"],
)
def test_signature_verification_rejects_with_401(verify_events_code, case):
    headers = _signed(SECRET, BODY)
    body, env = BODY, {"OFFICEFLOW_WEBHOOK_SECRET": SECRET}
    if case == "tampered":
        body = BODY.replace(EVENT_ID.encode(), b"33333333-3333-4333-8333-333333333333")
    elif case == "wrong_secret":
        env = {"OFFICEFLOW_WEBHOOK_SECRET": "whsec_" + base64.b64encode(b"x" * 32).decode()}
    elif case == "stale":
        headers = _signed(SECRET, BODY, ts=int(time.time()) - 3600)
    elif case == "no_secret_env":
        env = {}
    elif case == "bad_version_prefix":
        headers["webhook-signature"] = headers["webhook-signature"].replace("v1,", "v2,")
    else:
        headers = {}
    r = run_js(
        verify_events_code,
        input=[{"headers": headers}],
        binary=base64.b64encode(body).decode(),
        env=env,
    )
    assert r["ok"], r
    out = r["out"][0]["json"]
    assert out["valid"] is False and out["status"] == 401


def test_invalid_uuid_is_rejected_before_api_interpolation(verify_events_code, verify_food_code):
    bad_ev = json.dumps(
        {"data": {"event_id": "../admin"}, "id": "m1", "type": "events.event_published"},
        separators=(",", ":"),
        sort_keys=True,
    ).encode()
    r1 = run_js(
        verify_events_code,
        input=[{"headers": _signed(SECRET, bad_ev, msg_id="m1")}],
        binary=base64.b64encode(bad_ev).decode(),
        env={"OFFICEFLOW_EVENTS_WEBHOOK_SECRET": SECRET},
    )
    assert r1["ok"] and r1["out"][0]["json"]["valid"] is False
    assert r1["out"][0]["json"]["status"] == 400

    bad_grp = json.dumps(
        {"data": {"group_id": "not-a-uuid"}, "id": "m2", "type": "food.group_submitted"},
        separators=(",", ":"),
        sort_keys=True,
    ).encode()
    r2 = run_js(
        verify_food_code,
        input=[{"headers": _signed(SECRET, bad_grp, msg_id="m2")}],
        binary=base64.b64encode(bad_grp).decode(),
        env={"OFFICEFLOW_FOOD_WEBHOOK_SECRET": SECRET},
    )
    assert r2["ok"] and r2["out"][0]["json"]["valid"] is False
    assert r2["out"][0]["json"]["status"] == 400


def test_duplicate_detection(verify_events_code):
    wf = load(ROOT / "workflows" / "event-announcement.json")
    remember = code_of(wf, "Remember delivery")
    store = {}
    r = run_js(remember, nodes={"Verify signature": {"webhook_id": "msg_1"}}, static=store)
    store = r["static"]
    assert store["seenWebhookIds"] == ["msg_1"]
    r = run_js(
        verify_events_code,
        input=[{"headers": _signed(SECRET, BODY)}],
        static=store,
        binary=base64.b64encode(BODY).decode(),
        env={"OFFICEFLOW_WEBHOOK_SECRET": SECRET},
    )
    assert r["out"][0]["json"]["valid"] is True
    assert r["out"][0]["json"]["duplicate"] is True


@pytest.mark.parametrize(
    ("wf_file", "body_bytes", "env_key"),
    [
        ("event-announcement.json", BODY, "OFFICEFLOW_EVENTS_WEBHOOK_SECRET"),
        ("vendor-order-preparation.json", FOOD_BODY, "OFFICEFLOW_FOOD_WEBHOOK_SECRET"),
    ],
)
def test_concurrent_retry_inflight_deduplication_and_error_recovery(wf_file, body_bytes, env_key):
    wf = load(ROOT / "workflows" / wf_file)
    verify = code_of(wf, "Verify signature")
    remember = code_of(wf, "Remember delivery")
    clear = code_of(wf, "Clear in-flight")
    headers = _signed(SECRET, body_bytes, msg_id="msg_inflight_1")
    b64 = base64.b64encode(body_bytes).decode()

    # 1. First delivery: accepted and recorded immediately in store.inFlight.
    r1 = run_js(verify, input=[{"headers": headers}], binary=b64, env={env_key: SECRET})
    assert r1["ok"] and r1["out"][0]["json"]["valid"] is True
    assert r1["out"][0]["json"]["duplicate"] is False
    assert "msg_inflight_1" in r1["static"]["inFlight"]

    # 2. Concurrent retry while first delivery is still running: deduplicated!
    r2 = run_js(
        verify,
        input=[{"headers": headers}],
        static=r1["static"],
        binary=b64,
        env={env_key: SECRET},
    )
    assert r2["ok"] and r2["out"][0]["json"]["valid"] is True
    assert r2["out"][0]["json"]["duplicate"] is True

    # 3. If downstream fails, Clear in-flight releases the lock so the next retry runs.
    r_err = run_js(
        clear,
        input=[{"error": "upstream 503"}],
        nodes={"Verify signature": {"webhook_id": "msg_inflight_1"}},
        static=r2["static"],
    )
    assert r_err["ok"]
    assert "msg_inflight_1" not in r_err["static"]["inFlight"]

    r3 = run_js(
        verify,
        input=[{"headers": headers}],
        static=r_err["static"],
        binary=b64,
        env={env_key: SECRET},
    )
    assert r3["ok"] and r3["out"][0]["json"]["duplicate"] is False
    assert "msg_inflight_1" in r3["static"]["inFlight"]

    # 4. On success, Remember delivery moves id from inFlight to seenWebhookIds.
    r_done = run_js(
        remember,
        nodes={"Verify signature": {"webhook_id": "msg_inflight_1"}},
        static=r3["static"],
    )
    assert "msg_inflight_1" not in r_done["static"]["inFlight"]
    assert "msg_inflight_1" in r_done["static"]["seenWebhookIds"]


def test_dlq_handler_inflight_deduplication():
    wf = load(ROOT / "workflows" / "error-dlq-handler.json")
    sanitize = code_of(wf, "Sanitize error")
    remember = code_of(wf, "Remember delivery")
    clear = code_of(wf, "Clear in-flight")
    err_item = [
        {
            "workflow": {"name": "OfficeFlow - event announcement"},
            "execution": {
                "id": "exec-99",
                "webhook_id": "wh-99",
                "lastNodeExecuted": "Get event",
                "error": {"message": "502 Bad Gateway"},
            },
        }
    ]
    r1 = run_js(sanitize, input=err_item)
    assert r1["ok"] and r1["out"][0]["json"]["duplicate"] is False
    assert "wh-99" in r1["static"]["inFlight"]

    r2 = run_js(sanitize, input=err_item, static=r1["static"])
    assert r2["ok"] and r2["out"][0]["json"]["duplicate"] is True

    r_clear = run_js(clear, nodes={"Sanitize error": {"webhook_id": "wh-99"}}, static=r2["static"])
    assert "wh-99" not in r_clear["static"]["inFlight"]

    r3 = run_js(sanitize, input=err_item, static=r_clear["static"])
    assert r3["ok"] and r3["out"][0]["json"]["duplicate"] is False

    r_rem = run_js(remember, nodes={"Sanitize error": {"webhook_id": "wh-99"}}, static=r3["static"])
    assert "wh-99" not in r_rem["static"]["inFlight"]
    assert "wh-99" in r_rem["static"]["seenWebhookIds"]


def test_food_reminder_filters_org_audience_and_remembers_only_after_post():
    wf = load(ROOT / "workflows" / "food-deadline-reminder.json")
    closing = code_of(wf, "Closing soon")
    remember = code_of(wf, "Remember reminded")
    now = time.time()

    def iso(s):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + s))

    sessions = [
        {
            "id": "a",
            "title": "Org Lunch",
            "status": "OPEN",
            "audience": "ORGANIZATION",
            "deadline_at": iso(1800),
        },
        {
            "id": "dept1",
            "title": "R&D Private Lunch",
            "status": "OPEN",
            "audience": "DEPARTMENT",
            "deadline_at": iso(1200),
        },
        {
            "id": "b",
            "title": "Later",
            "status": "OPEN",
            "audience": "ORGANIZATION",
            "deadline_at": iso(7200),
        },
        {
            "id": "c",
            "title": "Closed",
            "status": "LOCKED",
            "audience": "ORGANIZATION",
            "deadline_at": iso(600),
        },
    ]
    r1 = run_js(closing, input=sessions)
    assert [o["json"]["id"] for o in r1["out"]] == ["a"], "must exclude DEPARTMENT sessions"
    assert r1["static"].get("remindedSessions") is None, "must NOT mark reminded before Post"

    # Simulate Post reminder succeeding -> Remember reminded records the session id.
    r_rem = run_js(
        remember,
        nodes={"Closing soon": [o["json"] for o in r1["out"]]},
        static=r1["static"],
    )
    assert r_rem["static"]["remindedSessions"] == ["a"]

    # Next poll skips already-reminded session.
    r2 = run_js(closing, input=sessions, static=r_rem["static"])
    assert r2["out"] == []


def test_approval_reminder_counts_pending_and_partially_approved():
    wf = load(ROOT / "workflows" / "approval-reminder.json")
    code = code_of(wf, "Count overdue")
    old = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 2 * 86400))
    new = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 3600))
    r = run_js(
        code,
        nodes={
            "Pending requests": {
                "items": [
                    {"id": "r1", "submitted_at": old, "amount_minor": 9},
                    {"id": "r2", "submitted_at": new},
                ]
            },
            "Partially approved requests": {
                "items": [
                    {"id": "r3", "submitted_at": old, "amount_minor": 50000},
                ]
            },
        },
    )
    assert r["out"] == [{"json": {"waiting": 2}}]


def test_failure_digest_includes_webhooks_retries_smtp_and_deduplicates():
    wf = load(ROOT / "workflows" / "integration-failure-digest.json")
    smtp = next(n for n in wf["nodes"] if n["name"] == "E-mail operations")
    assert smtp.get("retryOnFail") is True
    summarize = code_of(wf, "Summarize")
    remember = code_of(wf, "Remember digest")

    nodes = {
        "Dead outbox deliveries": {
            "total": 2,
            "items": [{"event_type": "a.b", "payload": {"secret": "x"}}, {"event_type": "a.b"}],
        },
        "Open calendar issues": {"total": 1, "items": []},
    }
    wh_deliveries = [
        {"total": 3, "items": [{"event_type": "events.event_published"}] * 3},
    ]
    r1 = run_js(summarize, input=wh_deliveries, nodes=nodes)
    out1 = r1["out"][0]["json"]
    assert out1["total"] == 6
    assert out1["changed"] is True
    assert "a.b: 2" in out1["text"]
    assert "Dead webhook deliveries: 3" in out1["text"]
    assert "secret" not in out1["text"]

    # Remember digest after SMTP succeeds.
    rem = run_js(remember, nodes={"Summarize": out1}, static=r1["static"])
    # Same failure snapshot next hour -> deduplicated (changed == False).
    r2 = run_js(summarize, input=wh_deliveries, nodes=nodes, static=rem["static"])
    assert r2["out"][0]["json"]["changed"] is False


def test_error_dlq_handler_redacts_secrets():
    wf = load(ROOT / "workflows" / "error-dlq-handler.json")
    code = code_of(wf, "Sanitize error")
    r = run_js(
        code,
        input=[
            {
                "workflow": {"name": "OfficeFlow - event announcement"},
                "execution": {
                    "id": "exec-42",
                    "lastNodeExecuted": "Get event",
                    "error": {
                        "message": "401 Bearer oft_secret12345 oft_ab-c_tail6789 whsec_abcd1234=="
                    },
                },
            }
        ],
    )
    assert r["ok"], r
    text = r["out"][0]["json"]["text"]
    assert "oft_secret12345" not in text
    assert "tail6789" not in text  # tokens contain - and _
    assert "whsec_abcd1234==" not in text
    assert "[REDACTED]" in text


# ------------------------------------------------------------------ shipped deployment

REPO = ROOT.parents[1]


def _compose_n8n_block() -> str:
    text = (REPO / "infrastructure/compose/docker-compose.yml").read_text(encoding="utf-8")
    start = text.index("\n  n8n:\n")
    return text[start : text.index("\nsecrets:\n", start)]


def test_shipped_compose_lets_workflows_read_env():
    """Every workflow reads $env; with access blocked none of them can run."""
    assert "N8N_BLOCK_ENV_ACCESS_IN_NODE:-false}" in _compose_n8n_block()
    values = (REPO / "infrastructure/kubernetes/helm/officeflow/values.yaml").read_text()
    assert 'N8N_BLOCK_ENV_ACCESS_IN_NODE: "false"' in values


def test_n8n_credentials_are_never_environment_variables():
    """Env access is only safe while the database password and key are files."""
    block = _compose_n8n_block()
    for name in ("DB_POSTGRESDB_PASSWORD", "N8N_ENCRYPTION_KEY"):
        assert f"{name}_FILE: /run/secrets/" in block
        assert not re.search(rf"^\s+{name}:", block, re.M), name


def test_every_alert_says_who_acts_and_how():
    text = (REPO / "infrastructure/monitoring/prometheus/alerts.yml").read_text(encoding="utf-8")
    for alert in text.split("- alert: ")[1:]:
        for key in ("severity:", "owner:", "runbook:"):
            assert key in alert, (alert.splitlines()[0], key)
