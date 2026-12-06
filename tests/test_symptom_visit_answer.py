"""Acceptance for helping first while a user is preparing to visit hospital."""
import asyncio
import json

import pytest
from fastapi import HTTPException

from careguide import agentarts_turn as turn


HOSPITAL = {'hospital_id': 'verified-map-poi', 'name': '安徽医科大学第一附属医院绩溪路院区',
            'address': '绩溪路218号', 'city_name': '合肥市',
            'location': {'longitude': 117.269, 'latitude': 31.846},
            'observed_at': '2026-12-06T00:00:00Z'}
USER_QUERY = '我现在头疼人在合肥 发烧37° 男生 给我一下解决方案 和准备去合肥医院就医'


@pytest.fixture(autouse=True)
def signing(monkeypatch):
    monkeypatch.setenv('CAREGUIDE_AGENTARTS_KEY', 'symptom-visit-test-only')


def request(query, state='', kind='knowledge'):
    return turn.TurnRequest(query=query, state=state, user_id='synthetic-user',
                            conversation_id='symptom-visit', decision=json.dumps({'kind': kind}))


async def hospitals(method, path, **kwargs):
    assert (method, path) == ('GET', '/map/hospitals/search')
    assert kwargs['params']['q'] == '合肥医院'
    return {'simulation': False, 'hospitals': [HOSPITAL]}


@pytest.mark.parametrize('kind', ['knowledge', 'hospital', 'clarify', 'parking'])
def test_compound_request_gets_help_and_hospital_options_without_interrogation(kind):
    result = asyncio.run(turn.run(request(USER_QUERY, kind=kind), hospitals, None))
    answer = result['answer']
    assert '饮水' in answer and HOSPITAL['name'] in answer
    assert '37' in answer and '发烧37' not in answer
    assert '0到10' not in answer and answer.count('？') <= 1
    assert '合成' not in answer and '告诉我所在城市' not in answer
    state = turn.decode_state(request('后续', result['state']))
    assert state['phase'] == 'hospital_list' and state['headache_event']
    assert state['dialogue']['recent'][-1]['user'] == USER_QUERY
    assert len(state['dialogue']['recent']) == 1


def test_simple_headache_also_gets_sourced_help_without_a_questionnaire():
    result = asyncio.run(turn.run(request('我现在头有点痛'), None, None))
    assert '饮水' in result['answer'] and '急诊' in result['answer']
    assert result['answer'].count('？') <= 1 and '0到10' not in result['answer']


def test_emergency_still_preempts_routine_hospital_search():
    async def forbidden(*args, **kwargs):
        pytest.fail('Emergency must preempt routine planning')
    result = asyncio.run(turn.run(request('我突然剧烈头痛，肢体无力，准备去合肥医院'), forbidden, None))
    assert '急诊' in result['answer'] and '饮水' not in result['answer']


@pytest.mark.parametrize('query', ['我头痛，不准备去合肥医院，先给我处理建议',
    '我头痛，不需要去合肥医院，先给我处理建议', '我头痛，不想查询合肥医院，先给我处理建议',
    '我头痛，还没准备去合肥医院', '我头痛，不要带我去合肥医院',
    '我头痛，准备去合肥医院，算了不去了', '我头痛，准备去合肥医院，不要查了',
    '我头痛，准备去合肥医院，还是不去合肥医院了'])
def test_negated_hospital_trip_does_not_start_a_search(query):
    async def forbidden(*args, **kwargs):
        pytest.fail('A negated hospital trip is not a search request')
    result = asyncio.run(turn.run(request(query), forbidden, None))
    assert '饮水' in result['answer'] and '找到以下医院' not in result['answer']


def test_map_outage_does_not_erase_care_advice():
    async def unavailable(*args, **kwargs):
        raise HTTPException(502, {'code': 'upstream_unavailable'})
    result = asyncio.run(turn.run(request(USER_QUERY), unavailable, None))
    assert '饮水' in result['answer'] and '暂时' in result['answer']
    assert '未找到匹配医院' not in result['answer']


def test_selecting_a_hospital_continues_already_requested_visit_help():
    first = asyncio.run(turn.run(request(USER_QUERY), hospitals, None))
    async def guide(target, query):
        assert target['name'] == HOSPITAL['name']
        return {'status': 'found', 'target': target, 'evidence': [{
            'content': '通过医院官方平台预约挂号。',
            'source_url': 'https://www.ayfy.com/fuwu/mzyy.htm'}]}
    selected = asyncio.run(turn.run(request('第一个', first['state'], 'select'), None, None,
                                    hospital_guide=guide))
    assert 'https://www.ayfy.com/fuwu/mzyy.htm' in selected['answer']
    assert '需要我把两项一起查好吗' not in selected['answer']
    state = turn.decode_state(request('后续', selected['state']))
    assert state['dialogue']['recent'][-1]['user'] == '第一个'


def test_combining_a_turn_does_not_drop_or_double_compress_recent_history():
    req = request(USER_QUERY)
    state = {'dialogue': {'recent': [
        {'user': str(i), 'assistant': '已回复', 'task': 'greeting'} for i in range(3)], 'older': []}}
    result = asyncio.run(turn.run(req.model_copy(update={'state': turn.encode_state(req, state)}),
                                  hospitals, None))
    history = turn.decode_state(request('后续', result['state']))['dialogue']
    assert [row['user'] for row in history['recent'][:2]] == ['1', '2']
    assert len(history['older']) == 1 and history['older'][0]['user_excerpt'] == '0'


def test_selection_keeps_symptom_facts_for_new_danger_followup():
    first = asyncio.run(turn.run(request('我刚刚突然头痛，准备去合肥医院'), hospitals, None))
    selected = asyncio.run(turn.run(request('第一个', first['state'], 'select'), None, None))
    async def forbidden(*args, **kwargs):
        pytest.fail('Remember sudden onset when severity arrives after a hospital choice')
    result = asyncio.run(turn.run(request('现在非常剧烈，9分', selected['state']), forbidden, None))
    assert '急诊' in result['answer'] and '饮水' not in result['answer']


def test_a_new_hospital_search_cannot_reuse_old_visit_continuation():
    first = asyncio.run(turn.run(request(USER_QUERY), hospitals, None))
    next_result = asyncio.run(turn.run(request('查询合肥医院', first['state'], 'hospital'), hospitals, None))
    state = turn.decode_state(request('后续', next_result['state']))
    assert not state.get('care_visit_pending')


def test_clinical_acknowledgement_does_not_swallow_the_hospital_read_offer(monkeypatch):
    first = asyncio.run(turn.run(request(USER_QUERY), hospitals, None))
    selected = asyncio.run(turn.run(request('第一个', first['state'], 'select'), None, None))
    async def resolver(*args):
        return {'action': 'read', 'tasks': ['registration', 'parking'], 'question': ''}
    async def combined(*args, **kwargs):
        return {'answer': '两项资料已查', 'state': selected['state'], 'context': '{}'}
    monkeypatch.setattr(turn, '_combined_visit', combined)
    result = asyncio.run(turn.run(request('是的', selected['state'], 'clarify'), None, None,
                                  semantic_resolver=resolver))
    assert result['answer'] == '两项资料已查'


def test_new_destination_failure_invalidates_old_hospital_number_choices():
    req = request(USER_QUERY)
    old = {**HOSPITAL, 'name': '上海甲医院', 'city_name': '上海市'}
    state = {'phase': 'hospital_list', 'campuses': [old]}
    async def unavailable(*args, **kwargs):
        raise HTTPException(502, {'code': 'upstream_unavailable'})
    result = asyncio.run(turn.run(req.model_copy(update={'state': turn.encode_state(req, state)}),
                                  unavailable, None))
    state = turn.decode_state(request('后续', result['state']))
    assert not state.get('campuses') and state.get('phase') != 'hospital_list'


def test_clinical_facts_remain_after_hospital_selection():
    first = asyncio.run(turn.run(request(USER_QUERY), hospitals, None))
    selected = asyncio.run(turn.run(request('第一个', first['state'], 'select'), None, None))
    state = turn.decode_state(request('后续', selected['state']))
    assert state.get('headache_event')


@pytest.mark.parametrize('query', ['我在合肥头痛，帮我找医院',
    '我头痛，人在合肥，推荐两家医院准备就医', '我头痛，在合肥，准备去医院'])
def test_alternative_visit_wording_uses_the_stated_city(query):
    result = asyncio.run(turn.run(request(query), hospitals, None))
    assert '饮水' in result['answer'] and HOSPITAL['name'] in result['answer']


def test_selecting_hospital_with_guide_outage_keeps_the_confirmed_destination():
    first = asyncio.run(turn.run(request(USER_QUERY), hospitals, None))
    async def unavailable(*args):
        raise HTTPException(502, {'code': 'upstream_unavailable'})
    result = asyncio.run(turn.run(request('第一个', first['state'], 'select'), None, None,
                                  hospital_guide=unavailable))
    state = turn.decode_state(request('后续', result['state']))
    assert state['hospital']['name'] == HOSPITAL['name']
    assert state['phase'] == 'hospital_selected' and '暂时' in result['answer']


def test_short_care_reply_does_not_reask_an_already_shown_safety_question():
    first = asyncio.run(turn.run(request('我现在头有点痛'), None, None))
    second = asyncio.run(turn.run(request('那我该怎么办', first['state']), None, None))
    assert '饮水' in second['answer'] and '我先只确认一件事' not in second['answer']


def test_brief_care_has_no_danger_question_that_an_ambiguous_yes_could_confirm():
    result = asyncio.run(turn.run(request('我现在头有点痛'), None, None))
    assert '？' not in result['answer'] and '急诊' in result['answer']


def test_a_destination_correction_can_reject_old_city_and_request_new_one():
    result = asyncio.run(turn.run(request('我现在头痛，不去上海医院，改去合肥医院就医'), hospitals, None))
    assert HOSPITAL['name'] in result['answer']
