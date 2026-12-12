"""Cross-tenant isolation: a member of org B must not read, reference or modify
anything of org A, and ids of org A must be indistinguishable from random ids."""

import uuid

import psycopg
import pytest

from tests.conftest import (
    TEST_URL,
    add_member,
    create_department,
    create_org,
    future,
    iso,
    signup_login,
    template_id,
)


@pytest.fixture
def two_orgs(app):
    a = signup_login(app, name="A admin")
    create_org(a, "org-a")
    b = signup_login(app, name="B admin")
    create_org(b, "org-b")
    room = a.post("resources", {"resource_type": "ROOM", "name": "A room"}).json()["id"]
    ev = a.post(
        "events",
        {
            "title": "A secret",
            "template_id": template_id(a, "training"),
            "starts_at": iso(future(48)),
        },
    ).json()
    a.post(f"events/{ev['id']}/publish")
    bk = a.post(
        "bookings", {"resource_id": room, "starts_at": iso(future(9)), "ends_at": iso(future(10))}
    ).json()
    dept = create_department(a, "A dept")
    a_member = add_member(a, name="A member")
    return {
        "a": a,
        "b": b,
        "room": room,
        "event": ev["id"],
        "booking": bk["id"],
        "dept": dept,
        "a_member": a_member,
    }


def test_reads_are_isolated(two_orgs):
    b, t = two_orgs["b"], two_orgs
    assert b.get(f"events/{t['event']}").status_code == 404
    assert b.get(f"events/{t['event']}/participants").status_code == 404
    assert b.get(f"resources/{t['room']}").status_code == 404
    assert b.get(f"bookings/{t['booking']}").status_code == 404
    assert b.get("events").json()["total"] == 0
    assert b.get("bookings").json()["total"] == 0
    assert b.get("resources").json() == []
    assert b.get("departments").json() == []
    assert b.get("organizations/current/members").json()["total"] == 1
    assert all(e["organization_id"] in (None, b.org) for e in b.get("event-templates").json())
    assert b.get("audit-events").json()["total"] == 1  # only "organization.created" of B
    # Random id and foreign id produce identical responses (no enumeration).
    r1 = b.get(f"events/{t['event']}").json()["error"]
    r2 = b.get(f"events/{uuid.uuid4()}").json()["error"]
    assert (r1["code"], r1["message"]) == (r2["code"], r2["message"])


def test_writes_are_isolated(two_orgs):
    b, t = two_orgs["b"], two_orgs
    assert b.post(f"events/{t['event']}/cancel").status_code == 404
    assert b.post(f"events/{t['event']}/rsvp", {"status": "ACCEPTED"}).status_code == 404
    assert b.post(f"bookings/{t['booking']}/cancel").status_code == 404
    assert b.patch(f"resources/{t['room']}", {"name": "pwned"}).status_code == 404
    r = b.post(
        "bookings",
        {"resource_id": t["room"], "starts_at": iso(future(20)), "ends_at": iso(future(21))},
    )
    assert r.status_code == 404


def test_cross_tenant_references_rejected(two_orgs):
    b, t = two_orgs["b"], two_orgs
    b_room = b.post("resources", {"resource_type": "ROOM", "name": "B room"}).json()["id"]
    r = b.post(
        "bookings",
        {
            "resource_id": b_room,
            "starts_at": iso(future(9)),
            "ends_at": iso(future(10)),
            "event_id": t["event"],
        },
    )
    assert r.status_code == 404
    b_ev = b.post(
        "events",
        {"title": "B", "template_id": template_id(b, "training"), "starts_at": iso(future(48))},
    ).json()
    r = b.post(f"events/{b_ev['id']}/invitations", {"user_ids": [t["a_member"].user_id]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "unknown_users"
    r = b.post(f"events/{b_ev['id']}/invitations", {"department_ids": [t["dept"]]})
    assert r.status_code == 422
    r = b.post(
        "events",
        {
            "title": "x",
            "template_id": template_id(b, "training"),
            "starts_at": iso(future(48)),
            "department_id": t["dept"],
        },
    )
    assert r.status_code == 422
    r = b.post(
        "organizations/current/invitations", {"email": "z@example.com", "department_id": t["dept"]}
    )
    assert r.status_code == 422


def test_org_header_cannot_be_spoofed(two_orgs):
    b, t = two_orgs["b"], two_orgs
    assert b.get(f"events/{t['event']}", org=t["a"].org).status_code == 404
    assert b.get("resources", org=t["a"].org).status_code == 404


def test_org_templates_not_shared(two_orgs):
    a, b = two_orgs["a"], two_orgs["b"]
    tid = a.post(
        "event-templates", {"key": "a_only", "name": "A only", "category": "x_cat"}
    ).json()["id"]
    r = b.post("events", {"title": "x", "template_id": tid, "starts_at": iso(future(48))})
    assert r.status_code == 422 and r.json()["error"]["code"] == "unknown_template"
    assert b.patch(f"event-templates/{tid}", {"name": "pwn"}).status_code == 404


def test_database_rejects_cross_tenant_rows(two_orgs):
    """Defense in depth: composite FKs stop a buggy query from linking tenants."""
    t = two_orgs
    url = TEST_URL.replace("+psycopg", "")
    with psycopg.connect(url) as conn:
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            conn.execute(
                "INSERT INTO booking.bookings (id, organization_id, resource_id, user_id, kind,"
                " purpose, starts_at, ends_at, timezone, status, version)"
                " VALUES (%s, %s, %s, %s, 'RESERVATION', '', now() + interval '1 day',"
                " now() + interval '25 hours', 'UTC', 'CONFIRMED', 1)",
                (uuid.uuid4(), t["b"].org, t["room"], t["b"].user_id),
            )
