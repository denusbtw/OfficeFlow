"""Historical exchange rates."""

from decimal import ROUND_HALF_UP, Decimal, localcontext

from sqlalchemy import Select, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import audit
from app.core.context import TenantContext
from app.core.errors import Conflict, NotFound
from app.core.money import exponent
from app.core.permissions import Perm
from app.modules.finance.models import ExchangeRate
from app.modules.finance.schemas import CurrencyConvertIn, CurrencyConvertOut, ExchangeRateCreate


def select_rates(
    ctx: TenantContext, base_currency: str | None = None, quote_currency: str | None = None
) -> Select[ExchangeRate]:
    stmt = select(ExchangeRate).where(ExchangeRate.organization_id == ctx.org_id)
    if base_currency:
        stmt = stmt.where(ExchangeRate.base_currency == base_currency.upper())
    if quote_currency:
        stmt = stmt.where(ExchangeRate.quote_currency == quote_currency.upper())
    return stmt.order_by(
        ExchangeRate.effective_date.desc(),
        ExchangeRate.base_currency,
        ExchangeRate.quote_currency,
        ExchangeRate.id,
    )


def create_exchange_rate(db: Session, ctx: TenantContext, body: ExchangeRateCreate) -> ExchangeRate:
    ctx.require(Perm.FINANCE_MANAGE_POLICIES)
    fx = ExchangeRate(
        organization_id=ctx.org_id,
        created_by_user_id=ctx.user_id,
        **body.model_dump(),
    )
    db.add(fx)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise Conflict(
            "Exchange rate already recorded for this pair and date", code="exchange_rate_exists"
        ) from None
    audit.record_by(
        db,
        ctx,
        "finance.exchange_rate_recorded",
        "exchange_rate",
        fx.id,
        {
            "pair": f"{fx.base_currency}/{fx.quote_currency}",
            "rate": str(fx.rate),
            "effective_date": fx.effective_date.isoformat(),
        },
    )
    return fx


def convert_currency(
    db: Session, ctx: TenantContext, body: CurrencyConvertIn
) -> CurrencyConvertOut:
    """Convert a historical major-unit FX quote, rounded in target minor units (FN-12)."""
    if body.from_currency == body.to_currency:
        return CurrencyConvertOut(
            amount_minor=body.amount_minor,
            from_currency=body.from_currency,
            to_currency=body.to_currency,
            on_date=body.on_date,
            rate="1.00000000",
            rate_effective_date=body.on_date,
            converted_minor=body.amount_minor,
            source="IDENTITY",
        )
    fx = db.scalar(
        select(ExchangeRate)
        .where(
            ExchangeRate.organization_id == ctx.org_id,
            ExchangeRate.base_currency == body.from_currency,
            ExchangeRate.quote_currency == body.to_currency,
            ExchangeRate.effective_date <= body.on_date,
        )
        .order_by(ExchangeRate.effective_date.desc())
        .limit(1)
    )
    if fx is None:
        raise NotFound(
            f"No historical exchange rate for {body.from_currency}/{body.to_currency} "
            f"on or before {body.on_date}"
        )
    # A rate quotes major units; round once, in the target currency's minor units.
    with localcontext() as decimal_ctx:
        decimal_ctx.prec = 40  # amount and stored rate digits, plus margin
        minor = (Decimal(body.amount_minor) * fx.rate).scaleb(
            exponent(body.to_currency) - exponent(body.from_currency)
        )
        converted = int(minor.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return CurrencyConvertOut(
        amount_minor=body.amount_minor,
        from_currency=body.from_currency,
        to_currency=body.to_currency,
        on_date=body.on_date,
        rate=f"{fx.rate:.8f}",
        rate_effective_date=fx.effective_date,
        converted_minor=converted,
        source=fx.source,
    )
