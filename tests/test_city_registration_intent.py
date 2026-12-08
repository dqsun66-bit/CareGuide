"""A stated city must not be lost in a mixed symptom/registration utterance."""
import asyncio
import json

import pytest

from careguide import agentarts_turn as turn


QUERY = '我现在人在合肥，有点发热 37°左右 想去医院挂号'
HOSPITAL = {'hospital_id': 'test-hefei', 'name': '安徽医科大学第一附属医院绩溪路院区',
            'address': '绩溪路218号', 'city_name': '合肥市',
            'location': {'longitude': 117.269, 'latitude': 31.846},
            'observed_at': '2026-12-07T00:00:00Z'}


@pytest.fixture(autouse=True)
def signing(monkeypatch):
    monkeypatch.setenv('CAREGUIDE_AGENTARTS_KEY', 'city-registration-test-only')


def request(query, state='', kind='hospital'):
    return turn.TurnRequest(query=query, state=state, user_id='test-user',
                            conversation_id='city-registration',
                            decision=json.dumps({'kind': kind}))


async def backend(method, path, **kwargs):
    assert (method, path) == ('GET', '/map/hospitals/search')
    assert kwargs['params'] == {'q': '合肥医院', 'city': '合肥'}
    return {'simulation': False, 'hospitals': [HOSPITAL]}


@pytest.mark.parametrize('kind', ['hospital', 'registration', 'clarify', 'knowledge'])
def test_screenshot_city_and_registration_are_used_even_with_wrong_single_label(kind):
    result = asyncio.run(turn.run(request(QUERY, kind=kind), backend, None))
    assert HOSPITAL['name'] in result['answer'] and '挂号' in result['answer']
    assert '请写明城市' not in result['answer'] and '告诉我所在城市' not in result['answer']
    state = turn.decode_state(request('后续', result['state']))
    assert state['phase'] == 'hospital_list'
    assert state['visit_read_scope']['city'] == '合肥'
    assert state['dialogue']['recent'][-1]['user'] == QUERY


def test_impatient_short_reply_reuses_current_options_instead_of_reasking_city():
    first = asyncio.run(turn.run(request(QUERY), backend, None))
    async def forbidden(*args, **kwargs):
        pytest.fail('Current choices can be shown without another map request')
    second = asyncio.run(turn.run(request('我让你给我', first['state'], 'clarify'), forbidden, None))
    assert '合肥' in second['answer'] and HOSPITAL['name'] in second['answer']
    assert '请告诉我要去的医院或所在城市' not in second['answer']


def test_hospital_choice_continues_the_known_registration_request():
    first = asyncio.run(turn.run(request(QUERY), backend, None))
    async def guide(target, query):
        assert target['name'] == HOSPITAL['name']
        return {'status': 'found', 'target': target, 'evidence': [{
            'content': '从本院官方微信公众号进入预约挂号。',
            'source_url': 'https://www.ayfy.com/fuwu/mzyy.htm'}]}
    async def must_not_reinterpret_choice(*args):
        pytest.fail('A numbered choice must execute selection before generic intent understanding')
    selected = asyncio.run(turn.run(request('第一个', first['state'], 'select'), None, None,
                                    hospital_guide=guide, visit_resolver=must_not_reinterpret_choice))
    assert 'https://www.ayfy.com/fuwu/mzyy.htm' in selected['answer']
    assert '需要我把两项一起查好吗' not in selected['answer']


@pytest.mark.parametrize('query', ['我在合肥，不想去医院挂号', '假如我在合肥想去医院挂号',
    '我在合肥，帮我确认支付挂号费', '我在合肥，取消我的预约'])
def test_new_read_path_does_not_authorize_negation_hypothetical_or_transactions(query):
    async def forbidden(*args, **kwargs):
        pytest.fail('No routine map lookup is authorized here')
    result = asyncio.run(turn.run(request(query, kind='clarify'), forbidden, None))
    assert HOSPITAL['name'] not in result['answer']


def test_cancelling_a_read_scope_prevents_a_short_reply_from_reviving_it():
    first = asyncio.run(turn.run(request(QUERY), backend, None))
    cancelled = asyncio.run(turn.run(request('不用查挂号了', first['state'], 'clarify'), None, None))
    state = turn.decode_state(request('继续查', cancelled['state']))
    assert not state.get('visit_read_scope')


def test_a_literal_destination_takes_priority_over_the_users_current_city():
    query = '我现在人在合肥，想去北京医院挂号'
    req = request(query).model_copy(update={'decision': json.dumps(
        {'kind': 'hospital', 'hospital_query': '北京医院', 'city': '北京'})})
    async def check(method, path, **kwargs):
        assert kwargs['params']['q'] == '北京医院'
        return {'simulation': False, 'hospitals': []}
    asyncio.run(turn.run(req, check, None))


def test_restoring_an_old_request_keeps_a_named_destination_in_another_city():
    req = request('我让你给我', kind='clarify')
    old = {'dialogue': {'recent': [{
        'user': '我现在人在合肥，想去北京医院挂号',
        'assistant': '请写明城市或医院全名', 'task': 'hospital'}], 'older': []}}
    async def destination(method, path, **kwargs):
        assert kwargs['params'] == {'q': '北京医院', 'city': ''}
        return {'simulation': False, 'hospitals': []}
    result = asyncio.run(turn.run(req.model_copy(update={'state': turn.encode_state(req, old)}),
                                  destination, None))
    state = turn.decode_state(request('后续', result['state']))
    assert state['visit_read_scope']['hospital_name'] == '北京医院'


def test_model_understands_an_alternative_city_phrase_with_grounded_scope():
    async def model(query, context):
        assert '合肥这边' in query
        return {'action': 'find_hospitals', 'source': 'current', 'city': '合肥',
                'hospital_name': '', 'tasks': ['registration']}
    result = asyncio.run(turn.run(request('合肥这边，给我找个医院挂号', kind='clarify'), backend, None,
                                  visit_resolver=model))
    assert HOSPITAL['name'] in result['answer']


def test_model_cannot_invent_a_city_or_use_an_assistant_quote():
    async def model(*args):
        return {'action': 'find_hospitals', 'source': 'current', 'city': '合肥',
                'hospital_name': '', 'tasks': ['registration']}
    async def forbidden(*args, **kwargs):
        pytest.fail('Ungrounded model city must not execute')
    result = asyncio.run(turn.run(request('我想去医院挂号', kind='clarify'), forbidden, None,
                                  visit_resolver=model))
    assert HOSPITAL['name'] not in result['answer']


def test_latest_unresolved_request_can_be_recovered_after_an_old_generic_reply():
    req = request('我让你给我', kind='clarify')
    old = {'dialogue': {'recent': [
        {'user': QUERY, 'assistant': '请写明城市或医院全名', 'task': 'hospital'},
        {'user': '我让你给我', 'assistant': '请告诉我所在城市', 'task': 'clarify'}], 'older': []}}
    async def model(query, context):
        assert context['unresolved_user_request'] == QUERY
        return {'action': 'find_hospitals', 'source': 'recent', 'city': '合肥',
                'hospital_name': '', 'tasks': ['registration']}
    for resolver in (None, model):
        result = asyncio.run(turn.run(req.model_copy(update={'state': turn.encode_state(req, old)}),
                                      backend, None, visit_resolver=resolver))
        assert HOSPITAL['name'] in result['answer']


def test_city_with_district_is_not_misread_as_an_unknown_city():
    result = asyncio.run(turn.run(request('我在合肥市蜀山区，想挂号'), backend, None))
    assert HOSPITAL['name'] in result['answer']


@pytest.mark.parametrize('location', ['安徽合肥', '安徽省合肥市', '安徽省合肥市蜀山区'])
def test_province_and_district_are_not_used_as_the_city(location):
    result = asyncio.run(turn.run(request(f'我在{location}，想挂号'), backend, None))
    assert HOSPITAL['name'] in result['answer']


@pytest.mark.parametrize('correction, expected', [
    ('不要挂号，只查停车', ['parking']), ('停车不用了，只要挂号', ['registration']),
    ('不用查挂号了', ['parking'])])
def test_pending_task_correction_updates_both_scope_and_selection_continuation(correction, expected, monkeypatch):
    first = asyncio.run(turn.run(request('我在合肥，想去医院挂号和停车都要'), backend, None))
    async def forbidden(*args, **kwargs):
        pytest.fail('Changing pending tasks must keep existing hospital options')
    result = asyncio.run(turn.run(request(correction, first['state'], 'clarify'), forbidden, None))
    state = turn.decode_state(request('后续', result['state']))
    assert state['visit_read_scope']['tasks'] == expected
    assert state['care_visit_pending']['tasks'] == expected
    assert state['phase'] == 'hospital_list' and state['campuses'][0]['name'] == HOSPITAL['name']
    calls = []
    async def guide(target, query):
        calls.append('registration')
        return {'status': 'found', 'target': target, 'evidence': [{
            'content': '本院官方挂号资料', 'source_url': 'https://www.ayfy.com/fuwu/mzyy.htm'}]}
    async def parking(working, target, decision, unused):
        calls.append('parking')
        working.update(phase='parking', hospital=target)
        return '本轮已查询停车'
    monkeypatch.setattr(turn, '_find_parking', parking)
    asyncio.run(turn.run(request('第一个', result['state'], 'select'), None, None, hospital_guide=guide))
    assert calls == expected


def test_wheelchair_constraint_is_collected_before_hospital_lookup_returns():
    result = asyncio.run(turn.run(request('我在合肥，家人需要坐轮椅，想去医院挂号'), backend, None))
    assert turn.decode_state(request('后续', result['state']))['wheelchair_requested'] is True


@pytest.mark.parametrize('query', ['我在合肥，不挂号，只找医院位置', '我在合肥，不预约挂号，只查医院'])
def test_declining_registration_keeps_the_location_query_without_auto_registration(query):
    result = asyncio.run(turn.run(request(query), backend, None))
    state = turn.decode_state(request('后续', result['state']))
    assert state['visit_read_scope']['tasks'] == [] and '想了解挂号方式' not in result['answer']


@pytest.mark.parametrize('ending', ['都不用', '都不需要'])
def test_joint_decline_keeps_only_the_hospital_location_query(ending):
    result = asyncio.run(turn.run(request(f'我在合肥，挂号和停车{ending}，只查医院位置'), backend, None))
    state = turn.decode_state(request('后续', result['state']))
    assert state['visit_read_scope']['tasks'] == []


def test_two_requested_read_tasks_remain_pending_until_hospital_choice():
    result = asyncio.run(turn.run(request('我在合肥，想去医院挂号和停车都要'), backend, None))
    state = turn.decode_state(request('后续', result['state']))
    assert state['visit_read_scope']['tasks'] == ['registration', 'parking']


def test_semantic_followup_can_show_current_choices_without_new_city_question():
    first = asyncio.run(turn.run(request(QUERY), backend, None))
    async def model(*args):
        return {'action': 'find_hospitals', 'source': 'pending', 'city': '合肥',
                'hospital_name': '', 'tasks': ['registration']}
    async def forbidden(*args, **kwargs):
        pytest.fail('Current verified options should be reused')
    result = asyncio.run(turn.run(request('别重复问了，直接给我可选医院', first['state'], 'clarify'),
                                  forbidden, None, visit_resolver=model))
    assert HOSPITAL['name'] in result['answer']


def test_selecting_hospital_executes_both_requested_read_tasks(monkeypatch):
    first = asyncio.run(turn.run(request('我在合肥，家人需要坐轮椅，想去医院挂号和停车都要'), backend, None))
    calls = []
    async def guide(target, query):
        calls.append('registration')
        return {'status': 'found', 'target': target, 'evidence': [{
            'content': '使用医院官方挂号平台。', 'source_url': 'https://www.ayfy.com/fuwu/mzyy.htm'}]}
    async def parking(state, target, decision, backend):
        assert state['wheelchair_requested'] is True and target['name'] == HOSPITAL['name']
        calls.append('parking')
        state.update(phase='parking', hospital=target)
        return '已查询这家医院停车场'
    monkeypatch.setattr(turn, '_find_parking', parking)
    async def selected_map(method, path, **kwargs):
        assert path == '/map/hospitals/search' and kwargs['params']['q'] == HOSPITAL['name']
        return {'simulation': False, 'hospitals': [HOSPITAL]}
    result = asyncio.run(turn.run(request('第一个', first['state'], 'select'), selected_map, None,
                                  hospital_guide=guide))
    assert calls == ['registration', 'parking']
    assert '出行与停车' in result['answer'] and '挂号' in result['answer']
    state = turn.decode_state(request('后续', result['state']))
    assert state['wheelchair_requested'] is True and not state.get('visit_read_scope')


def test_service_failure_does_not_leave_an_old_city_choice_available():
    from fastapi import HTTPException
    req = request(QUERY)
    old = {'phase': 'hospital_list', 'campuses': [{**HOSPITAL, 'city_name': '上海市'}]}
    async def unavailable(*args, **kwargs):
        raise HTTPException(502, {'code': 'upstream_unavailable'})
    result = asyncio.run(turn.run(req.model_copy(update={'state': turn.encode_state(req, old)}),
                                  unavailable, None))
    state = turn.decode_state(request('后续', result['state']))
    assert not state.get('campuses') and state['phase'] == 'destination_pending'
    assert state['visit_read_scope']['city'] == '合肥'


def test_model_exception_leaves_existing_safe_clarification_available():
    async def broken(*args):
        raise RuntimeError('synthetic model outage')
    result = asyncio.run(turn.run(request('我想去医院挂号', kind='clarify'), None, None,
                                  visit_resolver=broken))
    assert '医院' in result['answer']


@pytest.mark.parametrize('query, expected', [
    ('我在合肥，不知道怎么挂号，想找医院', ['registration']),
    ('我在合肥，不清楚停车和挂号怎么办', ['registration', 'parking'])])
def test_not_knowing_how_is_a_request_for_help_not_a_declined_task(query, expected):
    result = asyncio.run(turn.run(request(query), backend, None))
    state = turn.decode_state(request('后续', result['state']))
    assert state['visit_read_scope']['tasks'] == expected
