from bench.matrix_store import MatrixStore
from tests.bench.matrix_fixtures import plan_for, scenarios


def test_plan_and_result_do_not_persist_scenario_text_or_claim_token(tmp_path):
    items = scenarios(1)
    items[0]['persona'] = 'sensitive synthetic persona not for database'
    plan = plan_for(items, budget=1)
    assert items[0]['persona'] not in str(plan.payload)
    store = MatrixStore(tmp_path / 'state.sqlite')
    store.initialize(plan)
    claim = store.claim_next()
    store.finish(claim['case_id'], claim['claim_token'],
                 {'workflow_passed': True, 'judge_passed': True, 'tool_passed': True})
    report = store.summary()
    assert items[0]['persona'] not in str(report)
    assert claim['claim_token'] not in str(report)
    assert b'sensitive synthetic persona not for database' not in (tmp_path / 'state.sqlite').read_bytes()
