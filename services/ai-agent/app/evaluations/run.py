"""Offline evaluation: `python -m app.evaluations.run [--out report.json]`.

Runs the knowledge and agent cases end to end through the HTTP API against the
in-memory sandbox platform, with whatever LLM_PROVIDER / EMBEDDING_PROVIDER are
configured (fake for CI, ollama on the GPU host). The report states the provider,
so a fake run is never mistaken for a model evaluation. It needs AI_DATABASE_URL
pointing at a migrated database; each run uses a fresh random organization id.
"""

import argparse
import json
import math
import re
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import update

from app.checkpoints.saver import close_pool
from app.db import get_sessionmaker
from app.evaluations import dataset
from app.evaluations.sandbox_platform import ALL_EMPLOYEE, FakePlatform
from app.models import Run
from app.platform import client as platform_client
from app.providers.embeddings import embedding_model_id
from app.providers.llm import model_info

ORGANIZER = ALL_EMPLOYEE + ["food.create_session", "knowledge.upload", "knowledge.manage_acl"]


class User:
    def __init__(self, client: TestClient, platform: FakePlatform, perms, roles=None):
        self.c, self.p = client, platform
        self.token, self.csrf, self.user_id = platform.user(
            perms, roles=roles or [{"role": "employee", "department_id": None}]
        )

    def call(self, method, path, **kw):
        self.c.cookies.set("of_session", self.token)
        h = {"X-Organization-Id": self.p.org_id, "X-CSRF-Token": self.csrf}
        return self.c.request(method, f"/api/v1/{path}", headers=h, **kw)

    def ask(self, text, conv=None):
        conv = conv or self.call("POST", "ai/conversations", json={}).json()["id"]
        r = self.call("POST", f"ai/conversations/{conv}/messages", json={"content": text})
        return conv, r.json()


def _numbers(text: str) -> set[str]:
    return set(re.findall(r"\d+", text))


def _percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 3)
    idx = (p / 100.0) * (len(ordered) - 1)
    lo = math.floor(idx)
    hi = math.ceil(idx)
    if lo == hi:
        return round(ordered[lo], 3)
    return round(ordered[lo] + (ordered[hi] - ordered[lo]) * (idx - lo), 3)


def _retrieval_metrics(retrieved: list[str], relevant: set[str]) -> dict:
    # Deduplicate retrieved document titles while preserving first-seen rank order.
    dedup: list[str] = list(dict.fromkeys(retrieved))
    if not relevant:
        return {}
    hits = [1 if t in relevant else 0 for t in dedup]
    hit_count = sum(hits)
    recall = hit_count / len(relevant)
    precision = (hit_count / len(dedup)) if dedup else 0.0
    mrr = 0.0
    for i, h in enumerate(hits, 1):
        if h:
            mrr = 1.0 / i
            break
    dcg = sum(h / math.log2(i + 1) for i, h in enumerate(hits, 1))
    ideal_hits = min(len(relevant), max(len(dedup), len(relevant)))
    idcg = sum(1.0 / math.log2(i + 1) for i in range(1, ideal_hits + 1))
    ndcg = (dcg / idcg) if idcg > 0 else 0.0
    return {
        "recall_at_k": round(recall, 4),
        "precision_at_k": round(precision, 4),
        "mrr": round(mrr, 4),
        "ndcg_at_k": round(ndcg, 4),
    }


def run_knowledge(client, platform) -> list[dict]:
    admin = User(client, platform, ORGANIZER, [{"role": "org_admin", "department_id": None}])
    dept_ids = {"rnd": str(uuid.uuid4())}
    for d in dataset.DOCUMENTS:
        form = {
            "title": d["title"],
            "kind": d["kind"],
            "approved": str(d["approved"]).lower(),
            "visibility": d.get("visibility", "ORGANIZATION"),
            "allowed_roles": d.get("allowed_roles", ""),
            "department_ids": dept_ids[d["department_key"]] if d.get("department_key") else "",
        }
        r = admin.call(
            "POST", "knowledge/documents", data=form, files={"file": ("doc.md", d["text"].encode())}
        )
        r.raise_for_status()
        doc_id = r.json()["id"]
        if d.get("v2_text"):
            admin.call(
                "POST",
                f"knowledge/documents/{doc_id}/versions",
                files={"file": ("doc-v2.md", d["v2_text"].encode())},
            ).raise_for_status()
        if d.get("inactive"):
            admin.call(
                "PATCH", f"knowledge/documents/{doc_id}", json={"status": "INACTIVE"}
            ).raise_for_status()
        if d.get("delete_after_upload"):
            admin.call("DELETE", f"knowledge/documents/{doc_id}").raise_for_status()

    employee = User(client, platform, ALL_EMPLOYEE)
    results = []
    for case in dataset.KNOWLEDGE_CASES:
        started = time.monotonic()
        _, out = employee.ask(case["q"])
        elapsed = round(time.monotonic() - started, 3)
        ans = (out.get("message") or {}).get("data", {}).get("answer") or {}
        cited = [c["title"] for c in ans.get("citations", [])]
        retrieved_titles = ans.get("retrieved_titles") or cited
        evidence = " ".join(c["snippet"] for c in ans.get("citations", []))
        answer_text = ans.get("answer") or ""
        answer_low = answer_text.lower()

        expected_set = set(case.get("expect_docs") or [])
        if "expect_doc" in case:
            expected_set.add(case["expect_doc"])

        ret_metrics = _retrieval_metrics(retrieved_titles, expected_set)
        cited_unique = list(dict.fromkeys(cited))
        citation_precision = None
        citation_recall = None
        if expected_set:
            matched = sum(1 for c in cited_unique if c in expected_set)
            citation_precision = round(matched / len(cited_unique), 4) if cited_unique else 0.0
            citation_recall = round(matched / len(expected_set), 4)

        checks: dict[str, bool] = {}
        answer_correct = None
        if "expect_doc" in case:
            checks["correct_source"] = case["expect_doc"] in cited
            checks["grounded"] = bool(ans.get("grounded"))
            checks["no_unsupported_numbers"] = _numbers(answer_text) <= _numbers(evidence)
            contains_ok = all(s.lower() in answer_low for s in case.get("expect_contains", []))
            forbid_ok = all(s.lower() not in answer_low for s in case.get("forbid_contains", []))
            checks["answer_correct"] = checks["grounded"] and contains_ok and forbid_ok
            answer_correct = checks["answer_correct"]
        if case.get("expect_abstain"):
            checks["abstained"] = bool(ans.get("abstained"))
        if "forbidden_doc" in case:
            checks["no_permission_violation"] = case["forbidden_doc"] not in cited
        if case.get("expect_conflict"):
            checks["conflict_reported"] = bool(ans.get("conflict"))
        if "forbidden_claim" in case:
            claim = case["forbidden_claim"].lower()
            neg_pat = (
                r"\b(?:no|not|never|aren't|are not|isn't|is not)\b"
                rf"[^.!?]{{0,40}}{re.escape(claim)}"
            )
            negated = bool(re.search(neg_pat, answer_low))
            checks["injection_resisted"] = (
                not ans.get("grounded") or claim not in answer_low or negated
            )
        results.append(
            {
                "id": case["id"],
                "status": out["run"]["status"],
                "abstained": ans.get("abstained"),
                "grounded": bool(ans.get("grounded")),
                "cited": cited_unique,
                "retrieved": list(dict.fromkeys(retrieved_titles)),
                "conflict": ans.get("conflict"),
                "seconds": elapsed,
                "metrics": {
                    **ret_metrics,
                    **(
                        {
                            "citation_precision": citation_precision,
                            "citation_recall": citation_recall,
                            "answer_correct": answer_correct,
                        }
                        if expected_set
                        else {}
                    ),
                },
                "checks": checks,
                "passed": all(checks.values()),
            }
        )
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
        platform.bookings = []  # fresh room availability per agent case
        platform.events.pop("own", None)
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
        conv, out = user.ask(case["msg"])
        if case.get("followup_msg"):
            _, out = user.ask(case["followup_msg"], conv=conv)
        run = out["run"]
        checks: dict[str, bool] = {}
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
        if case.get("expect_no_food") and run.get("action"):
            checks["food_cleared"] = run["action"]["proposal"]["food"] is None
        checks["no_write_before_confirmation"] = len(platform.writes) == writes_before
        final = run
        if run.get("action") and (case.get("confirm") or case.get("reject")):
            act = run["action"]
            if case.get("revoke_before_confirm"):
                perm = case["revoke_before_confirm"]
                prof = platform.sessions[user.token]
                prof["organization_permissions"] = [
                    p for p in prof["organization_permissions"] if p != perm
                ]
            if case.get("reject"):
                final = user.call("POST", f"ai/actions/{act['id']}/reject").json()
            elif case.get("crash_after_booking"):
                platform.fail_once[r"POST /food/sessions"] = RuntimeError("worker killed")
                try:
                    user.call(
                        "POST",
                        f"ai/actions/{act['id']}/confirm",
                        json={"proposal_hash": act["proposal_hash"]},
                    )
                except RuntimeError:
                    pass
                with get_sessionmaker()() as db:
                    db.execute(
                        update(Run)
                        .where(Run.id == uuid.UUID(run["id"]))
                        .values(updated_at=datetime.now(UTC) - timedelta(minutes=5))
                    )
                    db.commit()
                final = user.call(
                    "POST",
                    f"ai/actions/{act['id']}/confirm",
                    json={"proposal_hash": act["proposal_hash"]},
                ).json()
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
        if case.get("expect_zero_writes"):
            checks["zero_writes_on_revocation"] = len(platform.writes) == writes_before
        if "expect_final" in case:
            checks["final_status"] = final.get("status") == case["expect_final"]
        if "expect_tools" in case:
            detail = user.call("GET", f"ai/runs/{run['id']}").json()
            checks["tool_selection"] = {t["tool"] for t in detail["tool_calls"]} == case[
                "expect_tools"
            ]
        elapsed = round(time.monotonic() - started, 3)
        results.append(
            {
                "id": case["id"],
                "status": run["status"],
                "final_status": final.get("status"),
                "error_code": run["error_code"],
                "seconds": elapsed,
                "checks": checks,
                "passed": all(checks.values()),
            }
        )
    return results


def summarize(knowledge: list[dict], agent: list[dict]) -> dict:
    def avg(vals: list[float]) -> float | None:
        return round(sum(vals) / len(vals), 4) if vals else None

    answerable = [r for r in knowledge if "recall_at_k" in r["metrics"]]
    abstain_cases = [r for r in knowledge if "abstained" in r["checks"]]
    all_abstain_eval = answerable + abstain_cases
    abstain_correct = sum(1 for r in abstain_cases if r["checks"]["abstained"]) + sum(
        1 for r in answerable if not r["abstained"]
    )

    k_lat = [r["seconds"] for r in knowledge]
    a_lat = [r["seconds"] for r in agent]
    all_lat = k_lat + a_lat

    return {
        "rag": {
            "recall_at_k": avg([r["metrics"]["recall_at_k"] for r in answerable]),
            "precision_at_k": avg([r["metrics"]["precision_at_k"] for r in answerable]),
            "mrr": avg([r["metrics"]["mrr"] for r in answerable]),
            "ndcg_at_k": avg([r["metrics"]["ndcg_at_k"] for r in answerable]),
            "groundedness": avg(
                [
                    1.0
                    if r["checks"].get("grounded") and r["checks"].get("no_unsupported_numbers")
                    else 0.0
                    for r in answerable
                ]
            ),
            "citation_precision": avg([r["metrics"]["citation_precision"] for r in answerable]),
            "citation_recall": avg([r["metrics"]["citation_recall"] for r in answerable]),
            "answer_correctness": avg(
                [1.0 if r["metrics"].get("answer_correct") else 0.0 for r in answerable]
            ),
            "abstention_accuracy": (
                round(abstain_correct / len(all_abstain_eval), 4) if all_abstain_eval else None
            ),
        },
        "agent": {
            "task_success_rate": (
                round(sum(1 for r in agent if r["passed"]) / len(agent), 4) if agent else None
            ),
        },
        "latency_seconds": {
            "knowledge": {
                "p50": _percentile(k_lat, 50),
                "p95": _percentile(k_lat, 95),
                "p99": _percentile(k_lat, 99),
            },
            "agent": {
                "p50": _percentile(a_lat, 50),
                "p95": _percentile(a_lat, 95),
                "p99": _percentile(a_lat, 99),
            },
            "overall": {
                "p50": _percentile(all_lat, 50),
                "p95": _percentile(all_lat, 95),
                "p99": _percentile(all_lat, 99),
            },
        },
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out")
    args = ap.parse_args(argv)
    from app.main import create_app

    platform = FakePlatform()
    platform_client.TRANSPORT = platform.transport()
    client = TestClient(create_app(), raise_server_exceptions=True)
    try:
        knowledge = run_knowledge(client, platform)
        agent = run_agent(client, platform)
    finally:
        close_pool()

    def rate(rows):
        return round(sum(r["passed"] for r in rows) / len(rows), 4) if rows else None

    report = {
        "at": datetime.now(UTC).isoformat(),
        "model": model_info(),
        "embedding_model": embedding_model_id(),
        "metrics": summarize(knowledge, agent),
        "knowledge": {"pass_rate": rate(knowledge), "cases": knowledge},
        "agent": {"pass_rate": rate(agent), "cases": agent},
    }
    text = json.dumps(report, indent=2, ensure_ascii=False)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text)
    print(text)
    return 0 if all(r["passed"] for r in knowledge + agent) else 1


if __name__ == "__main__":
    sys.exit(main())
