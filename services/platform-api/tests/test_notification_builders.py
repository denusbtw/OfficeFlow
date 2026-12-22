"""A notice is written after the event it reports. What it speaks about may be gone by
then: the notice is dropped, and the delivery does not fail and repeat for ever."""

import uuid

import pytest

from app.core import db as dbmod
from app.core import notifications, outbox
from tests.conftest import drain
from tests.test_food import _order, _session, _share, food  # noqa: F401

_IDS = ("booking_id", "event_id", "group_id", "request_id", "session_id", "step_id", "user_id")
_TIMES = ("old_starts_at", "old_ends_at", "new_starts_at", "new_ends_at")


def _gone(event_type, org) -> outbox.OutboxEvent:
    payload = {k: str(uuid.uuid4()) for k in _IDS}
    payload |= dict.fromkeys(_TIMES, "2027-01-10T09:00:00+00:00")
    payload |= {"organization_id": org, "user_ids": [], "change": "UPDATED", "kind": "ORG"}
    return outbox.OutboxEvent(
        id=uuid.uuid4(), organization_id=uuid.UUID(org), event_type=event_type, payload=payload
    )


def test_a_notice_about_something_deleted_is_dropped(admin):
    kinds = sorted(notifications._builders)
    assert {"food.session_locked", "finance.request_approved"} <= set(kinds)
    dbmod.get_engine()
    with dbmod._SessionLocal() as db:
        told = {k: notifications.build(db, _gone(k, admin.org)) for k in kinds}
    assert {k: v for k, v in told.items() if v} == {}


@pytest.mark.parametrize("note", [None, "They closed early"])
def test_everyone_with_food_from_a_dropped_vendor_is_told_why(food, note):  # noqa: F811
    om, (u1, u2, u3), it = food["om"], food["users"], food["items"]
    vendor = f"food/vendors/{food['sushi']['id']}"
    assert om.patch(vendor, {"min_order_minor": 1_000_00}).status_code == 200
    sid = _session(om, food, threshold_percent=80)["id"]
    _order(u1, sid, (it["Cola"], 1))
    _share(u2, sid, it["Set"], [u2, u3])  # below both the share of people and the minimum
    om.post(f"food/sessions/{sid}/close")
    groups = {g["vendor_name"]: g for g in om.get(f"food/sessions/{sid}/summary").json()["groups"]}
    assert set(groups["Sushi"]["ineligible_reasons"]) == {"BELOW_THRESHOLD", "MIN_ORDER_NOT_MET"}
    r = om.post(f"food/groups/{groups['Sushi']['id']}/drop", {"note": note} if note else {})
    assert r.status_code < 300, r.text
    drain()

    def why(user):
        items = user.get("notifications").json()["items"]
        return [n["body"] for n in items if "was dropped" in n["title"]]

    expected = note or "too few people ordered, the minimum order was not met"
    assert why(u2) == why(u3) == [expected]
    assert why(u1) == []
