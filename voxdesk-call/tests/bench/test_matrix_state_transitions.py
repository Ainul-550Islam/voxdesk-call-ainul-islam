import pytest
from bench.matrix_store import MatrixStateError, MatrixStore
from tests.bench.matrix_fixtures import plan_for


GOOD = {'workflow_passed': True, 'judge_passed': False, 'tool_passed': True}


def test_terminal_state_and_stale_claims_do_not_free_or_repeat_units(tmp_path):
    store = MatrixStore(tmp_path / 'run.sqlite')
    store.initialize(plan_for(budget=2))
    a = store.claim_next()
    b = store.claim_next()
    with pytest.raises(MatrixStateError):
        store.finish(a['case_id'], 'wrong-token', GOOD)
    store.finish(a['case_id'], a['claim_token'], GOOD)
    store.mark_unknown(b['case_id'], b['claim_token'])
    with pytest.raises(MatrixStateError):
        store.finish(a['case_id'], a['claim_token'], GOOD)
    with pytest.raises(MatrixStateError):
        store.finish(b['case_id'], b['claim_token'], GOOD)
    assert store.claim_next() is None
    report = store.summary()
    assert report['counts'] == {'pending': 0, 'running': 0, 'finished': 1, 'unknown': 1}
    assert report['synthetic_units_consumed'] == 2


def test_result_shape_is_strict(tmp_path):
    store = MatrixStore(tmp_path / 'run.sqlite')
    store.initialize(plan_for())
    claim = store.claim_next()
    for bad in ({**GOOD, 'extra': 'secret'}, {**GOOD, 'tool_passed': 1}, {'workflow_passed': True}):
        with pytest.raises(MatrixStateError):
            store.finish(claim['case_id'], claim['claim_token'], bad)
    assert store.summary()['counts']['running'] == 1
