"""Select a saved parking candidate and return both navigation legs."""
from copy import deepcopy
from urllib.parse import urlencode

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .amap_models import Coordinate, HospitalPoi, ParkingCandidate, MapRoute, RouteRequest
from .agentarts_state import StateConflict, session_store


class ParkingResume(BaseModel):
    model_config = ConfigDict(extra='forbid')
    parking_session: str = Field(pattern=r'^[A-Za-z0-9_-]{43}$')


class ParkingPlan(ParkingResume):
    candidate_version: int = Field(ge=1)
    parking_id: str = Field(min_length=1, max_length=100)


def navigation(point, name, *, mode, origin=None):
    query = {'to': f"{point['longitude']},{point['latitude']},{name}",
             'mode': mode, 'src': 'CareGuide'}
    if origin:
        query['from'] = f"{origin['longitude']},{origin['latitude']},停车地点"
    return 'https://uri.amap.com/navigation?' + urlencode(query)


def state_error(exc):
    raise HTTPException(409 if isinstance(exc, StateConflict) else 404,
                        {'code': 'state_conflict' if isinstance(exc, StateConflict) else 'session_expired',
                         'retryable': False, 'message': str(exc)}) from exc


def save_candidates(data, *, hospital_id, parking_session=None, previous=None):
    value = deepcopy(data)
    try:
        if value.get('simulation') is not False:
            raise ValueError('Real parking search cannot contain synthetic data')
        hospital = HospitalPoi.model_validate(value['hospital'])
        if hospital.hospital_id != hospital_id:
            raise ValueError('Hospital mismatch')
        candidates = [ParkingCandidate.model_validate(item) for item in value['candidates']]
        ids = [item.parking_id for item in candidates]
        if len(ids) != len(set(ids)) or any(i.startswith('SIM-') for i in ids):
            raise ValueError('Invalid parking identities')
        value['hospital'] = hospital.model_dump(mode='json')
        value['candidates'] = [item.model_dump(mode='json') for item in candidates]
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise HTTPException(502, {'code': 'invalid_parking_response', 'retryable': False,
                                 'message': '院区或停车资料不完整，未更新原有选择，请重新查询。'}) from exc
    for item in value['candidates']:
        point = item.get('entrance_location') or item['location']
        Coordinate.model_validate(point)
        item['driving_url'] = navigation(point, item['name'], mode='car')
    value['candidate_version'] = previous['payload']['candidate_version'] + 1 if previous else 1
    value['selected_parking_id'] = None
    store = session_store()
    try:
        state = (store.update(parking_session, 'parking', previous['version'], value, ttl_seconds=600)
                 if previous else store.create('parking', value, ttl_seconds=600))
    except (LookupError, StateConflict) as exc:
        state_error(exc)
    return present(state)


def present(state):
    return {**state['payload'], 'parking_session': state['token'], 'expires_at': state['expires_at'],
            'session_notice': '仅在本次对话保留此凭据，不向用户展示；候选十分钟内有效。',
            'next_action': '用户选定停车场后调用selectParkingAndPlan；已完成的其他任务不要重新执行。'}


def resume(token):
    try:
        return present(session_store().read(token, 'parking'))
    except LookupError as exc:
        state_error(exc)


async def plan(request, backend):
    store = session_store()
    try:
        state = store.read(request.parking_session, 'parking')
        data = state['payload']
        if data['candidate_version'] != request.candidate_version:
            raise StateConflict('停车候选已更新，请重新选择')
        selected = next((p for p in data['candidates'] if p['parking_id'] == request.parking_id), None)
        if selected is None:
            raise StateConflict('该停车场不属于当前院区候选，请重新选择')
    except (LookupError, StateConflict) as exc:
        state_error(exc)
    hospital = data['hospital']
    origin = selected.get('entrance_location') or selected['location']
    destination = hospital.get('entrance_location') or hospital['location']
    route_request = RouteRequest(origin=origin, destination=destination, mode='walking')
    result = {'status': 'completed', 'parking_id': selected['parking_id'], 'parking_name': selected['name'],
              'hospital': hospital, 'driving_url': navigation(origin, selected['name'], mode='car'),
              'walking_url': navigation(destination, hospital['name'], mode='walk', origin=origin),
              'destination_basis': 'hospital_entrance' if hospital.get('entrance_location') else 'hospital_poi',
              'wheelchair_verified': False, 'walking_route': None,
              'notice': '未核验实时余位、入口可通行性及无障碍状态；院区定位点不能替代真实门诊入口。'}
    try:
        payload = await backend('POST', '/map/routes', json=route_request.model_dump())
        if not isinstance(payload, dict) or payload.get('simulation') is not False:
            raise ValueError('Synthetic route cannot be used for real navigation')
        route = MapRoute.model_validate(payload['route']).model_dump(mode='json')
        if route['mode'] != 'walking' or route['distance_m'] < 0:
            raise ValueError('Invalid walking route')
        route.pop('polyline', None)
        for step in route.get('steps', []):
            step.pop('polyline', None)
        result['walking_route'] = route
    except HTTPException as exc:
        result.update(status='partial_completed', walking_error={
            'code': 'walking_route_unavailable', 'retryable': exc.status_code in {502, 503, 504},
            'message': '步行路线暂不可用，驾车链接已保留；请在地图核对步行路线。'})
    except (ValueError, KeyError, TypeError) as exc:
        result.update(status='partial_completed', walking_error={
            'code': 'invalid_walking_response', 'retryable': False,
            'message': '地图返回的步行路线无效，驾车链接已保留，请在地图核对。'})
    try:
        store.update(request.parking_session, 'parking', state['version'],
                     {**data, 'selected_parking_id': selected['parking_id'], 'last_plan': result})
    except (LookupError, StateConflict) as exc:
        state_error(exc)  # Never publish a result after another query replaced its coordinates.
    # Carry continuation metadata in the tool response, not in persisted payloads.
    return {**result, 'parking_session': request.parking_session,
            'candidate_version': request.candidate_version}
