import asyncio
import json
import re
from pathlib import Path

import pytest
from fastapi import HTTPException

from careguide import agentarts_turn as turn


@pytest.fixture(autouse=True)
def signing_key(monkeypatch):
    monkeypatch.setenv('CAREGUIDE_AGENTARTS_KEY', 'test-secret-for-bound-task-state')


def request(query, kind, *, state='', conversation='conversation-A', **decision):
    return turn.TurnRequest(query=query, user_id='test-user', conversation_id=conversation,
                            state=state, decision=json.dumps({'kind': kind, **decision}))


def test_knowledge_turn_shows_excerpts_and_sources_without_raw_backend_fields():
    async def backend(method, path, **kwargs):
        assert (method, path) == ('POST', '/search')
        return {'success': True, 'results': [
            {'title': '就诊准备', 'content': '请按院方通知准备就诊材料。',
             'source': {'url': 'https://hospital.example/guide'}, 'score': 0.98,
             'record_id': 'internal-record'},
            {'title': '开放资料', 'content': '研究资料摘录。',
             'citation': {'url': 'https://dataset.example/info',
                          'review_status': 'open_dataset_unreviewed'}}]}
    result = asyncio.run(turn.run(request('查询就诊准备资料', 'knowledge'), backend, None))
    answer = result['answer']
    assert '请按院方通知准备就诊材料。' in answer
    assert '[查看来源](https://hospital.example/guide)' in answer
    assert '未经临床审核' in answer
    assert 'internal-record' not in answer and 'score' not in answer


@pytest.mark.parametrize('data, message', [
    ({'success': True, 'results': []}, '未检索到'),
    ({'success': False, 'status': 'not_covered', 'results': []}, '未检索到'),
    ({'success': False, 'status': 'source_unavailable', 'results': []}, '暂不可用'),
    ([], '暂不可用'),
])
def test_knowledge_empty_and_failed_results_do_not_claim_found(data, message):
    async def backend(*args, **kwargs):
        return data
    answer = asyncio.run(turn.run(request('查询资料', 'knowledge'), backend, None))['answer']
    assert message in answer
    assert '检索到的公开资料' not in answer


@pytest.mark.parametrize('url', ['javascript:alert(1)', 'https://bad.example/\nspoof',
                                 'https://user:secret@host.example/info', 'https://[broken'])
def test_knowledge_source_links_reject_unsafe_or_malformed_addresses(url):
    answer = turn._knowledge_answer({'success': True, 'results': [
        {'content': '普通资料', 'url': url}]})
    assert '[查看来源]' not in answer
    assert '未提供可用来源链接' in answer


def test_context_signature_is_bound_and_expires(monkeypatch):
    now = [1000]
    monkeypatch.setattr(turn.time, 'time', lambda: now[0])
    req = request('你好', 'greeting')
    encoded = turn.encode_state(req, {'parking_session': 'private'})
    assert turn.decode_state(req.model_copy(update={'state': encoded}))['parking_session'] == 'private'
    for wrong in [encoded + 'tampered', encoded[:-4]]:
        with pytest.raises(HTTPException):
            turn.decode_state(req.model_copy(update={'state': wrong}))
    with pytest.raises(HTTPException):
        turn.decode_state(req.model_copy(update={'state': encoded, 'conversation_id': 'conversation-B'}))
    now[0] = 5000
    with pytest.raises(HTTPException):
        turn.decode_state(req.model_copy(update={'state': encoded}))


def test_parking_turn_does_not_execute_old_registration_and_selection_uses_saved_ids(monkeypatch):
    from careguide import agentarts_parking
    calls = []
    saved = {'parking_session': 'p' * 43, 'candidate_version': 7,
             'hospital': {'name': '医院A', 'address': '测试路1号'},
             'candidates': [{'parking_id': 'P2', 'name': '停车A', 'distance_to_hospital_m': 52,
                             'driving_url': 'https://uri.amap.com/navigation?mode=car'},
                            {'parking_id': 'P3', 'name': '停车B', 'distance_to_hospital_m': 82,
                             'driving_url': 'https://uri.amap.com/navigation?mode=car'}]}
    hospital = {'hospital_id': 'H1', 'name': '医院A', 'address': '测试路1号',
                'location': {'longitude': 120, 'latitude': 32}, 'observed_at': '2026-11-28T10:00:00Z'}

    async def backend(method, path, **kwargs):
        calls.append(path)
        if path == '/map/hospitals/search':
            return {'simulation': False, 'hospitals': [hospital]}
        if path.endswith('/parking'):
            return {'simulation': False, 'hospital': hospital, 'candidates': []}
        raise AssertionError(path)

    async def registration(query):
        raise AssertionError('Old registration must not run')

    async def plan(req, _backend):
        assert req.parking_id == 'P3' and req.candidate_version == 7
        return {'status': 'completed', 'parking_name': '停车B', 'driving_url': 'https://example.com/car',
                'walking_url': 'https://example.com/walk', 'walking_route': {'distance_m': 402,
                'duration_seconds': 322}, 'notice': '未核验无障碍状态'}

    monkeypatch.setattr(agentarts_parking, 'save_candidates', lambda *args, **kwargs: saved)
    monkeypatch.setattr(agentarts_parking, 'resume', lambda token: saved)
    monkeypatch.setattr(agentarts_parking, 'plan', plan)
    first = asyncio.run(turn.run(request('医院A测试路1号周边停车场，列两个', 'parking',
                                       hospital_query='医院A测试路1号', limit=2), backend, registration))
    assert '停车A' in first['answer'] and '挂号' not in first['answer']
    assert 'p' * 43 not in first['answer'] + first['context']
    second = asyncio.run(turn.run(request('选第二个', 'select', state=first['state'], index=2),
                                  backend, registration))
    assert '402' in second['answer'] and '驾车去停车场' in second['answer']
    assert '停车后步行到院区' in second['answer']
    assert calls == ['/map/hospitals/search', '/map/hospitals/H1/parking']


def test_forged_model_confirmation_is_blocked_by_current_user_message():
    req = request('看看预约记录', 'judge', operation='confirm')
    req.state = turn.encode_state(req, {'judge_session': 'opaque-demo', 'pending_id': 'ACTION-1'})
    async def unused(*args, **kwargs):
        raise AssertionError('No tool may run before explicit confirmation')
    with pytest.raises(HTTPException) as error:
        asyncio.run(turn.run(req, unused, unused))
    assert error.value.status_code == 409


@pytest.mark.parametrize('query', ['不确认', '不要确认', '取消确认', '确认之前先看看'])
def test_negated_or_qualified_confirmation_never_executes(query):
    req = request(query, 'judge', operation='confirm')
    req.state = turn.encode_state(req, {'judge_session': 'opaque-demo', 'pending_id': 'ACTION-1'})
    async def unused(*args, **kwargs):
        raise AssertionError('Negated/qualified confirmation cannot execute')
    with pytest.raises(HTTPException):
        asyncio.run(turn.run(req, unused, unused))


def test_model_cannot_replace_hospital_with_one_absent_from_current_query():
    async def unused(*args, **kwargs):
        raise AssertionError('Invented hospital must not reach map provider')
    with pytest.raises(HTTPException):
        asyncio.run(turn.run(request('医院A附近停车', 'parking', hospital_query='医院B'), unused, unused))


@pytest.mark.parametrize('operation', ['approve', 'decline', 'publish', 'handle', 'resolve',
                                     'book', 'reschedule', 'cancel', 'reject'])
def test_each_mutation_requires_its_own_current_turn_intent(monkeypatch, operation):
    req = request('你好', 'judge', operation=operation, item_id='ITEM-1')
    req.state = turn.encode_state(req, {'judge_session': 'j' * 43, 'pending_id': 'ACTION-1'})
    async def unused(*args, **kwargs):
        raise AssertionError('Unrelated current turn must not execute a synthetic mutation')
    monkeypatch.setattr(turn, 'judge_operation', unused)
    with pytest.raises(HTTPException) as error:
        asyncio.run(turn.run(req, unused, unused))
    assert error.value.status_code == 409


def test_old_displayed_choice_cannot_select_a_refreshed_candidate(monkeypatch):
    req = request('选第一个', 'select', index=1)
    req.state = turn.encode_state(req, {'parking_session': 'p' * 43, 'phase': 'parking',
        'displayed_count': 1, 'candidate_version': 1, 'parking_ids': ['OLD-ID']})
    monkeypatch.setattr(turn.agentarts_parking, 'resume', lambda token: {
        'candidate_version': 2, 'candidates': [{'parking_id': 'NEW-ID'}]})
    async def unused(*args, **kwargs):
        raise AssertionError('Old choice must be rejected before route calculation')
    monkeypatch.setattr(turn.agentarts_parking, 'plan', unused)
    with pytest.raises(HTTPException) as error:
        asyncio.run(turn.run(req, unused, unused))
    assert error.value.status_code == 409


@pytest.mark.parametrize('data', [{'simulation': False}, {'simulation': False, 'hospitals': [{}]}])
def test_invalid_map_envelope_is_controlled(data):
    async def backend(*args, **kwargs):
        return data
    with pytest.raises(HTTPException) as error:
        asyncio.run(turn.run(request('医院A停车', 'parking', hospital_query='医院A'), backend, backend))
    assert error.value.status_code == 502


def test_state_output_limit_and_summary_bound():
    req = request('你好', 'greeting')
    with pytest.raises(HTTPException):
        turn.encode_state(req, {'large': 'x' * 50000})
    compact = turn._summary({'records': ['x' * 50000], 'id': 'ITEM-1', 'description': 'x' * 50000})
    assert compact['id'] == 'ITEM-1' and len(json.dumps(compact)) < 1000


@pytest.mark.parametrize('query', ['不要审核通过', '不审核通过', '无需审核通过', '如何审核通过', '审核通过之前先看看'])
def test_qualified_demo_writes_are_blocked(query):
    with pytest.raises(HTTPException):
        turn._authorize_demo(query, 'approve', turn.Decision(kind='judge'), {})


def test_demo_target_must_be_previously_displayed():
    with pytest.raises(HTTPException):
        turn._authorize_demo('审核通过', 'approve', turn.Decision(kind='judge', item_id='guessed'),
                             {'demo_context': [{'id': 'REAL-ID'}]})


def test_expired_authentic_state_allows_explicit_restart_but_not_forged_state(monkeypatch):
    monkeypatch.setattr(turn.time, 'time', lambda: 1000)
    req = request('你好', 'greeting')
    encoded = turn.encode_state(req, {'judge_session': 'j' * 43})
    monkeypatch.setattr(turn.time, 'time', lambda: 5000)
    restart = request('重新开始独立合成演示', 'judge_start', state=encoded)
    assert turn.decode_state(restart) == {}
    with pytest.raises(HTTPException):
        turn.decode_state(restart.model_copy(update={'state': encoded + 'forged'}))
    with pytest.raises(HTTPException):
        turn.decode_state(restart.model_copy(update={'conversation_id': 'other'}))


def test_resumed_list_rebinds_all_displayed_choices(monkeypatch):
    req = request('恢复停车任务', 'resume', limit=3)
    req.state = turn.encode_state(req, {'parking_session': 'p' * 43, 'displayed_count': 2,
                                      'candidate_version': 1, 'parking_ids': ['OLD-1', 'OLD-2'],
                                      'phase': 'campus', 'campuses': [{'name': 'other'}]})
    candidates = [{'parking_id': f'P{i}', 'name': f'停车{i}', 'driving_url': 'https://uri.amap.com/'}
                  for i in range(3)]
    monkeypatch.setattr(turn.agentarts_parking, 'resume', lambda token: {
        'hospital': {'name': '医院', 'address': '测试地址'}, 'candidates': candidates, 'candidate_version': 2})
    async def unused(*args, **kwargs):
        raise AssertionError('Resume must not query again')
    result = asyncio.run(turn.run(req, unused, unused))
    state = turn.decode_state(req.model_copy(update={'state': result['state']}))
    assert state['displayed_count'] == 3 and state['candidate_version'] == 2
    assert state['parking_ids'] == ['P0', 'P1', 'P2']
    assert state['phase'] == 'parking' and 'campuses' not in state


@pytest.mark.parametrize('query', ['不拒绝', '不要拒绝', '并非不确认', '无需拒绝'])
def test_negated_rejection_does_not_reject_pending(query):
    with pytest.raises(HTTPException):
        turn._authorize_demo(query, 'reject', turn.Decision(kind='judge'), {})


@pytest.mark.parametrize('body', ['[]', 'null', '"unexpected"', '{invalid', '{"detail":"服务暂不可用"}'])
def test_workflow_response_parser_preserves_state_on_bad_envelopes(body):
    source = (Path(__file__).parents[1] / 'docs/agentarts/workflow-current-turn.js').read_text(encoding='utf-8')
    match = re.search(r"\['answer', 'state', 'context'\], `(.+?)`\);", source, re.S)
    namespace = {}
    exec(compile(match[1].replace(r'\n', '\n'), '<workflow-response-parser>', 'exec'), namespace)
    result = namespace['main']({'body': body, 'old_state': 'saved', 'old_context': 'recent'})
    assert result['state'] == 'saved' and result['context'] == 'recent'
    assert result['answer']


def test_demo_presentation_does_not_expose_internal_action_payload():
    text = turn._demo_answer('book', {'id': 'ACTION-1', 'status': 'pending_confirmation',
        'idempotency_key': 'private-internal', 'arguments': {'slot_id': 'SLOT-1', 'patient_id': 'demo'}})
    assert '待确认，尚未执行' in text and 'SLOT-1' in text
    assert 'private-internal' not in text and 'patient_id' not in text


def test_demo_keeps_appointment_and_slot_choices_for_reschedule(monkeypatch):
    async def judge(req):
        data = ([{'id': 'APT-1', 'status': 'booked'}] if req.operation == 'appointments' else
                {'doctors': [], 'slots': [{'id': 'SLOT-2', 'practitioner_id': 'D',
                    'department': '合成科室', 'start': '2030-01-02'}]})
        return {'data': data}
    monkeypatch.setattr(turn, 'judge_operation', judge)
    req = request('查询预约', 'judge', operation='appointments')
    req.state = turn.encode_state(req, {'judge_session': 'j' * 43})
    first = asyncio.run(turn.run(req, None, None))
    second_req = request('查看合成号源', 'judge', operation='slots', state=first['state'])
    second = asyncio.run(turn.run(second_req, None, None))
    state = turn.decode_state(second_req.model_copy(update={'state': second['state']}))
    turn._authorize_demo('模拟改期', 'reschedule', turn.Decision(kind='judge', item_id='APT-1', slot_id='SLOT-2'), state)
    assert state['demo_context']['appointments'][0]['id'] == 'APT-1'

@pytest.mark.parametrize('query', ['台州市人民医院总院区怎么挂号', '江苏泰州还是浙江台州的总院区怎么挂号'])
def test_confirm_city_then_continue_without_classifier(query):
    called = []
    async def lookup(question):
        called.append(question)
        return {'message': '挂号资料'}

    first = asyncio.run(turn.run(request(query, 'registration'), None, lookup))
    assert '两个城市' in first['answer'] and not called
    confirmed = request('江苏泰州市人民医院总院区', 'clarify', state=first['state'])
    confirmed.decision = ''
    assert asyncio.run(turn.run(confirmed, None, lookup))['answer'] == '挂号资料'
    assert len(called) == 1 and '太湖路366号' in called[0]


def test_wrong_branch_after_city_confirmation_needs_new_choice():
    req = request('台州市人民医院附近前两个停车场', 'parking')
    req.state = turn.encode_state(req, {'parking_session': 'old', 'hospital': {'name': '旧院区'}})
    first = asyncio.run(turn.run(req, None, None))
    assert 'parking_session' not in turn.decode_state(req.model_copy(update={'state': first['state']}))

    async def only_search(method, path, **kw):
        assert path == '/map/hospitals/search' and kw['params']['city'] == '泰州'
        return {'simulation': False, 'hospitals': [{'hospital_id': 'H1', 'name': '泰州市人民医院分院',
                'address': '迎春路100号', 'location': {'longitude': 120, 'latitude': 32},
                'observed_at': '2026-11-28T10:00:00Z'}]}
    result = asyncio.run(turn.run(request('江苏泰州市人民医院总院区', 'clarify', state=first['state']), only_search, None))
    assert '门牌不一致' in result['answer'] and '驾车导航' not in result['answer']


def test_explicit_resume_without_model_reads_only_current_session(monkeypatch):
    req = request('恢复刚才的停车路线', 'resume')
    req.decision = 'invalid'
    req.state = turn.encode_state(req, {'parking_session': 'current'})
    def restore(token):
        assert token == 'current'
        return {'hospital': {'name': '医院'}, 'last_plan': {'parking_name': '停车场A',
                'driving_url': 'https://example.com/car', 'walking_url': 'https://example.com/walk'}}
    monkeypatch.setattr(turn.agentarts_parking, 'resume', restore)
    answer = asyncio.run(turn.run(req, None, None))['answer']
    assert '停车场A' in answer and '停车后步行' in answer
    with pytest.raises(HTTPException):
        asyncio.run(turn.run(req.model_copy(update={'conversation_id': 'other'}), None, None))


def test_follow_up_reuses_hospital_without_search(monkeypatch):
    req = request('这个院区周边还有停车场吗', 'parking', hospital_query='这个院区')
    req.state = turn.encode_state(req, {'hospital': {'hospital_id': 'H1', 'address': '太湖路366号'}})
    async def find(state, hospital, decision, backend):
        assert hospital['hospital_id'] == 'H1'
        return '该院区停车场'
    monkeypatch.setattr(turn, '_find_parking', find)
    assert asyncio.run(turn.run(req, None, None))['answer'] == '该院区停车场'

@pytest.mark.parametrize('question', ['不要选第一个', '第一个还是第二个', '如果选第二个呢', '第一个太远了', '选一个停车场'])
def test_uncertain_parking_choice_leaves_route_intact(monkeypatch, question):
    def forbidden(token):
        pytest.fail('An unclear choice must never look up routes')
    monkeypatch.setattr(turn.agentarts_parking, 'resume', forbidden)
    req = request(question, 'select', index=1)
    saved = {'phase': 'parking', 'parking_session': 'original', 'selected_name': '旧停车场', 'displayed_count': 2}
    req.state = turn.encode_state(req, saved)
    result = asyncio.run(turn.run(req, None, None))
    assert '保留当前选择' in result['answer'] and '驾车去停车场' not in result['answer']
    updated = turn.decode_state(req.model_copy(update={'state':result['state']}))
    assert updated.pop('dialogue')['recent'][-1]['user'] == question
    assert updated == saved


@pytest.mark.parametrize('question', ['第一个太远，改选第二个', '不要选第一个，选第二个', '不是第一个，是第二个', '改选第二个'])
def test_correction_uses_last_explicit_target(monkeypatch, question):
    req = request(question, 'select', index=1)
    req.state = turn.encode_state(req, {'phase':'parking','parking_session':'a'*43,'candidate_version':3,
                                        'displayed_count':2,'parking_ids':['A','B']})
    monkeypatch.setattr(turn.agentarts_parking,'resume',lambda token: {'candidate_version':3,'candidates':[
        {'parking_id':'A'},{'parking_id':'B'}]})
    async def plan(selection, backend):
        assert selection.parking_id == 'B'
        return {'parking_name':'B','driving_url':'https://example.com/car','walking_url':'https://example.com/walk'}
    monkeypatch.setattr(turn.agentarts_parking,'plan',plan)
    result = asyncio.run(turn.run(req,None,None))
    assert '驾车去停车场' in result['answer'] and '停车后步行到院区' in result['answer']
    assert turn.decode_state(req.model_copy(update={'state':result['state']}))['selected_index'] == 2


@pytest.mark.parametrize('initial,known', [('台州市人民医院总院区挂号需要什么材料', True),
                                          ('台州市人民医院挂号需要什么材料', False)])
def test_short_city_reply_keeps_registration_topic(initial,known):
    seen = []
    async def lookup(q):
        seen.append(q)
        return {'message':'资料返回'}
    result = asyncio.run(turn.run(request(initial, 'registration'),None,lookup))
    result = asyncio.run(turn.run(request('江苏泰州','clarify',state=result['state']),None,lookup))
    if not known:
        assert not seen and '院区' in result['answer']
        result = asyncio.run(turn.run(request('总院区','clarify',state=result['state']),None,lookup))
    assert result['answer'] == '资料返回'
    assert len(seen) == 1 and '材料' in seen[0]

def test_confirming_city_alone_cannot_assign_unnamed_hospital():
    first = asyncio.run(turn.run(request('台州的总院区怎么挂号', 'registration'), None, None))
    second = asyncio.run(turn.run(request('江苏泰州', 'clarify', state=first['state']), None, None))
    assert '医院的全名' in second['answer']
    third = asyncio.run(turn.run(request('北京协和医院总院区', 'clarify', state=second['state']), None, None))
    assert '官方挂号渠道' in third['answer'] and '#小程序' not in third['answer']


def test_short_zhejiang_reply_ends_jiangsu_registration_lookup():
    first = asyncio.run(turn.run(request('台州市人民医院总院区怎么挂号', 'registration'), None, None))
    req = request('浙江台州', 'clarify', state=first['state'])
    second = asyncio.run(turn.run(req, None, None))
    assert '浙江台州' in second['answer'] and '#小程序' not in second['answer']
    assert 'pending_destination' not in turn.decode_state(req.model_copy(update={'state':second['state']}))

def test_memory_window_compacts_in_order_and_keeps_latest_correction():
    from careguide import agentarts_memory as memory
    state = {'hospital':{'name':'当前院区','address':'测试路'}, 'parking_session':'private-secret',
             'wheelchair_requested':False}
    for i in range(15):
        memory.record(state, f'第{i}轮需要确认', '参考资料'*150 + 'https://example.com/opaque', 'registration')
    memory.record(state, '这次不用轮椅，改选第二个', '已改选第二个', 'select')
    ctx = memory.context(state)
    value = json.loads(ctx)
    assert [row['user'] for row in value['recent']] == ['第13轮需要确认','第14轮需要确认','这次不用轮椅，改选第二个']
    assert [row['user_excerpt'] for row in value['older']] == [f'第{i}轮需要确认' for i in range(9,13)]
    assert value['recent'][-1]['assistant'] == '已改选第二个'
    assert all(x not in ctx for x in ['https://','private-secret','第0轮需要确认'])
    assert len(ctx.encode()) <= memory.CONTEXT_BYTES and value['wheelchair_requested'] is False


def test_budget_keeps_recent_when_map_and_demo_data_are_large():
    from careguide import agentarts_memory as memory
    state = {'campuses':[{'name':'路'*80,'address':'楼'*80} for _ in range(10)],
             'choices':[{'name':'楼'*80} for _ in range(10)], 'demo_context':{'slots':['large'*9000]}}
    for i in range(12):
        memory.record(state,'\\'*500+'尾部'+str(i),'"'*1500+'仅供参考','knowledge')
    result = memory.context(state)
    assert len(result.encode()) <= memory.CONTEXT_BYTES
    assert len(json.loads(result)['recent']) == 3 and json.loads(result)['recent'][-1]['user'].endswith('尾部11')


def test_registration_parking_reference_survives_rollover_and_ignores_old_route(monkeypatch):
    calls = []
    async def registration(query):
        return {'evidence':[{'content':'官网挂号资料','url':'https://example.com/guide'}]}
    async def backend(method,path,**kwargs):
        calls.append((path,kwargs))
        return {'simulation':False,'hospitals':[{'hospital_id':'new','name':'南京医科大学附属泰州人民医院',
                'address':'太湖路366号','city_name':'泰州市','location':{'longitude':120,'latitude':32},
                'observed_at':'2026-11-28T10:00:00Z'}]}
    async def find(state,hospital,decision,backend):
        assert hospital['hospital_id'] == 'new'
        return '当前院区停车列表'
    monkeypatch.setattr(turn,'_find_parking',find)
    start = request('我坐轮椅去泰州市人民医院总院区怎么挂号？','registration')
    start.state = turn.encode_state(start, {'hospital':{'hospital_id':'old','name':'旧医院','address':'旧址'}})
    prior = asyncio.run(turn.run(start,backend,registration))
    for _ in range(8):
        prior = asyncio.run(turn.run(request('你好','greeting',state=prior['state']),backend,registration))
    latest = asyncio.run(turn.run(request('这家医院附近怎么停车','parking',state=prior['state']),backend,registration))
    assert len(calls) == 1 and calls[0][1]['params']['city'] == '泰州'
    assert '本次轮椅' in latest['answer'] and json.loads(latest['context'])['wheelchair_requested'] is True
    corrected = asyncio.run(turn.run(request('这次不用轮椅了','clarify',state=latest['state']),backend,registration))
    assert json.loads(corrected['context'])['wheelchair_requested'] is False


def test_greeting_does_not_erase_pending_question_or_replay_prior_action():
    async def lookup(q):
        return {'message':'挂号资料返回'}
    first = asyncio.run(turn.run(request('台州市人民医院总院区怎么挂号', 'registration'),None,lookup))
    second = asyncio.run(turn.run(request('你好','greeting',state=first['state']),None,None))
    third = asyncio.run(turn.run(request('江苏泰州','clarify',state=second['state']),None,lookup))
    assert third['answer'] == '挂号资料返回'
    assert [r['user'] for r in json.loads(third['context'])['recent']] == ['台州市人民医院总院区怎么挂号','你好','江苏泰州']


def test_sensitive_strings_and_capabilities_are_not_in_classifier_history():
    from careguide import agentarts_memory as memory
    state = {'judge_session':'a'*43}
    memory.record(state,'邮箱 test@example.com 手机 13800000000 密码:secret-example', '链接 https://example.com/x', 'clarify')
    output = memory.context(state)
    assert all(x not in output for x in ('test@example.com','13800000000','secret-example','https://example','a'*43))

def test_refused_selection_is_remembered_as_failure_without_changing_choices():
    from fastapi.testclient import TestClient
    from careguide import agentarts_registration as gateway
    req = request('选第三个','select',index=3)
    req.state = turn.encode_state(req, {'phase':'campus','campuses':[{'name':'A','address':'B'}]})
    with TestClient(gateway.app) as client:
        result = client.post('/workflow-turn',headers={'X-CareGuide-Key':'test-secret-for-bound-task-state'},
                             json=req.model_dump()).json()
    assert '不在本轮候选' in result['answer']
    assert json.loads(result['context'])['recent'][-1]['task'] == 'read_failed'
    assert turn._load_state(req)[1] == turn._load_state(req.model_copy(update={'state':result['state']}))[1]


def test_classifier_receives_latest_context_not_an_independent_full_transcript():
    source = (Path(__file__).parents[1] / 'docs/agentarts/workflow-current-turn.js').read_text(encoding='utf8')
    assert "ref('context', 'node_start', 'memory.task_context', 'pre_defined')" in source
    assert '{{query}}' in source and '{{context}}' in source and 'enable_history: false' in source
    assert "const targets = ['state', 'context']" in source and 'node_assign' in source

def test_failed_registration_keeps_new_destination_without_committing_tool_mutations(monkeypatch):
    async def failed(q):
        raise HTTPException(504, {'code':'upstream_timeout'})
    req = request('我坐轮椅去泰州市人民医院总院区怎么挂号','registration')
    req.state = turn.encode_state(req, {'hospital':{'name':'旧医院','address':'旧地址'}, 'parking_session':'old'})
    result = asyncio.run(turn.run(req,None,failed))
    current, expiry = turn._load_state(req.model_copy(update={'state':result['state']}))
    assert expiry == turn._load_state(req)[1]
    assert current['visit_campus'] == turn.MAIN_CAMPUS and current['wheelchair_requested'] is True
    assert current['hospital']['name'] == '旧医院' and current['phase'] == 'registration'
    assert json.loads(result['context'])['recent'][-1]['task'] == 'read_failed'

def test_failed_new_parking_destination_cannot_reuse_previous_hospital(monkeypatch):
    req = request('医院B周边停车','parking',hospital_query='医院B')
    req.state = turn.encode_state(req,{'hospital':{'hospital_id':'OLD','name':'医院A','address':'旧址'},
                                      'phase':'parking','parking_session':'old'})
    async def failure(*args,**kw):
        raise HTTPException(502,{'code':'upstream_unavailable'})
    result = asyncio.run(turn.run(req,failure,None))
    async def forbidden(*args,**kw):
        pytest.fail('Old hospital may only be used after explicit resume')
    monkeypatch.setattr(turn,'_find_parking',forbidden)
    follow = request('这家医院附近怎么停车','parking',state=result['state'])
    final = asyncio.run(turn.run(follow,forbidden,None))
    assert '准确医院名称' in final['answer']


def test_standalone_wheelchair_correction_overrides_wrong_model_task():
    req = request('这次不用轮椅了', 'parking')
    req.state = turn.encode_state(req, {'wheelchair_requested':True, 'selected_name':'停车场B'})
    result = asyncio.run(turn.run(req,None,None))
    assert '已更新本次出行需求' in result['answer']
    assert json.loads(result['context'])['wheelchair_requested'] is False
    assert json.loads(result['context'])['selected_name'] == '停车场B'

@pytest.mark.parametrize('kind', ['registration','parking'])
def test_combined_visit_answers_both_and_records_one_turn(monkeypatch,kind):
    async def registration(q):
        return {'evidence':[{'content':'官方挂号步骤','url':'https://example.com/guide'}]}
    async def find(state,hospital,decision,backend):
        assert decision.limit == 2 and hospital['hospital_id'] == 'H1'
        state.update(phase='parking',hospital=hospital,displayed_count=2)
        return '两个停车场的驾车导航'
    async def backend(method,path,**kw):
        assert path == '/map/hospitals/search'
        return {'simulation':False,'hospitals':[{'hospital_id':'H1','name':'南京医科大学附属泰州人民医院',
                'address':'太湖路366号','location':{'longitude':119.935718,'latitude':32.437409},
                'observed_at':'2026-12-03T00:00:00Z'}]}
    monkeypatch.setattr(turn,'_find_parking',find)
    req = request('我明天坐轮椅去泰州市人民医院总院区，怎么挂号？家人开车送我，给我前两个停车场',kind)
    result = asyncio.run(turn.run(req,backend,registration))
    assert '官方挂号步骤' in result['answer'] and '两个停车场' in result['answer']
    ctx = json.loads(result['context'])
    assert len(ctx['recent']) == 1 and ctx['recent'][0]['user'] == req.query
    assert ctx['wheelchair_requested'] is True


def test_combined_city_confirmation_keeps_both_tasks():
    first = asyncio.run(turn.run(request('台州市人民医院总院区怎么挂号？哪里停车','registration'),None,None))
    state = turn.decode_state(request('你好','greeting',state=first['state']))
    assert state.get('pending_visit') is True

@pytest.mark.parametrize('failed', ['registration','parking'])
def test_combined_visit_preserves_successful_part_on_read_failure(monkeypatch,failed):
    async def guide(q):
        if failed == 'registration':
            raise HTTPException(504,{'code':'upstream_timeout'})
        return {'evidence':[{'content':'官方挂号资料','url':'https://example.com/guide'}]}
    async def backend(method,path,**kw):
        if failed == 'parking':
            raise HTTPException(502,{'code':'upstream_unavailable'})
        return {'simulation':False,'hospitals':[{'hospital_id':'H1','name':'南京医科大学附属泰州人民医院',
                'address':'太湖路366号','location':{'longitude':119.935718,'latitude':32.437409},
                'observed_at':'2026-12-03T00:00:00Z'}]}
    async def find(state,hospital,decision,backend):
        state.update(phase='parking',hospital=hospital)
        return '停车地点已找到'
    monkeypatch.setattr(turn,'_find_parking',find)
    req=request('这次不用轮椅，泰州市人民医院总院区怎么挂号？哪里停车方便','registration')
    result=asyncio.run(turn.run(req,backend,guide))
    assert '挂号指引' in result['answer'] and '出行与停车' in result['answer']
    assert ('停车地点已找到' if failed=='registration' else '官方挂号资料') in result['answer']
    assert ('超时' if failed=='registration' else '连不上') in result['answer']
    assert json.loads(result['context'])['wheelchair_requested'] is False


def test_combined_city_followup_keeps_actual_user_words(monkeypatch):
    first=asyncio.run(turn.run(request('台州市人民医院总院区怎么挂号？哪里停车','registration'),None,None))
    calls=[]
    async def guide(q):
        calls.append('guide')
        return {'evidence':[{'content':'官方挂号','url':'https://example.com'}]}
    async def backend(method,path,**kw):
        calls.append('map')
        return {'simulation':False,'hospitals':[]}
    result=asyncio.run(turn.run(request('江苏泰州','clarify',state=first['state']),backend,guide))
    assert calls == ['guide','map']
    assert json.loads(result['context'])['recent'][-1]['user'] == '江苏泰州'


def test_no_facility_can_be_chosen_from_old_campus_list():
    req=request('选第一个','select',index=1)
    req.state=turn.encode_state(req,{'phase':'campus','campuses':[{'name':'医院停车场','hospital_id':'P1'}]})
    with pytest.raises(HTTPException) as exc:
        asyncio.run(turn.run(req,None,None))
    assert exc.value.status_code==409

@pytest.mark.parametrize('query', ['给我两个停车场','请给我两家停车场','列两个停车场'])
def test_requested_limit_understands_natural_two(query):
    assert turn._requested_limit(query,3) == 2

@pytest.mark.parametrize('model_kind',['parking','hospital'])
def test_general_hospital_lookup_does_not_default_to_taizhou(model_kind):
    calls=[]
    async def backend(method,path,**kw):
        calls.append(kw)
        assert path=='/map/hospitals/search' and kw['params']['q']=='合肥医院'
        assert not kw['params'].get('city')
        return {'simulation':False,'hospitals':[{'hospital_id':'HF1','name':'合肥市测试医院',
                'address':'测试路1号','city_name':'合肥市','location':{'longitude':117.2,'latitude':31.8},
                'observed_at':'2026-12-03T00:00:00Z'}]}
    result=asyncio.run(turn.run(request('查询下合肥医院',model_kind),backend,None))
    assert len(calls)==1 and '合肥市测试医院' in result['answer']
    assert '本轮没有提出停车查询' not in result['answer']
    assert '驾车导航' not in result['answer']
    assert json.loads(result['context'])['phase']=='hospital_list'


def test_general_hospital_selection_confirms_without_automatically_querying_parking():
    req=request('选第一个','select',index=1)
    req.state=turn.encode_state(req,{'phase':'hospital_list','campuses':[{
        'hospital_id':'HF1','name':'合肥市测试医院','address':'测试路1号'}]})
    result=asyncio.run(turn.run(req,None,None))
    assert '已确认' in result['answer'] and '合肥市测试医院' in result['answer']
    state=turn.decode_state(req.model_copy(update={'state':result['state']}))
    assert state['hospital']['hospital_id']=='HF1' and state['phase']=='hospital_selected'

def test_new_city_search_takes_priority_over_old_campus_question():
    first=asyncio.run(turn.run(request('泰州市人民医院怎么挂号','registration'),None,None))
    calls=[]
    async def backend(method,path,**kw):
        assert path=='/map/hospitals/search'
        calls.append(kw['params']['q'])
        return {'simulation':False,'hospitals':[]}
    result=asyncio.run(turn.run(request('查询下合肥医院','parking',state=first['state']),backend,None))
    assert calls==['合肥医院'] and '匹配医院' in result['answer']
    assert 'pending_destination' not in turn.decode_state(request('a','clarify',state=result['state']))


@pytest.mark.parametrize('query',['我发烧应该去什么医院','头疼去什么医院','应该去什么医院'])
def test_medical_question_is_not_forced_into_place_lookup(query):
    assert turn._hospital_lookup_query(query) is None

def test_confirmed_hospital_reference_accepts_exact_saved_name_from_classifier(monkeypatch):
    hospital={'hospital_id':'HF1','name':'合肥市测试医院','address':'测试路1号'}
    req=request('这家医院附近怎么停车','parking',hospital_query='合肥市测试医院 测试路1号')
    req.state=turn.encode_state(req,{'hospital':hospital,'phase':'hospital_selected'})
    async def find(state,target,decision,backend):
        assert target == hospital
        return '该院停车场'
    monkeypatch.setattr(turn,'_find_parking',find)
    assert asyncio.run(turn.run(req,None,None))['answer']=='该院停车场'

@pytest.mark.parametrize('phase',['parking','hospital_selected'])
def test_registration_link_resolves_confirmed_hefei_hospital(phase):
    req=request('给我下挂号链接','registration')
    req.state=turn.encode_state(req,{'phase':phase,'hospital':{'hospital_id':'HF1',
        'name':'中国科学技术大学附属第一医院(安徽省立医院)','address':'庐江路17号'}})
    result=asyncio.run(turn.run(req,None,None))
    assert '安徽省立医院' in result['answer']
    assert '请确认要去的医院全名' not in result['answer']
    assert '#小程序' not in result['answer']
    state=turn.decode_state(req.model_copy(update={'state':result['state']}))
    assert state['hospital']['hospital_id']=='HF1' and state['phase']==phase
    assert 'pending_destination' not in state


def test_registration_link_resolves_taizhou_main_without_reasking():
    req=request('这家医院怎么用手机挂号','registration')
    req.state=turn.encode_state(req,{'phase':'parking','hospital':{'hospital_id':'TZ','name':'南京医科大学附属泰州人民医院','address':'太湖路366号'}})
    seen=[]
    async def guide(q):
        seen.append(q)
        return {'evidence':[{'content':'已核验的总院挂号入口','url':'https://example.com/guide'}]}
    result=asyncio.run(turn.run(req,None,guide))
    assert '已核验的总院挂号入口' in result['answer']
    assert len(seen)==1 and '太湖路366号' in seen[0]


@pytest.mark.parametrize('query', [
    '那这家医院怎么挂号呢？',
    '能给我这家医院的挂号入口吗？',
    '挂号链接呢',
    '可以给我该院的预约挂号网址吗？',
    '我想查一下这家医院的手机挂号方式',
])
def test_natural_registration_followup_keeps_confirmed_hospital(query):
    req=request(query,'clarify')
    req.state=turn.encode_state(req,{'phase':'parking','selected_name':'当前停车场',
        'hospital':{'hospital_id':'HF1','name':'安徽省立医院','address':'庐江路17号'}})
    result=asyncio.run(turn.run(req,None,None))
    assert 'https://www.ahslyy.com.cn/jyb/col1258/index' in result['answer']
    state=turn.decode_state(req.model_copy(update={'state':result['state']}))
    assert state['hospital']['hospital_id']=='HF1'
    assert state['phase']=='parking' and state['selected_name']=='当前停车场'


@pytest.mark.parametrize('query', [
    '不要给我这家医院的挂号入口',
    '不能给我这家医院挂号',
    '我不想查这家医院的挂号链接',
    '能给我北京协和医院的挂号入口吗？',
    '那换一家医院挂号呢？',
    '能给我这家医院的挂号入口并帮我取消预约吗？',
    '这家医院挂号要带什么材料？',
])
def test_registration_followup_does_not_swallow_other_intents(query):
    assert not turn._implicit_registration(query)


def test_explicit_new_hospital_never_uses_previous_hospital_for_registration():
    req=request('给我北京协和医院的挂号链接','registration')
    req.state=turn.encode_state(req,{'phase':'parking','hospital':{'hospital_id':'HF1','name':'安徽省立医院','address':'庐江路17号'}})
    result=asyncio.run(turn.run(req,None,None))
    assert '安徽省立医院' not in result['answer'] and '#小程序' not in result['answer']

def test_old_shorthand_prompt_can_recover_confirmed_hospital():
    req=request('给我下挂号链接','registration')
    req.state=turn.encode_state(req,{'phase':'registration','visit_campus':'',
        'hospital':{'hospital_id':'HF1','name':'安徽省立医院','address':'庐江路17号'},
        'pending_destination':'registration','destination_scope':'unknown',
        'dialogue':{'recent':[{'user':'这家医院附近停车','assistant':'已确认院区：安徽省立医院','task':'parking'}, {'user':'给我下挂号链接','assistant':'请确认医院','task':'clarify'}],'older':[]}})
    result=asyncio.run(turn.run(req,None,None))
    assert '安徽省立医院' in result['answer']
    assert '请确认' not in result['answer']

def test_repeated_link_request_after_explicit_new_hospital_never_recovers_old_target():
    req=request('给我北京协和医院的挂号链接','registration')
    req.state=turn.encode_state(req,{'phase':'parking','hospital':{'hospital_id':'OLD','name':'安徽省立医院','address':'庐江路17号'}})
    result=asyncio.run(turn.run(req,None,None))
    for _ in range(3):
        result=asyncio.run(turn.run(request('给我下挂号链接','registration',state=result['state']),None,None))
        assert '安徽省立医院' not in result['answer'] and '#小程序' not in result['answer']

def test_hefei_parking_to_registration_link_preserves_route_and_has_official_source():
    req=request('给我下挂号链接','registration')
    payload={'phase':'parking','parking_session':'private-saved-route','selected_name':'原停车场',
             'hospital':{'hospital_id':'HF','name':'中国科学技术大学附属第一医院(安徽省立医院)','address':'庐江路17号'}}
    req.state=turn.encode_state(req,payload)
    result=asyncio.run(turn.run(req,None,None))
    assert '[打开医院官网预约挂号页面](https://www.ahslyy.com.cn/jyb/col1258/index)' in result['answer']
    assert '选择中区' in result['answer'] and '还没有' not in result['answer']
    state=turn.decode_state(req.model_copy(update={'state':result['state']}))
    state.pop('dialogue')
    assert state==payload


def test_direct_anhui_registration_retains_identity_for_parking_followup():
    first=asyncio.run(turn.run(request('安徽省立医院怎么挂号','registration'),None,None))
    calls=[]
    async def backend(method,path,**kwargs):
        calls.append(kwargs['params'])
        return {'simulation':False,'hospitals':[]}
    follow=request('这家医院附近怎么停车','parking',state=first['state'])
    asyncio.run(turn.run(follow,backend,None))
    assert len(calls)==1 and '安徽省立医院' in calls[0]['q'] and calls[0]['city']=='合肥'

def test_anhui_combined_registration_and_parking_never_uses_taizhou():
    calls=[]
    async def backend(method,path,**kw):
        calls.append(kw['params'])
        return {'simulation':False,'hospitals':[]}
    result=asyncio.run(turn.run(request('安徽省立医院怎么挂号，哪里停车方便','registration'),backend,None))
    assert 'https://www.ahslyy.com.cn/jyb/col1258/index' in result['answer']
    assert '出行与停车' in result['answer']
    assert len(calls)==1 and calls[0]['city']=='合肥'
    assert '泰州' not in result['answer']


def test_conflicting_anhui_campus_does_not_auto_select_central():
    from careguide import official_registration
    result=official_registration.for_question('安徽省立医院南区庐江路17号怎么挂号')
    assert '选择中区' not in result['evidence'][0]['content']
    assert '选择实际要去的院区' in result['evidence'][0]['content']

@pytest.mark.parametrize('question',['我不想去安徽省立医院，给我挂号链接','我不打算去安徽省立医院，怎么挂号'])
def test_negated_anhui_destination_cannot_produce_booking_guide(question):
    from careguide import official_registration
    assert official_registration.for_question(question) is None


def test_failed_new_destination_never_reuses_old_reviewed_registration_target():
    first=asyncio.run(turn.run(request('安徽省立医院怎么挂号','registration'),None,None))
    async def failed(*args,**kw):
        raise HTTPException(502,{'code':'upstream_unavailable'})
    second=asyncio.run(turn.run(request('医院B周边停车','parking',state=first['state'],hospital_query='医院B'),failed,None))
    async def forbidden(*args,**kw):
        pytest.fail('Must not use the superseded registration hospital')
    third=asyncio.run(turn.run(request('这家医院附近怎么停车','parking',state=second['state']),forbidden,None))
    assert '准确医院名称' in third['answer']
