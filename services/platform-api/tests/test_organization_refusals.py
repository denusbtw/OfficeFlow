"""Departments, units, members, roles and invitations: what the organization API refuses."""

import uuid

from sqlalchemy import text

from app.core.db import get_engine
from tests.conftest import add_member, create_department, signup_login

NOBODY = str(uuid.uuid4())
ORG = "organizations/current"


def ok(r):
    assert r.status_code in (200, 201, 204), (r.status_code, r.text)
    return r.json() if r.content else None


def refused(r, status, code=None):
    assert r.status_code == status, r.text
    if code:
        assert r.json()["error"]["code"] == code, r.text


def unit(api, name, kind="OFFICE", **extra):
    return api.post(f"{ORG}/org-units", {"unit_type": kind, "name": name, **extra})


def member_of(admin, api):
    members = ok(admin.get(f"{ORG}/members"))["items"]
    return next(m for m in members if m["user_id"] == api.user_id)


def test_units_form_a_tree(admin):
    branch = ok(unit(admin, "Kyiv", "BRANCH"))["id"]
    office = ok(unit(admin, "Podil", parent_id=branch))["id"]
    floor = ok(unit(admin, "Second", "FLOOR", parent_id=office))["id"]
    url = f"{ORG}/org-units/{branch}"
    for parent in (branch, office, floor):
        refused(admin.patch(url, {"parent_id": parent}), 409, "org_unit_cycle")
    refused(admin.patch(url, {"parent_id": NOBODY}), 404)
    refused(admin.patch(url, {"name": None}), 422)
    refused(admin.patch(f"{ORG}/org-units/{NOBODY}", {"name": "x"}), 404)
    refused(unit(admin, "Lost", parent_id=NOBODY), 404)
    refused(unit(admin, "Podil"), 409, "org_unit_exists")
    second = ok(unit(admin, "Obolon"))["id"]
    refused(admin.patch(f"{ORG}/org-units/{second}", {"name": "Podil"}), 409, "org_unit_exists")
    assert ok(admin.patch(f"{ORG}/org-units/{floor}", {"parent_id": second}))["parent_id"] == second
    assert [
        u["name"] for u in ok(admin.get(f"{ORG}/org-units", params={"unit_type": "FLOOR"}))
    ] == ["Second"]
    refused(admin.delete(url), 409, "org_unit_has_children")
    refused(admin.delete(f"{ORG}/org-units/{NOBODY}"), 404)
    ok(admin.delete(f"{ORG}/org-units/{floor}"))


def test_an_existing_loop_of_units_does_not_hang_the_request(admin):
    """Before the check looked at more than one level, such loops could be saved."""
    a = ok(unit(admin, "A"))["id"]
    b = ok(unit(admin, "B", parent_id=a))["id"]
    c = ok(unit(admin, "C"))["id"]
    with get_engine().begin() as conn:
        conn.execute(
            text("update core.org_units set parent_id = :b where id = :a"), {"a": a, "b": b}
        )
    refused(admin.patch(f"{ORG}/org-units/{c}", {"parent_id": a}), 409, "org_unit_cycle")
    assert ok(admin.patch(f"{ORG}/org-units/{a}", {"parent_id": None}))["parent_id"] is None


def test_unit_members_belong_to_the_organization(admin):
    emp = add_member(admin)
    team = ok(unit(admin, "Team", "TEAM"))["id"]
    url = f"{ORG}/org-units/{team}/members"
    refused(admin.post(url, {"user_id": NOBODY}), 404)
    refused(admin.post(f"{ORG}/org-units/{NOBODY}/members", {"user_id": emp.user_id}), 404)
    ok(admin.post(url, {"user_id": emp.user_id, "role_in_unit": "Lead"}))
    ok(admin.post(url, {"user_id": emp.user_id, "role_in_unit": "Deputy"}))
    assert [m["role_in_unit"] for m in ok(admin.get(url))] == ["Deputy"]
    ok(admin.delete(f"{url}/{emp.user_id}"))
    refused(admin.delete(f"{url}/{emp.user_id}"), 404)


def test_departments(admin):
    a, b = create_department(admin, "A"), create_department(admin, "B")
    refused(admin.post("departments", {"name": "A"}), 409, "department_exists")
    refused(admin.post("departments", {"name": "C", "parent_id": NOBODY}), 422)
    url = f"departments/{a}"
    refused(admin.patch(url, {"name": None}), 422)
    refused(admin.patch(url, {"name": "B"}), 409, "department_exists")
    refused(admin.patch(url, {"parent_id": a}), 422, "department_cycle")
    ok(admin.patch(f"departments/{b}", {"parent_id": a}))
    refused(admin.patch(url, {"parent_id": b}), 422, "department_cycle")
    refused(admin.patch(f"departments/{NOBODY}", {"name": "x"}), 404)
    add_member(admin, department_id=b)
    refused(admin.delete(f"departments/{b}"), 409, "department_in_use")
    refused(admin.delete(f"departments/{NOBODY}"), 404)


def test_roles_and_the_last_administrator(admin):
    dept = create_department(admin, "Office")
    emp = add_member(admin, name="Oksana_1 Hr")
    boss, other = member_of(admin, admin), member_of(admin, emp)

    def roles(member, *assignments):
        body = {"assignments": list(assignments)}
        return admin.put(f"{ORG}/members/{member}/roles", body)

    refused(roles(boss["membership_id"], {"role": "employee"}), 409, "last_admin")
    refused(
        admin.patch(f"{ORG}/members/{boss['membership_id']}", {"status": "DEACTIVATED"}),
        409,
        "last_admin",
    )
    refused(roles(other["membership_id"], {"role": "department_manager"}), 422)
    refused(roles(other["membership_id"], {"role": "employee", "department_id": dept}), 422)
    refused(roles(NOBODY, {"role": "employee"}), 404)
    ok(roles(other["membership_id"], {"role": "org_admin"}))
    ok(roles(boss["membership_id"], {"role": "employee"}))
    refused(admin.get(f"{ORG}/invitations"), 403)

    found = ok(emp.get(f"{ORG}/members", params={"q": "oksana_1"}))
    assert [m["full_name"] for m in found["items"]] == ["Oksana_1 Hr"]
    assert ok(emp.get(f"{ORG}/members", params={"q": "%"}))["total"] == 0
    ok(emp.patch(f"{ORG}/members/{boss['membership_id']}", {"department_id": dept}))
    assert ok(emp.get(f"{ORG}/members", params={"department_id": dept}))["total"] == 1
    gone = ok(emp.patch(f"{ORG}/members/{boss['membership_id']}", {"department_id": None}))
    assert gone["department_id"] is None


def test_invitations_are_revoked_once_and_not_sent_to_members(admin):
    emp = add_member(admin)
    invite = {"email": emp.email, "roles": [{"role": "employee"}]}
    refused(admin.post(f"{ORG}/invitations", invite), 409, "already_member")
    fresh = {**invite, "email": "new.person@example.com"}
    refused(admin.post(f"{ORG}/invitations", {**fresh, "department_id": NOBODY}), 422)
    inv = ok(admin.post(f"{ORG}/invitations", fresh))
    url = f"{ORG}/invitations/{inv['id']}/revoke"
    ok(admin.post(url))
    refused(admin.post(url), 409, "invitation_not_pending")
    refused(admin.post(f"{ORG}/invitations/{NOBODY}/revoke"), 404)
    listed = ok(admin.get(f"{ORG}/invitations", params={"status": "REVOKED"}))
    assert [i["email"] for i in listed] == ["new.person@example.com"]
    refused(emp.get(f"{ORG}/invitations"), 403)


def test_an_invitation_into_a_deleted_department_is_no_longer_valid(admin):
    dep = admin.post("departments", {"name": "Short-lived"}).json()["id"]
    email = f"late-{uuid.uuid4().hex[:8]}@example.com"
    invited = admin.post(
        "organizations/current/invitations",
        {"email": email, "roles": [{"role": "department_manager", "department_id": dep}]},
    )
    assert admin.delete(f"departments/{dep}").status_code == 204
    person = signup_login(admin.app, email=email)
    r = person.post("invitations/accept", {"token": invited.json()["token"]}, org=None)
    assert r.status_code == 404, r.text
