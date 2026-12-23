"""Food orders: vendors, menus, ordering sessions, shared items, per-vendor
fulfillment groups, cost allocation, finance hand-off.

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
from dataclasses import dataclass, field
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import delete, exists, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import audit, contracts, csvio, modules, outbox
from app.core.clock import local_today
from app.core.errors import Conflict, Forbidden, InvalidState, NotFound, UnprocessableEntity
from app.core.models import Membership, Organization, RoleAssignment
from app.core.money import format_major, format_minor, parse_major
from app.core.org_service import require_department
from app.core.permissions import Perm, Role
from app.modules.food.allocation import allocate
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
    MenuItemCreate,
    MenuItemUpdate,
    MyOrderIn,
    PartialDeliverIn,
    RefundIn,
    SessionCreate,
    SessionOut,
    SharedItemCreate,
    SubstituteIn,
    VendorCreate,
    VendorUpdate,
)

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


# ------------------------------------------------------------------ vendors & menu


def get_vendor(db, ctx, vendor_id) -> Vendor:
    v = db.scalar(
        select(Vendor).where(Vendor.organization_id == ctx.org_id, Vendor.id == vendor_id)
    )
    if v is None:
        raise NotFound("Vendor not found")
    return v


def list_vendors(db, ctx, include_inactive=False):
    stmt = select(Vendor).where(Vendor.organization_id == ctx.org_id)
    if not include_inactive:
        stmt = stmt.where(Vendor.status == "ACTIVE")
    return db.scalars(stmt.order_by(Vendor.name)).all()


def create_vendor(db, ctx, body: VendorCreate) -> Vendor:
    ctx.require(Perm.FOOD_MANAGE_VENDORS)
    v = Vendor(organization_id=ctx.org_id, **body.model_dump(mode="json"))
    db.add(v)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise Conflict("Vendor already exists", code="vendor_exists") from None
    audit.record_by(db, ctx, "food.vendor_created", "food_vendor", v.id, {"name": v.name})
    return v


def update_vendor(db, ctx, vendor_id, body: VendorUpdate) -> Vendor:
    ctx.require(Perm.FOOD_MANAGE_VENDORS)
    v = get_vendor(db, ctx, vendor_id)
    changes = body.model_dump(exclude_unset=True)
    for k, val in changes.items():
        if val is None:
            raise UnprocessableEntity(f"{k} cannot be null")
        setattr(v, k, val)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise Conflict("Vendor already exists", code="vendor_exists") from None
    audit.record_by(db, ctx, "food.vendor_updated", "food_vendor", v.id, changes)
    return v


def menu(db, ctx, vendor_id, include_unavailable=False):
    get_vendor(db, ctx, vendor_id)
    stmt = select(MenuItem).where(
        MenuItem.organization_id == ctx.org_id, MenuItem.vendor_id == vendor_id
    )
    if not include_unavailable:
        stmt = stmt.where(MenuItem.available.is_(True))
    return db.scalars(stmt.order_by(MenuItem.category, MenuItem.name)).all()


def add_menu_item(db, ctx, vendor_id, body: MenuItemCreate) -> MenuItem:
    ctx.require(Perm.FOOD_MANAGE_VENDORS)
    v = get_vendor(db, ctx, vendor_id)
    m = MenuItem(organization_id=ctx.org_id, vendor_id=v.id, **body.model_dump())
    db.add(m)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise Conflict("Menu item already exists", code="menu_item_exists") from None
    audit.record_by(
        db,
        ctx,
        "food.menu_item_created",
        "food_menu_item",
        m.id,
        {"name": m.name, "price_minor": m.price_minor},
    )
    return m


def update_menu_item(db, ctx, item_id, body: MenuItemUpdate) -> MenuItem:
    """Price changes apply to future selections only; existing lines keep the
    price snapshotted when they were added."""
    ctx.require(Perm.FOOD_MANAGE_VENDORS)
    m = db.scalar(
        select(MenuItem).where(MenuItem.organization_id == ctx.org_id, MenuItem.id == item_id)
    )
    if m is None:
        raise NotFound("Menu item not found")
    changes = body.model_dump(exclude_unset=True)
    for k, val in changes.items():
        if val is None:
            raise UnprocessableEntity(f"{k} cannot be null")
        setattr(m, k, val)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise Conflict("Menu item already exists", code="menu_item_exists") from None
    audit.record_by(db, ctx, "food.menu_item_updated", "food_menu_item", m.id, changes)
    return m


MENU_COLUMNS = ("name", "price")
MENU_OPTIONAL = ("category", "description", "allergens", "dietary_labels", "available")
_YES = {"", "1", "yes", "true", "y", "так"}
_NO = {"0", "no", "false", "n", "ні"}


def _menu_row(row: dict[str, str], currency: str) -> tuple[MenuItemCreate, bool]:
    flag = row.get("available", "").lower()
    if flag not in _YES | _NO:
        raise ValueError(f"available: expected yes or no, got {flag!r}")

    def several(key: str) -> list[str]:
        return [x.strip() for x in row.get(key, "").split("|") if x.strip()]

    item = MenuItemCreate(
        name=row["name"],
        category=row.get("category", ""),
        description=row.get("description", ""),
        price_minor=parse_major(row["price"], currency),
        allergens=several("allergens"),
        dietary_labels=several("dietary_labels"),
    )
    return item, flag in _YES


def import_menu(db, ctx, vendor_id, body: csvio.CsvImportIn) -> csvio.CsvImportOut:
    """Upsert by item name. Columns absent from the file are left as they are;
    items absent from the file are not touched."""
    ctx.require(Perm.FOOD_MANAGE_VENDORS)
    v = get_vendor(db, ctx, vendor_id)
    parsed = csvio.parse(
        body.csv,
        required=MENU_COLUMNS,
        optional=MENU_OPTIONAL,
        convert=lambda row: (row, *_menu_row(row, v.currency)),
    )
    existing = {
        m.name: m
        for m in db.scalars(select(MenuItem).where(MenuItem.vendor_id == v.id).with_for_update())
    }
    seen: dict[str, int] = {}
    duplicates = []
    created = updated = 0
    for line, (row, item, available) in parsed:
        if item.name in seen:
            duplicates.append({"line": line, "message": f"name: already on line {seen[item.name]}"})
            continue
        seen[item.name] = line
        values = item.model_dump()
        m = existing.get(item.name)
        if m is None:
            created += 1
            db.add(
                MenuItem(organization_id=ctx.org_id, vendor_id=v.id, available=available, **values)
            )
            continue
        values["available"] = available
        given = {"price_minor", *row}
        changes = {k: x for k, x in values.items() if k in given and getattr(m, k) != x}
        for k, x in changes.items():
            setattr(m, k, x)
        updated += bool(changes)
    csvio.raise_rows(duplicates)
    if body.dry_run:
        db.rollback()
        return csvio.CsvImportOut(dry_run=True, created=created, updated=updated)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise Conflict(
            "The menu was changed meanwhile; try again", code="menu_item_exists"
        ) from None
    audit.record_by(
        db,
        ctx,
        "food.menu_imported",
        "food_vendor",
        v.id,
        {"created": created, "updated": updated},
    )
    return csvio.CsvImportOut(dry_run=False, created=created, updated=updated)


def export_menu(db, ctx, vendor_id) -> str:
    """The same columns `import_menu` reads."""
    v = get_vendor(db, ctx, vendor_id)
    return csvio.dump(
        [*MENU_COLUMNS, *MENU_OPTIONAL],
        [
            (
                m.name,
                format_major(m.price_minor, v.currency),
                m.category,
                m.description,
                "|".join(m.allergens),
                "|".join(m.dietary_labels),
                "yes" if m.available else "no",
            )
            for m in menu(db, ctx, vendor_id, include_unavailable=True)
        ],
    )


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


def vendor_ids(db, s: FoodSession) -> list[uuid.UUID]:
    return list(db.scalars(select(SessionVendor.vendor_id).where(SessionVendor.session_id == s.id)))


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
        b = compute(db, sess, excluded_vendors=_excluded_for_actual(db, sess), fees=_fees(db, sess))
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
    b = compute(db, s, excluded_vendors=_dropped(db, s), fees=_fees(db, s))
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


# ------------------------------------------------------------------ cost model


@dataclass
class Breakdown:
    lines: list[OrderLine]
    shared: list[tuple[SharedItem, list[tuple[uuid.UUID, int, int]]]]  # (user, weight, share)
    vendor_users: dict[uuid.UUID, set[uuid.UUID]] = field(default_factory=dict)
    vendor_subtotal: dict[uuid.UUID, int] = field(default_factory=dict)
    user_vendor_items: dict[tuple[uuid.UUID, uuid.UUID], int] = field(default_factory=dict)
    user_items: dict[uuid.UUID, int] = field(default_factory=dict)
    user_fee: dict[uuid.UUID, int] = field(default_factory=dict)
    user_vendor_fee: dict[tuple[uuid.UUID, uuid.UUID], int] = field(default_factory=dict)
    vendor_fee: dict[uuid.UUID, int] = field(default_factory=dict)


def _shared_items(
    db, s: FoodSession, excluded: set[uuid.UUID]
) -> list[tuple[SharedItem, list[tuple[uuid.UUID, int, int]]]]:
    """Shared items with everybody's (person, weight, part of the price)."""
    shared = []
    for si in db.scalars(
        select(SharedItem)
        .where(SharedItem.session_id == s.id)
        .order_by(SharedItem.created_at, SharedItem.id)
    ):
        if si.vendor_id in excluded or si.status != "ACTIVE":
            continue
        shares = sorted(
            db.scalars(select(SharedItemShare).where(SharedItemShare.shared_item_id == si.id)),
            key=lambda x: str(x.user_id),
        )
        if not shares:
            continue
        parts = allocate(si.quantity * si.unit_price_minor, [x.weight for x in shares])
        shared.append((si, [(x.user_id, x.weight, p) for x, p in zip(shares, parts, strict=True)]))
    return shared


def compute(
    db,
    s: FoodSession,
    *,
    excluded_vendors: set[uuid.UUID] | None = None,
    fees: dict[uuid.UUID, int] | None = None,
) -> Breakdown:
    excluded = excluded_vendors or set()
    lines = [
        ln
        for ln in db.scalars(select(OrderLine).where(OrderLine.session_id == s.id))
        if ln.vendor_id not in excluded and ln.status == "ACTIVE"
    ]
    shared = _shared_items(db, s, excluded)
    b = Breakdown(lines=lines, shared=shared)
    uv: dict[tuple[uuid.UUID, uuid.UUID], int] = defaultdict(int)
    for ln in lines:
        uv[(ln.user_id, ln.vendor_id)] += ln.quantity * ln.unit_price_minor
    for si, share_parts in shared:
        for u, _, p in share_parts:
            uv[(u, si.vendor_id)] += p
    b.user_vendor_items = dict(uv)
    for (u, v), amt in uv.items():
        b.vendor_users.setdefault(v, set()).add(u)
        b.vendor_subtotal[v] = b.vendor_subtotal.get(v, 0) + amt
        b.user_items[u] = b.user_items.get(u, 0) + amt
    # Delivery fee of each vendor is split over that vendor's participants in
    # proportion to what they ordered from it.
    fees = fees if fees is not None else {}
    for v, users in b.vendor_users.items():
        fee = fees.get(v, 0)
        b.vendor_fee[v] = fee
        ordered = sorted(users, key=str)
        weights = [b.user_vendor_items[(u, v)] for u in ordered]
        for u, part in zip(
            ordered, allocate(fee, weights) if sum(weights) else [0] * len(ordered), strict=True
        ):
            b.user_fee[u] = b.user_fee.get(u, 0) + part
            b.user_vendor_fee[(u, v)] = part
    if s.status != "OPEN":
        _apply_substitutions(db, s, b)
        if fees:
            _apply_actual_costs(db, s, b)
    return b


def _item_amounts(b: Breakdown, vendor_id: uuid.UUID) -> dict[uuid.UUID, dict[uuid.UUID, int]]:
    """Menu item -> person -> what they ordered of it, at snapshot prices."""
    out: dict[uuid.UUID, dict[uuid.UUID, int]] = defaultdict(lambda: defaultdict(int))
    for ln in b.lines:
        if ln.vendor_id == vendor_id:
            out[ln.menu_item_id][ln.user_id] += ln.quantity * ln.unit_price_minor
    for si, parts in b.shared:
        if si.vendor_id == vendor_id:
            for u, _, part in parts:
                out[si.menu_item_id][u] += part
    return out


def _substitution_deltas(g: FulfillmentGroup) -> dict[uuid.UUID, int]:
    out: dict[uuid.UUID, int] = defaultdict(int)
    for a in g.adjustments or []:
        if a["kind"] == "SUBSTITUTION":
            out[uuid.UUID(a["original_menu_item_id"])] += a["price_delta_minor"]
    return out


def _apply_substitutions(db, s: FoodSession, b: Breakdown) -> None:
    """The people who ordered the replaced item pay (or save) the difference."""
    for g in db.scalars(select(FulfillmentGroup).where(FulfillmentGroup.session_id == s.id)):
        deltas = _substitution_deltas(g)
        amounts = _item_amounts(b, g.vendor_id) if deltas else {}
        for item_id, delta in deltas.items():
            if item_id not in amounts:
                continue
            users = sorted(amounts[item_id], key=str)
            before = [amounts[item_id][u] for u in users]
            after = allocate(max(0, sum(before) + delta), before)
            for u, was, now in zip(users, before, after, strict=True):
                b.user_items[u] += now - was
                b.user_vendor_items[(u, g.vendor_id)] += now - was


def _group_cost(g: FulfillmentGroup) -> int:
    """What the vendor is paid in the end."""
    billed = g.delivered_amount_minor
    if billed is None:
        billed = g.subtotal_minor + g.delivery_fee_minor
    return max(0, billed - g.refund_minor)


def _apply_actual_costs(db, s: FoodSession, b: Breakdown) -> None:
    """After a partial delivery or a refund, those who ordered from that vendor pay less,
    in proportion to their orders. The delivery itself is the last thing to become free."""
    for g in db.scalars(select(FulfillmentGroup).where(FulfillmentGroup.session_id == s.id)):
        v = g.vendor_id
        users = sorted(b.vendor_users.get(v, ()), key=str)
        items = [b.user_vendor_items[(u, v)] for u in users]
        fees = [b.user_vendor_fee[(u, v)] for u in users]
        cost = _group_cost(g)
        if cost >= sum(items) + sum(fees):
            continue
        new_fee = min(sum(fees), cost)
        for total, before, per_user in (
            (cost - new_fee, items, b.user_items),
            (new_fee, fees, b.user_fee),
        ):
            after = allocate(total, before) if sum(before) else before
            for u, was, now in zip(users, before, after, strict=True):
                per_user[u] += now - was


def _fees(db, s: FoodSession, vendor_list=None) -> dict[uuid.UUID, int]:
    """F1: Once a session is LOCKED or later, ALWAYS use the snapshotted
    FulfillmentGroup.delivery_fee_minor, NEVER live Vendor.delivery_fee_minor."""
    if s.status != "OPEN":
        snap = {
            g.vendor_id: g.delivery_fee_minor
            for g in db.scalars(select(FulfillmentGroup).where(FulfillmentGroup.session_id == s.id))
        }
        if snap:
            return snap
    ids = vendor_list or vendor_ids(db, s)
    if not ids:
        return {}
    rows = db.scalars(select(Vendor).where(Vendor.id.in_(ids)))
    return {v.id: v.delivery_fee_minor for v in rows}


def participant_costs(s: FoodSession, b: Breakdown) -> list[dict]:
    out = []
    for u in sorted(b.user_items, key=str):
        total = b.user_items[u] + b.user_fee.get(u, 0)
        company = {
            "COMPANY": total,
            "EMPLOYEE": 0,
            "MIXED": min(total, s.company_allowance_minor or 0),
        }[s.funding]
        out.append(
            {
                "user_id": u,
                "items_minor": b.user_items[u],
                "delivery_fee_share_minor": b.user_fee.get(u, 0),
                "total_minor": total,
                "company_pays_minor": company,
                "employee_pays_minor": total - company,
            }
        )
    return out


def _item_names(db: Session, b: Breakdown) -> dict[uuid.UUID, str]:
    ids = {ln.menu_item_id for ln in b.lines} | {si.menu_item_id for si, _ in b.shared}
    return {
        i: name
        for i, name in db.execute(select(MenuItem.id, MenuItem.name).where(MenuItem.id.in_(ids)))
    }


def my_order(db, ctx, session_id) -> dict:
    s = get_session(db, ctx, session_id)
    b = compute(db, s, excluded_vendors=_excluded_for_actual(db, s), fees=_fees(db, s))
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


def _dropped(db, s) -> set[uuid.UUID]:
    return set(
        db.scalars(
            select(FulfillmentGroup.vendor_id).where(
                FulfillmentGroup.session_id == s.id, FulfillmentGroup.status == "DROPPED"
            )
        )
    )


def _excluded_for_actual(db, s) -> set[uuid.UUID]:
    return set(
        db.scalars(
            select(FulfillmentGroup.vendor_id).where(
                FulfillmentGroup.session_id == s.id,
                FulfillmentGroup.status.in_(("DROPPED", "FAILED")),
            )
        )
    )


def summary(db, ctx, session_id) -> dict:
    s = get_session(db, ctx, session_id)
    _require_manage(ctx, s)
    groups = {
        g.vendor_id: g
        for g in db.scalars(select(FulfillmentGroup).where(FulfillmentGroup.session_id == s.id))
    }
    fees = _fees(db, s)
    b = compute(db, s, excluded_vendors=_dropped(db, s), fees=fees)
    vendors = {v.id: v for v in db.scalars(select(Vendor).where(Vendor.id.in_(vendor_ids(db, s))))}
    names = _item_names(db, b)
    out_groups = []
    for vid in sorted(set(b.vendor_users) | set(groups), key=lambda v: vendors[v].name):
        g = groups.get(vid)
        agg: dict[tuple[uuid.UUID, int], int] = defaultdict(int)
        notes: dict[tuple[uuid.UUID, int], list[str]] = defaultdict(list)
        for ln in b.lines:
            if ln.vendor_id == vid:
                agg[(ln.menu_item_id, ln.unit_price_minor)] += ln.quantity
                if text := "; ".join(x for x in (ln.dietary_note, ln.note) if x):
                    notes[(ln.menu_item_id, ln.unit_price_minor)].append(f"{ln.quantity} x {text}")
        for si, _ in b.shared:
            if si.vendor_id == vid:
                agg[(si.menu_item_id, si.unit_price_minor)] += si.quantity
        sub = g.subtotal_minor if g and g.status != "DROPPED" else b.vendor_subtotal.get(vid, 0)
        fee = g.delivery_fee_minor if g and g.status != "DROPPED" else b.vendor_fee.get(vid, 0)
        out_groups.append(
            {
                "id": g.id if g else None,
                "vendor_id": vid,
                "vendor_name": vendors[vid].name,
                "status": g.status if g else "COLLECTING",
                "ineligible_reasons": g.ineligible_reasons if g else [],
                "participants": len(b.vendor_users.get(vid, ())),
                "subtotal_minor": sub,
                "delivery_fee_minor": fee,
                "total_minor": sub + fee,
                "delivered_amount_minor": g.delivered_amount_minor if g else None,
                "refund_minor": g.refund_minor if g else 0,
                "adjustments": g.adjustments if g else [],
                "external_ref": g.external_ref if g else None,
                "lines": [
                    {
                        "menu_item_id": m,
                        "name": names.get(m, ""),
                        "quantity": q,
                        "unit_price_minor": p,
                        "total_minor": q * p,
                        "notes": sorted(notes[(m, p)]),
                    }
                    for (m, p), q in sorted(agg.items(), key=lambda x: names.get(x[0][0], ""))
                ],
            }
        )
    # Nobody pays for a vendor that did not deliver.
    costs = participant_costs(
        s, compute(db, s, excluded_vendors=_excluded_for_actual(db, s), fees=fees)
    )
    return {
        "session": session_out(db, ctx, s),
        "participants_total": len(b.user_items),
        "groups": out_groups,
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
    company = sum(
        c["company_pays_minor"]
        for c in participant_costs(
            s, compute(db, s, excluded_vendors=_dropped(db, s), fees=_fees(db, s))
        )
    )
    if company > 0 and s.finance_category_id and finance_on:
        if s.currency != ctx.organization.currency:
            # Finance would take the amount as minor units of the new currency.
            raise Conflict(
                "The organization currency changed after this session was opened",
                code="currency_mismatch",
                details={"session": s.currency, "organization": ctx.organization.currency},
            )
        # F5: clamp expected_on to today+, pass event_id & department_id when permitted.
        zone = ZoneInfo(s.timezone or ctx.organization.timezone)
        day = max(
            (s.delivery_at or s.deadline_at).astimezone(zone).date(),
            local_today(s.timezone or ctx.organization.timezone),
        )
        link_event_id = None
        if s.event_id and modules.is_enabled(db, ctx.org_id, "events"):
            try:
                ev = contracts.events().ref(db, ctx, s.event_id)
                if (
                    ev.can_link
                    and "finance" in ev.capabilities
                    and ev.status not in contracts.FINISHED
                ):
                    link_event_id = s.event_id
            except NotFound:
                link_event_id = None
        link_dept_id = None
        if s.department_id and (
            s.department_id == ctx.membership.department_id
            or ctx.has(Perm.FINANCE_MANAGE_POLICIES, s.department_id)
        ):
            link_dept_id = s.department_id
        s.finance_request_id = contracts.finance().request_approval(
            db,
            ctx,
            title=f"Food: {s.title}",
            description=f"Company share of food session {s.id}",
            category_id=s.finance_category_id,
            department_id=link_dept_id,
            event_id=link_event_id,
            amount_minor=company,
            expected_on=day,
        )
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
    b = compute(db, s, excluded_vendors=_excluded_for_actual(db, s), fees=_fees(db, s))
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
    ordered = _item_amounts(compute(db, s), g.vendor_id).get(body.original_menu_item_id)
    if ordered is None:
        raise UnprocessableEntity(
            "The replaced item is not part of this order", code="item_not_in_order"
        )
    earlier = _substitution_deltas(g)[body.original_menu_item_id]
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
