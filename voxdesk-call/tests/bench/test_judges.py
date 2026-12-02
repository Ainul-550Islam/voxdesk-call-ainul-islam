import asyncio
import pytest
from bench.scoring.judges import Judge, Rubric, evaluate_pair


RUBRIC = Rubric('grounding', 'v1', 'Use evidence.', ('Do not invent facts.',))
TURNS = [{'role': 'user', 'content': 'Hi'}, {'role': 'assistant', 'content': 'Hello'}]


def test_two_fake_models_receive_independent_bounded_requests():
    calls = []
    async def a(request):
        calls.append((request['model_id'], request['temperature'], request['transcript'][0]['content']))
        request['transcript'][0]['content'] = 'changed'
        return {'label': 'pass', 'evidence_turns': [1], 'rationale': 'A short answer.'}
    async def b(request):
        calls.append((request['model_id'], request['temperature'], request['transcript'][0]['content']))
        return {'label': 'fail', 'evidence_turns': [0], 'rationale': 'No evidence of the claim.'}
    result = asyncio.run(evaluate_pair(RUBRIC, TURNS, (Judge('fake-a', a), Judge('fake-b', b))))
    assert calls == [('fake-a', 0, 'Hi'), ('fake-b', 0, 'Hi')]
    assert result['judges'][0]['label'] == 'pass' and result['judges'][1]['label'] == 'fail'
    assert not result['independence_verified'] and not result['provider_execution_verified']
    assert TURNS[0]['content'] == 'Hi'


def test_duplicate_judges_and_invalid_citations_are_rejected():
    async def a(_):
        return {'label': 'pass', 'evidence_turns': [99], 'rationale': 'bad reference'}
    async def b(_):
        return {'label': 'pass', 'evidence_turns': [0], 'rationale': 'ok'}
    for pair in ((Judge('same', a), Judge('same', b)), (Judge('a', a), Judge('b', a)),
                 (Judge('a', a), Judge('b', b))):
        with pytest.raises(ValueError):
            asyncio.run(evaluate_pair(RUBRIC, TURNS, pair))


def test_extra_model_fields_and_missing_evidence_are_rejected():
    async def good(_):
        return {'label': 'pass', 'evidence_turns': [0], 'rationale': 'ok'}
    for value in ({'label': 'pass', 'evidence_turns': [], 'rationale': 'ok'},
                  {'label': 'pass', 'evidence_turns': [True], 'rationale': 'ok'},
                  {'label': 'pass', 'evidence_turns': [0], 'rationale': 'ok', 'sql': 'select'}):
        async def bad(_, value=value):
            return value
        with pytest.raises(ValueError):
            asyncio.run(evaluate_pair(RUBRIC, TURNS, (Judge('good', good), Judge('bad', bad))))
