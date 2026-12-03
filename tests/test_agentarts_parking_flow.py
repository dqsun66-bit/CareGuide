import json

import pytest
from fastapi.testclient import TestClient

from careguide import agentarts_registration as gateway


HEADERS = {"X-CareGuide-Key": "test-key"}


@pytest.fixture
def flow(monkeypatch, tmp_path):
    monkeypatch.setenv("CAREGUIDE_AGENTARTS_KEY", "test-key")
    monkeypatch.setenv("CAREGUIDE_AGENTARTS_STATE_DIR", str(tmp_path))
    calls = []

    async def backend(method, path, **kwargs):
        calls.append((method, path, kwargs))
        if path.endswith('/parking'):
            return {"simulation": False, "hospital": {"hospital_id": "H1", "name": "医院A",
                    "address": "测试路1号", "observed_at": "2026-11-28T09:00:00Z",
                    "location": {"longitude": 120.0, "latitude": 32.0}},
                    "candidates": [{"parking_id": "P1", "name": "停车场A",
                    "location": {"longitude": 120.001, "latitude": 32.001},
                    "address": "测试路1号", "observed_at": "2026-11-28T09:00:00Z",
                    "distance_to_hospital_m": 52}]}
        if path == '/map/routes':
            return {"simulation": False, "route": {"mode": "walking", "distance_m": 180,
                    "duration_seconds": 150, "polyline": [], "steps": [],
                    "wheelchair_verified": False, "observed_at": "2026-11-28T09:00:00Z"}}
        raise AssertionError(path)

    monkeypatch.setattr(gateway, "backend", backend)
    with TestClient(gateway.app) as client:
        yield client, calls


def search(client, **kwargs):
    response = client.post('/parking', headers=HEADERS, json={"hospital_id": "H1", **kwargs})
    assert response.status_code == 200, response.text
    return json.loads(response.json()['result'])


def test_selected_parking_returns_both_legs_using_saved_coordinates(flow):
    client, calls = flow
    found = search(client)
    response = client.post('/parking-plan', headers=HEADERS, json={
        "parking_session": found['parking_session'], "candidate_version": found['candidate_version'],
        "parking_id": "P1"})
    assert response.status_code == 200, response.text
    result = json.loads(response.json()['result'])
    assert result['status'] == 'completed'
    assert 'uri.amap.com' in result['driving_url'] and 'uri.amap.com' in result['walking_url']
    assert result['walking_route']['distance_m'] == 180
    assert result['wheelchair_verified'] is False
    assert result['destination_basis'] == 'hospital_poi'
    assert result['parking_session'] == found['parking_session']
    assert result['candidate_version'] == found['candidate_version']
    from careguide.agentarts_state import session_store
    stored = session_store().read(found['parking_session'], 'parking')['payload']
    assert found['parking_session'] not in json.dumps(stored)
    assert calls[-1][2]['json']['origin']['longitude'] == 120.001
    assert calls[-1][2]['json']['destination']['longitude'] == 120.0


def test_unknown_parking_and_stale_version_are_rejected(flow):
    client, calls = flow
    found = search(client)
    payload = {"parking_session": found['parking_session'],
               "candidate_version": found['candidate_version'], "parking_id": "invented"}
    assert client.post('/parking-plan', headers=HEADERS, json=payload).status_code == 409
    refreshed = search(client, parking_session=found['parking_session'])
    assert refreshed['candidate_version'] > found['candidate_version']
    payload['parking_id'] = 'P1'
    assert client.post('/parking-plan', headers=HEADERS, json=payload).status_code == 409
    assert not any(path == '/map/routes' for _, path, _ in calls)


def test_resume_isolated_and_survives_store_recreation(flow):
    client, _ = flow
    found = search(client)
    from careguide.agentarts_state import SessionStore, state_directory
    restored = SessionStore(state_directory() / 'sessions.sqlite3').read(found['parking_session'], 'parking')
    assert restored['payload']['hospital']['hospital_id'] == 'H1'
    other = search(client)
    assert other['parking_session'] != found['parking_session']
    response = client.post('/parking-resume', headers=HEADERS,
                           json={"parking_session": found['parking_session']})
    assert response.status_code == 200
    assert client.post('/parking-resume', headers=HEADERS,
                       json={"parking_session": 'x' * 43}).status_code == 404


def test_walking_failure_keeps_driving_link_without_invented_distance(flow, monkeypatch):
    client, _ = flow
    found = search(client)
    from fastapi import HTTPException

    async def unavailable(*args, **kwargs):
        raise HTTPException(502, {'code': 'upstream_unavailable', 'retryable': True})

    monkeypatch.setattr(gateway, 'backend', unavailable)
    response = client.post('/parking-plan', headers=HEADERS, json={
        "parking_session": found['parking_session'], "candidate_version": found['candidate_version'],
        "parking_id": "P1"})
    data = json.loads(response.json()['result'])
    assert data['status'] == 'partial_completed'
    assert data['driving_url'] and data['walking_route'] is None
    assert data['walking_error']['retryable'] is True


def test_state_expiry_version_and_namespace(tmp_path):
    from careguide.agentarts_state import SessionStore
    now = [1000.0]
    store = SessionStore(tmp_path / 'sessions.db', now=lambda: now[0])
    state = store.create('parking', {'hospital': 'H1'}, ttl_seconds=10)
    with pytest.raises(LookupError):
        store.read(state['token'], 'judge')
    now[0] = 1011
    with pytest.raises(LookupError):
        store.read(state['token'], 'parking')


def test_empty_refresh_invalidates_previous_candidates(flow, monkeypatch):
    client, _ = flow
    found = search(client)

    async def empty(*args, **kwargs):
        return {'simulation': False, 'hospital': {'hospital_id': 'H2', 'name': '医院B',
                'address': '测试路2号', 'observed_at': '2026-11-28T09:00:00Z',
                'location': {'longitude': 121, 'latitude': 32}}, 'candidates': []}

    monkeypatch.setattr(gateway, 'backend', empty)
    response = client.post('/parking', headers=HEADERS, json={
        'hospital_id': 'H2', 'parking_session': found['parking_session']})
    assert response.status_code == 200
    assert client.post('/parking-plan', headers=HEADERS, json={
        'parking_session': found['parking_session'], 'candidate_version': found['candidate_version'],
        'parking_id': 'P1'}).status_code == 409


@pytest.mark.parametrize('payload', [None, [], 'invalid', {}, {'route': None},
                                     {'route': {'mode': 'driving', 'distance_m': -1}}])
def test_malformed_route_degrades_without_losing_driving_link(flow, monkeypatch, payload):
    client, _ = flow
    found = search(client)

    async def malformed(*args, **kwargs):
        return payload

    monkeypatch.setattr(gateway, 'backend', malformed)
    response = client.post('/parking-plan', headers=HEADERS, json={
        'parking_session': found['parking_session'], 'candidate_version': found['candidate_version'],
        'parking_id': 'P1'})
    assert response.status_code == 200
    result = json.loads(response.json()['result'])
    assert result['status'] == 'partial_completed'
    assert result['driving_url'] and result['walking_route'] is None


def test_result_from_previous_query_cannot_overwrite_new_query(flow, monkeypatch):
    client, _ = flow
    found = search(client)

    async def refresh_during_route(*args, **kwargs):
        from careguide.agentarts_state import session_store
        store = session_store()
        state = store.read(found['parking_session'], 'parking')
        payload = {**state['payload'], 'candidate_version': 2, 'candidates': []}
        store.update(found['parking_session'], 'parking', state['version'], payload)
        return {'simulation': False, 'route': {'mode': 'walking', 'distance_m': 180,
                'observed_at': '2026-11-28T09:00:00Z'}}

    monkeypatch.setattr(gateway, 'backend', refresh_during_route)
    assert client.post('/parking-plan', headers=HEADERS, json={
        'parking_session': found['parking_session'], 'candidate_version': 1,
        'parking_id': 'P1'}).status_code == 409
