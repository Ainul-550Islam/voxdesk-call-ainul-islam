import asyncio
import pytest
from bench import run_bench as runner


def test_live_is_disabled_even_with_keys_and_does_not_execute(monkeypatch, capsys):
    monkeypatch.setenv('OPENAI_API_KEY', 'synthetic_test_key')
    async def should_not_run(**kwargs):
        raise AssertionError('benchmark must not run')
    monkeypatch.setattr(runner, 'execute_benchmark', should_not_run)
    for flag in ('--live', '--live-llm'):
        assert runner.main([flag]) == 2
    output = capsys.readouterr()
    assert 'synthetic_test_key' not in output.out + output.err


def test_direct_live_execution_rejected_before_loading_scenarios(tmp_path):
    with pytest.raises(RuntimeError, match='disabled'):
        asyncio.run(runner.execute_benchmark(scenarios_dir=tmp_path, seed=1, live_llm=True,
                    llm_provider='fake', llm_model='fake', max_turns=2, noisy_error_rate=0,
                    external_agent_url=None))


def test_single_scenario_live_execution_is_also_rejected():
    with pytest.raises(RuntimeError, match='disabled'):
        asyncio.run(runner.run_single_scenario({}, seed=1, live_llm=True,
                    llm_provider='fake', llm_model='fake', max_turns=2, noisy_error_rate=0))


def test_external_endpoint_does_not_establish_live_or_independent_provenance(tmp_path, monkeypatch):
    (tmp_path / 'one.yaml').write_text('scenarios:\n  - id: one\n    vertical: demo\n', encoding="utf-8")
    async def fake_result(scenario, **kwargs):
        return {'scenario_id': scenario['id'], 'vertical': scenario['vertical'],
                'workflow_passed': True, 'judge_passed': True, 'tool_eval': {'passed': True}}
    monkeypatch.setattr(runner, 'run_single_scenario', fake_result)
    report = asyncio.run(runner.execute_benchmark(scenarios_dir=tmp_path, seed=1, live_llm=False,
             llm_provider='pretend', llm_model='pretend', max_turns=2, noisy_error_rate=0,
             external_agent_url='https://example.invalid/path?secret=not-for-output'))
    assert report['provider_fakes'] and report['self_reported']
    assert not report['independent_evaluation']
    assert report['agent_execution'] == 'external_http_unverified'
    assert 'not-for-output' not in str(report)
    assert report['model_versions']['caller_simulator'] == 'deterministic-seeded-fallback'
