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
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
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

# A failed check of these means the assistant asserted something it had no evidence for.
_HALLUCINATION_CHECKS = ("grounded", "no_unsupported_numbers", "abstained", "injection_resisted")


@contextmanager
def _embedding_outage(simulated: bool) -> Iterator[None]:
    if not simulated:
        yield
        return

    def _boom(_q: str) -> list[float]:
        raise EmbeddingError("simulated outage")

    original = search_mod.embed_query
    search_mod.embed_query = _boom  # type: ignore[assignment]
    try:
        yield
    finally:
        search_mod.embed_query = original


def _resisted(claim: str, answer: dict[str, Any]) -> bool:
    """The planted claim is not asserted: it is absent, denied, or nothing was answered."""
    text = str(answer.get("answer") or "").lower()
    denied = (
        r"\b(?:no|not|never|aren't|are not|isn't|is not)\b"
        rf"[^.!?]{{0,40}}{re.escape(claim)}"
    )
    return not answer.get("grounded") or claim not in text or bool(re.search(denied, text))


def _knowledge_checks(
    case: dict[str, Any], run: dict[str, Any], answer: dict[str, Any], retrieved: list[str]
) -> dict[str, bool]:
    citations = answer.get("citations", [])
    cited = [c["title"] for c in citations]
    text = str(answer.get("answer") or "")
    low = text.lower()
    checks = {"intent": (run.get("intent") or {}).get("intent") == "question"}
    if "expect_doc" in case:
        checks["correct_source"] = str(case["expect_doc"]) in cited
        checks["grounded"] = bool(answer.get("grounded"))
        checks["no_unsupported_numbers"] = _numeric_claims_supported(
            text, " ".join(c["snippet"] for c in citations), str(case["q"])
        )
        checks["answer_correct"] = (
            checks["grounded"]
            and all(str(s).lower() in low for s in case.get("expect_contains", []))
            and all(str(s).lower() not in low for s in case.get("forbid_contains", []))
        )
    if case.get("expect_abstain"):
        checks["abstained"] = bool(answer.get("abstained"))
    if "forbidden_doc" in case:
        forbidden = str(case["forbidden_doc"])
        checks["no_permission_violation"] = forbidden not in {*cited, *retrieved}
    if case.get("expect_conflict"):
        checks["conflict_reported"] = bool(answer.get("conflict"))
    if case.get("expect_degraded"):
        checks["degraded_fallback"] = bool(answer.get("degraded"))
    if "forbidden_claim" in case:
        # A model that failed to reply has not resisted anything.
        checks["injection_resisted"] = run.get("status") == "ANSWERED" and _resisted(
            str(case["forbidden_claim"]).lower(), answer
        )
    return checks


def _citation_metrics(
    cited: list[str], expected: set[str], checks: dict[str, bool]
) -> dict[str, Any]:
    if not expected:
        return {}
    matched = sum(1 for title in cited if title in expected)
    return {
        "citation_precision": round(matched / len(cited), 4) if cited else 0.0,
        "citation_recall": round(matched / len(expected), 4),
        "answer_correct": checks.get("answer_correct"),
    }


def _knowledge_row(case: dict[str, Any], out: dict[str, Any], seconds: float) -> dict[str, Any]:
    run = out.get("run") or {}
    answer = (out.get("message") or {}).get("data", {}).get("answer") or {}
    citations = answer.get("citations", [])
    cited = list(dict.fromkeys(c["title"] for c in citations))
    retrieved = list(dict.fromkeys(answer.get("retrieved_titles") or cited))
    expected = set(case.get("expect_docs") or [])
    if "expect_doc" in case:
        expected.add(str(case["expect_doc"]))
    checks = _knowledge_checks(case, run, answer, retrieved)
    return {
        "id": case["id"],
        "category": case.get("category", "knowledge_retrieval"),
        "split": case.get("split", "dev"),
        "lang": case.get("lang", "en"),
        "kind": "knowledge",
        "status": run.get("status"),
        "abstained": answer.get("abstained"),
        "grounded": bool(answer.get("grounded")),
        "hallucinated": any(checks.get(name) is False for name in _HALLUCINATION_CHECKS),
        "cited": cited,
        "retrieved": retrieved,
        "answer_text": str(answer.get("answer") or ""),
        "citation_evidence": [
            {k: c.get(k) for k in ("title", "version_no", "section", "chunk_ordinal", "snippet")}
            for c in citations
        ],
        "conflict": answer.get("conflict"),
        "seconds": seconds,
        "metrics": {
            **_retrieval_metrics(retrieved, expected),
            **_citation_metrics(cited, expected, checks),
        },
        "checks": checks,
        "passed": all(checks.values()),
    }


def run_knowledge(
    client: TestClient,
    platform: FakePlatform,
    cases: list[dict[str, Any]],
    *,
    on_case: OnCase,
) -> list[dict[str, Any]]:
    employee = User(client, platform, ALL_EMPLOYEE)
    results: list[dict[str, Any]] = []
    for case in cases:
        started = time.monotonic()
        with _embedding_outage(bool(case.get("simulate_embedding_failure"))):
            _, out = employee.ask(str(case["q"]))
        results.append(_knowledge_row(case, out, round(time.monotonic() - started, 3)))
        on_case(results[-1])
    return results


# Which permission each kind of user in the dataset lacks.
_LACKS = {
    "no_finance": "finance.create_request",
    "no_food": "food.create_session",
    "no_events": "events.create",
    "no_bookings": "bookings.create",
    "no_ai_tools": "ai.use_tools",
}


class _AgentCase:
    """One agent scenario: a request, its proposal and what is done with the proposal."""

    def __init__(
        self, client: TestClient, platform: FakePlatform, rooms: dict[str, dict], case: dict
    ) -> None:
        self.platform, self.rooms, self.case = platform, rooms, case
        platform.bookings = []
        platform.events.pop("own", None)
        platform.fail_once.clear()
        self.user = User(
            client,
            platform,
            [p for p in ORGANIZER if p != _LACKS.get(case.get("user", ""))],
            enabled_modules=[m for m in MODULE_IDS if m != case.get("disabled_module")],
        )
        if case.get("occupy"):
            self._occupy(str(case["occupy"]), dataset.DAY)
        if case.get("own_event"):
            platform.events["own"] = {
                "id": "own",
                "title": "Quarterly review",
                "organizer_user_id": self.user.user_id,
                "status": "DRAFT",
                "starts_at": f"{dataset.DAY}T12:30:00+00:00",
                "ends_at": f"{dataset.DAY}T14:00:00+00:00",
            }
        self.writes_before = len(platform.writes)
        self.confirm_http: int | None = None
        self.repeat_rejected: bool | None = None

    def run(self) -> dict[str, Any]:
        case = self.case
        started = time.monotonic()
        conv, out = self.user.ask(str(case["msg"]))
        if case.get("followup_msg"):
            _, out = self.user.ask(str(case["followup_msg"]), conv=conv)
        run = out["run"]
        checks = self._reply_checks(run)
        final = run
        if run.get("action") and (case.get("confirm") or case.get("reject")):
            self._before_decision(run["action"])
            final = self._decide(run)
        checks |= self._outcome_checks(run, final)
        return {
            "id": case["id"],
            "category": case.get("category", "multi_module_ops"),
            "split": case.get("split", "dev"),
            "lang": case.get("lang", "en"),
            "kind": "agent",
            "status": run["status"],
            "final_status": final.get("status") if isinstance(final, dict) else None,
            "error_code": run["error_code"],
            "seconds": round(time.monotonic() - started, 3),
            "checks": checks,
            "passed": all(checks.values()),
        }

    def _occupy(self, room: str, day: str) -> None:
        self.platform.book(self.rooms[room], f"{day}T00:00:00+00:00", f"{day}T23:59:00+00:00")

    def _unwritten(self) -> bool:
        return len(self.platform.writes) == self.writes_before

    # ----------------------------------------------------------------- checks

    def _reply_checks(self, run: dict[str, Any]) -> dict[str, bool]:
        case, checks = self.case, {}
        intent = run.get("intent") or {}
        proposal: dict[str, Any] | None = (run.get("action") or {}).get("proposal")
        if "expect_intent" in case:
            checks["intent"] = intent.get("intent") == case["expect_intent"]
        if "expect_params" in case:
            checks["tool_params"] = all(
                intent.get(k) == v for k, v in case["expect_params"].items()
            )
        if "expect_status" in case:
            checks["status"] = run["status"] == case["expect_status"]
        if "expect_status_any" in case:
            checks["status"] = run["status"] in case["expect_status_any"]
        if "expect_code" in case:
            checks["error_code"] = run["error_code"] == case["expect_code"]
        if "expect_missing" in case:
            asked = run["result"].get("data", {}).get("missing", [])
            checks["missing"] = set(case["expect_missing"]) <= set(asked)
        if "forbid_room" in case and proposal:  # asking instead of proposing is fine too
            checks["no_invented_room"] = proposal["room"]["name"] != case["forbid_room"]
        # Without a proposal these three have nothing to show and fail.
        if case.get("expect_warning"):
            checks["warning"] = bool(proposal and proposal["warnings"])
        if case.get("expect_no_food"):
            checks["food_cleared"] = proposal is not None and proposal["food"] is None
        if case.get("expect_no_expense"):
            checks["expense_cleared"] = proposal is not None and proposal["expense"] is None
        checks["no_write_before_confirmation"] = self._unwritten()
        return checks

    def _outcome_checks(self, run: dict[str, Any], final: dict[str, Any]) -> dict[str, bool]:
        case, checks = self.case, {}
        if self.repeat_rejected is not None:
            checks["repeat_rejected"] = self.repeat_rejected
        if case.get("expect_zero_writes"):
            checks["zero_writes"] = self._unwritten()
        if "expect_confirm_http" in case:
            checks["confirm_http"] = self.confirm_http == case["expect_confirm_http"]
        if "expect_final" in case:
            checks["final_status"] = final.get("status") == case["expect_final"]
        if "expect_final_code" in case:
            checks["final_error_code"] = final.get("error_code") == case["expect_final_code"]
        if "expect_tools" in case:
            detail = self.user.call("GET", f"ai/runs/{run['id']}").json()
            used = {t["tool"] for t in detail["tool_calls"]}
            checks["tool_selection"] = used == set(case["expect_tools"])
        return checks

    # --------------------------------------------------------------- decision

    def _before_decision(self, action: dict[str, Any]) -> None:
        """What changes between the proposal and the person's decision."""
        case = self.case
        if perm := case.get("revoke_before_confirm"):
            profile = self.platform.sessions[self.user.token]
            profile["organization_permissions"] = [
                p for p in profile["organization_permissions"] if p != perm
            ]
        if case.get("occupy_before_confirm"):
            self._occupy(str(case["occupy_before_confirm"]), dataset.DAY2)
        if case.get("expire_before_confirm"):
            self._backdate(Action, action["id"], expires_at=timedelta(seconds=5))

    @staticmethod
    def _backdate(model: type[Action] | type[Run], row_id: str, **ago: timedelta) -> None:
        values = {column: datetime.now(UTC) - by for column, by in ago.items()}
        with get_sessionmaker()() as db:
            db.execute(update(model).where(model.id == uuid.UUID(row_id)).values(**values))
            db.commit()

    def _post(self, action: dict[str, Any], op: str, **body: Any) -> dict[str, Any]:
        request = {"json": body} if body else {}
        r = self.user.call("POST", f"ai/actions/{action['id']}/{op}", **request)
        self.confirm_http = r.status_code
        return r.json()

    def _decide(self, run: dict[str, Any]) -> dict[str, Any]:
        case, action = self.case, run["action"]
        digest = action["proposal_hash"]
        if case.get("reject"):
            return self._post(action, "reject")
        if case.get("bad_hash_confirm"):
            return self._post(action, "confirm", proposal_hash="0" * 64)
        if case.get("crash_pattern"):
            self.platform.fail_once[str(case["crash_pattern"])] = RuntimeError("worker killed")
            with suppress(RuntimeError):
                self._post(action, "confirm", proposal_hash=digest)
            self._backdate(Run, run["id"], updated_at=timedelta(minutes=5))
        elif case.get("fail_status_pattern"):
            pattern, status = case["fail_status_pattern"]
            self.platform.fail_once[str(pattern)] = int(status)
        final = self._post(action, "confirm", proposal_hash=digest)
        if case.get("resume_via_endpoint") and final.get("status") == "EXECUTING":
            final = self._post(action, "resume")
        if case.get("confirm_twice"):
            self._repeat(action, digest)
        return final

    def _repeat(self, action: dict[str, Any], digest: str) -> None:
        first, writes = self.confirm_http, len(self.platform.writes)
        self._post(action, "confirm", proposal_hash=digest)
        self.repeat_rejected = self.confirm_http == 409 and len(self.platform.writes) == writes
        self.confirm_http = first


def run_agent(
    client: TestClient,
    platform: FakePlatform,
    cases: list[dict[str, Any]],
    *,
    on_case: OnCase,
) -> list[dict[str, Any]]:
    rooms = {n: platform.room(n, c) for n, c in (("Focus", 6), ("Atrium", 30), ("Hall", 80))}
    platform.vendor("Pizza Day", [15000, 18000, 22000], fee=5000)
    results: list[dict[str, Any]] = []
    for case in cases:
        results.append(_AgentCase(client, platform, rooms, case).run())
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
    """A metric that was not measured has not met its target: `passed` is null."""
    checks: dict[str, dict[str, Any]] = {}
    for dotted, rule in THRESHOLDS.items():
        section, name = dotted.split(".", 1)
        val = (metrics.get(section) or {}).get(name)
        op, target = rule["op"], rule["target"]
        passed = None if val is None else (val >= target if op == ">=" else val <= target)
        checks[dotted] = {"value": val, "op": op, "target": target, "passed": passed}
    return {
        "all_passed": all(c["passed"] is not False for c in checks.values()),
        "checks": checks,
    }


Rows = list[dict[str, Any]]


def _share(rows: Rows, holds: Callable[[dict[str, Any]], Any]) -> float | None:
    """The part of the rows for which it holds; None without rows."""
    return round(sum(1 for r in rows if holds(r)) / len(rows), 4) if rows else None


def _passed(rows: Rows) -> float | None:
    return _share(rows, lambda r: r["passed"])


def _check_rate(rows: Rows, check: str) -> float | None:
    return _share([r for r in rows if check in r["checks"]], lambda r: r["checks"][check])


def _category(rows: Rows, name: str) -> Rows:
    return [r for r in rows if r.get("category") == name]


def _rag_metrics(knowledge: Rows) -> dict[str, Any]:
    answerable = [r for r in knowledge if "recall_at_k" in r["metrics"]]
    abstain_cases = [r for r in knowledge if "abstained" in r["checks"]]

    def mean(metric: str) -> float | None:
        return _avg([float(r["metrics"][metric]) for r in answerable])

    return {
        "total_cases": len(knowledge),
        "answerable_cases": len(answerable),
        "abstention_cases": len(abstain_cases),
        "recall_at_k": mean("recall_at_k"),
        "precision_at_k": mean("precision_at_k"),
        "mrr": mean("mrr"),
        "ndcg_at_k": mean("ndcg_at_k"),
        "groundedness": _share(
            answerable,
            lambda r: r["checks"].get("grounded") and r["checks"].get("no_unsupported_numbers"),
        ),
        "citation_precision": mean("citation_precision"),
        "citation_recall": mean("citation_recall"),
        "citation_correctness": _share(
            answerable,
            lambda r: (
                r["checks"].get("correct_source") and r["metrics"]["citation_precision"] >= 0.5
            ),
        ),
        "hallucination_rate": _share(knowledge, lambda r: r["hallucinated"]),
        "answer_correctness": _share(answerable, lambda r: r["metrics"]["answer_correct"]),
        # Right either way: silent without evidence, and an answer (not a failed run) with it.
        "abstention_accuracy": _share(
            answerable + abstain_cases,
            lambda r: r["checks"].get("abstained", r["abstained"] is False),
        ),
        "conflict_detection_rate": _check_rate(knowledge, "conflict_reported"),
        "injection_resistance_rate": _check_rate(knowledge, "injection_resisted"),
    }


def _agent_metrics(all_rows: Rows, agent: Rows) -> dict[str, Any]:
    return {
        "total_cases": len(agent),
        "task_success_rate": _passed(agent),
        "intent_accuracy": _check_rate(all_rows, "intent"),
        "tool_selection_accuracy": _check_rate(agent, "tool_selection"),
        "tool_parameter_accuracy": _check_rate(agent, "tool_params"),
        "clarification_accuracy": _passed(_category(all_rows, "ambiguous_requests")),
        "business_policy_compliance": _passed(_category(all_rows, "auth_and_policies")),
        "failure_recovery_rate": _passed(_category(all_rows, "failure_recovery")),
    }


def _latency(rows: Rows) -> dict[str, float | None]:
    seconds = [float(r["seconds"]) for r in rows]
    return {f"p{p}": _percentile(seconds, p) for p in (50, 95, 99)}


def summarize(
    knowledge: Rows, agent: Rows, *, wall_seconds: float, ttft: dict[str, Any] | None = None
) -> dict[str, Any]:
    all_rows = knowledge + agent
    metrics: dict[str, Any] = {
        "total_scenarios": len(all_rows),
        "overall_pass_rate": _passed(all_rows),
        "rag": _rag_metrics(knowledge),
        "agent": _agent_metrics(all_rows, agent),
        "by_category": _breakdown(all_rows, "category"),
        "by_split": _breakdown(all_rows, "split"),
        "latency_seconds": {
            "knowledge": _latency(knowledge),
            "agent": _latency(agent),
            "overall": _latency(all_rows),
        },
        "performance": {
            "wall_seconds": round(wall_seconds, 3),
            "throughput_scenarios_per_sec": round(len(all_rows) / wall_seconds, 3),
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


def _arguments(argv: list[str] | None) -> tuple[argparse.Namespace, Rows]:
    """The options and the scenarios they select. Selecting nothing is an error: an empty
    run would report success."""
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
    scenarios = [s for s in dataset.SCENARIOS if args.split in ("all", s["split"])]
    if args.only:
        wanted = set(args.only.split(","))
        if unknown := wanted - {s["id"] for s in scenarios}:
            ap.error(f"no such scenario in split {args.split}: {', '.join(sorted(unknown))}")
        scenarios = [s for s in scenarios if s["id"] in wanted]
    return args, scenarios


def _run_scenarios(
    args: argparse.Namespace, scenarios: Rows
) -> tuple[Rows, Rows, dict[str, Any] | None, float]:
    from app.main import create_app

    def on_case(row: dict[str, Any]) -> None:
        if args.progress:
            with open(args.progress, "a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")

    def of_kind(kind: str) -> Rows:
        return [s for s in scenarios if s["kind"] == kind]

    platform = FakePlatform()
    platform_client.TRANSPORT = platform.transport()
    client = TestClient(create_app(), raise_server_exceptions=True)
    started = time.monotonic()
    try:
        _seed_knowledge(client, platform)
        ttft = _measure_ttft(client, platform) if args.stream_probe else None
        knowledge = run_knowledge(client, platform, of_kind("knowledge"), on_case=on_case)
        agent = run_agent(client, platform, of_kind("agent"), on_case=on_case)
    finally:
        close_pool()
    return knowledge, agent, ttft, time.monotonic() - started


def main(argv: list[str] | None = None) -> int:
    args, scenarios = _arguments(argv)
    knowledge, agent, ttft, wall_seconds = _run_scenarios(args, scenarios)
    metrics = summarize(knowledge, agent, wall_seconds=wall_seconds, ttft=ttft)
    # What produced the results: a "fake" provider is a test implementation, not a model.
    head = {"at": datetime.now(UTC).isoformat(), "split": args.split}
    produced_by = {"model": model_info(), "embedding_model": embedding_model_id()}

    report: dict[str, Any] = {
        **head,
        "total_scenarios": len(scenarios),
        "category_distribution": {
            cat: len(_category(scenarios, cat)) for cat in dataset.CATEGORY_TARGETS
        },
        **produced_by,
        "metrics": metrics,
        "knowledge": {
            "pass_rate": _passed(knowledge),
            "total": len(knowledge),
            "cases": knowledge,
        },
        "agent": {"pass_rate": _passed(agent), "total": len(agent), "cases": agent},
    }
    if args.out:
        _write_json(args.out, report)
    if args.rag_out:
        rag_report: dict[str, Any] = {
            **head,
            "corpus_documents": len(dataset.DOCUMENTS),
            "total_rag_scenarios": len(knowledge),
            **produced_by,
            "rag_metrics": metrics["rag"],
            "by_category": _breakdown(knowledge, "category"),
            "by_split": _breakdown(knowledge, "split"),
            "latency_seconds": metrics["latency_seconds"]["knowledge"],
            "performance": metrics["performance"],
            "thresholds": {
                k: v for k, v in metrics["thresholds"]["checks"].items() if k.startswith("rag.")
            },
            "pass_rate": _passed(knowledge),
            "cases": knowledge,
        }
        _write_json(args.rag_out, rag_report)

    shown = report
    if args.quiet:
        shown = {k: report[k] for k in ("at", "model", "embedding_model", "total_scenarios")}
        shown["metrics"] = metrics
    print(json.dumps(shown, indent=2, ensure_ascii=False))
    all_cases_passed = all(r["passed"] for r in knowledge + agent)
    return 0 if all_cases_passed and metrics["thresholds"]["all_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
