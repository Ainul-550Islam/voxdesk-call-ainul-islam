import asyncio
import pytest
from bench.simulators.caller import CallerConfig, CallerSimulator


def test_concurrent_turn_is_rejected_and_failed_response_consumes_attempt():
    async def run():
        entered, release = asyncio.Event(), asyncio.Event()
        async def fake(_):
            entered.set()
            await release.wait()
            return {'utterance': 'ok', 'goal_reached': False}
        caller = CallerSimulator(CallerConfig('p', 'g', seed=1, max_turns=1), fake)
        first = asyncio.create_task(caller.next_turn('hello'))
        await entered.wait()
        with pytest.raises(RuntimeError, match='concurrent'):
            await caller.next_turn('second')
        release.set()
        assert (await first)['utterance'] == 'ok'
        with pytest.raises(RuntimeError, match='limit'):
            await caller.next_turn('third')

        async def bad(_):
            return {'utterance': 'not a valid response'}
        caller = CallerSimulator(CallerConfig('p', 'g', seed=1, max_turns=1), bad)
        with pytest.raises(ValueError):
            await caller.next_turn('hello')
        with pytest.raises(RuntimeError):
            await caller.next_turn('retry')
    asyncio.run(run())
