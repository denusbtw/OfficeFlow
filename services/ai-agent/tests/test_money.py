import pytest

from app.money import format_minor, to_minor


@pytest.mark.parametrize(
    ("major", "currency", "minor", "text"),
    [
        (1250.5, "UAH", 125050, "1 250.50 UAH"),
        (0.29, "USD", 29, "0.29 USD"),
        (30000, "JPY", 30000, "30 000 JPY"),
        (1.234, "KWD", 1234, "1.234 KWD"),
    ],
)
def test_minor_units_follow_the_currency(major, currency, minor, text):
    assert to_minor(major, currency) == minor
    assert format_minor(minor, currency) == text
