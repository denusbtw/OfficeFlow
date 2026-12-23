"""Isolated localhost API probe. One synthetic tenant, one session, up to 100 workers.

Run via uv run --project services/platform-api python scripts/verify_concurrency_and_perf.py
Only for an isolated Compose installation publishing the API on 127.0.0.1:18081.
The caller owns the test volumes. No production data or credentials are required.
"""

import json
import math
import secrets
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

from perf_probe import Client


def main() -> None:
    client = Client("http://127.0.0.1:18081/api/v1")
    tag = uuid.uuid4().hex[:10]
    email = f"{tag}@example.com"
    password = secrets.token_urlsafe(25) + "1aA!"
    client.http.post(
        "auth/signup", json={"email": email, "full_name": "Probe", "password": password}
    ).raise_for_status()
    client.login(email, password)
    org = (
        client.call(
            "POST",
            "organizations",
            json={
                "name": f"Probe {tag}",
                "slug": f"probe-{tag}",
                "timezone": "Europe/Kyiv",
                "currency": "UAH",
            },
        )
        .raise_for_status()
        .json()
    )
    client.org(org["id"])
    resources = [
        client.call(
            "POST",
            "resources",
            json={"resource_type": "WORKSTATION", "name": f"Desk {i}", "capacity": 1},
        )
        .raise_for_status()
        .json()["id"]
        for i in range(20)
    ]
    base = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) + timedelta(days=7)

    def invoke(kind, i):
        start = base + timedelta(hours=i // 20)
        window = {
            "starts_at": start.isoformat(),
            "ends_at": (start + timedelta(minutes=45)).isoformat(),
        }
        if kind == "booking":
            return client.call(
                "POST",
                "bookings",
                json={**window, "resource_id": resources[i % 20], "purpose": "probe"},
            )
        if kind == "event":
            return client.call(
                "POST",
                "events",
                json={
                    **window,
                    "title": f"Event {i}",
                    "category": "meeting",
                    "visibility": "ORGANIZATION",
                },
            )
        return client.call("GET", kind)

    failed = []
    for phase, workers, count, kinds, offset in [
        ("seed", 5, 100, ["event"], 0),
        ("normal", 10, 200, ["events", "resources", "finance/requests", "booking"], 200),
        ("peak-events", 100, 200, ["events"], 500),
        ("peak-resources", 100, 200, ["resources"], 800),
        ("peak-bookings", 100, 200, ["booking"], 1100),
        ("mixed", 25, 500, ["events", "resources", "booking", "notifications", "event"], 1500),
        ("race", 50, 50, ["booking"], 2500),
    ]:

        def send(i, phase=phase, kinds=kinds, offset=offset):
            start = time.monotonic()
            try:
                status = invoke(
                    kinds[i % len(kinds)], offset if phase == "race" else i + offset
                ).status_code
            except Exception as exc:
                status = type(exc).__name__
            return status, (time.monotonic() - start) * 1000

        before = time.monotonic()
        with ThreadPoolExecutor(max_workers=workers) as pool:
            data = list(pool.map(send, range(count)))
        elapsed = time.monotonic() - before
        codes = Counter(str(x[0]) for x in data)
        latencies = sorted(x[1] for x in data)
        stats = {
            f"p{p}_ms": round(latencies[math.ceil(count * p / 100) - 1], 1) for p in (50, 95, 99)
        }
        ok = codes == {"201": 1, "409": 49} if phase == "race" else set(codes) <= {"200", "201"}
        target = 1000 if phase == "normal" else 4000
        print(
            json.dumps(
                dict(
                    phase=phase,
                    workers=workers,
                    n=count,
                    codes=codes,
                    rps=round(count / elapsed, 2),
                    seconds=round(elapsed, 2),
                    **stats,
                    correct=ok,
                    p95_target_ms=target,
                    within_target=stats["p95_ms"] <= target,
                )
            ),
            flush=True,
        )
        if not ok or stats["p95_ms"] > target:
            failed.append(phase)
    if failed:
        raise SystemExit(f"Failed probe gates: {failed}")


if __name__ == "__main__":
    main()
