"""Integer minor units <-> text, by ISO 4217. The same lists as the platform's core/money.py."""

from decimal import ROUND_HALF_UP, Decimal

_ZERO_DECIMAL = frozenset("BIF CLP DJF GNF ISK JPY KMF KRW PYG RWF UGX VND VUV XAF XOF XPF".split())
_THREE_DECIMAL = frozenset("BHD IQD JOD KWD LYD OMR TND".split())


def exponent(currency: str) -> int:
    cur = currency.upper()
    if cur in _ZERO_DECIMAL:
        return 0
    return 3 if cur in _THREE_DECIMAL else 2


def to_minor(major: float, currency: str) -> int:
    scaled = Decimal(str(major)).scaleb(exponent(currency))
    return int(scaled.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def format_minor(minor: int, currency: str) -> str:
    """125000 UAH -> "1 250.00 UAH"."""
    exp = exponent(currency)
    return f"{Decimal(minor).scaleb(-exp):,.{exp}f} {currency}".replace(",", " ")
