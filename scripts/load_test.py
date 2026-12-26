"""Load test of the ordinary business API (no AI) at 1 to 100 concurrent clients.

    uv run --project services/platform-api python scripts/load_test.py \
        --platform http://localhost:8000/api/v1 --database postgresql://postgres@localhost:5432/officeflow

Creates one synthetic company through the API and fills it with SQL (500 people, 100 resources,
5,000 events, 20,000 bookings, 5,000 expense requests by default). Every client is a different
signed-in employee and sends requests one after another: about 85 % reads and 15 % writes.
`--think 0` is the hardest case (a client never pauses); people pause for seconds.

Prints JSON: latency percentiles for reads and writes, throughput, unexpected statuses, CPU time
and memory of the API processes, database connections. Then checks that every accepted write is
in the database exactly once and that no exclusive resource is booked twice. Local URLs only.
"""

import argparse
import asyncio
import json
import os
import platform
import random
import statistics
import sys
import time
import uuid
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

import httpx
import psycopg
from psycopg import sql

PASSWORD = "Load-Test-Password-2026!"  # noqa: S105 (synthetic accounts)
EXPECTED = {200, 201, 204, 409}  # 409: somebody else took the slot


def pct(values: list[float], p: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, min(len(ordered) - 1, round(p / 100 * len(ordered)) - 1))]


class Client:
    def __init__(self, base: str, org: str | None = None):
        self.http = httpx.AsyncClient(base_url=base.rstrip("/") + "/", timeout=60)
        self.headers = {"X-Organization-Id": org} if org else {}

    async def login(self, email: str) -> None:
        r = await self.http.post("auth/login", json={"email": email, "password": PASSWORD})
        r.raise_for_status()
        self.headers["X-CSRF-Token"] = r.json()["csrf_token"]

    async def call(self, method: str, path: str, **kw) -> httpx.Response:
        return await self.http.request(method, path, headers=self.headers, **kw)

    async def create(self, path: str, body: dict) -> dict:
        r = await self.call("POST", path, json=body)
        r.raise_for_status()
        return r.json()


# ------------------------------------------------------------------ data


def clone(db, table: str, row_id: str, n: int, changes: dict[str, str]) -> None:
    """Copies one row n times. `changes` maps a column to an SQL expression over `g`."""
    schema, name = table.split(".")
    columns = [
        r[0]
        for r in db.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = %s"
            " AND table_name = %s AND is_generated = 'NEVER' ORDER BY ordinal_position",
            (schema, name),
        )
    ]
    changes = {"id": "gen_random_uuid()", **changes}
    values = sql.SQL(", ").join(
        sql.SQL(changes[c]) if c in changes else sql.Identifier("t", c) for c in columns
    )
    db.execute(
        sql.SQL(
            "INSERT INTO {} ({}) SELECT {} FROM {} t, generate_series(1, %s) g WHERE t.id = %s"
        ).format(
            sql.Identifier(schema, name),
            sql.SQL(", ").join(map(sql.Identifier, columns)),
            values,
            sql.Identifier(schema, name),
        ),
        (n, row_id),
    )


async def company(base: str, dsn: str, size: dict[str, int]) -> dict:
    tag = uuid.uuid4().hex[:8]
    owner = f"load-{tag}@load.example.com"
    c = Client(base)
    signup = {"email": owner, "password": PASSWORD, "full_name": "Load Owner"}
    (await c.http.post("auth/signup", json=signup)).raise_for_status()
    await c.login(owner)
    org = await c.create(
        "organizations",
        {
            "name": f"Load {tag}",
            "slug": f"load-{tag}",
            "timezone": "Europe/Kyiv",
            "currency": "UAH",
        },
    )
    c.headers["X-Organization-Id"] = org["id"]
    room = await c.create(
        "resources", {"resource_type": "ROOM", "name": "Room 0", "capacity": 12, "location": "HQ"}
    )
    start = (datetime.now(UTC) + timedelta(days=1)).replace(minute=0, second=0, microsecond=0)
    period = {"starts_at": start.isoformat(), "ends_at": (start + timedelta(hours=1)).isoformat()}
    event = await c.create("events", {"title": "Event 0", "category": "meeting", **period})
    event = (await c.call("POST", f"events/{event['id']}/publish", json={})).json()
    booking = await c.create("bookings", {"resource_id": room["id"], **period})
    category = await c.create("finance/categories", {"name": "Travel"})
    expense = {
        "category_id": category["id"],
        "title": "Trip 0",
        "estimated_amount_minor": 100_00,
        "currency": "UAH",
        "expected_on": start.date().isoformat(),
    }
    request = await c.create("finance/requests", expense)
    with psycopg.connect(dsn, autocommit=True) as db:
        fill(db, tag, org["id"], room["id"], event["id"], booking["id"], request["id"], size)
        rooms = [
            str(r[0])
            for r in db.execute(
                "SELECT id FROM booking.resources WHERE organization_id = %s", (org["id"],)
            )
        ]
    return {
        "org": org["id"],
        "tag": tag,
        "rooms": rooms,
        "expense": expense,
        "event": event["id"],
        "start": start,
    }


def fill(db, tag, org, room, event, booking, request, size) -> None:
    user, member = db.execute(
        "SELECT user_id, id FROM core.memberships WHERE organization_id = %s", (org,)
    ).fetchone()
    clone(
        db,
        "identity.users",
        user,
        size["people"],
        {"email": f"('p' || g || '-{tag}@load.example.com')", "full_name": "'Person ' || g"},
    )
    db.execute(
        "INSERT INTO core.memberships (id, organization_id, user_id, status, kind)"
        " SELECT gen_random_uuid(), %s, id, 'ACTIVE', 'MEMBER' FROM identity.users"
        " WHERE email LIKE %s",
        (org, f"p%-{tag}@load.example.com"),
    )
    db.execute(
        "INSERT INTO core.role_assignments (id, organization_id, membership_id, role)"
        " SELECT gen_random_uuid(), organization_id, id, 'employee' FROM core.memberships"
        " WHERE organization_id = %s AND id <> %s",
        (org, member),
    )
    db.execute(
        "CREATE TEMP TABLE people AS SELECT row_number() OVER () AS n, id, user_id"
        " FROM core.memberships WHERE organization_id = %s AND id <> %s",
        (org, member),
    )
    person = f"(SELECT {{}} FROM people WHERE n = 1 + mod(g, {size['people']}))"  # noqa: S608
    clone(db, "booking.resources", room, size["resources"] - 1, {"name": "'Room ' || g"})
    db.execute(
        "CREATE TEMP TABLE rooms AS SELECT row_number() OVER () AS n, id FROM booking.resources"
        " WHERE organization_id = %s",
        (org,),
    )
    hour = "t.starts_at + g * interval '20 minutes'"
    clone(
        db,
        "events.events",
        event,
        size["events"],
        {
            "title": "'Event ' || g",
            "organizer_user_id": person.format("user_id"),
            "organizer_membership_id": person.format("id"),
            "starts_at": hour,
            "ends_at": f"{hour} + interval '1 hour'",
        },
    )
    some_room = f"(SELECT id FROM rooms WHERE n = 1 + mod(g, {size['resources']}))"  # noqa: S608
    slot = f"t.starts_at + (1 + g / {size['resources']}) * interval '1 hour'"
    clone(
        db,
        "booking.bookings",
        booking,
        size["bookings"],
        {
            "resource_id": some_room,
            "user_id": person.format("user_id"),
            "starts_at": slot,
            "ends_at": f"{slot} + interval '50 minutes'",
        },
    )
    clone(
        db,
        "finance.expense_requests",
        request,
        size["requests"],
        {"title": "'Trip ' || g", "requester_user_id": person.format("user_id")},
    )
    db.execute("ANALYZE")


# ------------------------------------------------------------------ work


class Work:
    """One employee's requests. Writes that were accepted are remembered for the check."""

    def __init__(self, client: Client, data: dict, number: int):
        self.c, self.data, self.n = client, data, number
        self.accepted: Counter[str] = Counter()
        self.rnd = random.Random(number)  # noqa: S311
        self.reads = [
            ("GET /events", lambda: self.c.call("GET", "events", params={"limit": 20})),
            ("GET /events/{id}", lambda: self.c.call("GET", f"events/{data['event']}")),
            ("GET /resources/availability", self.availability),
            ("GET /bookings?mine", self.my_bookings),
            ("GET /finance/requests", lambda: self.c.call("GET", "finance/requests")),
            ("GET /notifications", lambda: self.c.call("GET", "notifications")),
            ("GET /auth/me", lambda: self.c.call("GET", "auth/me")),
        ]
        self.writes = [
            ("POST /bookings", self.book),
            ("POST /finance/requests", self.expense),
            ("POST /events/{id}/rsvp", self.rsvp),
        ]

    def pick(self):
        kind = "write" if self.rnd.random() < 0.15 else "read"
        return kind, *self.rnd.choice(self.writes if kind == "write" else self.reads)

    def my_bookings(self):
        return self.c.call("GET", "bookings", params={"mine": True, "limit": 20})

    def availability(self):
        start = self.data["start"] + timedelta(hours=self.rnd.randrange(200))
        window = {"from": start.isoformat(), "to": (start + timedelta(hours=1)).isoformat()}
        return self.c.call("GET", "resources/availability", params=window)

    async def book(self):
        """Few slots for many people, so clients do compete for the same one."""
        start = self.data["start"] + timedelta(days=60, hours=self.rnd.randrange(400))
        body = {
            "resource_id": self.rnd.choice(self.data["rooms"]),
            "starts_at": start.isoformat(),
            "ends_at": (start + timedelta(minutes=50)).isoformat(),
            "purpose": f"load-{self.data['run']}",
        }
        return self.count("bookings", await self.c.call("POST", "bookings", json=body))

    async def expense(self):
        body = {**self.data["expense"], "title": f"load-{self.data['run']}"}
        return self.count("requests", await self.c.call("POST", "finance/requests", json=body))

    def rsvp(self):
        status = self.rnd.choice(["ACCEPTED", "DECLINED"])
        path = f"events/{self.data['event']}/rsvp"
        return self.c.call("POST", path, json={"status": status})

    def count(self, what: str, r: httpx.Response) -> httpx.Response:
        self.accepted[what] += r.status_code == 201
        return r


def usage(pids: list[int]) -> tuple[float, float]:
    """CPU seconds and resident MB of the API processes (Linux only)."""
    cpu = rss = 0.0
    for pid in pids:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        cpu += (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")
        rss += int(fields[21]) * os.sysconf("SC_PAGE_SIZE") / 1e6
    return cpu, rss


async def level(clients: list[Client], data: dict, a, dsn: str) -> dict:
    data["run"] = uuid.uuid4().hex[:8]
    works = [Work(c, data, i) for i, c in enumerate(clients)]
    took: dict[str, list[float]] = defaultdict(list)
    by_kind: dict[str, list[float]] = defaultdict(list)
    unexpected: Counter[str] = Counter()
    conflicts = connections = 0
    began = time.perf_counter()
    deadline = began + a.seconds
    cpu_before, rss_before = usage(a.pid)

    async def run(w: Work) -> None:
        nonlocal conflicts
        while time.perf_counter() < deadline:
            kind, name, send = w.pick()
            t = time.perf_counter()
            try:
                status = (await send()).status_code
            except httpx.HTTPError as e:
                status = type(e).__name__
            ms = (time.perf_counter() - t) * 1000
            took[name].append(ms)
            by_kind[kind].append(ms)
            conflicts += status == 409
            if status not in EXPECTED:
                unexpected[f"{name} {status}"] += 1
            if a.think:
                await asyncio.sleep(w.rnd.uniform(0.5, 1.5) * a.think)

    async def watch() -> None:
        nonlocal connections
        async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as db:
            while time.perf_counter() < deadline:
                cur = await db.execute(
                    "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
                    " AND pid <> pg_backend_pid()"
                )
                connections = max(connections, (await cur.fetchone())[0])
                await asyncio.sleep(0.5)

    await asyncio.gather(watch(), *(run(w) for w in works))
    wall = time.perf_counter() - began
    cpu_after, rss_after = usage(a.pid)
    total = sum(map(len, by_kind.values()))
    accepted = sum((w.accepted for w in works), Counter())
    return {
        "clients": len(clients),
        "requests": total,
        "requests_per_second": round(total / wall, 1),
        **{
            kind: {f"p{p}_ms": round(pct(v, p), 1) for p in (50, 95, 99)} | {"n": len(v)}
            for kind, v in by_kind.items()
        },
        "p99_ms": round(pct([x for v in by_kind.values() for x in v], 99), 1),
        "endpoints_p95_ms": {k: round(pct(v, 95), 1) for k, v in sorted(took.items())},
        "median_ms": round(statistics.median(x for v in by_kind.values() for x in v), 1),
        "slot_conflicts": conflicts,
        "unexpected": dict(unexpected),
        "unexpected_rate": round(sum(unexpected.values()) / total, 5),
        "api_cpu_cores": round((cpu_after - cpu_before) / wall, 2),
        "api_rss_mb": [round(rss_before), round(rss_after)],
        "db_connections_max": connections,
        "lost_or_duplicated_writes": lost_or_duplicated(dsn, data, accepted),
    }


def lost_or_duplicated(dsn: str, data: dict, accepted: Counter) -> dict[str, int]:
    """Rows in the database minus requests answered with 201."""
    mark = f"load-{data['run']}"
    with psycopg.connect(dsn) as db:
        bookings = db.execute(
            "SELECT count(*) FROM booking.bookings WHERE purpose = %s", (mark,)
        ).fetchone()[0]
        requests = db.execute(
            "SELECT count(*) FROM finance.expense_requests WHERE title = %s", (mark,)
        ).fetchone()[0]
    return {
        "bookings": bookings - accepted["bookings"],
        "requests": requests - accepted["requests"],
    }


def double_bookings(dsn: str, org: str) -> int:
    with psycopg.connect(dsn) as db:
        return db.execute(
            "SELECT count(*) FROM booking.bookings a JOIN booking.bookings b"
            " ON a.resource_id = b.resource_id AND a.id < b.id AND a.period && b.period"
            " WHERE a.organization_id = %s AND a.status = 'CONFIRMED' AND b.status = 'CONFIRMED'",
            (org,),
        ).fetchone()[0]


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument(
        "--platform",
        nargs="+",
        default=["http://localhost:8000/api/v1"],
        help="Several replicas share the clients",
    )
    ap.add_argument("--database", required=True)
    ap.add_argument("--clients", type=int, nargs="+", default=[1, 10, 25, 50, 100])
    ap.add_argument("--seconds", type=float, default=30)
    ap.add_argument("--think", type=float, default=0, help="Average pause between requests, s")
    ap.add_argument("--pid", type=int, nargs="*", default=[], help="API processes to measure")
    for name, n in {
        "people": 500, "resources": 100, "events": 5000, "bookings": 20000, "requests": 5000
    }.items():  # fmt: skip
        ap.add_argument(f"--{name}", type=int, default=n)
    a = ap.parse_args()
    for url in (*a.platform, a.database):
        if urlparse(url).hostname not in {"localhost", "127.0.0.1"}:
            sys.exit("Only a local installation may be tested")
    size = {k: getattr(a, k) for k in ("people", "resources", "events", "bookings", "requests")}
    data = await company(a.platform[0], a.database, size)
    clients = []
    for i in range(max(a.clients)):
        c = Client(a.platform[i % len(a.platform)], data["org"])
        await c.login(f"p{i + 1}-{data['tag']}@load.example.com")
        clients.append(c)
    levels = [await level(clients[:n], data, a, a.database) for n in a.clients]
    doubles = double_bookings(a.database, data["org"])
    report = {
        "at": datetime.now(UTC).isoformat(),
        "machine": {"cpus": os.cpu_count(), "system": platform.platform()},
        "dataset": size,
        "api_replicas": len(a.platform),
        "seconds_per_level": a.seconds,
        "think_seconds": a.think,
        "levels": levels,
        "double_bookings": doubles,
    }
    print(json.dumps(report, indent=1))
    clean = all(
        x["unexpected_rate"] < 0.001 and not any(x["lost_or_duplicated_writes"].values())
        for x in levels
    )
    return 0 if clean and doubles == 0 else 1


if __name__ == "__main__":
    _lf = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    raise SystemExit(asyncio.run(main(), loop_factory=_lf))
