import asyncio
import pytest
from bench.simulators.caller import CallerConfig, CallerSimulator


def test_seeded_flags_language_requests_and_turn_limit():
    async def run():
        requests = []
        async def fake(request):
            requests.append(request)
            return {'utterance': 'next', 'goal_reached': False}
        config = CallerConfig('customer', 'make enquiry', seed=42, max_turns=3,
                              interruption_probability=0.5, switch_language='es', switch_at_turn=1)
        simulator = CallerSimulator(config, fake)
        turns = [await simulator.next_turn('hello') for _ in range(3)]
        with pytest.raises(RuntimeError):
            await simulator.next_turn('over limit')
        return turns, requests
    first, calls = asyncio.run(run())
    second, _ = asyncio.run(run())
    assert [x['interrupted'] for x in first] == [x['interrupted'] for x in second]
    assert [x['language_requested'] for x in first] == ['en', 'es', 'es']
    assert len(calls[2]['history']) == 5
    assert all(not x['provider_execution_verified'] for x in first)


def test_timeout_or_bad_response_consumes_attempt_and_goal_stops():
    async def run():
        async def fail(_):
            raise TimeoutError('unknown external outcome')
        caller = CallerSimulator(CallerConfig('p', 'g', seed=1, max_turns=1), fail)
        with pytest.raises(TimeoutError):
            await caller.next_turn('hello')
        with pytest.raises(RuntimeError):
            await caller.next_turn('retry')
        async def finish(_):
            return {'utterance': 'done', 'goal_reached': True}
        caller = CallerSimulator(CallerConfig('p', 'g', seed=1), finish)
        assert (await caller.next_turn('hello'))['goal_reached']
        with pytest.raises(RuntimeError):
            await caller.next_turn('again')
    asyncio.run(run())


def test_rejects_invalid_config():
    for kwargs in ({'max_turns': True}, {'interruption_probability': float('nan')},
                   {'switch_language': 'es'}, {'language': 'bad language'}, {'seed': True}):
        base = {'persona': 'p', 'goal': 'g', 'seed': 1}
        with pytest.raises(ValueError):
            CallerConfig(**(base | kwargs))
