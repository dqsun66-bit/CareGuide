"""Mobile hospital selection and navigation, with no live model/map calls."""
import asyncio
import json
from urllib.parse import parse_qs, urlsplit

import pytest

from careguide import agentarts_turn as turn


HOSPITAL = {
    'hospital_id': 'HF1', 'name': '安徽省立医院', 'address': '庐江路17号',
    'city_name': '合肥市', 'location': {'longitude': 117.29, 'latitude': 31.86},
    'observed_at': '2026-12-04T10:00:00Z',
}


@pytest.fixture(autouse=True)
def signing_key(monkeypatch):
    monkeypatch.setenv('CAREGUIDE_AGENTARTS_KEY', 'navigation-test-only-key')


def execute(query, state, *, kind='clarify'):
    req = turn.TurnRequest(query=query, user_id='mobile-user', conversation_id='mobile-chat',
                           decision=json.dumps({'kind': kind, 'index': 2}))
    req.state = turn.encode_state(req, state)

    async def unused(*args, **kwargs):
        pytest.fail('Saved hospital navigation must not repeat map search or query parking')

    result = asyncio.run(turn.run(req, unused, unused, present_read_errors=True))
    return result, turn.decode_state(req.model_copy(update={'state': result['state']}))


def assert_hospital_link(answer):
    import re
    link = re.search(r'\]\((https://uri\.amap\.com/navigation\?[^)]+)\)', answer)
    assert link, answer
    params = parse_qs(urlsplit(link[1]).query)
    assert params['to'] == ['117.29,31.86,安徽省立医院']
    assert params['mode'] == ['car']


@pytest.mark.parametrize('kind', ['select', 'parking', 'clarify'])
@pytest.mark.parametrize('query', ['导航第一个医院', '请帮我导航到第一家医院'])
def test_mobile_navigation_selects_displayed_hospital_and_ignores_model_index(query, kind):
    result, state = execute(query, {'phase': 'hospital_list', 'campuses': [HOSPITAL]}, kind=kind)
    assert_hospital_link(result['answer'])
    assert state['hospital']['hospital_id'] == 'HF1'
    assert state['phase'] == 'hospital_selected'
    assert '真实门诊入口' in result['answer']


@pytest.mark.parametrize('query', ['导航呢', '给我导航', '这家医院怎么导航', '导航到这家医院'])
def test_navigation_followup_reuses_confirmed_hospital(query):
    result, state = execute(query, {'phase': 'hospital_selected', 'hospital': HOSPITAL})
    assert_hospital_link(result['answer'])
    assert state['hospital']['hospital_id'] == 'HF1'


def test_mobile_sequence_survives_rejected_phrase_then_bare_selection():
    state = {'phase': 'hospital_list', 'campuses': [HOSPITAL]}
    result, state = execute('导航第一个医院', state, kind='select')
    assert_hospital_link(result['answer'])
    result, state = execute('导航呢', state)
    assert_hospital_link(result['answer'])


@pytest.mark.parametrize('query', ['不要导航第一个医院', '导航第一个还是第二个医院',
                                 '如果导航第一个医院', '导航第一个医院之前先看看',
                                 '不是这家医院，导航呢', '是的'])
def test_ambiguous_or_negated_navigation_never_emits_a_route(query):
    result, state = execute(query, {'phase': 'hospital_list', 'campuses': [HOSPITAL]})
    assert 'uri.amap.com' not in result['answer']
    assert state['phase'] == 'hospital_list'


@pytest.mark.parametrize('phase', ['destination_pending', 'request_cancelled', 'hospital_list'])
def test_navigation_never_reuses_stale_hospital_after_destination_change(phase):
    result, _ = execute('导航呢', {'phase': phase, 'hospital': HOSPITAL, 'campuses': []})
    assert 'uri.amap.com' not in result['answer']


def test_hospital_ordinal_cannot_be_applied_to_parking_candidates():
    result, _ = execute('导航第一个医院', {'phase': 'parking', 'hospital': HOSPITAL,
                                        'displayed_count': 2})
    assert 'uri.amap.com' not in result['answer']


def test_navigation_without_current_destination_asks_for_hospital():
    result, _ = execute('导航呢', {})
    assert '医院' in result['answer'] and 'uri.amap.com' not in result['answer']
