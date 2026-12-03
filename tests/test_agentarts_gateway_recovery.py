import asyncio

import httpx
import pytest
from fastapi import HTTPException

from careguide import agentarts_registration as gateway


@pytest.mark.parametrize('method,path,statuses,expected_calls', [
    ('GET', '/map/hospitals/H1/parking', [503, 200], 2),
    ('POST', '/map/routes', [502, 200], 2),
    ('GET', '/map/hospitals/search', [401], 1),
    ('POST', '/actions/confirm', [503], 1),
])
def test_only_safe_reads_retry(monkeypatch, method, path, statuses, expected_calls):
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(statuses[min(len(calls)-1, len(statuses)-1)], json={'ok': True})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(gateway.httpx, 'AsyncClient',
                        lambda **kwargs: real_client(transport=httpx.MockTransport(respond), **kwargs))
    if statuses[-1] == 200:
        assert asyncio.run(gateway.backend(method, path)) == {'ok': True}
    else:
        with pytest.raises(HTTPException) as failure:
            asyncio.run(gateway.backend(method, path))
        assert failure.value.detail['retryable'] is (statuses[-1] == 503)
    assert len(calls) == expected_calls


def test_read_timeout_retries_once(monkeypatch):
    calls = []

    def respond(request):
        calls.append(request)
        if len(calls) == 1:
            raise httpx.ReadTimeout('temporary', request=request)
        return httpx.Response(200, json={'ok': True})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(gateway.httpx, 'AsyncClient',
                        lambda **kwargs: real_client(transport=httpx.MockTransport(respond), **kwargs))
    assert asyncio.run(gateway.backend('POST', '/search')) == {'ok': True}
    assert len(calls) == 2

@pytest.mark.parametrize('failure,expected', [('unavailable', '连不上'), ('timeout', '超时'), ('bad_json', '资料不完整')])
def test_workflow_read_failure_keeps_previous_state(monkeypatch, failure, expected):
    from fastapi.testclient import TestClient
    from careguide import agentarts_turn as turn
    monkeypatch.setenv('CAREGUIDE_AGENTARTS_KEY', 'test-key')
    calls = []
    def respond(request):
        calls.append(request)
        if failure == 'unavailable':
            raise httpx.ConnectError('unreachable', request=request)
        if failure == 'timeout':
            raise httpx.ReadTimeout('timeout', request=request)
        return httpx.Response(200, json={})
    client_type = httpx.AsyncClient
    monkeypatch.setattr(gateway.httpx, 'AsyncClient', lambda **kw: client_type(transport=httpx.MockTransport(respond), **kw))
    req = turn.TurnRequest(user_id='u', conversation_id='c', query='泰州市人民医院总院区怎么挂号',
                           decision='{"kind":"registration"}')
    req.state = turn.encode_state(req, {'selected_name': '原停车场'})
    with TestClient(gateway.app) as client:
        response = client.post('/workflow-turn', headers={'X-CareGuide-Key': 'test-key'}, json=req.model_dump())
    data = response.json()
    assert response.status_code == 200 and expected in data['answer']
    after, expiry = turn._load_state(req.model_copy(update={'state': data['state']}))
    assert expiry == turn._load_state(req)[1]
    dialogue = after.pop('dialogue')
    assert after == {'selected_name': '原停车场', 'visit_campus': turn.MAIN_CAMPUS, 'phase':'registration'} and '原停车场' in data['context']
    assert dialogue['recent'][-1]['task'] == 'read_failed'
    assert len(calls) == (1 if failure == 'bad_json' else 2)
