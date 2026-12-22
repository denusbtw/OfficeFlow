from app.evaluations.run import _numeric_claims_supported
from app.rag import _scope_evidence


def test_numeric_provenance():
    check = _numeric_claims_supported
    assert check("10,000 UAH", "10000 UAH", "Amount?")
    assert not check("20,000 UAH", "10000 UAH", "Amount?")
    assert check("8-person group exceeds 5", "more than 5", "8-person group?")
    assert not check("8 UAH", "5 UAH", "8-person group?")
    assert not check("8-person group exceeds 6", "more than 5", "8-person group?")


def test_escalation_requires_direct_evidence():
    from unittest.mock import Mock

    routing = Mock(text="Department approval required for requests above 100.")
    authority = Mock(text="Escalate requests above 500 to finance.")
    assert _scope_evidence("Who approves?", [routing]) == [routing]
    assert not _scope_evidence("What is my escalation threshold?", [routing])
    assert _scope_evidence("When to escalate?", [routing, authority]) == [authority]
    assert not _scope_evidence("Який поріг ескалації?", [routing])
