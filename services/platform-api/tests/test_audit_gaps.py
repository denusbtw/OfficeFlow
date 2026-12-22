"""Password change and reset, notification language, archived events and event
reports, CSV import and export."""

import re
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from app.core import csvio, mailer
from app.core.l10n import T, resolve
from app.core.money import format_minor, parse_major
from tests.conftest import (
    PASSWORD,
    add_member,
    create_org,
    drain,
    future,
    iso,
    signup_login,
    template_id,
)
from tests.test_email import FakeSMTP, _rows, _sf, smtp  # noqa: F401 - fixture

NEW = "a brand new passphrase"


def ok(r, status=200):
    assert r.status_code == status, r.text
    return r.json() if r.content else None


def _err(r):
    return r.status_code, r.json()["error"]["code"]


def _mail(smtp_, to):  # the newest message to an address
    mailer.send_due(_sf())
    return [m for m in smtp_.sent if m["To"] == to]


# ------------------------------------------------------------------ password


def test_change_password_keeps_this_session_and_ends_the_others(app):
    api = signup_login(app)
    old = PASSWORD
    other = api.clone()
    ok(other.post("auth/login", {"email": api.email, "password": old}))
    r = api.post("auth/me/password", {"current_password": "wrong", "new_password": NEW})
    assert _err(r) == (422, "wrong_password")
    r = api.post("auth/me/password", {"current_password": old, "new_password": old})
    assert _err(r) == (422, "password_unchanged")
    r = api.post("auth/me/password", {"current_password": old, "new_password": "short"})
    assert r.status_code == 422
    ok(api.post("auth/me/password", {"current_password": old, "new_password": NEW}), 204)
    assert api.get("auth/me").status_code == 200
    assert other.get("auth/me").status_code == 401
    fresh = api.clone()
    assert fresh.post("auth/login", {"email": api.email, "password": old}).status_code == 401
    ok(fresh.post("auth/login", {"email": api.email, "password": NEW}))
    assert _rows(
        "SELECT count(*) FROM audit.audit_events WHERE action='user.password_changed'"
    ) == [(1,)]


def test_wrong_current_password_locks_like_a_login(app):
    api = signup_login(app)
    body = {"current_password": "wrong", "new_password": NEW}
    codes = [api.post("auth/me/password", body).status_code for _ in range(12)]
    assert codes[0] == 422 and codes[-1] == 429


def test_sso_account_has_no_password_to_change(app):
    api = signup_login(app)
    with _sf()() as db:
        db.execute(text("UPDATE identity.users SET password_hash = NULL"))
        db.commit()
    r = api.post("auth/me/password", {"current_password": "x", "new_password": NEW})
    assert _err(r) == (409, "password_not_set")
    ok(api.post("auth/password-reset", {"email": api.email}), 202)
    assert _rows("SELECT count(*) FROM identity.password_reset_tokens") == [(0,)]


def test_password_reset_end_to_end(app, smtp):  # noqa: F811
    api = signup_login(app)
    anon = api.clone()
    known = anon.post("auth/password-reset", {"email": api.email})
    unknown = anon.post("auth/password-reset", {"email": "nobody@example.com"})
    assert known.status_code == unknown.status_code == 202 and known.json() == unknown.json()
    # A second request within a minute sends nothing more.
    ok(anon.post("auth/password-reset", {"email": api.email}), 202)

    stored = _rows("SELECT body, body_encrypted FROM integration.email_messages")
    assert len(stored) == 1 and stored[0][1] is True and "reset-password" not in stored[0][0]
    [mail] = _mail(smtp, api.email)
    token = re.search(r"https://app\.example\.com/reset-password#token=(\S+)", mail.get_content())[
        1
    ]
    assert token not in str(_rows("SELECT token_hash FROM identity.password_reset_tokens"))

    confirm = "auth/password-reset/confirm"
    bad = anon.post(confirm, {"token": "x" * 43, "new_password": NEW})
    assert _err(bad) == (422, "reset_token_invalid")
    ok(anon.post(confirm, {"token": token, "new_password": NEW}), 204)
    assert api.get("auth/me").status_code == 401  # every session ended
    again = anon.post(confirm, {"token": token, "new_password": NEW + "!"})
    assert _err(again) == (422, "reset_token_invalid")
    ok(anon.post("auth/login", {"email": api.email, "password": NEW}))
    assert "changed" in _mail(smtp, api.email)[-1]["Subject"]


def test_reset_token_expires_and_is_cleaned_up(app, smtp):  # noqa: F811
    from app.core.jobs import cleanup
    from app.core.scheduler import JobContext

    api = signup_login(app)
    ok(api.clone().post("auth/password-reset", {"email": api.email}), 202)
    token = re.search(r"#token=(\S+)", _mail(smtp, api.email)[0].get_content())[1]
    with _sf()() as db:
        db.execute(text("UPDATE identity.password_reset_tokens SET expires_at = now()"))
        db.commit()
    r = api.clone().post("auth/password-reset/confirm", {"token": token, "new_password": NEW})
    assert _err(r) == (422, "reset_token_invalid")
    with _sf()() as db:
        cleanup(db, JobContext(datetime.now(UTC) + timedelta(seconds=1), "test"))
        db.commit()
    assert _rows("SELECT count(*) FROM identity.password_reset_tokens") == [(0,)]


# ------------------------------------------------------------------ language


def test_text_rendering():
    t = T("Hi {name}", "Вітаю, {name}", name="{oops} {0}")
    assert t.render("en") == "Hi {oops} {0}" and t.render("uk-UA") == "Вітаю, {oops} {0}"
    assert t.render("de") == "Hi {oops} {0}"
    assert T("[{x}]", "<{x}>", x=T("a", "б")).render("uk") == "<б>"
    assert resolve(None, "uk-UA") == "uk" and resolve("fr", None) == "en"


def test_every_builder_speaks_both_languages():
    """Titles and bodies are T(...) or data, never a sentence in one language."""
    import ast
    import pathlib

    root = pathlib.Path(__file__).parents[1] / "app" / "modules"
    messages = 0
    for f in [*root.glob("*/notifications.py"), root / "booking" / "sync.py"]:
        for node in ast.walk(ast.parse(f.read_text())):
            name = getattr(getattr(node, "func", None), "id", None)
            if name not in ("Message", "_participants", "_group", "_to_owner", "_requester"):
                continue
            messages += 1
            texts = node.args[1:3] if name == "Message" else node.args[:1]
            for arg in texts:
                words = [
                    c.value
                    for c in getattr(arg, "values", [arg])
                    if isinstance(c, ast.Constant) and re.search("[A-Za-z]", str(c.value))
                ]
                assert not words, f"{f}:{arg.lineno}: {words}"
    assert messages > 15


def test_notifications_follow_the_reader_then_the_organization(app, admin, smtp):  # noqa: F811
    ok(admin.patch("organizations/current", {"locale": "uk"}))
    emp = add_member(admin)
    ok(emp.patch("auth/me/preferences", {"locale": "en"}))
    assert ok(emp.get("auth/me/preferences")) == {"email_notifications": True, "locale": "en"}
    boss = add_member(admin)
    starts = future(72)
    ev = ok(
        admin.post(
            "events",
            {
                "template_id": template_id(admin, "training"),
                "title": "Demo",
                "starts_at": iso(starts),
                "ends_at": iso(starts + timedelta(hours=1)),
                "timezone": "Europe/Kyiv",
            },
        ),
        201,
    )
    ids = [ok(x.get("auth/me"))["user"]["id"] for x in (emp, boss)]
    ok(admin.post(f"events/{ev['id']}/invitations", {"user_ids": ids}))
    ok(admin.post(f"events/{ev['id']}/publish"))
    drain()
    assert ok(emp.get("notifications"))["items"][0]["title"] == "Event published: Demo"
    assert ok(boss.get("notifications"))["items"][0]["title"] == "Подію опубліковано: Demo"
    assert "Відкрити OfficeFlow" in _mail(smtp, boss.email)[-1].get_content()
    assert "Open OfficeFlow" in _mail(smtp, emp.email)[-1].get_content()
    # null: back to the organization's language
    assert ok(emp.patch("auth/me/preferences", {"locale": None}))["locale"] is None
    assert emp.patch("auth/me/preferences", {"locale": "de"}).status_code == 422


# ------------------------------------------------------------------ events


def _event(admin, **over):
    starts = future(48)
    body = {
        "template_id": template_id(admin, "training"),
        "title": "=Demo",
        "starts_at": iso(starts),
        "ends_at": iso(starts + timedelta(hours=1)),
        "timezone": "UTC",
    }
    return ok(admin.post("events", {**body, **over}), 201)


def test_archive_only_finished_events_and_only_by_the_manager(admin):
    emp = add_member(admin)
    ev = _event(admin)
    path = f"events/{ev['id']}"
    assert _err(admin.post(f"{path}/archive")) == (409, "invalid_state_transition")
    ok(admin.post(f"{path}/publish"))
    ok(admin.post(f"{path}/cancel"))
    assert emp.post(f"{path}/archive").status_code == 403
    assert ok(admin.post(f"{path}/archive"))["archived_at"]
    ok(admin.post(f"{path}/archive"))  # idempotent
    assert ok(admin.get("events"))["total"] == 0
    assert [e["id"] for e in ok(admin.get("events?archived=true"))["items"]] == [ev["id"]]
    assert ok(admin.get(path))["status"] == "CANCELLED"
    assert ok(admin.post(f"{path}/unarchive"))["archived_at"] is None
    assert ok(admin.get("events"))["total"] == 1


def test_event_report_counts_and_csv(admin):
    people = [add_member(admin, name=n) for n in ("Ann", "Bob", "Cid", "=Dan")]
    ids = [ok(p.get("auth/me"))["user"]["id"] for p in people]
    ev = _event(admin)
    path = f"events/{ev['id']}"
    ok(admin.post(f"{path}/invitations", {"user_ids": ids}))
    ok(admin.post(f"{path}/publish"))
    for p, answer in zip(people, ("ACCEPTED", "ACCEPTED", "DECLINED"), strict=False):
        ok(p.post(f"{path}/rsvp", {"status": answer}))
    ok(admin.post(f"{path}/guests", {"full_name": "Guest", "email": "g@example.com"}), 201)
    assert people[0].get(f"{path}/report").status_code == 403
    assert people[0].get(f"{path}/report.csv").status_code == 403
    before = ok(admin.get(f"{path}/report"))
    assert before["no_show"] is None and before["turnout_rate"] is None
    with _sf()() as db:
        db.execute(
            text("UPDATE events.events SET starts_at = now() - interval '1 hour', ends_at = now()")
        )
        db.commit()
    ok(admin.post(f"{path}/start"))
    entries = [{"user_id": ids[0], "status": "PRESENT"}]
    ok(admin.put(f"{path}/attendance", {"entries": entries}))
    ok(admin.post(f"{path}/complete"))
    rep = ok(admin.get(f"{path}/report"))
    want = {"accepted": 2, "declined": 1, "present": 1, "no_show": 1, "turnout_rate": 50}
    assert {k: rep[k] for k in want} == want and rep["guests"] == 1
    assert rep["invited"] == rep["accepted"] + rep["declined"] + rep["no_answer"]
    csv_text = admin.get(f"{path}/report.csv").text
    assert "'=Dan" in csv_text and "GUEST,Guest" in csv_text and "g@example.com" not in csv_text


# ------------------------------------------------------------------ CSV


def test_money_parsing():
    assert parse_major("120,50", "UAH") == 12050 and parse_major("1 200.5", "UAH") == 120050
    assert parse_major("500", "JPY") == 500 and format_minor(5, "UAH") == "0.05 UAH"
    for bad in ("1,200", "1e3", "NaN", "", "abc", "1.005", "1,200.00", "Infinity"):
        with pytest.raises(ValueError):
            parse_major(bad, "UAH")


def test_csv_guard_round_trips():
    for s in ("=1+1", " =x", "-5", "@a", "'quoted", "plain", ""):
        assert csvio.unsafe(csvio.safe(s)) == s
    assert csvio.safe("=1+1") == "'=1+1" and csvio.safe(" =x").startswith("'")


def _vendor(admin):
    return ok(
        admin.post("food/vendors", {"name": "Pizza", "kind": "RESTAURANT", "currency": "UAH"}), 201
    )["id"]


def test_menu_import_is_all_or_nothing_and_round_trips(admin):
    vid = _vendor(admin)
    path = f"food/vendors/{vid}/menu"
    bad = "name,price\nSoup,50\nBread,abc\nSoup,60\n,10\n"
    r = admin.post(f"{path}/import", {"csv": bad})
    assert _err(r) == (422, "csv_rows_invalid")
    assert [e["line"] for e in r.json()["error"]["details"]["errors"]] == [3, 5]
    r = admin.post(f"{path}/import", {"csv": "name,price\nSoup,50\nSoup,60\n"})
    assert r.json()["error"]["details"]["errors"][0]["line"] == 3
    assert ok(admin.get(path)) == []
    r = admin.post(f"{path}/import", {"csv": "title,price\nSoup,50\n"})
    assert _err(r) == (422, "csv_header_invalid")

    good = "\ufeffname;price;allergens;available\r\nСуп;50,25;gluten|milk;так\r\nBread;10;;ні\r\n"
    dry = ok(admin.post(f"{path}/import", {"csv": good, "dry_run": True}))
    assert dry == {"dry_run": True, "created": 2, "updated": 0}
    assert ok(admin.get(path)) == []
    assert ok(admin.post(f"{path}/import", {"csv": good}))["created"] == 2
    items = {m["name"]: m for m in ok(admin.get(f"{path}?include_unavailable=true"))}
    assert items["Суп"]["price_minor"] == 5025 and items["Суп"]["allergens"] == ["gluten", "milk"]
    assert items["Bread"]["available"] is False
    # A partial file changes only its own columns.
    out = ok(admin.post(f"{path}/import", {"csv": "name,price\nBread,12\n"}))
    assert (out["created"], out["updated"]) == (0, 1)
    items = {m["name"]: m for m in ok(admin.get(f"{path}?include_unavailable=true"))}
    assert items["Bread"]["available"] is False and items["Bread"]["price_minor"] == 1200
    exported = admin.get(f"food/vendors/{vid}/menu.csv").text
    same = ok(admin.post(f"{path}/import", {"csv": exported}))
    assert (same["created"], same["updated"]) == (0, 0)
    emp = add_member(admin)
    assert emp.post(f"{path}/import", {"csv": good}).status_code == 403


def test_menu_import_cannot_reach_another_tenant(app, admin):
    vid = _vendor(admin)
    stranger = signup_login(app)
    create_org(stranger)
    r = stranger.post(f"food/vendors/{vid}/menu/import", {"csv": "name,price\nX,1\n"})
    assert r.status_code == 404


def test_request_import_creates_drafts_once(admin):
    category = ok(admin.post("finance/categories", {"name": "Їжа та напої"}), 201)
    csv_text = (
        "title,category,amount,expected_on,kind\n"
        "Pizza,їжа та напої,1200.50,2027-01-15,purchase\n"
        '"Tea, coffee",Їжа та напої,300,2027-01-16,\n'
    )
    bad = csv_text + "X,Unknown,5,2027-01-01,\nY,Їжа та напої,5,yesterday,\n"
    r = admin.post("finance/requests/import", {"csv": bad})
    assert [e["line"] for e in r.json()["error"]["details"]["errors"]] == [4, 5]
    assert ok(admin.get("finance/requests"))["total"] == 0
    dry = ok(admin.post("finance/requests/import", {"csv": csv_text, "dry_run": True}))
    assert dry["created"] == 2 and ok(admin.get("finance/requests"))["total"] == 0
    for _ in range(2):  # the retry replays
        out = ok(
            admin.post(
                "finance/requests/import", {"csv": csv_text}, headers={"Idempotency-Key": "k1"}
            )
        )
        assert out["created"] == 2
    items = ok(admin.get("finance/requests"))["items"]
    assert len(items) == 2 and {x["status"] for x in items} == {"DRAFT"}
    assert {x["category_id"] for x in items} == {category["id"]}
    assert {x["estimated_amount_minor"] for x in items} == {120050, 30000}


def test_csv_row_limit():
    from app.core.errors import UnprocessableEntity

    body = "a\n" + "1\n" * (csvio.MAX_ROWS + 1)
    with pytest.raises(UnprocessableEntity) as e:
        csvio.parse(body, required=["a"], convert=dict)
    assert e.value.code == "csv_too_many_rows"
