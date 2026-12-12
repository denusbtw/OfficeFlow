import threading

from tests.conftest import add_member, create_department, future, iso, template_id


def _create(api, key="training", **over):
    body = {
        "title": "Python training",
        "template_id": template_id(api, key),
        "starts_at": iso(future(48)),
        **over,
    }
    r = api.post("events", body)
    assert r.status_code == 201, r.text
    return r.json()


def test_create_from_template_snapshots_config(admin):
    ev = _create(admin, "corporate_party", title="New Year party")
    assert ev["status"] == "DRAFT"
    assert ev["requires_approval"] is True
    assert set(ev["capabilities"]) == {"booking", "finance", "food", "rsvp"}
    assert ev["timezone"] == "Europe/Kyiv"
    assert ev["template_version"] == 1


def test_template_change_does_not_mutate_existing_event(admin):
    r = admin.post(
        "event-templates",
        {
            "key": "offsite",
            "name": "Offsite",
            "category": "offsite",
            "capabilities": ["rsvp"],
            "requires_approval": False,
        },
    )
    assert r.status_code == 201
    tid = r.json()["id"]
    ev = admin.post(
        "events", {"title": "Q3 offsite", "template_id": tid, "starts_at": iso(future(72))}
    ).json()
    r = admin.patch(
        f"event-templates/{tid}", {"requires_approval": True, "capabilities": ["rsvp", "finance"]}
    )
    assert r.json()["version"] == 2
    ev2 = admin.get(f"events/{ev['id']}").json()
    assert ev2["requires_approval"] is False and ev2["capabilities"] == ["rsvp"]
    assert ev2["template_version"] == 1


def test_system_templates_are_read_only(admin):
    tid = template_id(admin, "training")
    assert admin.patch(f"event-templates/{tid}", {"name": "X"}).status_code == 404


def test_custom_event_requires_category(admin):
    r = admin.post("events", {"title": "Thing", "starts_at": iso(future(48))})
    assert r.status_code == 422
    r = admin.post(
        "events",
        {
            "title": "Thing",
            "category": "book_club",
            "capabilities": ["rsvp"],
            "starts_at": iso(future(48)),
        },
    )
    assert r.status_code == 201


def test_validation(admin):
    tid = template_id(admin, "training")
    r = admin.post(
        "events",
        {
            "title": "X",
            "template_id": tid,
            "starts_at": iso(future(48)),
            "ends_at": iso(future(47)),
        },
    )
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_period"
    r = admin.post("events", {"title": "X", "template_id": tid, "starts_at": "2030-01-01T10:00:00"})
    assert r.status_code == 422, "naive datetimes are rejected"
    r = admin.post(
        "events",
        {"title": "X", "template_id": tid, "starts_at": iso(future(48)), "location_mode": "ONLINE"},
    )
    assert r.status_code == 422 and r.json()["error"]["code"] == "online_url_required"


def test_approval_lifecycle_and_segregation_of_duties(admin):
    organizer = add_member(admin, roles=[{"role": "event_organizer"}], name="Olga")
    ev = _create(organizer, "corporate_party")
    eid = ev["id"]
    r = organizer.post(f"events/{eid}/publish")
    assert r.status_code == 409 and r.json()["error"]["code"] == "approval_required"
    assert organizer.post(f"events/{eid}/submit").json()["status"] == "PENDING_APPROVAL"
    r = organizer.post(f"events/{eid}/approve")
    assert r.status_code == 403 and r.json()["error"]["code"] == "self_approval_forbidden"
    r = admin.post(f"events/{eid}/approve", {"reason": "budget ok"})
    assert r.status_code == 200 and r.json()["status"] == "APPROVED"
    assert organizer.post(f"events/{eid}/publish").json()["status"] == "SCHEDULED"
    assert organizer.post(f"events/{eid}/start").json()["status"] == "ACTIVE"
    assert organizer.post(f"events/{eid}/complete").json()["status"] == "COMPLETED"
    r = organizer.post(f"events/{eid}/cancel")
    assert r.status_code == 409 and r.json()["error"]["code"] == "invalid_state_transition"
    actions = [
        a["action"] for a in admin.get("audit-events", params={"entity_id": eid}).json()["items"]
    ]
    assert actions == [
        "event.complete",
        "event.start",
        "event.publish",
        "event.approve",
        "event.submit",
        "event.created",
    ]


def test_reject_and_revise(admin):
    emp = add_member(admin)
    ev = _create(emp, "corporate_party")
    emp.post(f"events/{ev['id']}/submit")
    r = admin.post(f"events/{ev['id']}/reject", {"reason": "too expensive"})
    assert r.json()["status"] == "REJECTED" and r.json()["status_reason"] == "too expensive"
    assert emp.post(f"events/{ev['id']}/publish").status_code == 409
    assert emp.post(f"events/{ev['id']}/revise").json()["status"] == "DRAFT"


def test_no_approval_template_publishes_directly(admin):
    emp = add_member(admin)
    ev = _create(emp, "training")
    r = emp.post(f"events/{ev['id']}/submit")
    assert r.status_code == 409 and r.json()["error"]["code"] == "approval_not_required"
    assert emp.post(f"events/{ev['id']}/publish").json()["status"] == "SCHEDULED"


def test_org_policy_overrides_template(admin):
    admin.patch("modules/events", {"settings": {"require_approval_for_all": True}})
    emp = add_member(admin)
    ev = _create(emp, "training")
    r = emp.post(f"events/{ev['id']}/publish")
    assert r.status_code == 409 and r.json()["error"]["code"] == "approval_required"


def test_department_manager_scope(admin):
    eng = create_department(admin, "Engineering")
    sales = create_department(admin, "Sales")
    mgr = add_member(
        admin,
        roles=[{"role": "department_manager", "department_id": eng}],
        department_id=eng,
        name="Manager",
    )
    eng_emp = add_member(admin, department_id=eng)
    sales_emp = add_member(admin, department_id=sales)
    e1 = _create(eng_emp, "team_building", department_id=eng)
    e2 = _create(sales_emp, "team_building", department_id=sales)
    eng_emp.post(f"events/{e1['id']}/submit")
    sales_emp.post(f"events/{e2['id']}/submit")
    assert mgr.post(f"events/{e1['id']}/approve").status_code == 200
    # Out-of-scope pending event is not even visible to the manager.
    assert mgr.post(f"events/{e2['id']}/approve").status_code == 404
    # Employees cannot attach events to another department.
    r = eng_emp.post(
        "events",
        {
            "title": "x",
            "template_id": template_id(admin, "training"),
            "starts_at": iso(future(48)),
            "department_id": sales,
        },
    )
    assert r.status_code == 403


def test_draft_visibility(admin):
    a = add_member(admin)
    b = add_member(admin)
    ev = _create(a)
    assert b.get(f"events/{ev['id']}").status_code == 404
    assert b.get("events").json()["total"] == 0
    assert admin.get(f"events/{ev['id']}").status_code == 200  # view_organization
    a.post(f"events/{ev['id']}/publish")
    assert b.get(f"events/{ev['id']}").status_code == 200


def test_department_visibility(admin):
    eng = create_department(admin, "Eng")
    sales = create_department(admin, "Sales")
    e = add_member(admin, department_id=eng)
    s = add_member(admin, department_id=sales)
    ev = _create(e, "department_meeting", department_id=eng)
    e.post(f"events/{ev['id']}/publish")
    assert s.get(f"events/{ev['id']}").status_code == 404
    assert e.get(f"events/{ev['id']}").status_code == 200


def test_optimistic_concurrency(admin):
    ev = _create(admin)
    eid = ev["id"]
    r = admin.patch(f"events/{eid}", {"title": "No etag"})
    assert r.status_code == 428
    etag = admin.get(f"events/{eid}").headers["ETag"]
    r = admin.patch(f"events/{eid}", {"title": "First"}, headers={"If-Match": etag})
    assert r.status_code == 200 and r.json()["title"] == "First"
    r = admin.patch(f"events/{eid}", {"title": "Second"}, headers={"If-Match": etag})
    assert r.status_code == 412
    admin.post(f"events/{eid}/publish")
    etag = admin.get(f"events/{eid}").headers["ETag"]
    r = admin.patch(f"events/{eid}", {"title": "Late"}, headers={"If-Match": etag})
    assert r.status_code == 409


def test_invitations_are_idempotent_and_tenant_checked(admin):
    eng = create_department(admin, "Eng")
    u1 = add_member(admin, department_id=eng)
    add_member(admin, department_id=eng)
    ev = _create(admin, "onboarding_session")
    r = admin.post(f"events/{ev['id']}/invitations", {"department_ids": [eng]})
    assert r.json() == {"invited": 2, "already_participating": 0}
    r = admin.post(f"events/{ev['id']}/invitations", {"user_ids": [u1.user_id]})
    assert r.json() == {"invited": 0, "already_participating": 1}


def test_rsvp_rules(admin):
    emp = add_member(admin)
    outsider = add_member(admin)
    ev = _create(admin, "onboarding_session")  # INVITE_ONLY
    eid = ev["id"]
    admin.post(f"events/{eid}/invitations", {"user_ids": [emp.user_id]})
    r = emp.post(f"events/{eid}/rsvp", {"status": "ACCEPTED"})
    assert r.status_code == 404  # drafts are invisible even to invitees
    admin.post(f"events/{eid}/publish")
    assert emp.post(f"events/{eid}/rsvp", {"status": "ACCEPTED"}).status_code == 200
    assert outsider.post(f"events/{eid}/rsvp", {"status": "ACCEPTED"}).status_code == 404
    r = admin.get(f"events/{eid}/participants")
    assert r.json()["summary"] == {"ACCEPTED": 1}
    # department meeting template has no RSVP capability
    ev2 = _create(admin, "department_meeting", visibility="ORGANIZATION")
    admin.post(f"events/{ev2['id']}/publish")
    r = emp.post(f"events/{ev2['id']}/rsvp", {"status": "ACCEPTED"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "rsvp_disabled"


def test_registration_deadline(admin):
    emp = add_member(admin)
    from datetime import UTC, datetime, timedelta

    ev2 = _create(admin, starts_at=iso(future(48)))
    etag = admin.get(f"events/{ev2['id']}").headers["ETag"]
    past = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    admin.patch(f"events/{ev2['id']}", {"registration_deadline": past}, headers={"If-Match": etag})
    # publishing is allowed, RSVPs are not
    admin.post(f"events/{ev2['id']}/publish")
    r = emp.post(f"events/{ev2['id']}/rsvp", {"status": "ACCEPTED"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "registration_closed"


def test_capacity_under_concurrency(admin):
    users = [add_member(admin, name=f"U{i}") for i in range(8)]
    ev = _create(admin, capacity=3)
    admin.post(f"events/{ev['id']}/publish")
    barrier = threading.Barrier(len(users))
    codes = []

    def go(u):
        c = u.clone()
        barrier.wait()
        codes.append(c.post(f"events/{ev['id']}/rsvp", {"status": "ACCEPTED"}).status_code)

    threads = [threading.Thread(target=go, args=(u,)) for u in users]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(codes) == [200] * 3 + [409] * 5
    summary = admin.get(f"events/{ev['id']}/participants").json()["summary"]
    assert summary == {"ACCEPTED": 3}


def test_idempotent_create(admin):
    tid = template_id(admin, "training")
    body = {"title": "Once", "template_id": tid, "starts_at": iso(future(48))}
    r1 = admin.post("events", body, headers={"Idempotency-Key": "k-1"})
    r2 = admin.post("events", body, headers={"Idempotency-Key": "k-1"})
    assert r1.status_code == r2.status_code == 201
    assert r1.json()["id"] == r2.json()["id"]
    assert r2.headers["Idempotent-Replayed"] == "true"
    r3 = admin.post("events", {**body, "title": "Other"}, headers={"Idempotency-Key": "k-1"})
    assert r3.status_code == 422
    assert admin.get("events").json()["total"] == 1


def test_list_filters_and_pagination(admin):
    for i in range(5):
        _create(admin, title=f"E{i}", starts_at=iso(future(48 + i)))
    r = admin.get("events", params={"limit": 2, "offset": 2})
    assert r.json()["total"] == 5 and [e["title"] for e in r.json()["items"]] == ["E2", "E3"]
    r = admin.get("events", params={"from": iso(future(50)), "status": "DRAFT"})
    assert r.json()["total"] == 3
    assert admin.get("events", params={"from": "2030-01-01T00:00:00"}).status_code == 422
