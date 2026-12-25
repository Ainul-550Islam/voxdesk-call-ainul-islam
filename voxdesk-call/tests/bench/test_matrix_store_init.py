import sqlite3
import pytest
from bench.matrix_store import MatrixStateError, MatrixStore
from tests.bench.matrix_fixtures import plan_for


def test_initialization_is_idempotent_and_plan_mismatch_fails(tmp_path):
    store = MatrixStore(tmp_path / 'run.sqlite')
    plan = plan_for()
    store.initialize(plan)
    store.initialize(plan)
    with pytest.raises(MatrixStateError, match='different'):
        store.initialize(plan_for(budget=3))
    assert store.summary()['counts']['pending'] == 2


def test_mutated_plan_and_corrupted_case_rejected(tmp_path):
    path = tmp_path / 'run.sqlite'
    plan = plan_for()
    store = MatrixStore(path)
    store.initialize(plan)
    with sqlite3.connect(path) as conn:
        conn.execute('DELETE FROM matrix_cases WHERE case_id = (SELECT case_id FROM matrix_cases LIMIT 1)')
    with pytest.raises(MatrixStateError, match='cases'):
        store.initialize(plan)
    plan = plan_for()
    plan.payload['budget_units'] = 999
    with pytest.raises(MatrixStateError, match='mutated'):
        MatrixStore(tmp_path / 'other.sqlite').initialize(plan)


def test_unrelated_database_and_symlink_are_not_opened(tmp_path):
    path = tmp_path / 'other.sqlite'
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE important_data (value TEXT)')
        conn.execute("INSERT INTO important_data VALUES ('keep')")
    with pytest.raises(MatrixStateError, match='dedicated'):
        MatrixStore(path).initialize(plan_for())
    with sqlite3.connect(path) as conn:
        assert conn.execute('SELECT value FROM important_data').fetchone()[0] == 'keep'
    alias = tmp_path / 'alias.sqlite'
    try:
        alias.symlink_to(path)
    except OSError:
        pytest.skip('symlinks need admin or Developer Mode')
    with pytest.raises(MatrixStateError, match='symlink'):
        MatrixStore(alias)
