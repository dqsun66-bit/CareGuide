import asyncio
import json

import pytest

from careguide import agentarts_turn as turn


@pytest.fixture(autouse=True)
def signing(monkeypatch):
    monkeypatch.setenv('CAREGUIDE_AGENTARTS_KEY', 'read-understanding-test-key')


def request(query, state=''):
    return turn.TurnRequest(query=query, user_id='test-user', conversation_id='read-plan',
                            state=state, decision=json.dumps({'kind': 'clarify'}))


def selected(query):
    req = request(query)
    state = {'phase': 'hospital_selected', 'hospital': {'hospital_id': 'selected-hospital',
             'name': '安徽医科大学第一附属医院绩溪路院区', 'address': '绩溪路218号',
             'city_name': '合肥市', 'location': {'longitude': 117.269, 'latitude': 31.846},
             'observed_at': '2026-12-06T00:00:00Z'},
             'pending_read_options': ['registration', 'parking']}
    state['dialogue'] = {'recent': [{'user': '第二个', 'assistant': '需要我查询挂号方式和周边停车吗？',
                                    'task': 'select'}], 'older': []}
    return req.model_copy(update={'state': turn.encode_state(req, state)})


@pytest.mark.parametrize('query', ['都要', '都需要', '两个都查一下', '是的', '一起给我吧'])
def test_model_can_resolve_contextual_joint_read_request(query, monkeypatch):
    seen = []
    async def model(q, context):
        assert q == query
        assert '绩溪路218号' in context and 'registration' in context
        return {'action': 'read', 'tasks': ['registration', 'parking'], 'question': ''}
    async def combined(req, normalized, *args, **kwargs):
        seen.append(normalized)
        assert req.query == query  # Keep the original utterance in history.
        return {'answer': '挂号方式和周边停车', 'state': req.state, 'context': '{}'}
    monkeypatch.setattr(turn, '_combined_visit', combined)
    result = asyncio.run(turn.run(selected(query), None, None, semantic_resolver=model))
    assert len(seen) == 1 and '挂号' in seen[0] and '停车' in seen[0]
    assert result['answer'] == '挂号方式和周边停车'


@pytest.mark.parametrize('query', ['都不要', '不用了', '如果都要呢', '确认支付', '都帮我预约提交'])
def test_contextual_request_never_authorizes_transactions_or_negation(query, monkeypatch):
    async def model(*args):
        return {'action': 'read', 'tasks': ['registration', 'parking'], 'question': ''}
    async def forbidden(*args, **kwargs):
        pytest.fail('Must not execute a read bundle for a negated or transactional request')
    monkeypatch.setattr(turn, '_combined_visit', forbidden)
    result = asyncio.run(turn.run(selected(query), None, None, semantic_resolver=model))
    assert result['answer'] != '挂号方式和周边停车'


def test_model_failure_produces_contextual_question_instead_of_demo_menu():
    async def unavailable(*args):
        return None
    answer = asyncio.run(turn.run(selected('都要'), None, None,
                                   semantic_resolver=unavailable))['answer']
    assert '绩溪路院区' in answer and '挂号' in answer and '停车' in answer
    assert '合成' not in answer


def test_no_confirmed_hospital_never_uses_model_to_invent_destination():
    async def forbidden(*args):
        pytest.fail('No confirmed destination should be sent as an executable read scope')
    result = asyncio.run(turn.run(request('都要'), None, None, semantic_resolver=forbidden))
    assert '医院' in result['answer']


@pytest.mark.parametrize('reason', ['', 'hospital_not_covered'])
def test_real_bundle_continues_parking_when_selected_hospital_guide_is_not_covered(reason, monkeypatch):
    calls = []
    async def model(*args):
        return {'action': 'read', 'tasks': ['registration', 'parking'], 'question': ''}
    async def guide(target, query):
        return {'status': 'not_covered', 'reason': reason, 'evidence': [], 'message': '当前挂号资料未覆盖'}
    async def find_parking(state, target, decision, backend):
        calls.append(target)
        state['phase'] = 'parking'
        return '已查询绩溪路院区周边停车场'
    monkeypatch.setattr(turn, '_find_parking', find_parking)
    result = asyncio.run(turn.run(selected('都要'), None, None, hospital_guide=guide,
                                  semantic_resolver=model))
    assert len(calls) == 1 and calls[0]['address'] == '绩溪路218号'
    assert '挂号指引' in result['answer'] and '周边停车场' in result['answer']
    continued = turn.decode_state(request('后续', result['state']))
    assert continued['dialogue']['recent'][-1]['user'] == '都要'
    assert continued['hospital']['hospital_id'] == 'selected-hospital'


def test_new_care_read_offer_can_be_accepted_after_prior_parking_task(monkeypatch):
    req = selected('都要')
    state = turn.decode_state(req)
    state['phase'] = 'parking'
    req = req.model_copy(update={'state': turn.encode_state(req, state)})
    async def model(*args):
        return {'action': 'read', 'tasks': ['registration', 'parking'], 'question': ''}
    async def combined(*args, **kwargs):
        return {'answer': '已查询两项', 'state': req.state, 'context': '{}'}
    monkeypatch.setattr(turn, '_combined_visit', combined)
    result = asyncio.run(turn.run(req, None, None, semantic_resolver=model))
    assert result['answer'] == '已查询两项'


def test_care_offer_and_bundle_use_current_registration_not_old_parking():
    req = request('我今天头痛3分，没有发热或外伤')
    state = {'phase': 'registration',
             'hospital': {'hospital_id': 'old-route', 'name': '甲医院', 'address': '旧路1号'},
             'registration_hospital': {'name': '乙医院', 'address': '新路2号', 'city_name': '合肥市'}}
    req = req.model_copy(update={'state': turn.encode_state(req, state)})
    care = asyncio.run(turn.run(req, None, None))
    assert '乙医院' in care['answer'] and '甲医院' not in care['answer']
    targets = []
    async def model(q, context):
        assert json.loads(context)['current_read_hospital']['name'] == '乙医院'
        return {'action': 'read', 'tasks': ['registration', 'parking'], 'question': ''}
    async def guide(target, query):
        targets.append(target['name'])
        return {'status': 'not_covered', 'evidence': [], 'message': '该院资料未覆盖'}
    async def backend(method, path, **kwargs):
        assert path == '/map/hospitals/search'
        targets.append(kwargs['params']['q'])
        return {'simulation': False, 'hospitals': []}
    result = asyncio.run(turn.run(request('都要', care['state']), backend, None,
                                  hospital_guide=guide, semantic_resolver=model))
    assert targets == ['乙医院', '乙医院']
    assert '甲医院' not in result['answer']
