"""The work behind a list or an order must not grow with rows it does not show."""

from contextlib import contextmanager

from sqlalchemy import event as sa_event
from sqlalchemy import text

from app.core.db import get_engine
from tests.conftest import add_member
from tests.test_events_review import series
from tests.test_finance_money_trail import DAY
from tests.test_fix_business_food_finance import ok, order, session, vendor


@contextmanager
def queries():
    seen: list[str] = []

    def record(_conn, _cursor, statement, *_):
        seen.append(statement)

    sa_event.listen(get_engine(), "before_cursor_execute", record)
    try:
        yield seen
    finally:
        sa_event.remove(get_engine(), "before_cursor_execute", record)


def cost(call) -> int:
    with queries() as seen:
        ok(call())
    return len(seen)


def test_the_approval_inbox_is_read_in_a_fixed_number_of_queries(admin):
    emp = add_member(admin)
    cat = ok(admin.post("finance/categories", {"name": "Supplies"}))["id"]
    body = {"title": "x", "category_id": cat, "estimated_amount_minor": 100, "expected_on": DAY}

    def submit():
        r = ok(emp.post("finance/requests", body))
        ok(emp.post(f"finance/requests/{r['id']}/submit"))
        return r["id"]

    def inbox():
        return admin.get("finance/requests?awaiting_my_approval=true")

    ids = [submit()]
    one = cost(inbox)
    ids += [submit() for _ in range(4)]
    assert cost(inbox) == one
    assert [r["id"] for r in ok(inbox())["items"]] == ids


def test_an_order_reads_only_the_persons_own_orders_of_the_month(admin):
    emp = add_member(admin)
    v, item = vendor(admin)
    ok(admin.patch("modules/food", {"settings": {"monthly_subsidy_limit_minor": 10**9}}))
    mine = session(admin, [v])

    def place():
        return order(emp, mine["id"], item)

    ok(place())
    alone = cost(place)
    for _ in range(4):
        ok(order(admin, session(admin, [v])["id"], item))
    assert cost(place) == alone


def test_the_monthly_limit_counts_own_lines_and_shares_of_other_sessions(admin):
    emp = add_member(admin)
    v, item = vendor(admin)
    price = item["price_minor"]
    ok(admin.patch("modules/food", {"settings": {"monthly_subsidy_limit_minor": 2 * price}}))
    first, second, third = (session(admin, [v])["id"] for _ in range(3))
    ok(order(emp, first, item))
    both = [{"user_id": u.user_id} for u in (emp, admin)]
    shares = {"menu_item_id": item["id"], "quantity": 2, "shares": both}
    ok(emp.post(f"food/sessions/{second}/shared-items", shares))
    r = order(emp, third, item)
    assert (r.status_code, r.json()["error"]["code"]) == (409, "subsidy_limit_exceeded")
    assert r.json()["error"]["details"]["used_minor"] == 2 * price


def test_the_series_list_is_read_in_a_fixed_number_of_queries(admin):
    def listed():
        return admin.get("event-series")

    ids = [series(admin)["id"]]
    one = cost(listed)
    ids += [series(admin)["id"] for _ in range(3)]
    assert cost(listed) == one
    rows = ok(listed())
    assert [s["id"] for s in rows] == ids[::-1]
    assert {len(s["occurrences"]) for s in rows} == {3}


def test_an_organizers_older_series_is_not_hidden_by_other_peoples(admin):
    member = add_member(admin)
    own = series(member)
    other = series(admin)
    with get_engine().begin() as conn:
        conn.execute(
            text(
                "INSERT INTO events.event_series SELECT (jsonb_populate_record(s,"
                " jsonb_build_object('id', gen_random_uuid(), 'created_at', now()))).*"
                " FROM events.event_series s, generate_series(1, 200) WHERE s.id = :id"
            ),
            {"id": other["id"]},
        )
    assert [s["id"] for s in ok(member.get("event-series"))] == [own["id"]]
