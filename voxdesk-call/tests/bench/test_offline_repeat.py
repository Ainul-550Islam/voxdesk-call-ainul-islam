import asyncio
from pathlib import Path
import yaml
from bench.run_bench import execute_benchmark


def test_seeded_fake_scenario_repeats_without_any_model_provider(tmp_path):
    root = Path(__file__).resolve().parents[2]
    doc = yaml.safe_load((root / 'bench/scenarios/ecommerce_support.yaml').read_text(encoding="utf-8"))
    (tmp_path / 'one.yaml').write_text(yaml.safe_dump({'scenarios': doc['scenarios'][:1]}), encoding="utf-8")
    async def run():
        return await execute_benchmark(scenarios_dir=tmp_path, seed=42, live_llm=False,
            llm_provider='ignored', llm_model='ignored', max_turns=4,
            noisy_error_rate=0.08, external_agent_url=None)
    first = asyncio.run(run())
    second = asyncio.run(run())
    assert first['scenarios'] == second['scenarios']
    assert first['provider_fakes'] and first['self_reported']
    assert first['agent_execution'] == 'deterministic_reference'
    assert first['model_versions']['judge'] == 'deterministic-heuristic-fallback'
