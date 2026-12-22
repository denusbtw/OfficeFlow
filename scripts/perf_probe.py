"""Measure latency of the main non-AI endpoints (and, separately, the AI pipeline).

    uv run --project services/platform-api python scripts/perf_probe.py \
        --platform http://localhost:8000/api/v1 --ai http://localhost:8100/api/v1

Reads run against the seeded demo company (log in as its admin, see data/README.md), so list
sizes are realistic. Writes run in a throw-away organization the probe creates, so the demo
data is not changed. Prints p50/p95/p99 per endpoint at the given concurrency. Local URLs only.
The numbers describe the machine they were measured on; see docs/testing.md for recorded runs.
"""

import argparse
import os
import statistics
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from urllib.parse import urlparse

import httpx

DEMO_ADMIN = "iryna.melnyk@atlas-digital.example.com"
PASSWORD = os.environ.get("DEMO_PASSWORD", "Demo-Password-2026!")


class Client:
    def __init__(self, base: str):
        self.http = httpx.Client(base_url=base.rstrip("/") + "/", timeout=30)
        self.headers: dict[str, str] = {}

    def login(self, email: str, password: str) -> None:
        r = self.http.post("auth/login", json={"email": email, "password": password})
        r.raise_for_status()
        self.headers["X-CSRF-Token"] = r.json()["csrf_token"]

    def org(self, org_id: str) -> None:
        self.headers["X-Organization-Id"] = org_id

    def call(self, method: str, path: str, **kw) -> httpx.Response:
        return self.http.request(method, path, headers=self.headers, **kw)


def pct(values: list[float], p: float) -> float:
    values = sorted(values)
    k = max(0, min(len(values) - 1, round(p / 100 * len(values)) - 1))
    return values[k]


def measure(name: str, fn, n: int, workers: int) -> dict:
    lat: list[float] = []
    codes: list[int] = []

    def one(i: int) -> None:
        t = time.perf_counter()
        r = fn(i)
        lat.append((time.perf_counter() - t) * 1000)
        codes.append(r.status_code)

    start = time.perf_counter()
    with ThreadPoolExecutor(workers) as ex:
        list(ex.map(one, range(n)))
    errors = sum(code >= 400 for code in codes)
    wall = time.perf_counter() - start
    row = {
        "endpoint": name,
        "n": n,
        "errors": errors,
        "codes": codes,
        "p50": statistics.median(lat),
        "p95": pct(lat, 95),
        "p99": pct(lat, 99),
        "rps": n / wall,
    }
    print(
        f"{name:42} n={n:4} err={errors:3} p50={row['p50']:7.1f}ms "
        f"p95={row['p95']:7.1f}ms p99={row['p99']:7.1f}ms {row['rps']:6.1f} req/s",
        flush=True,
    )
    return row


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--platform", default="http://localhost:8000/api/v1")
    ap.add_argument("--ai", default="http://localhost:8100/api/v1")
    ap.add_argument("-n", type=int, default=200)
    ap.add_argument("-c", "--concurrency", type=int, default=10)
    ap.add_argument("--ai-n", type=int, default=20)
    ap.add_argument("--scratch", action="store_true", help="Read from the empty probe organization")
    a = ap.parse_args()
    for url in (a.platform, a.ai):
        if urlparse(url).hostname not in {"localhost", "127.0.0.1"}:
            sys.exit(f"refusing non-local URL {url}")

    # Writes in a scratch organization.
    w = Client(a.platform)
    email = f"perf-{uuid.uuid4().hex[:10]}@perf.example.com"
    w.http.post(
        "auth/signup",
        json={"email": email, "password": PASSWORD, "full_name": "Perf Probe"},
    ).raise_for_status()
    w.login(email, PASSWORD)
    slug = f"perf-{uuid.uuid4().hex[:8]}"
    org = w.call(
        "POST",
        "organizations",
        json={
            "name": f"Perf {slug}",
            "slug": slug,
            "timezone": "Europe/Kyiv",
            "currency": "UAH",
        },
    ).json()
    w.org(org["id"])
    if a.scratch:
        admin = w
    else:
        admin = Client(a.platform)
        admin.login(DEMO_ADMIN, PASSWORD)
        me = admin.call("GET", "auth/me").json()
        atlas = next(m for m in me["memberships"] if m["organization_slug"].startswith("atlas"))
        admin.org(atlas["organization_id"])
        print(f"reads: {atlas['organization_name']}; concurrency {a.concurrency}")

    rows = []
    rows.append(measure("GET /events", lambda i: admin.call("GET", "events"), a.n, a.concurrency))
    rows.append(
        measure(
            "GET /resources",
            lambda i: admin.call("GET", "resources"),
            a.n,
            a.concurrency,
        )
    )
    day = datetime.now(UTC).replace(hour=9, minute=0, second=0, microsecond=0) + timedelta(days=3)
    window = {"from": day.isoformat(), "to": (day + timedelta(hours=1)).isoformat()}
    rows.append(
        measure(
            "GET /resources/availability",
            lambda i: admin.call("GET", "resources/availability", params=window),
            a.n,
            a.concurrency,
        )
    )
    rows.append(
        measure(
            "GET /finance/requests",
            lambda i: admin.call("GET", "finance/requests"),
            a.n,
            a.concurrency,
        )
    )
    rows.append(
        measure(
            "GET /notifications",
            lambda i: admin.call("GET", "notifications"),
            a.n,
            a.concurrency,
        )
    )

    rooms = [
        w.call(
            "POST",
            "resources",
            json={"resource_type": "ROOM", "name": f"R{k}", "capacity": 8},
        ).json()["id"]
        for k in range(4)
    ]
    base = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) + timedelta(days=30)

    def book(i: int) -> httpx.Response:
        start = base + timedelta(hours=i // len(rooms))
        return w.call(
            "POST",
            "bookings",
            json={
                "resource_id": rooms[i % len(rooms)],
                "starts_at": start.isoformat(),
                "ends_at": (start + timedelta(minutes=50)).isoformat(),
                "purpose": "perf",
            },
        )

    def event(i: int) -> httpx.Response:
        start = base + timedelta(days=1, hours=i)
        return w.call(
            "POST",
            "events",
            json={
                "title": f"Perf {i}",
                "category": "meeting",
                "starts_at": start.isoformat(),
                "ends_at": (start + timedelta(hours=1)).isoformat(),
                "visibility": "ORGANIZATION",
            },
        )

    rows.append(measure("POST /bookings (no conflicts)", book, a.n, a.concurrency))
    rows.append(measure("POST /events", event, a.n, a.concurrency))

    # The same slot from every worker: one wins, the rest get 409 (expected errors).
    clash = base + timedelta(days=5 + a.n // 24)
    body = {
        "resource_id": rooms[0],
        "starts_at": clash.isoformat(),
        "ends_at": (clash + timedelta(hours=1)).isoformat(),
        "purpose": "race",
    }
    race = measure(
        "POST /bookings (same slot, race)",
        lambda i: w.call("POST", "bookings", json=body),
        50,
        a.concurrency,
    )
    print(f"  race: {50 - race['errors']} created, {race['errors']} rejected (expected 1 / 49)")

    if sorted(race["codes"]) != [201] + [409] * 49:
        raise RuntimeError("Unexpected booking outcomes", race["codes"])
    if any(row["errors"] for row in rows):
        raise RuntimeError("HTTP failures during performance probe")

    # AI pipeline, measured separately (spec 30). With the fake model this is the service
    # overhead (retrieval, graph, persistence); a real model adds its own latency on top.
    ai = Client(a.ai)
    ai.http.cookies = admin.http.cookies
    ai.headers = dict(admin.headers)
    st = ai.call("GET", "ai/status")
    if st.status_code == 200:
        print(f"AI model: {st.json()['model']}")
        conv = ai.call("POST", "ai/conversations", json={"title": "perf"}).json()["id"]
        measure(
            "POST /ai/conversations/{id}/messages",
            lambda i: ai.call(
                "POST",
                f"ai/conversations/{conv}/messages",
                json={"content": "What is the travel policy?"},
            ),
            a.ai_n,
            1,
        )
    else:
        print(f"AI service not measured: status {st.status_code}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
