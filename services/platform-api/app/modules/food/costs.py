"""What a food session costs, and whom: items at the prices of the time they were
added, shared items by weight, delivery fees, substitutions, partial deliveries
and refunds."""

import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field

from sqlalchemy import select

from app.modules.food.allocation import allocate
from app.modules.food.models import (
    FoodSession,
    FulfillmentGroup,
    OrderLine,
    SessionVendor,
    SharedItem,
    SharedItemShare,
    Vendor,
)


def vendor_ids(db, s: FoodSession) -> list[uuid.UUID]:
    return list(db.scalars(select(SessionVendor.vendor_id).where(SessionVendor.session_id == s.id)))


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
    items = [
        si
        for si in db.scalars(
            select(SharedItem)
            .where(SharedItem.session_id == s.id, SharedItem.status == "ACTIVE")
            .order_by(SharedItem.created_at, SharedItem.id)
        )
        if si.vendor_id not in excluded
    ]
    if not items:
        return []
    shares: dict[uuid.UUID, list[SharedItemShare]] = defaultdict(list)
    for share in db.scalars(
        select(SharedItemShare).where(SharedItemShare.shared_item_id.in_([si.id for si in items]))
    ):
        shares[share.shared_item_id].append(share)
    shared = []
    for si in items:
        sharers = sorted(shares[si.id], key=lambda x: str(x.user_id))
        if not sharers:
            continue
        parts = allocate(si.quantity * si.unit_price_minor, [x.weight for x in sharers])
        shared.append((si, [(x.user_id, x.weight, p) for x, p in zip(sharers, parts, strict=True)]))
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
        groups = db.scalars(
            select(FulfillmentGroup).where(FulfillmentGroup.session_id == s.id)
        ).all()
        _apply_substitutions(groups, b)
        if fees:
            _apply_actual_costs(groups, b)
    return b


def item_amounts(b: Breakdown, vendor_id: uuid.UUID) -> dict[uuid.UUID, dict[uuid.UUID, int]]:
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


def substitution_deltas(g: FulfillmentGroup) -> dict[uuid.UUID, int]:
    out: dict[uuid.UUID, int] = defaultdict(int)
    for a in g.adjustments or []:
        if a["kind"] == "SUBSTITUTION":
            out[uuid.UUID(a["original_menu_item_id"])] += a["price_delta_minor"]
    return out


def _apply_substitutions(groups: Sequence[FulfillmentGroup], b: Breakdown) -> None:
    """The people who ordered the replaced item pay (or save) the difference."""
    for g in groups:
        deltas = substitution_deltas(g)
        amounts = item_amounts(b, g.vendor_id) if deltas else {}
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


def _apply_actual_costs(groups: Sequence[FulfillmentGroup], b: Breakdown) -> None:
    """After a partial delivery or a refund, those who ordered from that vendor pay less,
    in proportion to their orders. The delivery itself is the last thing to become free."""
    for g in groups:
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
    """Once a session is LOCKED or later, always use the snapshotted
    FulfillmentGroup.delivery_fee_minor rather than live Vendor.delivery_fee_minor."""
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


def planned(db, s: FoodSession) -> Breakdown:
    """What is still to be ordered or already is: everything but dropped vendors."""
    return compute(db, s, excluded_vendors=_dropped(db, s), fees=_fees(db, s))


def actual(db, s: FoodSession) -> Breakdown:
    """What has to be paid: a vendor that failed to deliver costs nothing."""
    return compute(db, s, excluded_vendors=_excluded_for_actual(db, s), fees=_fees(db, s))
