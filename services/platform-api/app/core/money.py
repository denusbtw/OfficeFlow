"""Integer minor units <-> text, by ISO 4217 exponent. No floats anywhere."""

from decimal import Decimal, InvalidOperation

_ZERO_DECIMAL = frozenset("BIF CLP DJF GNF ISK JPY KMF KRW PYG RWF UGX VND VUV XAF XOF XPF".split())
_THREE_DECIMAL = frozenset("BHD IQD JOD KWD LYD OMR TND".split())


def exponent(currency: str) -> int:
    cur = currency.upper()
    if cur in _ZERO_DECIMAL:
        return 0
    return 3 if cur in _THREE_DECIMAL else 2


def format_major(amount_minor: int, currency: str) -> str:
    exp = exponent(currency)
    return f"{Decimal(amount_minor).scaleb(-exp):.{exp}f}"


def format_minor(amount_minor: int, currency: str) -> str:
    return f"{format_major(amount_minor, currency)} {currency.upper()}"


def parse_major(text: str, currency: str) -> int:
    """ "120.50" or "120,50" -> 12050 for UAH. Raises ValueError on anything that
    is not a plain amount or is finer than the currency allows: rounding someone
    else's price silently is worse than refusing it."""
    cleaned = text.strip().replace(" ", "").replace("\u00a0", "").replace(",", ".")
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        raise ValueError("not an amount") from None
    if not value.is_finite() or "e" in cleaned.lower() or abs(value) > Decimal(10) ** 13:
        raise ValueError("not an amount")
    # Counted as written: "1,200" is refused for UAH instead of becoming 1.20.
    if -int(value.as_tuple().exponent) > exponent(currency):
        raise ValueError(f"too many decimal places for {currency.upper()}")
    return int(value.scaleb(exponent(currency)))
