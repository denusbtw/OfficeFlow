"""Food orders: ordering sessions, shared items, per-vendor fulfillment groups,
finance hand-off. Vendors and menus are in `vendors`, the cost model in `costs`.

Session lifecycle:
  OPEN --close--> LOCKED --finalize--> PENDING_APPROVAL (company money + finance
  category) --finance approved--> READY_FOR_SUBMISSION ; or LOCKED --finalize-->
  READY_FOR_SUBMISSION directly. READY --submit a group--> SUBMITTED --all
  remaining groups delivered/failed--> COMPLETED (or CANCELLED if all fail).
  CANCELLED from OPEN, LOCKED, PENDING_APPROVAL, READY_FOR_SUBMISSION.
  Finance rejection or cancellation returns to LOCKED.

Group lifecycle (one per vendor):
  PENDING | INELIGIBLE --drop--> DROPPED (affected people are notified)
  INELIGIBLE --keep--> PENDING (explicit organizer override, audited)
  PENDING --submit--> SUBMITTED --confirm--> CONFIRMED --deliver--> DELIVERED | PARTIALLY_DELIVERED
  SUBMITTED | CONFIRMED --fail--> FAILED
  DELIVERED | PARTIALLY_DELIVERED | FAILED --refund--> REFUNDED (if full refund)
"""

import hashlib
import uuid
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import delete, exists, func, or_, select, update
from sqlalchemy.orm import Session

from app.core import audit, contracts, csvio, modules, outbox
from app.core.clock import local_today
from app.core.errors import Conflict, Forbidden, InvalidState, NotFound, UnprocessableEntity
from app.core.models import Membership, Organization, RoleAssignment
from app.core.money import format_minor
from app.core.org_service import require_department
from app.core.permissions import Perm, Role
from app.modules.food.costs import (
    Breakdown,
    _fees,
    actual,
    compute,
    item_amounts,
    participant_costs,
    planned,
    substitution_deltas,
    vendor_ids,
)
from app.modules.food.costs import _excluded_for_actual as _excluded_for_actual
from app.modules.food.models import (
    FoodSession,
    FulfillmentGroup,
    MenuItem,
    OrderLine,
    SessionVendor,
    SharedItem,
    SharedItemShare,
    Vendor,
)
from app.modules.food.schemas import (
    FoodSettings,
    MyOrderIn,
    PartialDeliverIn,
    RefundIn,
    SessionCreate,
    SessionOut,
    SharedItemCreate,
    SubstituteIn,
)
from app.modules.food.vendors import get_vendor
from app.modules.food.vendors import menu as menu

MODULE_ID = "food"
EV_OPENED = "food.session_opened"
EV_PARTICIPATION = "food.public_participation_milestone"
EV_DEADLINE = "food.public_deadline_reminder"
EV_LOCKED = "food.session_locked"
EV_GROUP_DROPPED = "food.group_dropped"
EV_GROUP_SUBMITTED = "food.group_submitted"
EV_EVENT_CANCELLED_AFTER_ORDER = "food.order_needs_vendor_cancellation"
CANCELLABLE = ("OPEN", "LOCKED", "PENDING_APPROVAL", "READY_FOR_SUBMISSION")


def _settings(db, org_id: uuid.UUID) -> FoodSettings:
    return modules.module_settings(db, org_id, MODULE_ID)  # type: ignore[return-value]


# ------------------------------------------------------------------ sessions


def _visible(ctx):
    preds = [FoodSession.organizer_user_id == ctx.user_id, FoodSession.audience == "ORGANIZATION"]
    if ctx.membership.department_id:
        preds.append(FoodSession.department_id == ctx.membership.department_id)
    if ctx.has_org_wide(Perm.FOOD_MANAGE_SESSION):
        preds.append(FoodSession.organization_id == ctx.org_id)
    return (FoodSession.organization_id == ctx.org_id) & or_(*preds)


def hold_organization(db: Session, org_id: uuid.UUID) -> None:
    """Offboarding locks the organization first, then takes orders away. Whoever changes
    a session waits here, before locking it, so the two neither mix nor deadlock."""
    db.execute(
        select(Organization.id)
        .where(Organization.id == org_id)
        .with_for_update(read=True, key_share=True)
    )


def get_session(db, ctx, session_id, *, lock=False) -> FoodSession:
    stmt = select(FoodSession).where(FoodSession.id == session_id, _visible(ctx))
    if lock:
        hold_organization(db, ctx.org_id)
        stmt = stmt.with_for_update(of=FoodSession)
    s = db.scalar(stmt)
    if s is None:
        raise NotFound("Session not found")
    return s


def list_sessions(db, ctx, status=None, *, limit=200, offset=0):
    stmt = select(FoodSession).where(_visible(ctx))
    if status:
        stmt = stmt.where(FoodSession.status == status)
    newest = stmt.order_by(FoodSession.deadline_at.desc(), FoodSession.id)
    return db.scalars(newest.limit(limit).offset(offset)).all()


def _can_manage(ctx, s) -> bool:
    return s.organizer_user_id == ctx.user_id or ctx.has_org_wide(Perm.FOOD_MANAGE_SESSION)


def _require_manage(ctx, s):
    if not _can_manage(ctx, s):
        raise Forbidden("Only the organizer can do this", code="permission_denied")


def _usable_vendors(db, ctx, vendor_ids: list[uuid.UUID]) -> list[Vendor]:
    vendors = [get_vendor(db, ctx, v) for v in dict.fromkeys(vendor_ids)]
    for v in vendors:
        if v.status != "ACTIVE":
            raise InvalidState(f"Vendor {v.name} is inactive", code="vendor_inactive")
        if v.currency != ctx.organization.currency:
            raise UnprocessableEntity(
                "All vendors must use the organization currency", code="currency_mismatch"
            )
    return vendors


def create_session(db, ctx, body: SessionCreate) -> FoodSession:
    ctx.require(Perm.FOOD_CREATE_SESSION, body.department_id)
    if body.deadline_at <= datetime.now(UTC):
        raise UnprocessableEntity("deadline_at must be in the future", code="deadline_in_past")
    if body.delivery_at is not None and body.delivery_at < body.deadline_at:
        raise UnprocessableEntity(
            "delivery_at must not be before deadline_at", code="invalid_delivery_time"
        )
    currency = ctx.organization.currency
    vendors = _usable_vendors(db, ctx, body.vendor_ids)
    if body.department_id is not None:
        require_department(db, ctx.org_id, body.department_id)
        if not (
            body.department_id == ctx.membership.department_id
            or ctx.has_org_wide(Perm.FOOD_MANAGE_SESSION)
            or ctx.has(Perm.FOOD_CREATE_SESSION, body.department_id)
        ):
            raise Forbidden(
                "Cannot create food sessions for another department", code="permission_denied"
            )
    if body.event_id:
        _check_event(db, ctx, body.event_id)
    if body.finance_category_id:
        if not modules.is_enabled(db, ctx.org_id, "finance"):
            raise UnprocessableEntity("Finance module is disabled", code="module_disabled")
        contracts.finance().require_category(db, ctx.org_id, body.finance_category_id)
    data = body.model_dump(exclude={"vendor_ids"})
    if not data.get("timezone"):
        data["timezone"] = ctx.organization.timezone
    s = FoodSession(
        organization_id=ctx.org_id,
        organizer_user_id=ctx.user_id,
        currency=currency,
        **data,
    )
    db.add(s)
    db.flush()
    for v in vendors:
        db.add(SessionVendor(organization_id=ctx.org_id, session_id=s.id, vendor_id=v.id))
    db.flush()
    audit.record_by(
        db,
        ctx,
        "food.session_created",
        "food_session",
        s.id,
        {"vendors": [str(v.id) for v in vendors], "funding": s.funding},
    )
    # Group announcements are explicit opt-in and only eligible for standalone
    # organization-wide sessions. The renderer rechecks audience/state at delivery.
    if s.audience == "ORGANIZATION" and s.event_id is None:
        outbox.emit_by(db, ctx, EV_OPENED, {"session_id": str(s.id)})
    return s


def _check_event(db, ctx, event_id):
    contracts.require_linkable_event(
        db, ctx, event_id, capability="food", action="attach a food session to"
    )


def _in_audience(db, ctx, s: FoodSession, user_id) -> bool:
    m = db.scalar(
        select(Membership).where(
            Membership.organization_id == ctx.org_id,
            Membership.user_id == user_id,
            Membership.status == "ACTIVE",
            Membership.kind == "MEMBER",
        )
    )
    if m is None:
        return False
    return s.audience == "ORGANIZATION" or m.department_id == s.department_id


def _require_open(s: FoodSession):
    if s.status != "OPEN" or datetime.now(UTC) >= s.deadline_at:
        raise InvalidState("Ordering is closed for this session", code="ordering_closed")


def _item_for(db, ctx, s, item_id) -> MenuItem:
    m = db.scalar(
        select(MenuItem)
        .join(Vendor, Vendor.id == MenuItem.vendor_id)
        .where(
            MenuItem.organization_id == ctx.org_id,
            MenuItem.id == item_id,
            MenuItem.available.is_(True),
            Vendor.status == "ACTIVE",
            MenuItem.vendor_id.in_(vendor_ids(db, s)),
        )
    )
    if m is None:
        raise UnprocessableEntity(
            "Item is not orderable in this session",
            code="item_not_orderable",
            details={"menu_item_id": str(item_id)},
        )
    return m


def _monthly_company_spend(
    db: Session, org_id: uuid.UUID, user_id: uuid.UUID, month_ref: datetime, exclude_session_id=None
) -> int:
    """Sum company-paid food spend for `user_id` in the organization's calendar month
    of `month_ref`. A vendor that failed to deliver costs nothing."""
    zone = db.scalars(select(Organization.timezone).where(Organization.id == org_id)).one()
    start = month_ref.astimezone(ZoneInfo(zone)).replace(
        day=1, hour=0, minute=0, second=0, microsecond=0
    )
    if start.month == 12:
        end = start.replace(year=start.year + 1, month=1)
    else:
        end = start.replace(month=start.month + 1)
    takes_part = or_(
        exists().where(OrderLine.session_id == FoodSession.id, OrderLine.user_id == user_id),
        exists().where(
            SharedItem.session_id == FoodSession.id,
            SharedItemShare.shared_item_id == SharedItem.id,
            SharedItemShare.user_id == user_id,
        ),
    )
    sessions = db.scalars(
        select(FoodSession).where(
            FoodSession.organization_id == org_id,
            takes_part,
            FoodSession.status != "CANCELLED",
            FoodSession.funding.in_(("COMPANY", "MIXED")),
            FoodSession.deadline_at >= start,
            FoodSession.deadline_at < end,
        )
    ).all()
    total = 0
    for sess in sessions:
        if exclude_session_id is not None and sess.id == exclude_session_id:
            continue
        b = actual(db, sess)
        if user_id in b.user_items:
            costs = participant_costs(sess, b)
            for c in costs:
                if c["user_id"] == user_id:
                    total += c["company_pays_minor"]
    return total


def _check_subsidy_limit(db: Session, s: FoodSession, user_ids: list[uuid.UUID]) -> None:
    if s.funding == "EMPLOYEE":
        return
    limit = _settings(db, s.organization_id).monthly_subsidy_limit_minor
    if limit is None:
        return
    b = planned(db, s)
    costs = {c["user_id"]: c["company_pays_minor"] for c in participant_costs(s, b)}
    for uid in sorted(user_ids, key=str):
        this_session = costs.get(uid, 0)
        if this_session == 0:
            continue
        # Orders in different sessions lock different rows: serialize per person.
        key = f"food.subsidy:{s.organization_id}:{uid}"
        db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))
        prior = _monthly_company_spend(
            db, s.organization_id, uid, s.deadline_at, exclude_session_id=s.id
        )
        if prior + this_session > limit:
            raise Conflict(
                "Monthly employee food subsidy limit exceeded",
                code="subsidy_limit_exceeded",
                details={
                    "limit_minor": limit,
                    "used_minor": prior,
                    "projected_minor": prior + this_session,
                },
            )


def public_open(s: FoodSession, now: datetime) -> bool:
    return (
        s.status == "OPEN"
        and s.audience == "ORGANIZATION"
        and s.event_id is None
        and s.deadline_at > now
    )


def public_order_bucket(db: Session, s: FoodSession) -> int:
    """Count distinct active members with active personal lines or shared portions, never dishes."""
    own = select(OrderLine.user_id).where(
        OrderLine.organization_id == s.organization_id,
        OrderLine.session_id == s.id,
        OrderLine.status == "ACTIVE",
    )
    shares = (
        select(SharedItemShare.user_id)
        .join(SharedItem, SharedItem.id == SharedItemShare.shared_item_id)
        .where(
            SharedItemShare.organization_id == s.organization_id,
            SharedItem.organization_id == s.organization_id,
            SharedItem.session_id == s.id,
            SharedItem.status == "ACTIVE",
        )
    )
    members = (
        select(func.count())
        .select_from(Membership)
        .where(
            Membership.organization_id == s.organization_id,
            Membership.status == "ACTIVE",
            Membership.kind == "MEMBER",
            Membership.user_id.in_(own.union(shares)),
        )
    )
    return ((db.scalar(members) or 0) // 10) * 10


def _before_public_edit(db, s):
    return public_order_bucket(db, s) if public_open(s, datetime.now(UTC)) else None


def _after_public_edit(db, ctx, s, before):
    if before is None:
        return
    after = public_order_bucket(db, s)
    # Only growth is news: a post after somebody left would say that they did.
    if after > before:
        outbox.emit_by(db, ctx, EV_PARTICIPATION, {"session_id": str(s.id), "bucket": after})


def set_my_order(db, ctx, session_id, body: MyOrderIn):
    s = get_session(db, ctx, session_id, lock=True)
    _require_open(s)
    if not _in_audience(db, ctx, s, ctx.user_id):
        raise Forbidden("You are not in this session's audience", code="not_in_audience")
    # F2: preserve existing snapshotted unit_price_minor for items already in the user's order.
    existing_prices = {
        ln.menu_item_id: ln.unit_price_minor
        for ln in db.scalars(
            select(OrderLine).where(
                OrderLine.session_id == s.id,
                OrderLine.user_id == ctx.user_id,
                OrderLine.status == "ACTIVE",
            )
        )
    }
    items = [(_item_for(db, ctx, s, ln.menu_item_id), ln) for ln in body.lines]
    before = _before_public_edit(db, s)
    db.execute(
        delete(OrderLine).where(OrderLine.session_id == s.id, OrderLine.user_id == ctx.user_id)
    )
    for m, ln in items:
        price = existing_prices.get(m.id, m.price_minor)
        db.add(
            OrderLine(
                organization_id=ctx.org_id,
                session_id=s.id,
                user_id=ctx.user_id,
                menu_item_id=m.id,
                vendor_id=m.vendor_id,
                quantity=ln.quantity,
                unit_price_minor=price,
                note=ln.note,
                dietary_note=ln.dietary_note,
            )
        )
    db.flush()
    _check_subsidy_limit(db, s, [ctx.user_id])
    _after_public_edit(db, ctx, s, before)
    audit.record_by(db, ctx, "food.order_set", "food_session", s.id, {"lines": len(items)})
    return s


def add_shared_item(db, ctx, session_id, body: SharedItemCreate) -> SharedItem:
    s = get_session(db, ctx, session_id, lock=True)
    _require_open(s)
    if not _in_audience(db, ctx, s, ctx.user_id):
        raise Forbidden("You are not in this session's audience", code="not_in_audience")
    users = [sh.user_id for sh in body.shares]
    if len(set(users)) != len(users):
        raise UnprocessableEntity("Duplicate participant in shares", code="duplicate_share")
    if ctx.user_id not in users:
        raise UnprocessableEntity("You must be one of the sharers", code="creator_not_sharing")
    outsiders = [str(u) for u in users if not _in_audience(db, ctx, s, u)]
    if outsiders:
        raise UnprocessableEntity(
            "Some sharers are not in this session's audience",
            code="unknown_users",
            details={"user_ids": outsiders},
        )
    m = _item_for(db, ctx, s, body.menu_item_id)
    si = SharedItem(
        organization_id=ctx.org_id,
        session_id=s.id,
        created_by_user_id=ctx.user_id,
        menu_item_id=m.id,
        vendor_id=m.vendor_id,
        quantity=body.quantity,
        unit_price_minor=m.price_minor,
    )
    before = _before_public_edit(db, s)
    db.add(si)
    db.flush()
    for sh in body.shares:
        db.add(
            SharedItemShare(
                organization_id=ctx.org_id,
                shared_item_id=si.id,
                user_id=sh.user_id,
                weight=sh.weight,
            )
        )
    db.flush()
    _check_subsidy_limit(db, s, users)
    _after_public_edit(db, ctx, s, before)
    audit.record_by(
        db,
        ctx,
        "food.shared_item_added",
        "food_session",
        s.id,
        {"shared_item_id": str(si.id), "sharers": len(users)},
    )
    return si


def remove_shared_item(db, ctx, shared_item_id) -> None:
    si = db.scalar(
        select(SharedItem).where(
            SharedItem.organization_id == ctx.org_id, SharedItem.id == shared_item_id
        )
    )
    if si is None:
        raise NotFound("Shared item not found")
    s = get_session(db, ctx, si.session_id, lock=True)
    if si.created_by_user_id != ctx.user_id:
        raise Forbidden("Only the creator can remove a shared item", code="permission_denied")
    _require_open(s)
    before = _before_public_edit(db, s)
    db.delete(si)
    db.flush()
    _after_public_edit(db, ctx, s, before)
    audit.record_by(
        db, ctx, "food.shared_item_removed", "food_session", s.id, {"shared_item_id": str(si.id)}
    )


def _item_names(db: Session, b: Breakdown) -> dict[uuid.UUID, str]:
    ids = {ln.menu_item_id for ln in b.lines} | {si.menu_item_id for si, _ in b.shared}
    return {
        i: name
        for i, name in db.execute(select(MenuItem.id, MenuItem.name).where(MenuItem.id.in_(ids)))
    }


def my_order(db, ctx, session_id) -> dict:
    s = get_session(db, ctx, session_id)
    b = actual(db, s)
    names = _item_names(db, b)
    lines = [
        {
            "menu_item_id": ln.menu_item_id,
            "vendor_id": ln.vendor_id,
            "name": names.get(ln.menu_item_id, ""),
            "quantity": ln.quantity,
            "unit_price_minor": ln.unit_price_minor,
            "total_minor": ln.quantity * ln.unit_price_minor,
            "note": ln.note,
            "dietary_note": ln.dietary_note,
        }
        for ln in b.lines
        if ln.user_id == ctx.user_id
    ]
    shared = [
        {
            "shared_item_id": si.id,
            "menu_item_id": si.menu_item_id,
            "vendor_id": si.vendor_id,
            "name": names.get(si.menu_item_id, ""),
            "quantity": si.quantity,
            "item_total_minor": si.quantity * si.unit_price_minor,
            "weight": w,
            "my_share_minor": p,
        }
        for si, parts in b.shared
        for u, w, p in parts
        if u == ctx.user_id
    ]
    return {
        "session_id": s.id,
        "currency": s.currency,
        "lines": lines,
        "shared": shared,
        "items_minor": b.user_items.get(ctx.user_id, 0),
        "note": "Delivery fees are split over each vendor's participants when the "
        "session is locked."
        if s.status == "OPEN"
        else "",
    }


def _vendor_lines(b: Breakdown, vendor_id: uuid.UUID, names: dict[uuid.UUID, str]) -> list[dict]:
    """What to order from one vendor: equal items at the same price are one line."""
    quantity: dict[tuple[uuid.UUID, int], int] = defaultdict(int)
    notes: dict[tuple[uuid.UUID, int], list[str]] = defaultdict(list)
    for ln in b.lines:
        if ln.vendor_id == vendor_id:
            key = (ln.menu_item_id, ln.unit_price_minor)
            quantity[key] += ln.quantity
            if text := "; ".join(x for x in (ln.dietary_note, ln.note) if x):
                notes[key].append(f"{ln.quantity} x {text}")
    for si, _ in b.shared:
        if si.vendor_id == vendor_id:
            quantity[(si.menu_item_id, si.unit_price_minor)] += si.quantity
    return [
        {
            "menu_item_id": item,
            "name": names.get(item, ""),
            "quantity": n,
            "unit_price_minor": price,
            "total_minor": n * price,
            "notes": sorted(notes[(item, price)]),
        }
        for (item, price), n in sorted(quantity.items(), key=lambda x: names.get(x[0][0], ""))
    ]


def _apply_line_substitutions(lines: list[dict], adjustments: list[dict]) -> list[dict]:
    """Reflect group substitutions in vendor lines so exported totals match subtotal_minor."""
    deltas: dict[uuid.UUID, int] = defaultdict(int)
    names: dict[uuid.UUID, str] = {}
    for adj in adjustments:
        if adj.get("kind") != "SUBSTITUTION":
            continue
        item_id = uuid.UUID(str(adj["original_menu_item_id"]))
        deltas[item_id] += int(adj.get("price_delta_minor", 0))
        if adj.get("substitute_name"):
            names[item_id] = str(adj["substitute_name"])
    if not names and not deltas:
        return lines

    grouped: dict[uuid.UUID, list[dict]] = defaultdict(list)
    order: list[uuid.UUID] = []
    for ln in lines:
        item_id = ln["menu_item_id"]
        if item_id not in grouped:
            order.append(item_id)
        grouped[item_id].append(ln)

    out: list[dict] = []
    for item_id in order:
        item_lines = grouped[item_id]
        if item_id not in names and item_id not in deltas:
            out.extend(item_lines)
            continue
        qty = sum(ln["quantity"] for ln in item_lines)
        total = max(0, sum(ln["total_minor"] for ln in item_lines) + deltas[item_id])
        notes = sorted({n for ln in item_lines for n in ln["notes"]})
        name = names.get(item_id, item_lines[0]["name"])
        base, rem = divmod(total, qty)
        if rem == 0:
            out.append(
                {
                    "menu_item_id": item_id,
                    "name": name,
                    "quantity": qty,
                    "unit_price_minor": base,
                    "total_minor": total,
                    "notes": notes,
                }
            )
        else:
            out.append(
                {
                    "menu_item_id": item_id,
                    "name": name,
                    "quantity": rem,
                    "unit_price_minor": base + 1,
                    "total_minor": rem * (base + 1),
                    "notes": notes,
                }
            )
            out.append(
                {
                    "menu_item_id": item_id,
                    "name": name,
                    "quantity": qty - rem,
                    "unit_price_minor": base,
                    "total_minor": (qty - rem) * base,
                    "notes": [],
                }
            )
    return sorted(out, key=lambda x: (x["name"], -x["unit_price_minor"]))


def _group_out(vendor: Vendor, g: FulfillmentGroup | None, b: Breakdown, names) -> dict:
    if g is None:
        # The session is still open; the group exists only once it is locked.
        g = FulfillmentGroup(
            status="COLLECTING",
            ineligible_reasons=[],
            subtotal_minor=b.vendor_subtotal[vendor.id],
            delivery_fee_minor=b.vendor_fee[vendor.id],
            refund_minor=0,
            adjustments=[],
        )
    dropped = g.status == "DROPPED"
    subtotal = 0 if dropped else g.subtotal_minor
    fee = 0 if dropped else g.delivery_fee_minor
    lines = _vendor_lines(b, vendor.id, names)
    if not dropped and g.adjustments:
        lines = _apply_line_substitutions(lines, g.adjustments)
    return {
        "id": g.id,
        "vendor_id": vendor.id,
        "vendor_name": vendor.name,
        "status": g.status,
        "ineligible_reasons": g.ineligible_reasons,
        "participants": len(b.vendor_users.get(vendor.id, ())),
        "subtotal_minor": subtotal,
        "delivery_fee_minor": fee,
        "total_minor": subtotal + fee,
        "delivered_amount_minor": g.delivered_amount_minor,
        "refund_minor": g.refund_minor,
        "adjustments": g.adjustments,
        "external_ref": g.external_ref,
        "lines": lines,
    }


def summary(db, ctx, session_id) -> dict:
    s = get_session(db, ctx, session_id)
    _require_manage(ctx, s)
    groups = {
        g.vendor_id: g
        for g in db.scalars(select(FulfillmentGroup).where(FulfillmentGroup.session_id == s.id))
    }
    b = planned(db, s)
    ordered_from = set(b.vendor_users) | set(groups)
    vendors = db.scalars(select(Vendor).where(Vendor.id.in_(ordered_from)))
    names = _item_names(db, b)
    # Nobody pays for a vendor that did not deliver.
    costs = participant_costs(s, actual(db, s))
    return {
        "session": session_out(db, ctx, s),
        "participants_total": len(b.user_items),
        "groups": [
            _group_out(v, groups.get(v.id), b, names) for v in sorted(vendors, key=lambda v: v.name)
        ],
        "participants": costs,
        "total_minor": sum(c["total_minor"] for c in costs),
        "company_total_minor": sum(c["company_pays_minor"] for c in costs),
        "employee_total_minor": sum(c["employee_pays_minor"] for c in costs),
    }


def session_out(db, ctx, s: FoodSession) -> SessionOut:
    return sessions_out(db, ctx, [s])[0]


def sessions_out(db, ctx, rows: Sequence[FoodSession]) -> list[SessionOut]:
    """An invite-only event stays unknown to those who are not invited to it."""
    vendors: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    for sid, vid in db.execute(
        select(SessionVendor.session_id, SessionVendor.vendor_id).where(
            SessionVendor.session_id.in_([s.id for s in rows])
        )
    ):
        vendors[sid].append(vid)
    linked = {s.event_id for s in rows if s.event_id and s.organizer_user_id != ctx.user_id}
    hidden = contracts.events().hidden(db, ctx, linked) if linked else set()
    return [
        SessionOut.model_validate(s).model_copy(
            update={
                "vendor_ids": vendors[s.id],
                "event_id": None
                if s.event_id in hidden and s.organizer_user_id != ctx.user_id
                else s.event_id,
            }
        )
        for s in rows
    ]


# ------------------------------------------------------------------ lifecycle


def close(db, ctx, session_id) -> FoodSession:
    s = get_session(db, ctx, session_id, lock=True)
    _require_manage(ctx, s)
    if s.status != "OPEN":
        raise InvalidState(f"Cannot close a session in status {s.status}")
    return lock_session(db, s, actor_user_id=ctx.user_id, correlation_id=ctx.correlation_id)


def lock_session(db, s: FoodSession, *, actor_user_id, correlation_id) -> FoodSession:
    """Shared by the organizer's close and the deadline job (actor_user_id=None)."""
    vendors = {v.id: v for v in db.scalars(select(Vendor).where(Vendor.id.in_(vendor_ids(db, s))))}
    b = compute(db, s, fees=_fees(db, s))
    if not b.user_items:
        raise InvalidState("Nobody has ordered anything", code="empty_session")
    denom = len(b.user_items)
    for vid, users in b.vendor_users.items():
        reasons = []
        if s.threshold_percent and len(users) * 100 < s.threshold_percent * denom:
            reasons.append("BELOW_THRESHOLD")
        if b.vendor_subtotal[vid] < vendors[vid].min_order_minor:
            reasons.append("MIN_ORDER_NOT_MET")
        db.add(
            FulfillmentGroup(
                organization_id=s.organization_id,
                session_id=s.id,
                vendor_id=vid,
                status="INELIGIBLE" if reasons else "PENDING",
                ineligible_reasons=reasons,
                participants=len(users),
                subtotal_minor=b.vendor_subtotal[vid],
                delivery_fee_minor=b.vendor_fee[vid],
                updated_at=datetime.now(UTC),
            )
        )
    s.status = "LOCKED"
    db.flush()
    audit.record(
        db,
        action="food.session_locked",
        entity_type="food_session",
        entity_id=s.id,
        organization_id=s.organization_id,
        actor_user_id=actor_user_id,
        correlation_id=correlation_id,
        data={"participants": denom},
    )
    outbox.emit(
        db,
        organization_id=s.organization_id,
        event_type=EV_LOCKED,
        payload={"session_id": str(s.id)},
        correlation_id=correlation_id,
    )
    return s


def _group(db, ctx, group_id, *, lock=True) -> tuple[FulfillmentGroup, FoodSession]:
    g = db.scalar(
        select(FulfillmentGroup)
        .where(FulfillmentGroup.organization_id == ctx.org_id, FulfillmentGroup.id == group_id)
        .with_for_update()
        if lock
        else select(FulfillmentGroup).where(
            FulfillmentGroup.organization_id == ctx.org_id, FulfillmentGroup.id == group_id
        )
    )
    if g is None:
        raise NotFound("Group not found")
    s = get_session(db, ctx, g.session_id, lock=True)
    _require_manage(ctx, s)
    return g, s


def drop_group(db, ctx, group_id, note=None):
    g, s = _group(db, ctx, group_id)
    if s.status != "LOCKED" or g.status not in ("PENDING", "INELIGIBLE"):
        raise InvalidState("Groups can only be dropped while the session is LOCKED")
    g.status, g.status_note, g.updated_at = "DROPPED", note, datetime.now(UTC)
    db.execute(
        update(OrderLine)
        .where(OrderLine.session_id == s.id, OrderLine.vendor_id == g.vendor_id)
        .values(status="DROPPED")
    )
    db.execute(
        update(SharedItem)
        .where(SharedItem.session_id == s.id, SharedItem.vendor_id == g.vendor_id)
        .values(status="DROPPED")
    )
    db.flush()
    audit.record_by(
        db,
        ctx,
        "food.group_dropped",
        "food_session",
        s.id,
        {"vendor_id": str(g.vendor_id), "note": note},
    )
    outbox.emit_by(db, ctx, EV_GROUP_DROPPED, {"group_id": str(g.id), "note": note})
    return g


def keep_group(db, ctx, group_id, note=None):
    g, s = _group(db, ctx, group_id)
    if s.status != "LOCKED" or g.status != "INELIGIBLE":
        raise InvalidState("Only an INELIGIBLE group of a LOCKED session can be kept")
    g.status, g.status_note, g.updated_at = "PENDING", note, datetime.now(UTC)
    db.flush()
    audit.record_by(
        db,
        ctx,
        "food.group_kept",
        "food_session",
        s.id,
        {"vendor_id": str(g.vendor_id), "reasons": g.ineligible_reasons, "note": note},
    )
    return g


def _finance_event(db, ctx, s: FoodSession) -> uuid.UUID | None:
    """The session's event, when a finance request of this caller may name it."""
    if not s.event_id or not modules.is_enabled(db, ctx.org_id, "events"):
        return None
    try:
        ev = contracts.events().ref(db, ctx, s.event_id)
    except NotFound:
        return None
    usable = ev.can_link and "finance" in ev.capabilities and ev.status not in contracts.FINISHED
    return s.event_id if usable else None


def _finance_department(ctx, s: FoodSession) -> uuid.UUID | None:
    if s.department_id and (
        s.department_id == ctx.membership.department_id
        or ctx.has(Perm.FINANCE_MANAGE_POLICIES, s.department_id)
    ):
        return s.department_id
    return None


def _request_company_share(
    db, ctx, s: FoodSession, category_id: uuid.UUID, company_minor: int
) -> uuid.UUID:
    if s.currency != ctx.organization.currency:
        # Finance would take the amount as minor units of the new currency.
        raise Conflict(
            "The organization currency changed after this session was opened",
            code="currency_mismatch",
            details={"session": s.currency, "organization": ctx.organization.currency},
        )
    timezone = s.timezone or ctx.organization.timezone
    day = (s.delivery_at or s.deadline_at).astimezone(ZoneInfo(timezone)).date()
    return contracts.finance().request_approval(
        db,
        ctx,
        title=f"Food: {s.title}",
        description=f"Company share of food session {s.id}",
        category_id=category_id,
        department_id=_finance_department(ctx, s),
        event_id=_finance_event(db, ctx, s),
        amount_minor=company_minor,
        # Finance refuses a date in the past.
        expected_on=max(day, local_today(timezone)),
    )


def finalize(db, ctx, session_id) -> FoodSession:
    s = get_session(db, ctx, session_id, lock=True)
    _require_manage(ctx, s)
    finance_on = modules.is_enabled(db, ctx.org_id, "finance")
    # With Finance switched off nobody could ever decide the pending request.
    if s.status != "LOCKED" and not (s.status == "PENDING_APPROVAL" and not finance_on):
        raise InvalidState(f"Cannot finalize a session in status {s.status}")
    groups = db.scalars(select(FulfillmentGroup).where(FulfillmentGroup.session_id == s.id)).all()
    if any(g.status == "INELIGIBLE" for g in groups):
        raise InvalidState(
            "Decide on ineligible vendor groups first (drop or keep)",
            code="ineligible_groups_pending",
        )
    if not any(g.status == "PENDING" for g in groups):
        raise InvalidState("No vendor groups left to order", code="nothing_to_order")
    company = sum(c["company_pays_minor"] for c in participant_costs(s, planned(db, s)))
    if company > 0 and s.finance_category_id and finance_on:
        s.finance_request_id = _request_company_share(db, ctx, s, s.finance_category_id, company)
        s.status = "PENDING_APPROVAL"
    else:
        s.status = "READY_FOR_SUBMISSION"
    s.status_reason = None
    db.flush()
    audit.record_by(
        db,
        ctx,
        "food.session_finalized",
        "food_session",
        s.id,
        {"company_minor": company, "status": s.status},
    )
    return s


def submit_group(db, ctx, group_id) -> FulfillmentGroup:
    g, s = _group(db, ctx, group_id)
    if s.status not in ("READY_FOR_SUBMISSION", "SUBMITTED") or g.status != "PENDING":
        raise InvalidState("Group cannot be submitted now")
    # Finance may have approved less than was asked for.
    _check_funding(db, s)
    g.status, g.updated_at = "SUBMITTED", datetime.now(UTC)
    s.status = "SUBMITTED"
    db.flush()
    audit.record_by(db, ctx, "food.group_submitted", "food_session", s.id, {"group_id": str(g.id)})
    # The amounts are in the session's currency; the organization's may have changed since.
    outbox.emit_by(db, ctx, EV_GROUP_SUBMITTED, {"group_id": str(g.id), "currency": s.currency})
    return g


def _set_group(db, ctx, group_id, allowed, to, note=None, ref=None):
    g, s = _group(db, ctx, group_id)
    if g.status not in allowed:
        raise InvalidState(f"Group in status {g.status} cannot become {to}")
    g.status, g.updated_at = to, datetime.now(UTC)
    if note:
        g.status_note = note
    if ref:
        g.external_ref = ref
    if to == "DELIVERED":
        g.delivered_amount_minor = g.subtotal_minor + g.delivery_fee_minor
    _maybe_complete(db, s, actor_user_id=ctx.user_id, correlation_id=ctx.correlation_id)
    db.flush()
    audit.record_by(
        db,
        ctx,
        f"food.group_{to.lower()}",
        "food_session",
        s.id,
        {"group_id": str(g.id), "note": note, "external_ref": ref},
    )
    return g


def _company_share(db: Session, s: FoodSession) -> int:
    """The company's part of what the vendors are paid, person by person: an allowance one
    person did not use never pays for another."""
    b = actual(db, s)
    return sum(c["company_pays_minor"] for c in participant_costs(s, b))


def _check_funding(db: Session, s: FoodSession) -> None:
    """What the company is about to owe must fit the approved amount and the budget."""
    if not (s.finance_request_id and modules.is_enabled(db, s.organization_id, "finance")):
        return
    contracts.finance().check_linked_spend(
        db, s.organization_id, s.finance_request_id, _company_share(db, s)
    )


def _maybe_complete(
    db: Session, s: FoodSession, *, actor_user_id=None, correlation_id: str | None = None
) -> None:
    groups = list(
        db.scalars(
            select(FulfillmentGroup).where(
                FulfillmentGroup.session_id == s.id, FulfillmentGroup.status != "DROPPED"
            )
        )
    )
    if not groups:
        return
    terminal = ("DELIVERED", "PARTIALLY_DELIVERED", "FAILED", "REFUNDED")
    if not all(g.status in terminal for g in groups):
        return
    # F4: if ALL non-dropped groups failed, cancel session and linked finance request.
    if all(g.status == "FAILED" for g in groups):
        s.status = "CANCELLED"
        s.status_reason = "all vendor groups failed"
        _cancel_request(db, s, s.status_reason, actor_user_id, correlation_id)
        return
    # F3: at least one group succeeded -> COMPLETE session and auto-record ExpenseRecord in finance.
    s.status, s.status_reason = "COMPLETED", None
    if s.finance_request_id is None:
        return
    actual_company = _company_share(db, s)
    if actual_company == 0:
        # Release the approved money: nothing is left to pay for.
        _cancel_request(db, s, "nothing was delivered", actor_user_id, correlation_id)
        return
    recorded = None
    if modules.is_enabled(db, s.organization_id, "finance"):
        recorded = contracts.finance().record_linked_expense(
            db,
            s.organization_id,
            s.finance_request_id,
            amount_minor=actual_company,
            currency=s.currency,
            incurred_on=local_today(s.timezone or "UTC"),
            note=f"Completed food session: {s.title}",
            external_ref=f"food-session-{s.id}",
            actor_user_id=actor_user_id or s.organizer_user_id,
            correlation_id=correlation_id,
            auto_complete=True,
        )
    if recorded is None:
        s.status_reason = (
            f"company share {format_minor(actual_company, s.currency)} was not recorded in "
            "Finance: record it by hand"
        )


def _cancel_request(db: Session, s: FoodSession, reason, actor_user_id, correlation_id) -> None:
    """Also with Finance switched off: the request must not wait there for approval,
    or hold budget, once the module is back."""
    if s.finance_request_id is not None:
        contracts.finance().cancel_linked_request(
            db,
            s.organization_id,
            s.finance_request_id,
            reason,
            actor_user_id=actor_user_id,
            correlation_id=correlation_id,
        )


def confirm_group(db, ctx, gid, ref=None, note=None):
    return _set_group(db, ctx, gid, ("SUBMITTED",), "CONFIRMED", note, ref)


def deliver_group(db, ctx, gid, note=None):
    return _set_group(db, ctx, gid, ("CONFIRMED",), "DELIVERED", note)


def fail_group(db, ctx, gid, note=None):
    return _set_group(db, ctx, gid, ("SUBMITTED", "CONFIRMED"), "FAILED", note)


def substitute_group(db, ctx, group_id, body: SubstituteIn) -> FulfillmentGroup:
    g, s = _group(db, ctx, group_id)
    if g.status not in ("SUBMITTED", "CONFIRMED"):
        raise InvalidState("Substitutions are only allowed for SUBMITTED or CONFIRMED groups")
    ordered = item_amounts(compute(db, s), g.vendor_id).get(body.original_menu_item_id)
    if ordered is None:
        raise UnprocessableEntity(
            "The replaced item is not part of this order", code="item_not_in_order"
        )
    earlier = substitution_deltas(g)[body.original_menu_item_id]
    if sum(ordered.values()) + earlier + body.price_delta_minor < 0:
        raise UnprocessableEntity("The replacement cannot cost less than nothing")
    g.subtotal_minor += body.price_delta_minor
    g.adjustments = [
        *(g.adjustments or []),
        {
            "kind": "SUBSTITUTION",
            "original_menu_item_id": str(body.original_menu_item_id),
            "substitute_name": body.substitute_name,
            "price_delta_minor": body.price_delta_minor,
            "note": body.note,
            "at": datetime.now(UTC).isoformat(),
        },
    ]
    g.updated_at = datetime.now(UTC)
    db.flush()
    if body.price_delta_minor > 0:
        _check_funding(db, s)
    audit.record_by(
        db,
        ctx,
        "food.group_substituted",
        "food_session",
        s.id,
        {
            "group_id": str(g.id),
            "substitute_name": body.substitute_name,
            "price_delta_minor": body.price_delta_minor,
        },
    )
    return g


def partial_deliver_group(db, ctx, group_id, body: PartialDeliverIn) -> FulfillmentGroup:
    g, s = _group(db, ctx, group_id)
    if g.status != "CONFIRMED":
        raise InvalidState("Only CONFIRMED groups can be partially delivered")
    planned_total = g.subtotal_minor + g.delivery_fee_minor
    if body.delivered_amount_minor > planned_total:
        raise UnprocessableEntity(
            "delivered_amount_minor cannot exceed planned group total",
            code="delivered_exceeds_total",
        )
    g.status = "PARTIALLY_DELIVERED"
    g.delivered_amount_minor = body.delivered_amount_minor
    if body.note:
        g.status_note = body.note
    g.adjustments = [
        *(g.adjustments or []),
        {
            "kind": "PARTIAL_DELIVERY",
            "delivered_amount_minor": body.delivered_amount_minor,
            "note": body.note,
            "at": datetime.now(UTC).isoformat(),
        },
    ]
    g.updated_at = datetime.now(UTC)
    _maybe_complete(db, s, actor_user_id=ctx.user_id, correlation_id=ctx.correlation_id)
    db.flush()
    audit.record_by(
        db,
        ctx,
        "food.group_partially_delivered",
        "food_session",
        s.id,
        {
            "group_id": str(g.id),
            "delivered_amount_minor": body.delivered_amount_minor,
            "note": body.note,
        },
    )
    return g


def refund_group(db, ctx, group_id, body: RefundIn) -> FulfillmentGroup:
    g, s = _group(db, ctx, group_id)
    if g.status not in ("DELIVERED", "PARTIALLY_DELIVERED", "FAILED"):
        raise InvalidState(
            "Refunds can only be recorded on DELIVERED, PARTIALLY_DELIVERED, or FAILED groups"
        )
    base_total = (
        g.delivered_amount_minor
        if g.delivered_amount_minor is not None
        else (g.subtotal_minor + g.delivery_fee_minor)
    )
    if g.refund_minor + body.refund_minor > base_total:
        raise UnprocessableEntity(
            "Total refunds cannot exceed delivered amount", code="refund_exceeds_total"
        )
    # Finance holds actuals only once the session is complete; then the refund's
    # company part is the change in the company's share, not the gross refund.
    company_before = _company_share(db, s) if s.status == "COMPLETED" else 0
    g.refund_minor += body.refund_minor
    # A FAILED group stays FAILED: it never contributed to actual spend.
    if g.refund_minor == base_total and g.status != "FAILED":
        g.status = "REFUNDED"
    g.adjustments = [
        *(g.adjustments or []),
        {
            "kind": "REFUND",
            "refund_minor": body.refund_minor,
            "note": body.note,
            "at": datetime.now(UTC).isoformat(),
        },
    ]
    g.updated_at = datetime.now(UTC)
    db.flush()
    company_refund = company_before - _company_share(db, s) if company_before else 0
    if company_refund > 0 and s.finance_request_id:
        contracts.finance().record_linked_adjustment(
            db,
            ctx.org_id,
            s.finance_request_id,
            kind="REFUND",
            amount_minor=company_refund,
            currency=s.currency,
            reason=body.note or f"Food vendor refund for group {g.id}",
            actor_user_id=ctx.user_id,
            correlation_id=ctx.correlation_id,
        )
    db.flush()
    audit.record_by(
        db,
        ctx,
        "food.group_refunded",
        "food_session",
        s.id,
        {"group_id": str(g.id), "refund_minor": body.refund_minor, "note": body.note},
    )
    return g


def _cancel(db, s, reason, *, actor_user_id=None, correlation_id=None) -> bool:
    if s.status not in CANCELLABLE:
        return False
    s.status, s.status_reason = "CANCELLED", reason
    _cancel_request(db, s, "food session cancelled", actor_user_id, correlation_id)
    return True


def cancel(db, ctx, session_id, reason=None) -> FoodSession:
    s = get_session(db, ctx, session_id, lock=True)
    _require_manage(ctx, s)
    if not _cancel(
        db,
        s,
        reason or "cancelled",
        actor_user_id=ctx.user_id,
        correlation_id=ctx.correlation_id,
    ):
        raise InvalidState(f"Session in status {s.status} cannot be cancelled")
    db.flush()
    audit.record_by(db, ctx, "food.session_cancelled", "food_session", s.id, {"reason": reason})
    return s


def export_csv(db, ctx, group_id) -> str:
    import csv
    import io

    g, s = _group(db, ctx, group_id, lock=False)
    data = summary(db, ctx, s.id)
    grp = next(x for x in data["groups"] if x["id"] == g.id)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["vendor", csvio.safe(grp["vendor_name"])])
    w.writerow(["session", csvio.safe(s.title)])
    w.writerow(["delivery_at", s.delivery_at.isoformat() if s.delivery_at else ""])
    w.writerow([])
    w.writerow(["item", "quantity", "unit_price_minor", "total_minor", "notes"])
    for ln in grp["lines"]:
        w.writerow(
            [
                csvio.safe(ln["name"]),
                ln["quantity"],
                ln["unit_price_minor"],
                ln["total_minor"],
                csvio.safe(" | ".join(ln["notes"])),
            ]
        )
    w.writerow(["subtotal", "", "", grp["subtotal_minor"]])
    w.writerow(["delivery_fee", "", "", grp["delivery_fee_minor"]])
    w.writerow(["total", "", "", grp["total_minor"]])
    return buf.getvalue()


# ------------------------------------------------------------------ cross-module hooks


def on_person_erased(db: Session, payload: dict) -> None:
    """Notes on an order may tell about health or religion; the order itself is accounting."""
    db.execute(
        update(OrderLine)
        .where(OrderLine.user_id == payload["user_id"])
        .values(note="", dietary_note="")
    )


def on_event_cancelled(db: Session, payload: dict) -> None:
    for s in db.scalars(
        select(FoodSession)
        .where(
            FoodSession.organization_id == payload["organization_id"],
            FoodSession.event_id == payload["event_id"],
        )
        .with_for_update()
    ):
        if _cancel(
            db,
            s,
            "event cancelled",
            actor_user_id=payload.get("actor_user_id"),
            correlation_id=payload.get("correlation_id"),
        ):
            audit.record(
                db,
                action="food.session_cancelled",
                entity_type="food_session",
                entity_id=s.id,
                organization_id=payload["organization_id"],
                actor_user_id=payload["actor_user_id"],
                correlation_id=payload.get("correlation_id"),
                data={"reason": "event cancelled"},
            )
        elif s.status == "SUBMITTED":
            # Already with the vendor: only a person can call it off.
            s.status_reason = "event cancelled: cancel the order with the vendor"
            outbox.emit(
                db,
                organization_id=s.organization_id,
                event_type=EV_EVENT_CANCELLED_AFTER_ORDER,
                payload={"session_id": str(s.id)},
                correlation_id=payload.get("correlation_id"),
            )
    db.flush()


def on_event_rescheduled(db: Session, payload: dict) -> None:
    """Delivery and ordering deadline follow the event. An order already with the
    vendor is left as sent and flagged for a person to change."""
    delta = payload["new_starts_at"] - payload["old_starts_at"]
    if not delta:
        return
    now = datetime.now(UTC)
    for s in db.scalars(
        select(FoodSession)
        .where(
            FoodSession.organization_id == payload["organization_id"],
            FoodSession.event_id == payload["event_id"],
            FoodSession.status.not_in(("CANCELLED", "COMPLETED")),
        )
        .with_for_update()
    ):
        if s.status == "SUBMITTED":
            s.status_reason = "event rescheduled: confirm the new delivery time with the vendor"
        else:
            if s.delivery_at is not None:
                s.delivery_at += delta
            # A closed deadline stays closed; an open one must not jump into the past.
            if s.status == "OPEN" and s.deadline_at + delta > now:
                s.deadline_at += delta
            elif s.delivery_at is not None and s.delivery_at < s.deadline_at:
                # The event moved closer: order sooner rather than eat after it.
                if s.status != "OPEN" or s.delivery_at > now:
                    s.deadline_at = s.delivery_at
                else:
                    s.delivery_at = s.deadline_at
        audit.record(
            db,
            action="food.session_rescheduled",
            entity_type="food_session",
            entity_id=s.id,
            organization_id=s.organization_id,
            actor_user_id=payload.get("actor_user_id"),
            correlation_id=payload.get("correlation_id"),
            data={"event_id": str(s.event_id), "status": s.status},
        )
    db.flush()


def on_finance_decided(db: Session, payload: dict) -> None:
    s = db.scalar(
        select(FoodSession)
        .where(
            FoodSession.organization_id == payload["organization_id"],
            FoodSession.finance_request_id == payload["request_id"],
            FoodSession.status == "PENDING_APPROVAL",
        )
        .with_for_update()
    )
    if s is None:
        return
    if payload["status"] == "APPROVED":
        s.status, s.status_reason = "READY_FOR_SUBMISSION", None
    else:
        s.status = "LOCKED"
        s.status_reason = f"finance request {payload['status'].lower()}"
        s.finance_request_id = None
    db.flush()


def on_finance_cancelled(db: Session, payload: dict) -> None:
    """FN3/F6: when an approved/pending finance request is cancelled, revert session to LOCKED."""
    s = db.scalar(
        select(FoodSession)
        .where(
            FoodSession.organization_id == payload["organization_id"],
            FoodSession.finance_request_id == payload["request_id"],
            FoodSession.status.in_(("PENDING_APPROVAL", "READY_FOR_SUBMISSION", "SUBMITTED")),
        )
        .with_for_update()
    )
    if s is None:
        return
    if s.status == "SUBMITTED":
        raise InvalidState(
            "The food order is already with the vendor; its money cannot be withdrawn",
            code="food_order_submitted",
        )
    s.status = "LOCKED"
    s.status_reason = "finance request cancelled"
    s.finance_request_id = None
    db.flush()


def on_member_deactivated(db: Session, payload: dict) -> None:
    """Offboarding: remove user's open unpaid order lines in OPEN sessions before deadline
    and hand over active food sessions organized by the leaver (CO-09)."""
    now = datetime.now(UTC)
    org_id = payload["organization_id"]
    uid = payload["user_id"]
    # Hand over unfinished sessions owned by the leaver to an active office manager or org admin.
    owned = db.scalars(
        select(FoodSession)
        .where(
            FoodSession.organization_id == org_id,
            FoodSession.organizer_user_id == uid,
            FoodSession.status.notin_(("COMPLETED", "CANCELLED")),
        )
        .with_for_update()
    ).all()
    if owned:
        replacement = db.scalar(
            select(Membership.user_id)
            .join(RoleAssignment, RoleAssignment.membership_id == Membership.id)
            .where(
                Membership.organization_id == org_id,
                Membership.status == "ACTIVE",
                Membership.kind == "MEMBER",
                Membership.user_id != uid,
                RoleAssignment.role.in_((Role.OFFICE_MANAGER.value, Role.ORG_ADMIN.value)),
            )
            .order_by(Membership.created_at)
            .limit(1)
        )
        if replacement is None:
            replacement = payload.get("actor_user_id")
        if replacement is not None and replacement != uid:
            for sess in owned:
                sess.organizer_user_id = replacement
                audit.record(
                    db,
                    action="food.session_reassigned_on_offboarding",
                    entity_type="food_session",
                    entity_id=sess.id,
                    organization_id=org_id,
                    actor_user_id=payload.get("actor_user_id"),
                    correlation_id=payload.get("correlation_id"),
                    data={"from_user_id": str(uid), "to_user_id": str(replacement)},
                )
    open_session_ids = list(
        db.scalars(
            select(FoodSession.id).where(
                FoodSession.organization_id == org_id,
                FoodSession.status == "OPEN",
                FoodSession.deadline_at > now,
            )
        )
    )
    if not open_session_ids:
        db.flush()
        return
    removed_lines = int(
        getattr(
            db.execute(
                delete(OrderLine).where(
                    OrderLine.session_id.in_(open_session_ids),
                    OrderLine.user_id == uid,
                    OrderLine.status == "ACTIVE",
                )
            ),
            "rowcount",
            0,
        )
        or 0
    )
    # Remove their share from shared items in open sessions; drop shared items nobody shares.
    shared_ids = list(
        db.scalars(
            select(SharedItemShare.shared_item_id)
            .join(SharedItem, SharedItem.id == SharedItemShare.shared_item_id)
            .where(
                SharedItem.session_id.in_(open_session_ids),
                SharedItemShare.user_id == uid,
            )
        )
    )
    if shared_ids:
        db.execute(
            delete(SharedItemShare).where(
                SharedItemShare.shared_item_id.in_(shared_ids),
                SharedItemShare.user_id == uid,
            )
        )
        for sid in shared_ids:
            rem = db.scalars(
                select(SharedItemShare.user_id).where(SharedItemShare.shared_item_id == sid)
            ).all()
            # The remaining sharers still want the item and now pay for it.
            if not rem:
                db.execute(delete(SharedItem).where(SharedItem.id == sid))
            else:
                db.execute(
                    update(SharedItem)
                    .where(SharedItem.id == sid, SharedItem.created_by_user_id == uid)
                    .values(created_by_user_id=rem[0])
                )
    if removed_lines or shared_ids:
        audit.record(
            db,
            action="food.offboarding_orders_removed",
            entity_type="food_session",
            entity_id=None,
            organization_id=org_id,
            actor_user_id=payload.get("actor_user_id"),
            correlation_id=payload.get("correlation_id"),
            data={
                "user_id": str(uid),
                "lines_removed": removed_lines,
                "shares_removed": len(shared_ids),
            },
        )
    db.flush()


def simulated_vendor(
    db: Session, event: outbox.OutboxEvent, delivery: outbox.OutboxDelivery
) -> None:
    """Demo adapter: confirms orders for SIMULATED vendors with a deterministic
    reference. It never contacts a real provider."""
    g = db.get(FulfillmentGroup, uuid.UUID(event.payload["group_id"]), with_for_update=True)
    if g is None or g.status != "SUBMITTED":
        return
    v = db.get(Vendor, g.vendor_id)
    if v is None or v.integration != "SIMULATED":
        return
    g.status = "CONFIRMED"
    g.external_ref = "SIM-" + hashlib.sha256(str(g.id).encode()).hexdigest()[:10].upper()
    g.status_note = "confirmed by simulated vendor adapter"
    g.updated_at = datetime.now(UTC)
