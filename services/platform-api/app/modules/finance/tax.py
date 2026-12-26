"""Tax rules and the calculation kept with a request."""

from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from pydantic_core import to_jsonable_python
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core import audit
from app.core.context import TenantContext
from app.core.errors import Forbidden, InvalidState, NotFound
from app.core.permissions import Perm
from app.modules.finance.models import ExpenseRequest, TaxRule
from app.modules.finance.schemas import ApplyTaxIn, TaxCalculateIn, TaxRuleCreate

UNVERIFIED = "WARNING: This tax rule is NOT legally verified; for internal estimation only."


def list_tax_rules(db, ctx, country_code: str | None = None, regime: str | None = None):
    stmt = select(TaxRule).where(TaxRule.organization_id == ctx.org_id)
    if country_code:
        stmt = stmt.where(TaxRule.country_code == country_code.upper())
    if regime:
        stmt = stmt.where(TaxRule.regime == regime)
    return list(
        db.scalars(
            stmt.order_by(
                TaxRule.country_code,
                TaxRule.regime,
                TaxRule.effective_from.desc(),
                TaxRule.version.desc(),
            )
        )
    )


def create_tax_rule(db, ctx, body: TaxRuleCreate) -> TaxRule:
    ctx.require(Perm.FINANCE_MANAGE_POLICIES)
    max_ver = db.scalar(
        select(func.coalesce(func.max(TaxRule.version), 0)).where(
            TaxRule.organization_id == ctx.org_id,
            TaxRule.country_code == body.country_code,
            TaxRule.regime == body.regime,
        )
    )
    rule = TaxRule(
        organization_id=ctx.org_id,
        version=int(max_ver) + 1,
        created_by_user_id=ctx.user_id,
        **body.model_dump(),
    )
    db.add(rule)
    db.flush()
    audit.record_by(
        db,
        ctx,
        "finance.tax_rule_created",
        "finance_tax_rule",
        rule.id,
        {
            "country_code": rule.country_code,
            "regime": rule.regime,
            "version": rule.version,
            "rate_percent": str(rule.rate_percent),
            "is_verified_legal": rule.is_verified_legal,
        },
    )
    return rule


def _calculation(rule: TaxRule, amount_minor: int) -> dict[str, Any]:
    pct_tax = (Decimal(amount_minor) * rule.rate_percent / 100).quantize(
        Decimal("1"), rounding=ROUND_HALF_UP
    )
    tax_minor = int(pct_tax) + rule.fixed_fee_minor
    return {
        "rule_id": rule.id,
        "version": rule.version,
        "country_code": rule.country_code,
        "regime": rule.regime,
        "effective_from": rule.effective_from,
        "effective_to": rule.effective_to,
        "rate_percent": str(rule.rate_percent),
        "fixed_fee_minor": rule.fixed_fee_minor,
        "taxable_minor": amount_minor,
        "tax_minor": tax_minor,
        "total_minor": amount_minor + tax_minor,
        "currency": rule.currency,
        "is_verified_legal": rule.is_verified_legal,
        "unverified_warning": None if rule.is_verified_legal else UNVERIFIED,
    }


def _rule_for(db: Session, ctx: TenantContext, body: TaxCalculateIn) -> TaxRule:
    rule = db.scalar(
        select(TaxRule)
        .where(
            TaxRule.organization_id == ctx.org_id,
            TaxRule.country_code == body.country_code,
            TaxRule.regime == body.regime,
            TaxRule.currency == body.currency,
            TaxRule.active.is_(True),
            TaxRule.effective_from <= body.on_date,
            or_(TaxRule.effective_to.is_(None), TaxRule.effective_to > body.on_date),
        )
        .order_by(TaxRule.effective_from.desc(), TaxRule.version.desc())
        .limit(1)
    )
    if rule is None:
        raise NotFound("No active tax rule matches the given country, regime, currency, and date")
    if body.official_filing and not rule.is_verified_legal:
        raise Forbidden(
            "Unverified tax rule cannot be used for official filing",
            code="unverified_tax_rule",
            details={"rule_id": str(rule.id), "version": rule.version},
        )
    return rule


def calculate_tax(db: Session, ctx: TenantContext, body: TaxCalculateIn) -> dict[str, Any]:
    return _calculation(_rule_for(db, ctx, body), body.amount_minor)


def _store(r: ExpenseRequest, rule: TaxRule, on_date: date) -> None:
    """Keep the figures and the rule version they came from with the request."""
    calc = _calculation(rule, r.approved_amount_minor or r.estimated_amount_minor)
    r.tax_rule_id, r.tax_rule_version = rule.id, rule.version
    r.tax_rate_percent, r.tax_amount_minor = rule.rate_percent, calc["tax_minor"]
    r.tax_is_verified_legal = rule.is_verified_legal
    r.tax_snapshot = to_jsonable_python(
        {**calc, "on_date": on_date, "calculated_at": datetime.now(UTC)}
    )


def _clear(r: ExpenseRequest) -> None:
    r.tax_rule_id = r.tax_rule_version = r.tax_rate_percent = r.tax_amount_minor = None
    r.tax_is_verified_legal = r.tax_snapshot = None


def refresh_tax(db: Session, r: ExpenseRequest) -> None:
    """The amount or the date changed before the decision: the calculation follows, by the
    same rule. If the rule no longer covers the request, it has to be applied anew."""
    rule = db.get(TaxRule, r.tax_rule_id) if r.tax_rule_id else None
    if rule is None:
        return
    covered = rule.effective_from <= r.expected_on and (
        rule.effective_to is None or rule.effective_to > r.expected_on
    )
    if covered and rule.currency == r.currency:
        _store(r, rule, r.expected_on)
    else:
        _clear(r)


def apply_tax_to_request(
    db: Session, ctx: TenantContext, r: ExpenseRequest, body: ApplyTaxIn
) -> ExpenseRequest:
    """The requester may do this in a draft; finance also after the approval."""
    if ctx.has_org_wide(Perm.FINANCE_MANAGE_POLICIES):
        editable = r.status not in ("COMPLETED", "CANCELLED")
    elif r.requester_user_id == ctx.user_id:
        editable = r.status == "DRAFT"
    else:
        raise Forbidden("Only the requester or finance admin can attach a tax calculation")
    if not editable:
        raise InvalidState(f"Cannot attach tax to a request in status {r.status}")
    on_date = body.on_date or r.expected_on
    rule = _rule_for(
        db,
        ctx,
        TaxCalculateIn(
            country_code=body.country_code,
            regime=body.regime,
            amount_minor=r.estimated_amount_minor,
            currency=r.currency,
            on_date=on_date,
            official_filing=body.official_filing,
        ),
    )
    _store(r, rule, on_date)
    db.flush()
    audit.record_by(
        db,
        ctx,
        "finance.tax_applied",
        "finance_request",
        r.id,
        {
            "rule_id": str(rule.id),
            "version": rule.version,
            "tax_minor": r.tax_amount_minor,
            "is_verified_legal": rule.is_verified_legal,
        },
    )
    return r
