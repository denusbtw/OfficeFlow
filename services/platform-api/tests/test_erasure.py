"""An operator erases one person; the records of the company stay."""

from sqlalchemy import text

from app.core import erasure
from app.core.db import get_engine
from tests.conftest import PASSWORD, add_member, drain, signup_login
from tests.test_food import _order, _session, food  # noqa: F401


def _everything():
    """Every text and JSON value of the database, by table."""
    with get_engine().connect() as c:
        tables = c.execute(
            text(
                "SELECT schemaname, tablename FROM pg_tables "
                "WHERE schemaname NOT IN ('pg_catalog', 'information_schema')"
            )
        ).all()
        return {
            f"{s}.{t}": " ".join(
                c.execute(text(f'SELECT to_jsonb(x)::text FROM "{s}"."{t}" x')).scalars()
            )
            for s, t in tables
        }


def test_nothing_about_the_person_is_left_except_the_audit_log(food):  # noqa: F811
    admin, om = food["admin"], food["om"]
    person = add_member(admin, name="Oksana Unusualname")
    sid = _session(om, food)["id"]
    cola = food["items"]["Cola"]
    line = {"menu_item_id": cola, "quantity": 1, "dietary_note": "coeliac disease"}
    r = person.put(f"food/sessions/{sid}/my-order", {"lines": [line]})
    assert r.status_code == 200, r.text
    om.post(f"food/sessions/{sid}/close")
    person.post("me/telegram/link-code", org=None)
    drain()

    # Still employed: refused, and nothing changed.
    assert erasure.main([person.email]) == 1
    assert person.get("auth/me", org=None).status_code == 200

    members = admin.get("organizations/current/members").json()["items"]
    member = next(m for m in members if m["user_id"] == person.user_id)
    url = f"organizations/current/members/{member['membership_id']}/offboard"
    assert admin.post(url).status_code == 200
    drain()
    assert erasure.main([person.email]) == 0
    assert erasure.main([person.email]) == 1  # nobody has this address any more

    left = _everything()
    for secret in (person.email, "Unusualname", "coeliac"):
        found = {table for table, rows in left.items() if secret.lower() in rows.lower()}
        assert found <= {"audit.audit_events"}, secret
    # The order still adds up, for somebody without a name.
    summary = om.get(f"food/sessions/{sid}/summary")
    assert summary.status_code == 200 and summary.json()["total_minor"] > 0
    r = person.client.post("/api/v1/auth/login", json={"email": person.email, "password": PASSWORD})
    assert r.status_code == 401
    # The address is free for a new account.
    assert signup_login(admin.app, email=person.email).user_id != person.user_id


def test_other_people_keep_everything(admin):
    leaver, stays = add_member(admin), add_member(admin)
    before = stays.get("auth/me", org=None).json()
    members = admin.get("organizations/current/members").json()["items"]
    member = next(m for m in members if m["user_id"] == leaver.user_id)
    admin.post(f"organizations/current/members/{member['membership_id']}/offboard")
    assert erasure.main([leaver.email]) == 0
    assert stays.get("auth/me", org=None).json() == before
