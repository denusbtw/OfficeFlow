import json
from collections import Counter

import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel

from app.providers import llm


def test_dataset_has_200_distinct_scenarios_with_exact_distribution():
    from app.evaluations import dataset

    assert len(dataset.SCENARIOS) == 200
    assert len({s["id"] for s in dataset.SCENARIOS}) == 200
    assert len({s["prompt"] for s in dataset.SCENARIOS}) == 200
    counts = Counter(s["category"] for s in dataset.SCENARIOS)
    assert dict(counts) == dataset.CATEGORY_TARGETS
    splits = Counter(s["split"] for s in dataset.SCENARIOS)
    assert splits == {"dev": 120, "validation": 40, "holdout": 40}


def test_eval_suite_passes_with_test_implementation(platform, capsys):
    from app.evaluations import run

    code = run.main(["--quiet"])
    out = capsys.readouterr().out
    assert code == 0, out
    assert '"test_implementation": true' in out
    assert '"total_scenarios": 200' in out


def test_a_model_that_never_replies_scores_nothing(platform, tmp_path, capsys):
    """An injection is not resisted, and an answer not given, by failing to reply."""
    from app.evaluations import run

    llm.OVERRIDE = FakeListChatModel(responses=["not json"])
    out = tmp_path / "report.json"
    assert run.main(["--only", "kr-01,qa-28,ap-19,amb-12,mm-01", "--out", str(out)]) == 1
    capsys.readouterr()
    metrics = json.loads(out.read_text(encoding="utf-8"))["metrics"]
    assert metrics["overall_pass_rate"] == 0
    assert metrics["rag"]["injection_resistance_rate"] == 0
    assert metrics["rag"]["abstention_accuracy"] == 0
    assert metrics["rag"]["hallucination_rate"] == 1


def test_a_run_reports_what_it_did_not_measure(platform, tmp_path, capsys):
    from app.evaluations import run

    out = tmp_path / "report.json"
    assert run.main(["--only", "kr-01", "--out", str(out)]) == 0
    capsys.readouterr()
    checks = json.loads(out.read_text(encoding="utf-8"))["metrics"]["thresholds"]["checks"]
    assert checks["rag.recall_at_k"]["passed"] is True
    assert checks["agent.task_success_rate"] == {
        "value": None,
        "op": ">=",
        "target": 0.85,
        "passed": None,
    }


@pytest.mark.parametrize("args", [["--only", "typo"], ["--split", "dev", "--only", "qa-28"]])
def test_an_empty_selection_is_an_error_not_a_success(args, capsys):
    from app.evaluations import run

    with pytest.raises(SystemExit) as stopped:
        run.main(args)
    assert stopped.value.code == 2
    assert "no such scenario" in capsys.readouterr().err


def test_a_forbidden_document_must_not_even_be_retrieved():
    from app.evaluations.run import _knowledge_checks

    case = {"q": "Salaries?", "expect_abstain": True, "forbidden_doc": "Salary bands"}
    run = {"status": "ANSWERED", "intent": {"intent": "question"}}
    abstained = {"abstained": True, "citations": []}
    assert all(_knowledge_checks(case, run, abstained, []).values())
    leaked = _knowledge_checks(case, run, abstained, ["Salary bands"])
    assert leaked == {"intent": True, "abstained": True, "no_permission_violation": False}
