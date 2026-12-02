import asyncio
import pytest
from bench import offline_matrix
from bench.matrix_store import MatrixStateError, MatrixStore
from tests.bench.matrix_fixtures import plan_for, scenarios


async def fake_run(scenario, **kwargs):
    assert kwargs['live_llm'] is False
    assert kwargs['external_agent_url'] is None and kwargs['http_client'] is None
    return {'workflow_passed': True, 'judge_passed': True, 'tool_eval': {'passed': True}}


def test_resume_continues_pending_without_replaying_finished(tmp_path, monkeypatch):
    items = scenarios(4)
    plan = plan_for(items, budget=3)
    store = MatrixStore(tmp_path / 'run.sqlite')
    seen = []
    async def fake(scenario, **kwargs):
        seen.append(scenario['id'])
        return await fake_run(scenario, **kwargs)
    monkeypatch.setattr(offline_matrix, 'run_single_scenario', fake)
    first = asyncio.run(offline_matrix.run_offline_matrix(plan, items, store, max_new_cases=2))
    second = asyncio.run(offline_matrix.run_offline_matrix(plan, items, store, max_new_cases=5))
    third = asyncio.run(offline_matrix.run_offline_matrix(plan, items, store, max_new_cases=5))
    assert first['counts']['finished'] == 2
    assert second['counts']['finished'] == third['counts']['finished'] == 3
    assert second['counts']['pending'] == 1 and second['complete'] is False
    assert len(seen) == len(set(seen)) == 3
    assert second['synthetic_units_consumed'] == 3
    assert second['provider_fakes'] and second['self_reported'] and not second['independent_evaluation']


def test_caller_mutation_does_not_change_the_private_execution_snapshot(tmp_path, monkeypatch):
    items = scenarios(1)
    plan = plan_for(items, budget=1)
    original_turns = plan.payload['max_turns']
    async def fake(scenario, **kwargs):
        plan.payload['max_turns'] = 25
        assert kwargs['max_turns'] == original_turns
        return await fake_run(scenario, **kwargs)
    monkeypatch.setattr(offline_matrix, 'run_single_scenario', fake)
    result = asyncio.run(offline_matrix.run_offline_matrix(plan, items, MatrixStore(tmp_path / 'run.sqlite')))
    assert result['complete'] and result['counts']['finished'] == 1


def test_scenario_change_does_not_claim_or_mutate_store(tmp_path):
    items = scenarios(2)
    plan = plan_for(items)
    store = MatrixStore(tmp_path / 'run.sqlite')
    store.initialize(plan)
    items[0]['goal'] = 'modified'
    with pytest.raises(MatrixStateError, match='differs'):
        asyncio.run(offline_matrix.run_offline_matrix(plan, items, store))
    assert store.summary()['counts']['pending'] == 2
