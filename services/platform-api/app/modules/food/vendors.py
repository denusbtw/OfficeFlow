"""Vendors and their menus."""

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core import audit, csvio
from app.core.errors import Conflict, NotFound, UnprocessableEntity
from app.core.money import format_major, parse_major
from app.core.permissions import Perm
from app.modules.food.models import MenuItem, Vendor
from app.modules.food.schemas import MenuItemCreate, MenuItemUpdate, VendorCreate, VendorUpdate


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
