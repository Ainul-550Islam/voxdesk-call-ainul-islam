import asyncio
import pytest
from bench import offline_matrix
from bench.matrix_store import MatrixStore
from tests.bench.matrix_fixtures import plan_for, scenarios


def test_exception_marks_unknown_without_retry_or_releasing_units(tmp_path, monkeypatch):
    items = scenarios(2)
    plan = plan_for(items, budget=1)
    store = MatrixStore(tmp_path / 'run.sqlite')
    calls = []
    async def fails(scenario, **kwargs):
        calls.append(scenario['id'])
        raise RuntimeError('synthetic failure with sensitive content')
    monkeypatch.setattr(offline_matrix, 'run_single_scenario', fails)
    with pytest.raises(RuntimeError):
        asyncio.run(offline_matrix.run_offline_matrix(plan, items, store, max_new_cases=1))
    report = asyncio.run(offline_matrix.run_offline_matrix(plan, items, store, max_new_cases=2))
    assert report['counts']['unknown'] == 1 and report['counts']['pending'] == 1
    assert report['synthetic_units_consumed'] == 1
    assert len(calls) == 1
    assert 'sensitive content' not in str(report)


def test_cancellation_marks_unknown_and_propagates(tmp_path, monkeypatch):
    items = scenarios(1)
    plan = plan_for(items, budget=1)
    store = MatrixStore(tmp_path / 'run.sqlite')
    async def cancelled(*args, **kwargs):
        raise asyncio.CancelledError()
    monkeypatch.setattr(offline_matrix, 'run_single_scenario', cancelled)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(offline_matrix.run_offline_matrix(plan, items, store))
    assert store.summary()['counts']['unknown'] == 1
