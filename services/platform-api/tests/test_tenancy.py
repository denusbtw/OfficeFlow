import uuid

from tests.conftest import add_member, create_department, create_org, signup_login


def test_creator_becomes_admin(admin):
    r = admin.get("auth/me", org=None)
    (m,) = r.json()["memberships"]
    assert m["roles"] == [{"role": "org_admin", "department_id": None}]
    r = admin.get("organizations/current")
    assert r.status_code == 200 and r.json()["timezone"] == "Europe/Kyiv"


def test_org_validation(app):
    api = signup_login(app)
    r = api.post(
        "organizations",
        {"name": "X", "slug": "x-org", "timezone": "Mars/Base", "currency": "UAH"},
        org=None,
    )
    assert r.status_code == 422
    r = api.post(
        "organizations",
        {"name": "X", "slug": "x-org", "timezone": "UTC", "currency": "UAH", "status": "SUSPENDED"},
        org=None,
    )
    assert r.status_code == 422, "unknown fields must be rejected (mass assignment)"


def test_slug_unique(app):
    a = signup_login(app)
    b = signup_login(app)
    body = {"name": "Acme", "slug": "acme", "timezone": "UTC", "currency": "EUR"}
    assert a.post("organizations", body, org=None).status_code == 201
    assert b.post("organizations", body, org=None).status_code == 409


def test_header_required_and_non_member_gets_404(admin, app):
    assert admin.get("organizations/current", org=None).status_code == 400
    stranger = signup_login(app)
    assert stranger.get("organizations/current", org=admin.org).status_code == 404
    assert stranger.get("organizations/current", org=str(uuid.uuid4())).status_code == 404
    assert stranger.get("organizations/current", org="not-a-uuid").status_code == 404


def test_invitation_flow(admin, app):
    dept = create_department(admin, "Engineering")
    user = add_member(admin, department_id=dept, name="Bob")
    r = user.get("organizations/current")
    assert r.status_code == 200
    members = admin.get("organizations/current/members").json()
    assert members["total"] == 2
    bob = next(m for m in members["items"] if m["full_name"] == "Bob")
    assert bob["department_id"] == dept
    assert bob["roles"] == [{"role": "employee", "department_id": None}]


def test_invitation_bound_to_email(admin, app):
    r = admin.post("organizations/current/invitations", {"email": "target@example.com"})
    token = r.json()["token"]
    thief = signup_login(app)
    assert thief.post("invitations/accept", {"token": token}, org=None).status_code == 404
    target = signup_login(app, "target@example.com")
    assert target.post("invitations/accept", {"token": token}, org=None).status_code == 200
    # Single use.
    assert target.post("invitations/accept", {"token": token}, org=None).status_code in (404,)


def test_employee_cannot_invite_or_assign(admin):
    emp = add_member(admin)
    r = emp.post("organizations/current/invitations", {"email": "x@example.com"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "permission_denied"
    r = emp.put(
        f"organizations/current/members/{emp.org}/roles", {"assignments": [{"role": "org_admin"}]}
    )
    assert r.status_code == 403


def test_department_manager_requires_scope(admin):
    emp = add_member(admin)
    mid = _membership_id(admin, emp)
    r = admin.put(
        f"organizations/current/members/{mid}/roles",
        {"assignments": [{"role": "department_manager"}]},
    )
    assert r.status_code == 422 and r.json()["error"]["code"] == "role_requires_scope"


def test_cannot_remove_last_admin(admin):
    mid = _membership_id(admin, admin)
    r = admin.put(
        f"organizations/current/members/{mid}/roles", {"assignments": [{"role": "employee"}]}
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "last_admin"
    r = admin.patch(f"organizations/current/members/{mid}", {"status": "DEACTIVATED"})
    assert r.status_code == 409


def test_deactivated_member_loses_access(admin):
    emp = add_member(admin)
    mid = _membership_id(admin, emp)
    assert (
        admin.patch(f"organizations/current/members/{mid}", {"status": "DEACTIVATED"}).status_code
        == 200
    )
    assert emp.get("organizations/current").status_code == 401


def test_offboarding_leaves_the_account_to_the_persons_other_organization(admin):
    other = signup_login(admin.app)
    create_org(other)
    emp = add_member(admin)
    invitation = other.post("organizations/current/invitations", {"email": emp.email}).json()
    accepted = emp.post("invitations/accept", {"token": invitation["token"]}, org=None)
    assert accepted.status_code == 200, accepted.text
    mid = _membership_id(admin, emp)
    assert admin.post(f"organizations/current/members/{mid}/offboard").status_code == 200
    assert emp.get("organizations/current", org=admin.org).status_code == 404
    # The other organization did not end the membership: its member stays signed in.
    assert emp.get("organizations/current", org=other.org).status_code == 200


def test_roles_catalog(admin):
    roles = {r["role"]: r["permissions"] for r in admin.get("roles").json()}
    assert "bookings.manage_resources" in roles["office_manager"]
    assert "organization.manage" not in roles["employee"]


def test_audit_trail(admin):
    create_department(admin, "Ops")
    r = admin.get("audit-events", params={"entity_type": "department"})
    assert r.status_code == 200
    assert r.json()["items"][0]["action"] == "department.created"
    assert r.json()["items"][0]["correlation_id"]


def _membership_id(admin, user) -> str:
    members = admin.get("organizations/current/members", params={"limit": 200}).json()["items"]
    return next(m["membership_id"] for m in members if m["user_id"] == user.user_id)


def test_my_access(admin):
    r = admin.get("organizations/current/my-access")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["organization_id"] == admin.org and body["user_id"] == admin.user_id
    assert "knowledge.manage_acl" in body["organization_permissions"]
    assert body["is_token"] is False and body["membership_kind"] == "MEMBER"
    dept = create_department(admin, "R&D")
    mgr = add_member(
        admin, roles=[{"role": "department_manager", "department_id": dept}], department_id=dept
    )
    body = mgr.get("organizations/current/my-access").json()
    assert body["department_id"] == dept
    assert body["organization_permissions"] == []
    (d,) = body["department_permissions"]
    assert d["department_id"] == dept and "events.approve" in d["permissions"]
    emp = add_member(admin)
    body = emp.get("organizations/current/my-access").json()
    assert "ai.use_tools" in body["organization_permissions"]
    assert "knowledge.upload" not in body["organization_permissions"]


def test_my_access_verify_requires_csrf(admin):
    assert admin.post("organizations/current/my-access/verify").status_code == 200
    r = admin.post("organizations/current/my-access/verify", csrf=False)
    assert r.status_code == 403 and r.json()["error"]["code"] == "csrf_failed"
