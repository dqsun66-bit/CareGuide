"""Regression for the public workflow's empty headache response."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from careguide import agentarts_turn as turn
from careguide.api import search
from careguide.tool_manager import MCPToolManager, Tool


@pytest.fixture(autouse=True)
def signing_key(monkeypatch):
    monkeypatch.setenv('CAREGUIDE_AGENTARTS_KEY', 'test-symptom-recovery-key')
    # This suite exercises the scoped retrieval fallback. The new action-plan
    # path has separate real-catalog and workflow integration coverage.
    monkeypatch.setattr('careguide.actionable_care.headache_answer', lambda *args, **kwargs: None)


def request(query, *, state='', kind='knowledge'):
    return turn.TurnRequest(query=query, user_id='test-user', conversation_id='symptom-test',
                            state=state, decision=json.dumps({'kind': kind}))


@pytest.mark.parametrize('query', ['我现在头有点痛', '我现在头有点疼', '我头痛'])
@pytest.mark.parametrize('kind', ['knowledge', 'clarify', 'parking'])
def test_current_headache_asks_missing_facts_without_search_or_navigation(query, kind):
    async def forbidden(*args, **kwargs):
        pytest.fail('Incomplete symptom facts must precede retrieval or navigation')
    answer = asyncio.run(turn.run(request(query, kind=kind), forbidden, None))['answer']
    assert '什么时候' in answer and '0到10分' in answer
    assert '暂不可用' not in answer


def test_workflow_headache_red_flags_preempt_even_parking_classification():
    async def forbidden(*args, **kwargs):
        pytest.fail('Danger signs must preempt retrieval and parking')
    answer = asyncio.run(turn.run(request('我突然剧烈头痛，右侧肢体无力，附近哪里停车',
                                          kind='parking'), forbidden, None))['answer']
    assert '急诊' in answer and '不能代替' in answer


def test_headache_followup_uses_signed_history_and_only_care_guidance():
    first = asyncio.run(turn.run(request('我现在头有点痛'), None, None))
    calls = []
    async def backend(method, path, **kwargs):
        calls.append((method, path, kwargs))
        return {'status': 'found', 'evidence': [{'content': '记录头痛开始时间及变化。',
                'citation': {'url': 'https://www.nhs.uk/symptoms/headaches/'}}]}
    result = asyncio.run(turn.run(request('今天逐渐开始，3分，没有发热、呕吐、肢体无力，也没有外伤',
                                           state=first['state'], kind='clarify'), backend, None))
    assert len(calls) == 1
    assert calls[0][:2] == ('POST', '/tools/query')
    payload = calls[0][2]['json']
    assert payload['agent'] == 'triage' and payload['tool'] == 'search_care_guidance'
    assert '头痛' in payload['arguments']['query']
    assert '记录头痛' in result['answer'] and '病因' not in result['answer']


def test_educational_headache_query_stays_in_retrieval():
    async def backend(method, path, **kwargs):
        assert path == '/search'
        return {'success': True, 'results': [{'content': '头痛日记记录模板。'}]}
    answer = asyncio.run(turn.run(request('头痛日记怎么记录'), backend, None))['answer']
    assert '记录模板' in answer


def test_headache_pending_does_not_swallow_new_hospital_query():
    first = asyncio.run(turn.run(request('我现在头有点痛'), None, None))
    async def backend(method, path, **kwargs):
        assert path == '/map/hospitals/search'
        return {'simulation': False, 'hospitals': []}
    result = asyncio.run(turn.run(request('查询合肥医院', state=first['state'], kind='hospital'), backend, None))
    assert '匹配医院' in result['answer'] and '0到10分' not in result['answer']


def test_old_denial_never_masks_new_positive_danger_sign():
    async def backend(*args, **kwargs):
        return {'status': 'not_covered', 'evidence': []}
    first = asyncio.run(turn.run(request('我今天头痛3分，没有肢体无力、没有外伤'), backend, None))
    async def forbidden(*args, **kwargs):
        pytest.fail('New positive danger sign must override an old denial')
    answer = asyncio.run(turn.run(request('现在头痛，出现肢体无力', state=first['state']),
                                  forbidden, None))['answer']
    assert '急诊' in answer


@pytest.mark.parametrize('query', ['突然剧烈，快帮我找医院', '肢体无力，应该去哪个医院', '意识不清'])
def test_dangerous_headache_followup_preempts_request_to_find_hospital(query):
    first = asyncio.run(turn.run(request('我现在头有点痛'), None, None))
    async def forbidden(*args, **kwargs):
        pytest.fail('Dangerous followup must preempt ordinary hospital search')
    answer = asyncio.run(turn.run(request(query, state=first['state'], kind='hospital'),
                                  forbidden, None))['answer']
    assert '急诊' in answer


def test_new_self_symptom_does_not_inherit_relative_danger_signs():
    first = asyncio.run(turn.run(request('我家人昨天突然剧烈头痛'), None, None))
    async def backend(*args, **kwargs):
        return {'status': 'not_covered', 'evidence': []}
    result = asyncio.run(turn.run(request('我现在头痛，今天开始3分，没有发热或外伤',
                                          state=first['state']), backend, None))
    assert '急诊' not in result['answer'] and '是否伴随' not in result['answer']


def test_benign_followup_is_understood_without_repeating_symptom_name():
    first = asyncio.run(turn.run(request('我现在头有点痛'), None, None))
    async def backend(method, path, **kwargs):
        assert path == '/tools/query'
        return {'status': 'not_covered', 'evidence': []}
    answer = asyncio.run(turn.run(request('从上午开始，轻微，无其他症状', state=first['state']),
                                  backend, None))['answer']
    assert '未检索到' in answer and '什么时候' not in answer


def test_sudden_onset_is_retained_when_followup_repeats_headache():
    first = asyncio.run(turn.run(request('我刚刚突然头痛'), None, None))
    async def forbidden(*args, **kwargs):
        pytest.fail('Sudden plus severe across adjacent symptom turns must preempt retrieval')
    answer = asyncio.run(turn.run(request('我头痛非常剧烈，9分', state=first['state']),
                                  forbidden, None))['answer']
    assert '急诊' in answer


def test_repeated_symptom_name_keeps_already_provided_onset():
    first = asyncio.run(turn.run(request('我今天开始头痛'), None, None))
    async def backend(method, path, **kwargs):
        assert path == '/tools/query'
        return {'status': 'not_covered', 'evidence': []}
    answer = asyncio.run(turn.run(request('我头痛3分，没有其他症状', state=first['state']),
                                  backend, None))['answer']
    assert '未检索到' in answer and '什么时候' not in answer


def test_pending_headache_does_not_turn_hypothetical_education_into_current_injury():
    first = asyncio.run(turn.run(request('我现在头有点痛'), None, None))
    async def backend(method, path, **kwargs):
        assert path == '/search'
        return {'success': False, 'status': 'not_covered', 'results': []}
    answer = asyncio.run(turn.run(request('如果头部外伤怎么办，我想看科普资料', state=first['state']),
                                  backend, None))['answer']
    assert '急诊' not in answer


@pytest.mark.parametrize('first, second', [
    ('我刚刚突然头痛', '今天已经痛到9分，很剧烈，没有其他症状'),
    ('我头痛，今天开始，有高热', '现在颈部僵硬，3分'),
    ('我今天头痛3分，没有肢体无力、没有外伤', '出现肢体无力'),
])
def test_same_event_keeps_independent_positive_safety_facts(first, second):
    async def backend(*args, **kwargs):
        return {'status': 'not_covered', 'evidence': []}
    start = asyncio.run(turn.run(request(first), backend, None))
    async def forbidden(*args, **kwargs):
        pytest.fail('Same-event danger facts must be retained and preempt search')
    answer = asyncio.run(turn.run(request(second, state=start['state']), forbidden, None))['answer']
    assert '急诊' in answer


def test_current_specific_denial_replaces_only_that_positive_fact():
    start = asyncio.run(turn.run(request('我头痛，今天开始，有高热'), None, None))
    async def backend(method, path, **kwargs):
        assert path == '/tools/query'
        return {'status': 'not_covered', 'evidence': []}
    result = asyncio.run(turn.run(request('没有高热了，颈部僵硬，3分', state=start['state']), backend, None))
    assert '急诊' not in result['answer']


@pytest.mark.parametrize('query', ['面歪', '口角歪斜', '言语不清', '撞到头'])
def test_followup_recognizes_all_existing_danger_terms(query):
    start = asyncio.run(turn.run(request('我现在头有点痛'), None, None))
    async def forbidden(*args, **kwargs):
        pytest.fail('Existing danger terms must not fall into broad search')
    answer = asyncio.run(turn.run(request(query, state=start['state']), forbidden, None))['answer']
    assert '急诊' in answer


def test_denial_does_not_extend_across_comma_to_new_positive_fact():
    start = asyncio.run(turn.run(request('我头痛，今天开始，有高热'), None, None))
    async def forbidden(*args, **kwargs):
        pytest.fail('No injury must not negate a separately stated stiff neck')
    answer = asyncio.run(turn.run(request('没有外伤，颈部僵硬，3分', state=start['state']),
                                  forbidden, None))['answer']
    assert '急诊' in answer


@pytest.mark.parametrize('fails, expected', [(False, 'not_covered'), (True, 'source_unavailable')])
def test_search_api_distinguishes_empty_recall_from_tool_failure(fails, expected):
    manager = MCPToolManager(api_key='test-only', client=SimpleNamespace())
    async def handler(params, context):
        if fails:
            raise RuntimeError('synthetic failure')
        return []
    manager.register(Tool('knowledge_search', 'test', handler,
                          {'type': 'object', 'properties': {'query': {'type': 'string'}}}, cache_ttl=0))
    runtime = (SimpleNamespace(knowledge_backend=SimpleNamespace(name='embedded'),
                               tool_manager=manager),)
    result = asyncio.run(search('no-match', runtime=runtime))
    assert result['status'] == expected
    answer = turn._knowledge_answer(result)
    assert ('未检索到' in answer) == (not fails)
    assert ('暂不可用' in answer) == fails
