"""Regression tests of the internal security review (audit/security-review.md)."""

import re
import socket
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from urllib.parse import parse_qsl, urlencode

import pytest
from sqlalchemy import insert, select, text
from sqlalchemy.exc import SQLAlchemyError

from app.core import db as dbmod
from app.core import mailer, security, webhooks
from app.core.config import Settings, get_settings
from app.core.db import Base
from tests.conftest import PASSWORD, Api, add_member, create_org, signup_login
from tests.test_email import smtp  # noqa: F401
from tests.test_telegram import init_data, link, tg  # noqa: F401

KEYS = "k:" + "A" * 43 + "="


def _rows(q, **p):
    with dbmod.session_factory()() as db:
        return db.execute(text(q), p).all()


# ------------------------------------------------------------------ sign-in
def test_parallel_password_checks_share_a_memory_budget(monkeypatch):
    """One Argon2id check needs 64 MiB; the container has 1 GiB and 40 threads."""
    lock, running, most = threading.Lock(), [0], [0]

    class Hasher:
        def _slow(self, *_):
            with lock:
                running[0] += 1
                most[0] = max(most[0], running[0])
            time.sleep(0.02)
            with lock:
                running[0] -= 1
            return True

        hash = verify = _slow

    monkeypatch.setattr(security, "_hasher", Hasher())
    with ThreadPoolExecutor(16) as pool:
        for i in range(16):
            pool.submit(security.verify_password if i % 2 else security.hash_password, "x", "x")
    assert 1 <= most[0] <= 4


def test_production_refuses_session_cookies_without_the_secure_flag():
    with pytest.raises(ValueError, match="COOKIE_SECURE"):
        Settings(environment="production", secrets_keys=KEYS, cookie_secure=False)
    assert Settings(environment="production", secrets_keys=KEYS, cookie_secure=True)


def test_password_reset_removes_a_telegram_sign_in_and_linking_is_reported(app, smtp, tg):  # noqa: F811
    """A stolen session can link the thief's Telegram; recovery must end that access."""
    victim = signup_login(app)
    link(victim, 666)
    subjects = _rows(
        "SELECT subject FROM integration.email_messages WHERE to_address = :a", a=victim.email
    )
    assert any("Telegram" in s for (s,) in subjects)

    anon = victim.clone()
    anon.post("auth/password-reset", {"email": victim.email}, org=None)
    with dbmod.session_factory()() as db:
        Mail = mailer.EmailMessageRow
        body = mailer._build(db.scalar(select(Mail).where(Mail.body_encrypted))).get_content()
    token = re.search(r"#token=(\S+)", body)[1]
    r = anon.post(
        "auth/password-reset/confirm", {"token": token, "new_password": PASSWORD + "2"}, org=None
    )
    assert r.status_code == 204, r.text
    assert _rows("SELECT count(*) FROM identity.telegram_accounts") == [(0,)]
    thief = anon.post("auth/telegram/mini-app", {"init_data": init_data(666)}, org=None)
    assert (thief.status_code, thief.json()["error"]["code"]) == (401, "telegram_not_linked")


@pytest.mark.parametrize("raw", ["garbage", "a=1&&", "hash=%D0%B0&auth_date=1"])
def test_malformed_init_data_is_unauthenticated_not_a_crash(app, tg, raw):  # noqa: F811
    r = signup_login(app).post("auth/telegram/mini-app", {"init_data": raw}, org=None)
    assert (r.status_code, r.json()["error"]["code"]) == (401, "invalid_init_data")


def test_init_data_with_an_impossible_date_is_refused(app, tg):  # noqa: F811
    raw = init_data(5, auth_date="9" * 30)
    assert dict(parse_qsl(raw))["hash"] and urlencode(parse_qsl(raw)) == raw
    r = signup_login(app).post("auth/telegram/mini-app", {"init_data": raw}, org=None)
    assert r.status_code == 401


def test_metrics_token_with_odd_characters_is_unauthorized(app, monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import create_app

    monkeypatch.setenv("OFFICEFLOW_METRICS_TOKEN", "m" * 32)
    get_settings.cache_clear()
    try:
        client = TestClient(create_app())
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()
    assert client.get("/metrics", headers={"Authorization": b"Bearer \xff"}).status_code == 401
    assert client.get("/metrics", headers={"Authorization": f"Bearer {'m' * 32}"}).is_success


# ------------------------------------------------------------------ webhooks
def _server(answer) -> int:
    """A receiver that accepts one connection and answers as `answer(connection)`."""
    listener = socket.create_server(("127.0.0.1", 0))

    def serve():
        conn, _ = listener.accept()
        with conn, listener:
            conn.recv(65536)
            try:
                answer(conn)
            except OSError:
                pass  # the sender hung up, which is what the tests want

    threading.Thread(target=serve, daemon=True).start()
    return listener.getsockname()[1]


def _drip_headers(conn):
    conn.sendall(b"HTTP/1.1 200 OK\r\n")
    for i in range(50):
        conn.sendall(b"X-%d: y\r\n" % i)
        time.sleep(0.1)


def _endless_body(conn):
    conn.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
    for _ in range(50):
        conn.sendall(b"x" * 1000)
        time.sleep(0.1)


@pytest.fixture
def local_receivers(monkeypatch, app):
    s = get_settings()
    monkeypatch.setattr(s, "webhook_allow_http", True)
    monkeypatch.setattr(s, "webhook_allow_private_networks", True)
    monkeypatch.setattr(s, "webhook_timeout_seconds", 0.5)


def _ping(admin, port) -> str:
    r = admin.post(
        "webhooks",
        {"url": f"http://127.0.0.1:{port}/", "event_types": ["events.event_published"]},
    )
    assert r.status_code == 201, r.text
    assert admin.post(f"webhooks/{r.json()['id']}/ping").is_success
    return r.json()["id"]


@pytest.mark.parametrize(
    ("answer", "stats"),
    [
        (_drip_headers, {"delivered": 0, "retried": 1, "dead": 0}),
        (_endless_body, {"delivered": 1, "retried": 0, "dead": 0}),  # the status is enough
    ],
)
def test_slow_webhook_receiver_cannot_hold_the_worker(admin, local_receivers, answer, stats):
    _ping(admin, _server(answer))
    started = time.monotonic()
    assert webhooks.send_due(dbmod.session_factory()) == stats
    assert time.monotonic() - started < 2


def test_unreachable_receiver_costs_one_timeout_per_round(admin, local_receivers):
    """Other organizations wait for the same worker."""
    ports = [_server(_drip_headers) for _ in range(3)]
    for port in ports:
        _ping(admin, port)
    other = signup_login(admin.app)
    create_org(other)
    _ping(other, _server(_endless_body))
    stats = webhooks.send_due(dbmod.session_factory())
    assert stats == {"delivered": 1, "retried": 1, "dead": 0}


@pytest.mark.parametrize(
    "ip", ["64:ff9b::7f00:1", "64:ff9b::a9fe:a9fe", "fec0::1", "::7f00:1", "::ffff:127.0.0.1"]
)
def test_addresses_that_lead_back_inside_are_not_public(admin, monkeypatch, ip):
    monkeypatch.setattr(webhooks, "_resolve", lambda host: [ip])
    r = admin.post("webhooks", {"url": "https://a.example.com/", "event_types": ["x"]})
    assert r.status_code == 422
    with pytest.raises(webhooks.UnprocessableEntity, match="non-public"):
        webhooks.check_url("https://a.example.com/")


@pytest.mark.parametrize(
    "url", ["https://a.example.com:99999/", "https://[::1", f"https://{'a' * 70}.example.com/"]
)
def test_malformed_webhook_url_is_a_client_error(admin, url):
    r = admin.post("webhooks", {"url": url, "event_types": ["events.event_published"]})
    assert r.status_code == 422, r.text


# ------------------------------------------------------------------ secrets at rest, logs
def test_replayable_answers_do_not_keep_live_secrets_in_clear(admin):
    r = admin.post(
        "api-tokens",
        {"name": "ci", "scopes": ["events.create"], "expires_in_days": 7},
    )
    assert r.status_code == 201, r.text
    key = {"Idempotency-Key": "rotate-1"}
    url = f"api-tokens/{r.json()['id']}/rotate"
    first, again = admin.post(url, headers=key), admin.post(url, headers=key)
    assert first.status_code == 200, first.text
    assert first.json() == again.json() and again.headers["Idempotent-Replayed"] == "true"
    stored = str(_rows("SELECT response_body FROM core.idempotency_keys"))
    assert first.json()["token"] not in stored and "enc:v1:" in stored


def test_database_errors_do_not_carry_personal_data(app):
    with pytest.raises(SQLAlchemyError) as exc, dbmod.session_factory()() as db:
        db.execute(text("SELECT CAST(:v AS uuid)"), {"v": "maria@example.com"})
    assert "[SQL parameters hidden" in str(exc.value)


def test_api_answers_are_not_sniffed(admin):
    assert admin.get("auth/me", org=None).headers["x-content-type-options"] == "nosniff"


# ------------------------------------------------------------------ every route
PUBLIC = {
    "POST /api/v1/auth/signup": "creates the account",
    "POST /api/v1/auth/login": "the password is the credential",
    "POST /api/v1/auth/password-reset": "the person cannot sign in; same answer for any address",
    "POST /api/v1/auth/password-reset/confirm": "the e-mailed token is the credential",
    "POST /api/v1/auth/telegram/mini-app": "the signed initData is the credential",
    "POST /api/v1/telegram/webhook": "Telegram calls it; the secret header is the credential",
    "GET /healthz": "liveness, no data",
    "GET /readyz": "readiness, no data",
    "GET /metrics": "no tenant data; protected when OFFICEFLOW_METRICS_TOKEN is set",
    "GET /api/v1/openapi.json": "documentation",
    "GET /api/v1/docs": "documentation",
    "GET /docs/oauth2-redirect": "documentation",
    "GET /redoc": "documentation",
}
NO_ORGANIZATION = re.compile("/api/v1/(auth|me|platform|invitations)/|/api/v1/organizations$")
FOREIGN = uuid.uuid4()  # the id of every planted object
NOW = "2027-01-04T09:00:00Z"
SAMPLES = {  # by format or pattern
    "uuid": str(FOREIGN),
    "date": "2027-01-04",
    "date-time": NOW,
    "email": "a@example.com",
    "^[A-Z]{3}$": "UAH",
    "^[A-Z]{2}$": "UA",
    "^[a-v0-9]{5,300}$": "abcde",
}
BY_NAME = {
    "ends_at": "2027-01-04T10:00:00Z",
    "period_end": "2027-02-04",
    "start_local": "2027-01-04T09:00:00",
    "max_active_bookings": 1,
    "event_types": ["events.event_published"],
}


VALUES = {"currency": "UAH", "base_currency": "USD", "quote_currency": "UAH", "country_code": "UA"}
OVERRIDES = {
    "delegations": {"delegate_user_id": uuid.uuid4()},
    "module_configurations": {"lifecycle_state": "DISABLED"},
    "role_assignments": {"role": "employee"},
    # A terminal private job intentionally has no stored plaintext/ciphertext.
    "telegram_ai_jobs": {"status": "SUPPRESSED", "encrypted_question": None},
}


def _routes(routes) -> set[tuple[str, str]]:
    """Every route that is served, documented or not."""
    found = set()
    for r in routes:
        if inner := getattr(r, "original_router", None):
            prefix = r.include_context.prefix
            found |= {(m, prefix + p) for m, p in _routes(inner.routes)}
        elif methods := getattr(r, "methods", None):
            found |= {(m, r.path) for m in methods - {"HEAD"}}
    return found


def _sample(schema: dict, spec: dict):
    """The smallest value the schema accepts; every id is FOREIGN."""
    if ref := schema.get("$ref"):
        return _sample(spec["components"]["schemas"][ref.rsplit("/", 1)[1]], spec)
    if options := schema.get("anyOf") or schema.get("allOf"):
        return _sample(options[0], spec)
    if "const" in schema or "enum" in schema:
        return schema.get("const") or schema["enum"][0]
    kind = schema.get("type")
    if kind == "object":
        props = schema.get("properties", {})
        wanted = [n for n in props if n in schema.get("required", []) or "_id" in n or n in BY_NAME]
        return {n: BY_NAME.get(n, _sample(props[n], spec)) for n in wanted}
    if kind == "array":
        return [_sample(schema["items"], spec)] * max(1, schema.get("minItems", 0))
    if kind == "string":
        rule = schema.get("format") or schema.get("pattern", "")
        if options := re.match(r"\^\((\w+)\|", rule):
            return options[1]
        return SAMPLES.get(rule) or "x" * max(1, schema.get("minLength", 0))
    return {"integer": schema.get("minimum", 1), "number": 1, "boolean": False}.get(kind)


def _row(table, organization_id: str) -> dict:
    """A value for every column that needs one. All ids are FOREIGN, times grow by column."""
    checks = " ".join(str(c.sqltext) for c in table.constraints if hasattr(c, "sqltext"))
    row, clock = {}, datetime.fromisoformat(NOW)
    for i, col in enumerate(table.c):
        needed = not col.nullable and col.default is None and col.server_default is None
        kind = col.type.python_type
        if col is table.autoincrement_column or not (needed or col.name == "id"):
            continue
        if options := re.search(rf"\b{col.name} IN \('(\w+)'", checks):
            row[col.name] = options[1]
        elif kind is str:
            row[col.name] = str(VALUES.get(col.name, "x"))
        elif issubclass(kind, date):
            at = clock + timedelta(days=i)
            row[col.name] = at if kind is datetime else at.date()
        else:
            row[col.name] = {uuid.UUID: FOREIGN, dict: {}, list: [], bool: False}.get(kind, 10)
    return {**row, **OVERRIDES.get(table.name, {}), "organization_id": uuid.UUID(organization_id)}


def _tenant_tables():
    return [t for t in Base.metadata.sorted_tables if "organization_id" in t.c]


def _plant(organization_id: str) -> None:
    """One row in every tenant table, without foreign keys: the walk needs ids that exist,
    not a story that makes sense."""
    with dbmod.get_engine().begin() as conn:
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        for table in _tenant_tables():
            conn.execute(insert(table).values(_row(table, organization_id)))


def _content(organization_id: str) -> dict[str, str]:
    q = "SELECT string_agg(t::text, '|' ORDER BY t::text) FROM {} t WHERE organization_id = :o"
    with dbmod.get_engine().connect() as conn:
        return {
            t.fullname: conn.scalar(text(q.format(t.fullname)), {"o": organization_id})
            for t in _tenant_tables()
        }


def _url(path: str) -> str:
    return re.sub(r"\{\w+\}", str(FOREIGN), path)


def _body(op: dict, spec: dict):
    body = op.get("requestBody")
    return _sample(body["content"]["application/json"]["schema"], spec) if body else None


def _call(api, method: str, path: str, spec: dict, **kw):
    op = spec["paths"][path][method.lower()]
    body = _body(op, spec)
    if method == "PATCH" and "/mock/outlook/calendars/{calendar_id}/events/{event_id}" in path:
        # GraphPatch has optional fields but requires at least one actual edit.
        # Exercise the normal authorized route with a valid schema, not a 422.
        body = {"subject": "Synthetic date update"}
    query = {
        p["name"]: _sample(p["schema"], spec)
        for p in op.get("parameters", [])
        if p["in"] == "query" and p.get("required")
    }
    return api.request(
        method, _url(path), params=query, json=body, headers={"If-Match": '"1"'}, **kw
    )


def test_every_route_needs_a_session_unless_listed_as_public(app):
    served = {f"{method} {path}" for method, path in _routes(app.routes)}
    assert set(PUBLIC) <= served and len(served) > 200
    anon = Api(app, "nobody@example.com")
    open_routes = {
        key
        for key in served - set(PUBLIC)
        if anon.request(key.split()[0], _url(key.split()[1]), json={}).status_code != 401
    }
    assert open_routes == set()
    documented = {
        f"{method.upper()} {path}"
        for path, item in app.openapi()["paths"].items()
        for method, op in item.items()
        if not op.get("security")
    }
    assert documented == {k for k in PUBLIC if k in documented}


@pytest.fixture
def plugin_schemas(database):
    """Plugin teardown drops tables but leaves their mappers in shared metadata."""
    from sqlalchemy import inspect

    from examples.inventory_module import plugin as inventory
    from examples.visitor_log_module import plugin as visitors

    engine = dbmod.get_engine()
    created = []
    with engine.begin() as conn:
        inspector = inspect(conn)
        for module, model in (
            (inventory, inventory.InventoryItem),
            (visitors, visitors.VisitorEntry),
        ):
            table = model.__table__
            if not inspector.has_table(table.name, schema=table.schema):
                module.ensure_tables(conn)
                created.append(table)
    try:
        yield
    finally:
        with engine.begin() as conn:
            for table in reversed(created):
                table.drop(conn)


@pytest.fixture
def strangers(app, plugin_schemas):
    """The administrator of one organization, and another organization with one of everything."""
    victim, attacker = signup_login(app), signup_login(app)
    create_org(victim)
    create_org(attacker)
    _plant(victim.org)
    assert all(_content(victim.org).values())
    return attacker, victim


def test_no_route_serves_an_organization_to_a_stranger(app, strangers):
    attacker, victim = strangers
    spec, before = app.openapi(), _content(victim.org)
    answers = {
        f"{method.upper()} {path}": _call(attacker, method.upper(), path, spec, org=victim.org)
        for path, item in spec["paths"].items()
        for method in item
        if path.startswith("/api/v1/") and not NO_ORGANIZATION.search(path)
    }
    assert len(answers) > 180
    assert {k: r.status_code for k, r in answers.items() if r.status_code != 404} == {}
    assert _content(victim.org) == before


def test_no_route_reads_or_changes_an_object_of_another_organization(app, strangers):
    """The attacker is an administrator with every permission, in the wrong organization."""
    attacker, victim = strangers
    spec, before = app.openapi(), _content(victim.org)
    answers = {
        f"{method.upper()} {path}": _call(attacker, method.upper(), path, spec)
        for path, item in spec["paths"].items()
        for method in item
        if "{" in path and "{module_id}" not in path
    }
    assert len(answers) > 120
    unknown = {"PATCH /api/v1/finance/categories/{category_id}": 422}  # as for a random id
    assert {k: r.status_code for k, r in answers.items() if r.status_code != 404} == unknown
    assert _content(victim.org) == before


def test_no_list_shows_an_object_of_another_organization(app, strangers):
    attacker, victim = strangers
    assert str(FOREIGN) in victim.get("departments").text
    spec = app.openapi()
    lists = [p for p, item in spec["paths"].items() if "get" in item and "{" not in p]
    answers = {path: _call(attacker, "GET", path, spec) for path in lists}
    assert len(answers) > 40
    assert [p for p, r in answers.items() if str(FOREIGN) in r.text or r.status_code >= 500] == []


def _unknown(r) -> bool:
    code = r.json()["error"]["code"]
    return r.status_code == 404 or (r.status_code == 422 and code.startswith("unknown_"))


def test_no_body_can_refer_to_an_object_of_another_organization(app, strangers):
    attacker, victim = strangers
    spec, before = app.openapi(), _content(victim.org)
    answers = {
        f"{method.upper()} {path}": _call(attacker, method.upper(), path, spec)
        for path, item in spec["paths"].items()
        for method, op in item.items()
        if "{" not in path and str(FOREIGN) in str(_body(op, spec))
    }
    assert len(answers) > 12
    assert {k: r.text for k, r in answers.items() if not _unknown(r)} == {}
    assert _content(victim.org) == before


# ------------------------------------------------------------------ sessions
def _age_session(assignment: str) -> None:
    with dbmod.get_engine().begin() as conn:
        conn.execute(text(f"UPDATE identity.sessions SET {assignment}"))  # noqa: S608


@pytest.mark.parametrize(
    "aged",
    [
        "last_seen_at = now() - interval '12 hours 1 minute'",
        "expires_at = now()",
        "revoked_at = now()",
    ],
)
def test_session_ends_when_idle_too_old_or_revoked(admin, aged):
    assert admin.get("auth/me", org=None).status_code == 200
    _age_session(aged)
    assert admin.get("auth/me", org=None).status_code == 401
    assert admin.get("events").status_code == 401


def test_a_disabled_account_loses_its_open_sessions(admin):
    with dbmod.get_engine().begin() as conn:
        conn.execute(text("UPDATE identity.users SET status = 'DISABLED'"))
    assert admin.get("auth/me", org=None).status_code == 401
    assert admin.get("events").status_code == 401


def test_sign_in_never_reuses_a_session_id_from_the_browser(app):
    api = signup_login(app)
    planted = "a" * 43
    api.client.cookies.clear()
    api.client.cookies.set("of_session", planted)
    r = api.post("auth/login", {"email": api.email, "password": PASSWORD}, org=None)
    first = r.cookies["of_session"]
    second = api.post("auth/login", {"email": api.email, "password": PASSWORD}, org=None)
    assert len({planted, first, second.cookies["of_session"]}) == 3
    stored = {h for (h,) in _rows("SELECT token_hash FROM identity.sessions")}
    assert security.token_digest(first) in stored and first not in stored


def test_idempotency_key_of_one_person_means_nothing_for_another(admin):
    other = add_member(admin, roles=[{"role": "org_admin"}])
    r = admin.post("api-tokens", {"name": "ci", "scopes": ["events.create"]})
    url, key = f"api-tokens/{r.json()['id']}/rotate", {"Idempotency-Key": "same"}
    mine, theirs = admin.post(url, headers=key), other.post(url, headers=key)
    assert mine.status_code == theirs.status_code == 200, theirs.text
    assert "Idempotent-Replayed" not in theirs.headers
    assert mine.json()["token"] != theirs.json()["token"]
