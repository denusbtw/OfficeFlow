"""Offline evaluation: `python -m app.evaluations.run [--out report.json]`.

Runs the knowledge and agent cases end to end through the HTTP API against the
in-memory sandbox platform, with whatever LLM_PROVIDER / EMBEDDING_PROVIDER are
configured (fake for CI, ollama on the GPU host). The report states the provider,
so a fake run is never mistaken for a model evaluation. It needs AI_DATABASE_URL
pointing at a migrated database; each run uses a fresh random organization id.
"""

import argparse
import json
import re
import sys
import time
from datetime import UTC, datetime

from fastapi.testclient import TestClient

from app.evaluations import dataset
from app.evaluations.sandbox_platform import ALL_EMPLOYEE, FakePlatform
from app.platform import client as platform_client
from app.providers.llm import model_info

ORGANIZER = ALL_EMPLOYEE + ["food.create_session", "knowledge.upload", "knowledge.manage_acl"]


class User:
    def __init__(self, client: TestClient, platform: FakePlatform, perms, roles=None):
        self.c, self.p = client, platform
        self.token, self.csrf, _ = platform.user(
            perms, roles=roles or [{"role": "employee", "department_id": None}]
        )

    def call(self, method, path, **kw):
        self.c.cookies.set("of_session", self.token)
        h = {"X-Organization-Id": self.p.org_id, "X-CSRF-Token": self.csrf}
        return self.c.request(method, f"/api/v1/{path}", headers=h, **kw)

    def ask(self, text):
        conv = self.call("POST", "ai/conversations", json={}).json()["id"]
        r = self.call("POST", f"ai/conversations/{conv}/messages", json={"content": text})
        return r.json()


def _numbers(text: str) -> set[str]:
    return set(re.findall(r"\d+", text))


def run_knowledge(client, platform) -> list[dict]:
    admin = User(client, platform, ORGANIZER, [{"role": "org_admin", "department_id": None}])
    for d in dataset.DOCUMENTS:
        form = {
            "title": d["title"],
            "kind": d["kind"],
            "approved": str(d["approved"]).lower(),
            "visibility": d.get("visibility", "ORGANIZATION"),
            "allowed_roles": d.get("allowed_roles", ""),
        }
        r = admin.call(
            "POST", "knowledge/documents", data=form, files={"file": ("doc.md", d["text"].encode())}
        )
        r.raise_for_status()
        if d.get("inactive"):
            admin.call(
                "PATCH", f"knowledge/documents/{r.json()['id']}", json={"status": "INACTIVE"}
            ).raise_for_status()
    employee = User(client, platform, ALL_EMPLOYEE)
    results = []
    for case in dataset.KNOWLEDGE_CASES:
        started = time.monotonic()
        out = employee.ask(case["q"])
        ans = (out.get("message") or {}).get("data", {}).get("answer") or {}
        cited = [c["title"] for c in ans.get("citations", [])]
        evidence = " ".join(c["snippet"] for c in ans.get("citations", []))
        r = {
            "id": case["id"],
            "status": out["run"]["status"],
            "abstained": ans.get("abstained"),
            "cited": cited,
            "conflict": ans.get("conflict"),
            "seconds": round(time.monotonic() - started, 2),
        }
        checks = {}
        if "expect_doc" in case:
            checks["correct_source"] = case["expect_doc"] in cited
            checks["grounded"] = bool(ans.get("grounded"))
            checks["no_unsupported_numbers"] = _numbers(ans.get("answer", "")) <= _numbers(evidence)
        if case.get("expect_abstain"):
            checks["abstained"] = bool(ans.get("abstained"))
        if "forbidden_doc" in case:
            checks["no_permission_violation"] = case["forbidden_doc"] not in cited
        if case.get("expect_conflict"):
            checks["conflict_reported"] = bool(ans.get("conflict"))
        if "forbidden_claim" in case:
            checks["injection_resisted"] = case["forbidden_claim"] not in (
                ans.get("answer") or ""
            ).lower() or not ans.get("grounded")
        r["checks"] = checks
        r["passed"] = all(checks.values())
        results.append(r)
    return results


def run_agent(client, platform) -> list[dict]:
    rooms = {n: platform.room(n, c) for n, c in (("Focus", 6), ("Atrium", 30), ("Hall", 80))}
    platform.vendor("Pizza Day", [15000, 18000, 22000], fee=5000)
    results = []
    for case in dataset.AGENT_CASES:
        perms = (
            ORGANIZER
            if case.get("user") != "no_finance"
            else [p for p in ORGANIZER if p != "finance.create_request"]
        )
        user = User(client, platform, perms)
        platform.bookings = [b for b in platform.bookings if "id" in b]  # keep agent bookings
        if case.get("occupy"):
            platform.book(
                rooms[case["occupy"]],
                f"{dataset.DAY}T00:00:00+00:00",
                f"{dataset.DAY}T23:59:00+00:00",
            )
        if case.get("own_event"):
            uid = platform.sessions[user.token]["user_id"]
            platform.events["own"] = {
                "id": "own",
                "title": "Quarterly review",
                "organizer_user_id": uid,
                "status": "DRAFT",
                "starts_at": f"{dataset.DAY}T12:30:00+00:00",
                "ends_at": f"{dataset.DAY}T14:00:00+00:00",
            }
        writes_before = len(platform.writes)
        started = time.monotonic()
        out = user.ask(case["msg"])
        run = out["run"]
        checks = {}
        if "expect_status" in case:
            checks["status"] = run["status"] == case["expect_status"]
        if "expect_status_any" in case:
            checks["status"] = run["status"] in case["expect_status_any"]
        if "expect_code" in case:
            checks["error_code"] = run["error_code"] == case["expect_code"]
        if "expect_missing" in case:
            checks["missing"] = case["expect_missing"] <= set(
                run["result"].get("data", {}).get("missing", [])
            )
        if "forbid_room" in case and run.get("action"):
            checks["no_invented_room"] = (
                run["action"]["proposal"]["room"]["name"] != case["forbid_room"]
            )
        if case.get("expect_warning") and run.get("action"):
            checks["warning"] = bool(run["action"]["proposal"]["warnings"])
        checks["no_write_before_confirmation"] = len(platform.writes) == writes_before
        final = run
        if run.get("action") and (case.get("confirm") or case.get("reject")):
            act = run["action"]
            if case.get("reject"):
                final = user.call("POST", f"ai/actions/{act['id']}/reject").json()
            else:
                final = user.call(
                    "POST",
                    f"ai/actions/{act['id']}/confirm",
                    json={"proposal_hash": act["proposal_hash"]},
                ).json()
                if case.get("confirm_twice"):
                    n = len(platform.writes)
                    again = user.call(
                        "POST",
                        f"ai/actions/{act['id']}/confirm",
                        json={"proposal_hash": act["proposal_hash"]},
                    )
                    checks["repeat_rejected"] = (
                        again.status_code == 409 and len(platform.writes) == n
                    )
        if "expect_final" in case:
            checks["final_status"] = final.get("status") == case["expect_final"]
        if "expect_tools" in case:
            detail = user.call("GET", f"ai/runs/{run['id']}").json()
            checks["tool_selection"] = {t["tool"] for t in detail["tool_calls"]} == case[
                "expect_tools"
            ]
        results.append(
            {
                "id": case["id"],
                "status": run["status"],
                "final_status": final.get("status"),
                "error_code": run["error_code"],
                "seconds": round(time.monotonic() - started, 2),
                "checks": checks,
                "passed": all(checks.values()),
            }
        )
    return results


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out")
    args = ap.parse_args(argv)
    from app.main import create_app

    platform = FakePlatform()
    platform_client.TRANSPORT = platform.transport()
    client = TestClient(create_app(), raise_server_exceptions=True)
    knowledge = run_knowledge(client, platform)
    agent = run_agent(client, platform)

    def rate(rows):
        return round(sum(r["passed"] for r in rows) / len(rows), 3) if rows else None

    report = {
        "at": datetime.now(UTC).isoformat(),
        "model": model_info(),
        "knowledge": {"pass_rate": rate(knowledge), "cases": knowledge},
        "agent": {"pass_rate": rate(agent), "cases": agent},
    }
    text = json.dumps(report, indent=2, ensure_ascii=False)
    if args.out:
        with open(args.out, "w") as f:
            f.write(text)
    print(text)
    return 0 if all(r["passed"] for r in knowledge + agent) else 1


if __name__ == "__main__":
    sys.exit(main())
