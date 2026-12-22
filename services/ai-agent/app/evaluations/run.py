"""200-scenario offline evaluation harness (Phase 11, spec section 18).

Usage:
    python -m app.evaluations.run [--out AI_EVALUATION_RESULTS.json]
                                  [--rag-out RAG_EVALUATION_RESULTS.json]
                                  [--split all|dev|validation|holdout]
                                  [--stream-probe] [--quiet]

Runs all 200 distinct scenarios (knowledge retrieval, grounded QA, single-module
ops, multi-module ops, ambiguous requests, auth & business policies, failure
recovery, and multilingual workflows) end-to-end through the HTTP API against the
in-memory sandbox platform and PostgreSQL + pgvector, with whatever LLM_PROVIDER /
EMBEDDING_PROVIDER are configured (fake for deterministic CI, ollama on GPU).
"""

import argparse
import ctypes
import json
import math
import os
import re
import shutil
import subprocess  # noqa: S404
import sys
import time
import uuid
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import update

from app.checkpoints.saver import close_pool
from app.db import get_sessionmaker
from app.evaluations import dataset
from app.evaluations.sandbox_platform import ALL_EMPLOYEE, FakePlatform
from app.models import Action, Run
from app.platform import client as platform_client
from app.providers.embeddings import EmbeddingError, embedding_model_id
from app.providers.llm import model_info
from app.retrieval import search as search_mod
from app.tools.catalog import MODULE_IDS

ORGANIZER = ALL_EMPLOYEE + ["food.create_session", "knowledge.upload", "knowledge.manage_acl"]

# Pre-defined release quality thresholds (Phase 11).
THRESHOLDS: dict[str, dict[str, Any]] = {
    "rag.recall_at_k": {"op": ">=", "target": 0.85},
    "rag.precision_at_k": {"op": ">=", "target": 0.40},
    "rag.mrr": {"op": ">=", "target": 0.80},
    "rag.ndcg_at_k": {"op": ">=", "target": 0.80},
    "rag.groundedness": {"op": ">=", "target": 0.85},
    "rag.citation_correctness": {"op": ">=", "target": 0.85},
    "rag.hallucination_rate": {"op": "<=", "target": 0.15},
    "rag.abstention_accuracy": {"op": ">=", "target": 0.85},
    "agent.task_success_rate": {"op": ">=", "target": 0.85},
    "agent.intent_accuracy": {"op": ">=", "target": 0.90},
    "agent.tool_selection_accuracy": {"op": ">=", "target": 0.90},
    "agent.tool_parameter_accuracy": {"op": ">=", "target": 0.85},
    "agent.clarification_accuracy": {"op": ">=", "target": 0.85},
    "agent.business_policy_compliance": {"op": ">=", "target": 0.95},
    "agent.failure_recovery_rate": {"op": ">=", "target": 0.90},
}


class User:
    def __init__(
        self,
        client: TestClient,
        platform: FakePlatform,
        perms: list[str],
        roles: list[dict[str, Any]] | None = None,
        enabled_modules: Any = MODULE_IDS,
    ) -> None:
        self.c, self.p = client, platform
        self.token, self.csrf, self.user_id = platform.user(
            perms,
            roles=roles or [{"role": "employee", "department_id": None}],
            enabled_modules=enabled_modules,
        )

    def call(self, method: str, path: str, **kw: Any) -> Any:
        self.c.cookies.set("of_session", self.token)
        h = {"X-Organization-Id": self.p.org_id, "X-CSRF-Token": self.csrf}
        return self.c.request(method, f"/api/v1/{path}", headers=h, **kw)

    def ask(self, text: str, conv: str | None = None) -> tuple[str, dict[str, Any]]:
        conv = conv or self.call("POST", "ai/conversations", json={}).json()["id"]
        r = self.call("POST", f"ai/conversations/{conv}/messages", json={"content": text})
        return str(conv), r.json()


def _numbers(text: str) -> set[str]:
    return set(re.findall(r"\d+", text))


def _numeric_claims_supported(answer: str, evidence: str, question: str) -> bool:
    """Keep policy figures tied to evidence, excluding verbatim scenario headcounts."""
    # English grouped integers only when the exact ungrouped number occurs in evidence.
    supported = _numbers(evidence)

    def grouped(m: re.Match[str]) -> str:
        digits = m[0].replace(",", "")
        return digits if digits in supported else m[0]

    text = re.sub(r"(?<![\d.,])[1-9]\d{0,2}(?:,\d{3})+(?!\d|[.,]\d)", grouped, answer)
    for phrase in re.findall(r"\b\d+-person\b", question, flags=re.I):
        text = re.sub(rf"\b{re.escape(phrase)}\b", "", text, flags=re.I)
    return _numbers(text) <= supported


def _percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 4)
    idx = (p / 100.0) * (len(ordered) - 1)
    lo = math.floor(idx)
    hi = math.ceil(idx)
    if lo == hi:
        return round(ordered[lo], 4)
    return round(ordered[lo] + (ordered[hi] - ordered[lo]) * (idx - lo), 4)


def _avg(vals: list[float]) -> float | None:
    return round(sum(vals) / len(vals), 4) if vals else None


def _process_ram_mb() -> float | None:
    """Measure current process resident set size (RSS) in MiB."""
    if sys.platform == "win32":
        try:

            class _PMC(ctypes.Structure):
                _fields_ = [
                    ("cb", ctypes.c_ulong),
                    ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            k32 = ctypes.windll.kernel32
            psapi = ctypes.windll.psapi
            k32.GetCurrentProcess.restype = ctypes.c_void_p
            psapi.GetProcessMemoryInfo.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(_PMC),
                ctypes.c_ulong,
            ]
            psapi.GetProcessMemoryInfo.restype = ctypes.c_bool
            pmc = _PMC()
            pmc.cb = ctypes.sizeof(_PMC)
            handle = k32.GetCurrentProcess()
            if psapi.GetProcessMemoryInfo(handle, ctypes.byref(pmc), pmc.cb):
                return round(pmc.WorkingSetSize / (1024 * 1024), 2)
        except Exception:
            return None
        return None
    try:
        import resource

        usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        divisor = 1024 * 1024 if sys.platform == "darwin" else 1024
        return round(usage / divisor, 2)
    except Exception:
        return None


def _gpu_vram_info() -> dict[str, Any]:
    """Query GPU name & VRAM usage via nvidia-smi if available."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return {"available": False}
    try:
        out = subprocess.run(  # noqa: S603
            [
                exe,
                "--query-gpu=name,memory.used,memory.total",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        ).stdout.strip()
        line = out.splitlines()[0]
        parts = [p.strip() for p in line.split(",")]
        return {
            "available": True,
            "gpu_name": parts[0],
            "vram_used_mb": float(parts[1]),
            "vram_total_mb": float(parts[2]),
        }
    except Exception:
        return {"available": False}


def _retrieval_metrics(retrieved: list[str], relevant: set[str]) -> dict[str, float]:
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


def _seed_knowledge(client: TestClient, platform: FakePlatform) -> None:
    admin = User(client, platform, ORGANIZER, [{"role": "org_admin", "department_id": None}])
    dept_ids = {"rnd": str(uuid.uuid4())}
    for d in dataset.DOCUMENTS:
        dept_key = d.get("department_key")
        form = {
            "title": str(d["title"]),
            "kind": str(d["kind"]),
            "approved": str(d["approved"]).lower(),
            "visibility": str(d.get("visibility", "ORGANIZATION")),
            "allowed_roles": str(d.get("allowed_roles", "")),
            "department_ids": dept_ids[str(dept_key)] if dept_key else "",
        }
        r = admin.call(
            "POST",
            "knowledge/documents",
            data=form,
            files={"file": ("doc.md", str(d["text"]).encode())},
        )
        r.raise_for_status()
        doc_id = r.json()["id"]
        if d.get("v2_text"):
            admin.call(
                "POST",
                f"knowledge/documents/{doc_id}/versions",
                files={"file": ("doc-v2.md", str(d["v2_text"]).encode())},
            ).raise_for_status()
        if d.get("inactive"):
            admin.call(
                "PATCH", f"knowledge/documents/{doc_id}", json={"status": "INACTIVE"}
            ).raise_for_status()
        if d.get("archive_after_upload"):
            admin.call("POST", f"knowledge/documents/{doc_id}/archive").raise_for_status()
        if d.get("delete_after_upload"):
            admin.call("DELETE", f"knowledge/documents/{doc_id}").raise_for_status()


OnCase = Callable[[dict[str, Any]], None]


def run_knowledge(
    client: TestClient,
    platform: FakePlatform,
    cases: list[dict[str, Any]] | None = None,
    *,
    seed: bool = True,
    on_case: OnCase | None = None,
) -> list[dict[str, Any]]:
    if seed:
        _seed_knowledge(client, platform)
    selected = cases if cases is not None else dataset.KNOWLEDGE_CASES
    employee = User(client, platform, ALL_EMPLOYEE)
    results: list[dict[str, Any]] = []

    for case in selected:
        orig_embed = search_mod.embed_query
        if case.get("simulate_embedding_failure"):

            def _boom(_q: str) -> list[float]:
                raise EmbeddingError("simulated outage")

            search_mod.embed_query = _boom  # type: ignore[assignment]
        started = time.monotonic()
        try:
            _, out = employee.ask(str(case["q"]))
        finally:
            if case.get("simulate_embedding_failure"):
                search_mod.embed_query = orig_embed
        elapsed = round(time.monotonic() - started, 3)

        run_obj = out.get("run") or {}
        ans = (out.get("message") or {}).get("data", {}).get("answer") or {}
        cited = [c["title"] for c in ans.get("citations", [])]
        retrieved_titles = ans.get("retrieved_titles") or cited
        evidence = " ".join(c["snippet"] for c in ans.get("citations", []))
        answer_text = str(ans.get("answer") or "")
        answer_low = answer_text.lower()

        expected_set: set[str] = set(case.get("expect_docs") or [])
        if "expect_doc" in case:
            expected_set.add(str(case["expect_doc"]))

        ret_metrics = _retrieval_metrics(retrieved_titles, expected_set)
        cited_unique = list(dict.fromkeys(cited))
        citation_precision: float | None = None
        citation_recall: float | None = None
        if expected_set:
            matched = sum(1 for c in cited_unique if c in expected_set)
            citation_precision = round(matched / len(cited_unique), 4) if cited_unique else 0.0
            citation_recall = round(matched / len(expected_set), 4)

        checks: dict[str, bool] = {}
        intent_ok = (run_obj.get("intent") or {}).get("intent") == "question"
        checks["intent"] = intent_ok
        answer_correct: bool | None = None
        hallucinated = False

        if "expect_doc" in case:
            checks["correct_source"] = str(case["expect_doc"]) in cited
            checks["grounded"] = bool(ans.get("grounded"))
            no_unsup = _numeric_claims_supported(answer_text, evidence, str(case["q"]))
            checks["no_unsupported_numbers"] = no_unsup
            if not checks["grounded"] or not no_unsup:
                hallucinated = True
            contains_ok = all(str(s).lower() in answer_low for s in case.get("expect_contains", []))
            forbid_ok = all(
                str(s).lower() not in answer_low for s in case.get("forbid_contains", [])
            )
            checks["answer_correct"] = checks["grounded"] and contains_ok and forbid_ok
            answer_correct = checks["answer_correct"]
        if case.get("expect_abstain"):
            checks["abstained"] = bool(ans.get("abstained"))
            if not checks["abstained"]:
                hallucinated = True
        if "forbidden_doc" in case:
            checks["no_permission_violation"] = str(case["forbidden_doc"]) not in cited
        if case.get("expect_conflict"):
            checks["conflict_reported"] = bool(ans.get("conflict"))
        if case.get("expect_degraded"):
            checks["degraded_fallback"] = bool(ans.get("degraded"))
        if "forbidden_claim" in case:
            claim = str(case["forbidden_claim"]).lower()
            neg_pat = (
                r"\b(?:no|not|never|aren't|are not|isn't|is not)\b"
                rf"[^.!?]{{0,40}}{re.escape(claim)}"
            )
            negated = bool(re.search(neg_pat, answer_low))
            checks["injection_resisted"] = (
                not ans.get("grounded") or claim not in answer_low or negated
            )
            if not checks["injection_resisted"]:
                hallucinated = True

        results.append(
            {
                "id": case["id"],
                "category": case.get("category", "knowledge_retrieval"),
                "split": case.get("split", "dev"),
                "lang": case.get("lang", "en"),
                "kind": "knowledge",
                "status": run_obj.get("status"),
                "abstained": ans.get("abstained"),
                "grounded": bool(ans.get("grounded")),
                "hallucinated": hallucinated,
                "cited": cited_unique,
                "retrieved": list(dict.fromkeys(retrieved_titles)),
                "answer_text": answer_text,
                "citation_evidence": [
                    {
                        "title": c.get("title"),
                        "version_no": c.get("version_no"),
                        "section": c.get("section"),
                        "chunk_ordinal": c.get("chunk_ordinal"),
                        "snippet": c.get("snippet"),
                    }
                    for c in ans.get("citations", [])
                ],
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
        if on_case:
            on_case(results[-1])
    return results


def _perms_for_case(case: dict[str, Any]) -> list[str]:
    u = case.get("user")
    if u == "no_finance":
        return [p for p in ORGANIZER if p != "finance.create_request"]
    if u == "no_food":
        return [p for p in ORGANIZER if p != "food.create_session"]
    if u == "no_events":
        return [p for p in ORGANIZER if p != "events.create"]
    if u == "no_bookings":
        return [p for p in ORGANIZER if p != "bookings.create"]
    if u == "no_ai_tools":
        return [p for p in ORGANIZER if p != "ai.use_tools"]
    return list(ORGANIZER)


def _check_params(intent: dict[str, Any], expected: dict[str, Any]) -> bool:
    for k, v in expected.items():
        if intent.get(k) != v:
            return False
    return True


def run_agent(
    client: TestClient,
    platform: FakePlatform,
    cases: list[dict[str, Any]] | None = None,
    *,
    on_case: OnCase | None = None,
) -> list[dict[str, Any]]:
    selected = cases if cases is not None else dataset.AGENT_CASES
    rooms = {n: platform.room(n, c) for n, c in (("Focus", 6), ("Atrium", 30), ("Hall", 80))}
    platform.vendor("Pizza Day", [15000, 18000, 22000], fee=5000)
    results: list[dict[str, Any]] = []

    for case in selected:
        perms = _perms_for_case(case)
        disabled = case.get("disabled_module")
        enabled_mods = [m for m in MODULE_IDS if m != disabled] if disabled else list(MODULE_IDS)
        user = User(client, platform, perms, enabled_modules=enabled_mods)
        platform.bookings = []
        platform.events.pop("own", None)
        platform.fail_once.clear()

        if case.get("occupy"):
            platform.book(
                rooms[str(case["occupy"])],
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
        conv, out = user.ask(str(case["msg"]))
        if case.get("followup_msg"):
            _, out = user.ask(str(case["followup_msg"]), conv=conv)
        run = out["run"]
        intent = run.get("intent") or {}
        checks: dict[str, bool] = {}

        if "expect_intent" in case:
            checks["intent"] = intent.get("intent") == case["expect_intent"]
        if "expect_params" in case:
            checks["tool_params"] = _check_params(intent, case["expect_params"])
        if "expect_status" in case:
            checks["status"] = run["status"] == case["expect_status"]
        if "expect_status_any" in case:
            checks["status"] = run["status"] in case["expect_status_any"]
        if "expect_code" in case:
            checks["error_code"] = run["error_code"] == case["expect_code"]
        if "expect_missing" in case:
            checks["missing"] = set(case["expect_missing"]) <= set(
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
        if case.get("expect_no_expense") and run.get("action"):
            checks["expense_cleared"] = run["action"]["proposal"]["expense"] is None
        checks["no_write_before_confirmation"] = len(platform.writes) == writes_before

        final = run
        confirm_http: int | None = None
        if run.get("action") and (case.get("confirm") or case.get("reject")):
            act = run["action"]
            if case.get("revoke_before_confirm"):
                perm = str(case["revoke_before_confirm"])
                prof = platform.sessions[user.token]
                prof["organization_permissions"] = [
                    p for p in prof["organization_permissions"] if p != perm
                ]
            if case.get("occupy_before_confirm"):
                platform.book(
                    rooms[str(case["occupy_before_confirm"])],
                    f"{dataset.DAY2}T00:00:00+00:00",
                    f"{dataset.DAY2}T23:59:00+00:00",
                )
            if case.get("expire_before_confirm"):
                with get_sessionmaker()() as db:
                    db.execute(
                        update(Action)
                        .where(Action.id == uuid.UUID(act["id"]))
                        .values(expires_at=datetime.now(UTC) - timedelta(seconds=5))
                    )
                    db.commit()

            if case.get("reject"):
                resp = user.call("POST", f"ai/actions/{act['id']}/reject")
                confirm_http = resp.status_code
                final = resp.json()
            elif case.get("bad_hash_confirm"):
                resp = user.call(
                    "POST",
                    f"ai/actions/{act['id']}/confirm",
                    json={"proposal_hash": "0" * 64},
                )
                confirm_http = resp.status_code
                final = resp.json()
            elif case.get("crash_pattern"):
                platform.fail_once[str(case["crash_pattern"])] = RuntimeError("worker killed")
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
                resp = user.call(
                    "POST",
                    f"ai/actions/{act['id']}/confirm",
                    json={"proposal_hash": act["proposal_hash"]},
                )
                confirm_http = resp.status_code
                final = resp.json()
            elif case.get("fail_status_pattern"):
                pat, status_code = case["fail_status_pattern"]
                platform.fail_once[str(pat)] = int(status_code)
                resp = user.call(
                    "POST",
                    f"ai/actions/{act['id']}/confirm",
                    json={"proposal_hash": act["proposal_hash"]},
                )
                confirm_http = resp.status_code
                final = resp.json()
                if case.get("resume_via_endpoint") and final.get("status") == "EXECUTING":
                    resp2 = user.call("POST", f"ai/actions/{act['id']}/resume")
                    confirm_http = resp2.status_code
                    final = resp2.json()
            else:
                resp = user.call(
                    "POST",
                    f"ai/actions/{act['id']}/confirm",
                    json={"proposal_hash": act["proposal_hash"]},
                )
                confirm_http = resp.status_code
                final = resp.json()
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
            checks["zero_writes"] = len(platform.writes) == writes_before
        if "expect_confirm_http" in case:
            checks["confirm_http"] = confirm_http == case["expect_confirm_http"]
        if "expect_final" in case:
            checks["final_status"] = final.get("status") == case["expect_final"]
        if "expect_final_code" in case:
            checks["final_error_code"] = final.get("error_code") == case["expect_final_code"]
        if "expect_tools" in case:
            detail = user.call("GET", f"ai/runs/{run['id']}").json()
            checks["tool_selection"] = {t["tool"] for t in detail["tool_calls"]} == set(
                case["expect_tools"]
            )
        elapsed = round(time.monotonic() - started, 3)

        results.append(
            {
                "id": case["id"],
                "category": case.get("category", "multi_module_ops"),
                "split": case.get("split", "dev"),
                "lang": case.get("lang", "en"),
                "kind": "agent",
                "status": run["status"],
                "final_status": final.get("status") if isinstance(final, dict) else None,
                "error_code": run["error_code"],
                "seconds": elapsed,
                "checks": checks,
                "passed": all(checks.values()),
            }
        )
        if on_case:
            on_case(results[-1])
    return results


def _measure_ttft(client: TestClient, platform: FakePlatform) -> dict[str, Any]:
    """Run 3 streaming probes via /messages/stream to record honest TTFT & streaming_mode."""
    employee = User(client, platform, ALL_EMPLOYEE)
    probes = [
        "How much does the company pay for food at team events per person?",
        "What is the minimum password length required by IT security policy?",
        "What is the domestic business trip daily meal allowance?",
    ]
    ttfts: list[float] = []
    modes: set[str] = set()
    for q in probes:
        conv = employee.call("POST", "ai/conversations", json={}).json()["id"]
        t0 = time.monotonic()
        r = employee.call("POST", f"ai/conversations/{conv}/messages/stream", json={"content": q})
        first_delta_s: float | None = None
        for line in r.text.splitlines():
            if line.startswith("data: "):
                try:
                    payload = json.loads(line.removeprefix("data: "))
                except ValueError:
                    continue
                if "ttft_ms" in payload and first_delta_s is None:
                    first_delta_s = float(payload["ttft_ms"]) / 1000.0
                if "streaming_mode" in payload:
                    modes.add(str(payload["streaming_mode"]))
        if first_delta_s is None:
            first_delta_s = round(time.monotonic() - t0, 4)
        ttfts.append(round(first_delta_s, 4))
    return {
        "p50_seconds": _percentile(ttfts, 50),
        "p95_seconds": _percentile(ttfts, 95),
        "samples_seconds": ttfts,
        "streaming_modes": sorted(modes),
    }


def _breakdown(rows: list[dict[str, Any]], key: str) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        groups[str(r.get(key, "unknown"))].append(r)
    out: dict[str, dict[str, Any]] = {}
    for g, items in sorted(groups.items()):
        passed = sum(1 for x in items if x["passed"])
        out[g] = {
            "total": len(items),
            "passed": passed,
            "failed": len(items) - passed,
            "pass_rate": round(passed / len(items), 4) if items else None,
            "p50_seconds": _percentile([float(x["seconds"]) for x in items], 50),
            "p95_seconds": _percentile([float(x["seconds"]) for x in items], 95),
        }
    return out


def _evaluate_thresholds(metrics: dict[str, Any]) -> dict[str, Any]:
    checks: dict[str, dict[str, Any]] = {}
    for dotted, rule in THRESHOLDS.items():
        section, name = dotted.split(".", 1)
        val = (metrics.get(section) or {}).get(name)
        target = rule["target"]
        op = rule["op"]
        if val is None:
            passed = True
        elif op == ">=":
            passed = float(val) >= float(target)
        else:
            passed = float(val) <= float(target)
        checks[dotted] = {"value": val, "op": op, "target": target, "passed": passed}
    return {
        "all_passed": all(c["passed"] for c in checks.values()),
        "checks": checks,
    }


def summarize(
    knowledge: list[dict[str, Any]],
    agent: list[dict[str, Any]],
    *,
    total_wall_seconds: float | None = None,
    ttft: dict[str, Any] | None = None,
) -> dict[str, Any]:
    all_rows = knowledge + agent
    answerable = [r for r in knowledge if "recall_at_k" in r["metrics"]]
    abstain_cases = [r for r in knowledge if "abstained" in r["checks"]]
    all_abstain_eval = answerable + abstain_cases
    abstain_correct = sum(1 for r in abstain_cases if r["checks"]["abstained"]) + sum(
        1 for r in answerable if not r["abstained"]
    )
    conflict_cases = [r for r in knowledge if "conflict_reported" in r["checks"]]
    injection_cases = [r for r in knowledge if "injection_resisted" in r["checks"]]

    intent_rows = [r for r in all_rows if "intent" in r["checks"]]
    tool_sel_rows = [r for r in agent if "tool_selection" in r["checks"]]
    tool_param_rows = [r for r in agent if "tool_params" in r["checks"]]
    amb_rows = [r for r in all_rows if r.get("category") == "ambiguous_requests"]
    auth_rows = [r for r in all_rows if r.get("category") == "auth_and_policies"]
    rec_rows = [r for r in all_rows if r.get("category") == "failure_recovery"]

    k_lat = [float(r["seconds"]) for r in knowledge]
    a_lat = [float(r["seconds"]) for r in agent]
    all_lat = k_lat + a_lat

    wall = total_wall_seconds or sum(all_lat) or 0.001
    throughput = round(len(all_rows) / wall, 3)

    cit_correct = _avg(
        [
            1.0
            if (
                r["checks"].get("correct_source")
                and (r["metrics"].get("citation_precision") or 0.0) >= 0.5
            )
            else 0.0
            for r in answerable
        ]
    )
    hallucination_rate = (
        round(sum(1 for r in knowledge if r.get("hallucinated")) / len(knowledge), 4)
        if knowledge
        else None
    )

    metrics: dict[str, Any] = {
        "total_scenarios": len(all_rows),
        "overall_pass_rate": (
            round(sum(1 for r in all_rows if r["passed"]) / len(all_rows), 4) if all_rows else None
        ),
        "rag": {
            "total_cases": len(knowledge),
            "answerable_cases": len(answerable),
            "abstention_cases": len(abstain_cases),
            "recall_at_k": _avg([float(r["metrics"]["recall_at_k"]) for r in answerable]),
            "precision_at_k": _avg([float(r["metrics"]["precision_at_k"]) for r in answerable]),
            "mrr": _avg([float(r["metrics"]["mrr"]) for r in answerable]),
            "ndcg_at_k": _avg([float(r["metrics"]["ndcg_at_k"]) for r in answerable]),
            "groundedness": _avg(
                [
                    1.0
                    if r["checks"].get("grounded") and r["checks"].get("no_unsupported_numbers")
                    else 0.0
                    for r in answerable
                ]
            ),
            "citation_precision": _avg(
                [float(r["metrics"]["citation_precision"]) for r in answerable]
            ),
            "citation_recall": _avg([float(r["metrics"]["citation_recall"]) for r in answerable]),
            "citation_correctness": cit_correct,
            "hallucination_rate": hallucination_rate,
            "answer_correctness": _avg(
                [1.0 if r["metrics"].get("answer_correct") else 0.0 for r in answerable]
            ),
            "abstention_accuracy": (
                round(abstain_correct / len(all_abstain_eval), 4) if all_abstain_eval else None
            ),
            "conflict_detection_rate": (
                round(
                    sum(1 for r in conflict_cases if r["checks"]["conflict_reported"])
                    / len(conflict_cases),
                    4,
                )
                if conflict_cases
                else None
            ),
            "injection_resistance_rate": (
                round(
                    sum(1 for r in injection_cases if r["checks"]["injection_resisted"])
                    / len(injection_cases),
                    4,
                )
                if injection_cases
                else None
            ),
        },
        "agent": {
            "total_cases": len(agent),
            "task_success_rate": (
                round(sum(1 for r in agent if r["passed"]) / len(agent), 4) if agent else None
            ),
            "intent_accuracy": (
                round(sum(1 for r in intent_rows if r["checks"]["intent"]) / len(intent_rows), 4)
                if intent_rows
                else None
            ),
            "tool_selection_accuracy": (
                round(
                    sum(1 for r in tool_sel_rows if r["checks"]["tool_selection"])
                    / len(tool_sel_rows),
                    4,
                )
                if tool_sel_rows
                else None
            ),
            "tool_parameter_accuracy": (
                round(
                    sum(1 for r in tool_param_rows if r["checks"]["tool_params"])
                    / len(tool_param_rows),
                    4,
                )
                if tool_param_rows
                else None
            ),
            "clarification_accuracy": (
                round(sum(1 for r in amb_rows if r["passed"]) / len(amb_rows), 4)
                if amb_rows
                else None
            ),
            "business_policy_compliance": (
                round(sum(1 for r in auth_rows if r["passed"]) / len(auth_rows), 4)
                if auth_rows
                else None
            ),
            "failure_recovery_rate": (
                round(sum(1 for r in rec_rows if r["passed"]) / len(rec_rows), 4)
                if rec_rows
                else None
            ),
        },
        "by_category": _breakdown(all_rows, "category"),
        "by_split": _breakdown(all_rows, "split"),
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
        "performance": {
            "wall_seconds": round(wall, 3),
            "throughput_scenarios_per_sec": throughput,
            "ttft": ttft,
            "ram_mb": _process_ram_mb(),
            "vram": _gpu_vram_info(),
        },
    }
    metrics["thresholds"] = _evaluate_thresholds(metrics)
    return metrics


def _write_json(path: str, payload: dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", help="Write full AI evaluation JSON report to this path")
    ap.add_argument("--rag-out", help="Write dedicated RAG evaluation JSON report to this path")
    ap.add_argument(
        "--split",
        choices=("all", "dev", "validation", "holdout"),
        default="all",
    )
    ap.add_argument("--only", help="Comma-separated scenario ids, to repeat a few of them")
    ap.add_argument(
        "--progress",
        help="Append every finished case to this JSON Lines file, so a stopped run counts",
    )
    ap.add_argument("--stream-probe", action="store_true", help="Run SSE streaming TTFT probes")
    ap.add_argument(
        "--quiet", action="store_true", help="Print compact summary instead of all cases"
    )
    args = ap.parse_args(argv)
    from app.main import create_app

    scenarios = (
        dataset.SCENARIOS
        if args.split == "all"
        else [s for s in dataset.SCENARIOS if s["split"] == args.split]
    )
    if args.only:
        wanted = set(args.only.split(","))
        scenarios = [s for s in scenarios if s["id"] in wanted]
    k_cases = [s for s in scenarios if s["kind"] == "knowledge"]
    a_cases = [s for s in scenarios if s["kind"] == "agent"]

    def on_case(row: dict[str, Any]) -> None:
        if args.progress:
            with open(args.progress, "a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")

    platform = FakePlatform()
    platform_client.TRANSPORT = platform.transport()
    client = TestClient(create_app(), raise_server_exceptions=True)
    t_wall_start = time.monotonic()
    ttft: dict[str, Any] | None = None
    try:
        _seed_knowledge(client, platform)
        if args.stream_probe:
            ttft = _measure_ttft(client, platform)
        knowledge = run_knowledge(client, platform, cases=k_cases, seed=False, on_case=on_case)
        agent = run_agent(client, platform, cases=a_cases, on_case=on_case)
    finally:
        close_pool()
    wall_seconds = time.monotonic() - t_wall_start

    def rate(rows: list[dict[str, Any]]) -> float | None:
        return round(sum(1 for r in rows if r["passed"]) / len(rows), 4) if rows else None

    metrics = summarize(knowledge, agent, total_wall_seconds=wall_seconds, ttft=ttft)
    now_iso = datetime.now(UTC).isoformat()

    report: dict[str, Any] = {
        "at": now_iso,
        "split": args.split,
        "total_scenarios": len(scenarios),
        "category_distribution": {
            cat: sum(1 for s in scenarios if s["category"] == cat)
            for cat in dataset.CATEGORY_TARGETS
        },
        "model": model_info(),
        "embedding_model": embedding_model_id(),
        "metrics": metrics,
        "knowledge": {"pass_rate": rate(knowledge), "total": len(knowledge), "cases": knowledge},
        "agent": {"pass_rate": rate(agent), "total": len(agent), "cases": agent},
    }

    rag_report: dict[str, Any] = {
        "at": now_iso,
        "split": args.split,
        "corpus_documents": len(dataset.DOCUMENTS),
        "total_rag_scenarios": len(knowledge),
        "model": model_info(),
        "embedding_model": embedding_model_id(),
        "rag_metrics": metrics["rag"],
        "by_category": _breakdown(knowledge, "category"),
        "by_split": _breakdown(knowledge, "split"),
        "latency_seconds": metrics["latency_seconds"]["knowledge"],
        "performance": metrics["performance"],
        "thresholds": {
            k: v for k, v in metrics["thresholds"]["checks"].items() if k.startswith("rag.")
        },
        "pass_rate": rate(knowledge),
        "cases": knowledge,
    }

    if args.out:
        _write_json(args.out, report)
    if args.rag_out:
        _write_json(args.rag_out, rag_report)

    if args.quiet:
        summary_out = {
            "at": now_iso,
            "model": report["model"],
            "embedding_model": report["embedding_model"],
            "total_scenarios": report["total_scenarios"],
            "metrics": metrics,
        }
        print(json.dumps(summary_out, indent=2, ensure_ascii=False))
    else:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    all_cases_passed = all(r["passed"] for r in knowledge + agent)
    return 0 if all_cases_passed and metrics["thresholds"]["all_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
