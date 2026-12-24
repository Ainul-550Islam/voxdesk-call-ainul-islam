import copy
import pytest
from bench.matrix_store import MatrixStore
from bench.report import render_offline_summary
from tests.bench.matrix_fixtures import plan_for


def test_render_reports_offline_status_without_scenario_details(tmp_path):
    store = MatrixStore(tmp_path / "state.sqlite")
    store.initialize(plan_for())
    report = store.summary() | {"complete": False, "budget_kind": "simulated_units_not_currency"}
    text = render_offline_summary(report)
    assert "not a live-provider" in text and "not money or a provider spend cap" in text
    assert "pending: 2" in text and "case_0" not in text


def test_report_rejects_live_claims_inconsistent_counts_and_false_completion(tmp_path):
    store = MatrixStore(tmp_path / "state.sqlite")
    store.initialize(plan_for())
    base = store.summary() | {"complete": False, "budget_kind": "simulated_units_not_currency"}
    cases = []
    value = copy.deepcopy(base)
    value["provider_fakes"] = False
    cases.append(value)
    value = copy.deepcopy(base)
    value["counts"]["finished"] = 99
    cases.append(value)
    value = copy.deepcopy(base)
    value["complete"] = True
    cases.append(value)
    value = copy.deepcopy(base)
    value["synthetic_units_remaining"] = 0
    cases.append(value)
    value = copy.deepcopy(base)
    value["cases"][1]["case_id"] = value["cases"][0]["case_id"]
    cases.append(value)
    for value in cases:
        with pytest.raises(ValueError):
            render_offline_summary(value)
