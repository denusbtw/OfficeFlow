from app.evaluations.run import _numeric_claims_supported


def test_numeric_provenance():
    check = _numeric_claims_supported
    assert check("10,000 UAH", "10000 UAH", "Amount?")
    assert not check("20,000 UAH", "10000 UAH", "Amount?")
    assert check("8-person group exceeds 5", "more than 5", "8-person group?")
    assert not check("8 UAH", "5 UAH", "8-person group?")
    assert not check("8-person group exceeds 6", "more than 5", "8-person group?")
