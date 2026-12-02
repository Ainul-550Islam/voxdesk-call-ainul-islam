from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from bench.matrix_store import MatrixStore
from tests.bench.matrix_fixtures import plan_for, scenarios


def test_concurrent_claims_do_not_exceed_synthetic_budget(tmp_path):
    store = MatrixStore(tmp_path / 'local.sqlite')
    store.initialize(plan_for(scenarios(20), budget=5))
    barrier = Barrier(20)
    def claim():
        barrier.wait(timeout=10)
        return MatrixStore(tmp_path / 'local.sqlite').claim_next()
    with ThreadPoolExecutor(max_workers=20) as executor:
        results = list(executor.map(lambda _: claim(), range(20)))
    claims = [item for item in results if item is not None]
    assert len(claims) == 5
    assert len({x['case_id'] for x in claims}) == 5
    summary = store.summary()
    assert summary['counts']['running'] == 5
    assert summary['counts']['pending'] == 15
    assert summary['synthetic_units_consumed'] == 5
    assert summary['synthetic_units_remaining'] == 0
