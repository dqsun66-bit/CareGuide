"""Current-turn corrections cannot authorize or restore an older task."""
import asyncio
import json

import pytest
from fastapi import HTTPException

from careguide import agentarts_turn as turn


@pytest.fixture(autouse=True)
def signing_key(monkeypatch):
    monkeypatch.setenv('CAREGUIDE_AGENTARTS_KEY', 'context-boundary-test-key')


def request(query, kind='clarify', *, state='', **decision):
    return turn.TurnRequest(query=query, user_id='boundary-user', conversation_id='boundary-chat',
                            state=state, decision=json.dumps({'kind': kind, **decision}))


def saved_request(query, kind='clarify', **decision):
    req = request(query, kind, **decision)
    req.state = turn.encode_state(req, {
        'phase': 'parking', 'hospital': {'hospital_id': 'HF', 'name': '安徽省立医院', 'address': '庐江路17号'},
        'parking_session': 'saved-private-route', 'selected_name': '旧停车场',
        'displayed_count': 1, 'parking_ids': ['P1'], 'candidate_version': 1,
        'choices': [{'name': '旧停车场'}],
        'pending_destination': 'registration', 'destination_scope': 'hospital',
        'judge_session': 'saved-demo', 'pending_id': 'ACTION-1',
    })
    return req


async def forbidden(*args, **kwargs):
    pytest.fail('A correction must not execute a tool or historical task')


@pytest.mark.parametrize('query,kind', [
    ('不要查挂号了', 'registration'), ('不用再查挂号了', 'registration'),
    ('不要给我这家医院的挂号入口', 'registration'), ('取消本次停车查询', 'parking'),
])
def test_cancel_read_request_overrides_classifier_and_clears_pending_question(query, kind):
    req = saved_request(query, kind)
    result = asyncio.run(turn.run(req, forbidden, forbidden))
    state = turn.decode_state(req.model_copy(update={'state': result['state']}))
    assert '已停止' in result['answer']
    assert 'pending_destination' not in state
    assert state['parking_session'] == 'saved-private-route'
    assert state['judge_session'] == 'saved-demo' and state['pending_id'] == 'ACTION-1'
    assert state['phase'] == 'request_cancelled'
    assert json.loads(result['context'])['recent'][-1]['user'] == query


@pytest.mark.parametrize('kind', ['parking', 'registration', 'select'])
def test_change_hospital_invalidates_old_reference_and_number_selection(kind):
    req = saved_request('不是这家，换另一个', kind, hospital_query='安徽省立医院', index=1)
    result = asyncio.run(turn.run(req, forbidden, forbidden))
    current = turn.decode_state(req.model_copy(update={'state': result['state']}))
    assert '医院全名' in result['answer']
    assert current['phase'] == 'destination_pending'
    assert all(key not in current for key in ('hospital', 'choices', 'selected_name', 'parking_ids', 'pending_destination'))
    assert current['parking_session'] == 'saved-private-route'
    assert current['pending_id'] == 'ACTION-1'
    context = json.loads(result['context'])
    assert 'parking_campus' not in context and 'choices' not in context
    assert 'saved-private-route' not in result['context']
    # An old model decision cannot resolve "this hospital" or an old ordinal.
    reference = asyncio.run(turn.run(request('这家医院附近怎么停车', 'parking', state=result['state']), forbidden, forbidden))
    assert '准确医院名称' in reference['answer']
    select = asyncio.run(turn.run(request('选第一个', 'select', state=result['state']), forbidden, forbidden))
    assert '先查询' in select['answer']


def test_changed_hospital_old_route_requires_explicit_resume(monkeypatch):
    req = saved_request('不是这家，换另一个', 'parking')
    result = asyncio.run(turn.run(req, forbidden, forbidden))
    calls = []
    def resume(token):
        calls.append(token)
        return {'hospital': {'name': '安徽省立医院', 'address': '庐江路17号'},
                'candidate_version': 1, 'candidates': []}
    monkeypatch.setattr(turn.agentarts_parking, 'resume', resume)
    restored = asyncio.run(turn.run(request('恢复上次的停车路线', state=result['state']), forbidden, forbidden))
    assert calls == ['saved-private-route'] and '已恢复' in restored['answer']


@pytest.mark.parametrize('limit', [1, 2])
def test_changed_hospital_resume_rebinds_only_redisplayed_choices_and_selected_summary(monkeypatch, limit):
    hospital = {'name': '安徽省立医院', 'address': '庐江路17号'}
    candidates = [{'parking_id': f'P{i}', 'name': f'停车场{i}',
                   'driving_url': 'https://example.com/car'} for i in range(1, 4)]
    plan = {'parking_id': 'P1', 'parking_name': '停车场1',
            'driving_url': 'https://example.com/car', 'walking_url': 'https://example.com/walk'}
    data = {'hospital': hospital, 'candidate_version': 7, 'candidates': candidates,
            'selected_parking_id': 'P1', 'last_plan': plan}
    req = saved_request('不是这家，换另一个', 'parking')
    payload = turn.decode_state(req)
    payload.update(parking_session='p' * 43, displayed_count=2, parking_ids=['P1', 'P2'])
    req.state = turn.encode_state(req, payload)
    changed = asyncio.run(turn.run(req, forbidden, forbidden))
    assert 'choices' not in json.loads(changed['context'])
    monkeypatch.setattr(turn.agentarts_parking, 'resume', lambda token: data)
    resume_query = '恢复上次的停车路线，给我前' + {1: '一', 2: '两'}[limit] + '个停车场'
    resumed = asyncio.run(turn.run(request(resume_query, 'resume', state=changed['state'], limit=limit),
                                  forbidden, forbidden))
    state = turn.decode_state(req.model_copy(update={'state': resumed['state']}))
    assert state['displayed_count'] == limit
    assert state['candidate_version'] == 7
    assert state['parking_ids'] == [f'P{i}' for i in range(1, limit + 1)]
    assert state['selected_index'] == 1 and state['selected_name'] == '停车场1'
    for i in range(1, limit + 1):
        assert f'{i}. **停车场{i}**' in resumed['answer']
    assert f'{limit + 1}. **停车场{limit + 1}**' not in resumed['answer']
    planned = []
    async def select(selection, backend):
        planned.append(selection.parking_id)
        return {**plan, 'parking_id': selection.parking_id, 'parking_name': '停车场2'}
    monkeypatch.setattr(turn.agentarts_parking, 'plan', select)
    selection = request('选第二个', 'select', state=resumed['state'])
    if limit == 1:
        with pytest.raises(HTTPException) as exc:
            asyncio.run(turn.run(selection, forbidden, forbidden))
        assert exc.value.status_code == 409 and planned == []
    else:
        chosen = asyncio.run(turn.run(selection, forbidden, forbidden))
        assert planned == ['P2'] and '已选定 **停车场2**' in chosen['answer']


def test_ambiguous_change_does_not_silently_discard_confirmed_hospital():
    req = saved_request('换一个', 'select')
    result = asyncio.run(turn.run(req, forbidden, forbidden))
    state = turn.decode_state(req.model_copy(update={'state': result['state']}))
    assert state['hospital']['hospital_id'] == 'HF'
    assert state['phase'] == 'parking'
    assert '明确' in result['answer']


@pytest.mark.parametrize('query,prior,expected', [
    ('不是我坐轮椅', False, False), ('不是不用轮椅', True, True),
    ('并非我需要轮椅', False, False), ('不是不需要轮椅', True, True),
    ('我需要轮椅', False, True), ('我不用轮椅了', True, False),
    ('不是不用轮椅，我需要轮椅', False, True),
    ('我需要轮椅，这次不用轮椅了', True, False),
    ('我不用轮椅了，我需要轮椅', False, True),
    ('如果我坐轮椅呢', False, False),
])
def test_wheelchair_correction_respects_negation_and_latest_explicit_clause(query, prior, expected):
    req = request(query, 'clarify')
    req.state = turn.encode_state(req, {'wheelchair_requested': prior})
    result = asyncio.run(turn.run(req, forbidden, forbidden))
    assert json.loads(result['context'])['wheelchair_requested'] is expected


@pytest.mark.parametrize('query', [
    '不要重新查询停车', '如果重新查询停车呢', '不要重新开始独立合成演示',
    '重新开始独立合成演示之前先看看',
])
def test_expired_state_cannot_be_reset_by_negated_or_qualified_restart(query, monkeypatch):
    req = request(query, 'parking')
    req.state = turn.encode_state(req, {'parking_session': 'old-route'}, expires=100)
    monkeypatch.setattr(turn.time, 'time', lambda: 200)
    with pytest.raises(HTTPException) as exc:
        turn.decode_state(req)
    assert exc.value.status_code == 409


@pytest.mark.parametrize('changed', [{'user_id': 'other-user'}, {'conversation_id': 'other-chat'}])
def test_explicit_expired_restart_stays_bound_to_original_user_and_chat(changed, monkeypatch):
    req = request('重新查询安徽省立医院周边停车', 'parking')
    req.state = turn.encode_state(req, {'parking_session': 'old-route'}, expires=100)
    monkeypatch.setattr(turn.time, 'time', lambda: 200)
    assert turn.decode_state(req) == {}
    with pytest.raises(HTTPException):
        turn.decode_state(req.model_copy(update=changed))
    with pytest.raises(HTTPException):
        turn.decode_state(req.model_copy(update={'state': req.state + 'forged'}))


def test_read_failure_retry_runs_only_current_explicit_read_and_retains_pending_write(monkeypatch):
    req = saved_request('合肥市测试医院周边停车', 'parking', hospital_query='合肥市测试医院', city='合肥')
    calls = []
    async def backend(method, path, **kwargs):
        calls.append((method, path))
        if len(calls) == 1:
            raise HTTPException(504, {'code': 'upstream_timeout'})
        return {'simulation': False, 'hospitals': []}
    monkeypatch.setattr(turn, 'judge_operation', forbidden)
    failed = asyncio.run(turn.run(req, backend, forbidden))
    assert '超时' in failed['answer']
    assert turn._load_state(req)[1] == turn._load_state(req.model_copy(update={'state': failed['state']}))[1]
    retried = asyncio.run(turn.run(req.model_copy(update={'state': failed['state']}), backend, forbidden))
    state = turn.decode_state(req.model_copy(update={'state': retried['state']}))
    assert calls == [('GET', '/map/hospitals/search')] * 2
    assert state['pending_id'] == 'ACTION-1'
    assert [row['task'] for row in state['dialogue']['recent']] == ['read_failed', 'parking']


def test_failed_parking_payload_is_presented_without_replacing_current_route():
    req = saved_request('安徽省立医院周边停车', 'parking', hospital_query='安徽省立医院', city='合肥')
    calls = []
    async def backend(method, path, **kwargs):
        calls.append((method, path))
        if path == '/map/hospitals/search':
            return {'simulation': False, 'hospitals': [{
                'hospital_id': 'HF', 'name': '安徽省立医院', 'address': '庐江路17号',
                'location': {'longitude': 117.2, 'latitude': 31.8},
                'observed_at': '2026-12-03T00:00:00Z'}]}
        assert path == '/map/hospitals/HF/parking'
        return {'simulation': True, 'candidates': []}
    result = asyncio.run(turn.run(req, backend, forbidden))
    state = turn.decode_state(req.model_copy(update={'state': result['state']}))
    assert '资料不完整' in result['answer']
    assert state['parking_session'] == 'saved-private-route'
    assert state['pending_id'] == 'ACTION-1'
    assert json.loads(result['context'])['recent'][-1]['task'] == 'read_failed'
    assert calls == [('GET', '/map/hospitals/search'), ('GET', '/map/hospitals/HF/parking')]


@pytest.mark.parametrize('query', ['取消挂号', '取消预约'])
def test_booking_cancellation_still_requires_demo_proposal_and_confirmation(query, monkeypatch):
    req = saved_request(query, 'judge', operation='cancel', item_id='APPOINTMENT-1')
    payload = turn.decode_state(req)
    payload['judge_session'] = 'j' * 43
    payload['demo_context'] = {'appointments': [{'id': 'APPOINTMENT-1'}]}
    payload.pop('pending_id')
    req.state = turn.encode_state(req, payload)
    calls = []
    async def proposal(operation):
        calls.append(operation)
        return {'data': {'id': 'ACTION-NEW', 'status': 'pending_confirmation',
                         'arguments': {'appointment_id': 'APPOINTMENT-1'}}}
    monkeypatch.setattr(turn, 'judge_operation', proposal)
    result = asyncio.run(turn.run(req, forbidden, forbidden))
    assert len(calls) == 1 and calls[0].operation == 'cancel'
    state = turn.decode_state(req.model_copy(update={'state': result['state']}))
    assert state['pending_id'] == 'ACTION-NEW'
    assert '尚未执行' in result['answer']


@pytest.mark.parametrize('query', ['不取消挂号', '不要取消挂号', '不是不取消挂号'])
def test_negated_booking_cancellation_never_runs_write_or_cancels_read_request(query, monkeypatch):
    req = saved_request(query, 'judge', operation='cancel')
    monkeypatch.setattr(turn, 'judge_operation', forbidden)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(turn.run(req, forbidden, forbidden))
    assert exc.value.status_code == 409
