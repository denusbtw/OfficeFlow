from collections import Counter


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
