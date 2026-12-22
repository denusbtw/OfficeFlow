"""The background process survives failures of its parts; a broken plugin stops the start."""

import types

import pytest

from app import worker
from app.core.config import get_settings
from app.core.db import session_factory
from app.core.modules import ModuleSpec
from app.core.observability import JOB_RUNS, OUTBOX_DELIVERIES
from app.modules import events, registry


def _count(counter, **labels):
    return counter.labels(**labels)._value.get()


def test_one_failing_stage_does_not_stop_the_others(database, monkeypatch):
    def broken(*_args, **_kwargs):
        raise RuntimeError("no connection")

    monkeypatch.setattr(worker, "run_due", broken)
    monkeypatch.setattr(worker, "send_due", broken)
    monkeypatch.setattr(worker, "dispatch_once", lambda _s: {"delivered": 2, "dead": 0})
    before = _count(OUTBOX_DELIVERIES, result="delivered")
    assert worker.run_iteration(session_factory()) is True
    assert _count(OUTBOX_DELIVERIES, result="delivered") == before + 2
    monkeypatch.setattr(worker, "dispatch_once", lambda _s: {"delivered": 0})
    assert worker.run_iteration(session_factory(), scheduler_enabled=False) is False


def test_job_results_are_counted_except_skipped_ones():
    names = {"result": "failed", "job": "t.bad"}, {"result": "ok", "job": "t.good"}
    before = [_count(JOB_RUNS, **n) for n in names]
    worker.record_jobs({"t.bad": "error: boom", "t.good": {"n": 1}, "t.other": "skipped"})
    assert [_count(JOB_RUNS, **n) for n in names] == [b + 1 for b in before]


def test_the_loop_ends_after_the_pass_in_which_it_was_asked_to_stop(database, monkeypatch):
    passes, handlers = [], {}

    def iteration(_sessions, *, scheduler_enabled):
        passes.append(scheduler_enabled)
        if len(passes) == 2:
            handlers[worker.signal.SIGTERM]()
        return len(passes) == 1

    slept = []
    monkeypatch.setattr(worker, "_running", True)
    monkeypatch.setattr(worker.signal, "signal", handlers.__setitem__)
    monkeypatch.setattr(worker.time, "sleep", slept.append)
    monkeypatch.setattr(worker, "run_iteration", iteration)
    monkeypatch.setattr(worker, "create_app", lambda: None)
    monkeypatch.setattr(worker.modules, "migrate_modules", lambda _engine: None)
    worker.main(poll_seconds=0.5)
    assert len(passes) == 2 and slept == [0.5]  # it only waits when there was nothing to do


SPEC = ModuleSpec(id="t_plugin", version="1.0.0", description="Test", router_factory=lambda: None)


@pytest.mark.parametrize(
    "plugin",
    [
        SPEC,
        types.SimpleNamespace(SPEC=SPEC),
        types.SimpleNamespace(get_spec=lambda: SPEC),
        lambda: SPEC,
    ],
)
def test_a_plugin_may_expose_its_spec_in_four_ways(plugin):
    assert registry._extract_spec(plugin, "t") is SPEC


@pytest.mark.parametrize(
    "plugin", [object(), lambda: "nothing", types.SimpleNamespace(get_spec=lambda: None)]
)
def test_a_plugin_without_a_spec_stops_the_start(plugin):
    with pytest.raises(ValueError, match="did not expose a ModuleSpec"):
        registry._extract_spec(plugin, "t")


class _EntryPoint:
    name = "t"

    def __init__(self, obj):
        self.load = lambda: obj


def test_entry_points_are_loaded_once_and_ids_are_unique(monkeypatch):
    points = [_EntryPoint(SPEC), _EntryPoint(SPEC)]
    monkeypatch.setattr(registry.importlib.metadata, "entry_points", lambda group: points)
    monkeypatch.setattr(get_settings(), "extra_modules", "")
    assert [s.id for s in registry.discover_specs()].count("t_plugin") == 1
    points.append(
        _EntryPoint(
            ModuleSpec(
                id=events.SPEC.id, version="1.0.0", description="Fake", router_factory=lambda: None
            )
        )
    )
    with pytest.raises(ValueError, match="Duplicate module id"):
        registry.discover_specs()
