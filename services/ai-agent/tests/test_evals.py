def test_eval_suite_passes_with_test_implementation(platform, capsys):
    from app.evaluations import run

    code = run.main([])
    out = capsys.readouterr().out
    assert code == 0, out
    assert '"test_implementation": true' in out
