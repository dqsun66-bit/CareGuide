"""Explicit current-turn execution for the conversational workflow.

The workflow keeps a signed, session-bound continuation, never old user tasks.
The continuation includes bounded recent dialogue and grounded task state.
"""
import base64
import hashlib
import hmac
import json
import logging
import os
import re
import time
from typing import Literal
from urllib.parse import quote, urlsplit

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import agentarts_memory, agentarts_parking, official_registration
from .agentarts_destination import (CAMPUS_PROMPT, CITY_PROMPT, HOSPITAL_PROMPT, MAIN_CAMPUS,
                                    OTHER_REGISTRATION, address_matches, campus_notice, city_notice, explicit_city, hospital_notice)
from .agentarts_judge import JudgeOperation, judge_operation, open_session
from .amap_models import HospitalPoi, is_campus_destination
from .medical_triage import (evaluate_medical_triage, update_headache_event,
                            headache_danger_mentioned)


class Decision(BaseModel):
    model_config = ConfigDict(extra='forbid')
    kind: Literal['greeting', 'hospital', 'registration', 'parking', 'select', 'resume',
                  'judge_start', 'judge', 'knowledge', 'clarify']
    hospital_query: str = Field(default='', max_length=100)
    city: str = Field(default='泰州', max_length=50)
    limit: int = Field(default=3, ge=1, le=3)
    index: int | None = Field(default=None, ge=1, le=50)
    operation: Literal['', 'overview', 'slots', 'book', 'reschedule', 'cancel', 'confirm',
                       'reject', 'appointments', 'handoffs', 'handle', 'resolve',
                       'submissions', 'approve', 'decline', 'publish', 'evaluate'] = ''
    item_id: str = Field(default='', max_length=100)
    slot_id: str = Field(default='', max_length=100)


class TurnRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    query: str = Field(min_length=1, max_length=2000)
    conversation_id: str = Field(min_length=1, max_length=100)
    user_id: str = Field(min_length=1, max_length=100)
    state: str = Field(default='', max_length=64000)
    decision: str = Field(default='', max_length=5000)


def _key():
    key = os.environ.get('CAREGUIDE_AGENTARTS_KEY', '')
    if not key:
        raise HTTPException(503, '任务状态签名尚未配置')
    return key.encode()


def encode_state(request, payload, *, expires=None):
    raw = json.dumps({'user': request.user_id, 'conversation': request.conversation_id,
                      'expires': time.time() + 3600 if expires is None else expires, 'data': payload},
                     ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()
    body = base64.urlsafe_b64encode(raw).rstrip(b'=')
    encoded = (body + b'.' + hmac.new(_key(), body, hashlib.sha256).hexdigest().encode()).decode()
    if len(encoded) > 64000:
        raise HTTPException(502, '任务状态过大，未更新当前任务，请缩小查询范围。')
    return encoded


def decode_state(request):
    return _load_state(request)[0]


def _load_state(request):
    if not request.state:
        return {}, None
    try:
        body, signature = request.state.encode().rsplit(b'.', 1)
        expected = hmac.new(_key(), body, hashlib.sha256).hexdigest().encode()
        if not hmac.compare_digest(signature, expected):
            raise ValueError('Invalid signature')
        value = json.loads(base64.urlsafe_b64decode(body + b'=' * (-len(body) % 4)))
        if (value['user'] != request.user_id or value['conversation'] != request.conversation_id
                or not isinstance(value['data'], dict)):
            raise ValueError('Wrong context')
        if value['expires'] <= time.time():
            if (re.search(r'重新(?:开始.*(?:演示|模拟)|查询.*停车)', request.query)
                    and not re.search(r'不|别|勿|莫|如果|假如|是否|能否|如何|怎么|之前|以后|取消', request.query)):
                return {}, None  # Only an authentic, same-session expired state may be reset.
            raise ValueError('Expired context')
        return value['data'], value['expires']
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(409, '当前任务状态无效或已过期，请明确重新查询或开始演示；不会重做旧操作。') from exc


def _normalize(text):
    return re.sub(r'[\W_]+', '', text)


# Only an unambiguous affirmative choice can generate a route.
_ORDINAL = r'(?!一(?:个|家|项|条))第?(?:[1-9][0-9]?|[一二三四五六七八九十])(?:个|家|项|条|号)?'
_CHOICE = re.compile(rf'(?:请|那就|那|我)?(?:改选|改成|换成|换到|换|选择|选|要|就选)?'
                     rf'(?P<ordinal>{_ORDINAL})(?:停车场|院区)?')
_REJECTED_CHOICE = rf'(?:(?:我)?(?:不要|别|不想|不是|不|不考虑)(?:选|去)?{_ORDINAL}|{_ORDINAL}(?:太远了?|不要了?|不合适|不方便))'


def _choice_number(query):
    text = re.sub(r'\s+', '', query).rstrip('。！!')
    parts = re.fullmatch(rf'{_REJECTED_CHOICE}[，,。；;]?((?:(?:还是|那就)?(?:改选|改成|换成|选择|选)|是)?第.+)', text)
    if parts:
        text = re.sub(r'^(?:还是|那就|是)', '', parts[1])
    choice = _CHOICE.fullmatch(text)
    if not choice:
        return None
    number = re.search(r'[0-9]+|[一二三四五六七八九十]', choice['ordinal'])[0]
    return int(number) if number.isdigit() else '一二三四五六七八九十'.index(number) + 1


def _hospital_navigation_request(query):
    """Recognize explicit navigation only; model indices never authorize a choice."""
    text = re.sub(r'\s+', '', query).rstrip('。！!？?')
    prefix = r'(?:请)?(?:帮我|给我)?'
    choice = re.fullmatch(prefix + rf'导航(?:到|去)?(?P<ordinal>{_ORDINAL})(?:医院|院区)', text)
    if choice:
        return _choice_number(choice['ordinal'])
    if re.fullmatch(prefix + r'(?:导航(?:到|去)?(?:这家医院|该医院|这个院区)?|'
                    r'(?:这家医院|该医院|这个院区)(?:怎么)?导航)(?:呢|吧)?', text):
        return 0
    return None


def _navigate_hospital(request, state, number):
    phase = state.get('phase')
    selecting = number > 0
    if selecting:
        hospitals = state.get('campuses', []) if phase in {'hospital_list', 'campus'} else []
        if not 1 <= number <= len(hospitals):
            return _reply(request, state, '请先查询医院，再按当前医院列表中的编号导航；停车场编号不能用来选择医院。')
        hospital = hospitals[number - 1]
    elif phase in {'hospital_selected', 'parking'}:
        if phase == 'parking' and not re.search(r'医院|院区', request.query):
            return _reply(request, state, '请说明导航到当前医院，还是恢复刚才的停车路线。')
        hospital = state.get('hospital')
    else:
        return _reply(request, state, '请先查询并确认要去的医院；可回复当前医院列表中的“导航第一个医院”。')
    try:
        hospital = HospitalPoi.model_validate(hospital).model_dump(mode='json')
        if not is_campus_destination(hospital['name']):
            raise ValueError('Not a hospital destination')
    except (ValueError, TypeError):
        return _reply(request, state, '当前医院位置资料不完整，请重新查询医院后再导航。')
    if selecting:
        _clear_destination(state)
        _clear_parking(state)
        state.update(hospital=hospital, phase='hospital_selected')
    point = hospital.get('entrance_location') or hospital['location']
    url = agentarts_parking.navigation(point, hospital['name'], mode='car')
    answer = (f"已确认 **{hospital['name']}**（{hospital['address']}）。\n\n"
              f"[驾车到医院]({url})\n\n"
              '导航使用地图标注位置；真实门诊入口和无障碍通行情况未核验，请以院方和现场指引为准。'
              '\n\n需要先停车，可继续问“这家医院附近怎么停车”。')
    return _reply(request, state, answer, 'navigation')


def _parking_list(data, limit):
    lines = [f"已确认院区：{data['hospital']['name']}（{data['hospital']['address']}）。"]
    for index, item in enumerate(data['candidates'][:limit], 1):
        distance = item.get('distance_to_hospital_m')
        text = f'地图标注距院区约 {distance} 米' if distance is not None else '地图距离未知'
        lines.append(f"{index}. **{item['name']}**\n   {text} · [驾车导航]({item['driving_url']})")
    if not data['candidates']:
        lines.append('当前范围未查询到停车场，请确认院区或扩大查询范围。')
    elif min(limit, len(data['candidates'])) == 1:
        lines.append('回复“选第一个”，可同时获取驾车和停车后步行路线。')
    else:
        lines.append('回复“选第一个”或“选第二个”，可同时获取驾车和停车后步行路线。')
    lines.append('实时余位和无障碍可通行性未核验，请以现场为准。')
    return '\n\n'.join(lines)


def _route_answer(result):
    text = [f"已选定 **{result['parking_name']}**。",
            f"[驾车去停车场]({result['driving_url']})",
            f"[停车后步行到院区]({result['walking_url']})"]
    route = result.get('walking_route')
    if route:
        text.append(f"地图步行路线约 {route['distance_m']} 米，预计 {route.get('duration_seconds', '未知')} 秒。")
    else:
        text.append('步行路线暂未查询成功，驾车链接已保留；请在地图核对。')
    text.append(result.get('notice', '入口和无障碍可通行性未核验，请以现场为准。'))
    return '\n\n'.join(text)


def _knowledge_answer(result):
    """Present retrieved excerpts without exposing backend/debug envelopes."""
    from datetime import date, datetime

    def source_date(value, *, timestamp=False):
        if not isinstance(value, str) or len(value) > 32:
            return None
        pattern = r'[0-9]{4}-[0-9]{2}-[0-9]{2}'
        if timestamp:
            pattern += (r'T(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]'
                        r'(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])')
        if not re.fullmatch(pattern, value):
            return None
        try:
            if timestamp:
                return datetime.fromisoformat(value.replace('Z', '+00:00')).date().isoformat()
            return date.fromisoformat(value).isoformat()
        except ValueError:
            return None

    unavailable = '知识资料服务暂不可用，请稍后重试；本轮未获取到可用资料。'
    if not isinstance(result, dict) or not isinstance(result.get('results'), list):
        return unavailable
    if result.get('status') == 'not_covered' and not result['results']:
        return '未检索到适用资料，请补充医院、院区或具体问题；不要据此推断院方流程。'
    if result.get('status') == 'source_unavailable' or result.get('success') is not True:
        return unavailable
    lines = []
    for item in result['results'][:3]:
        if not isinstance(item, dict):
            continue
        content = item.get('content') or item.get('text') or item.get('summary')
        if not isinstance(content, str) or not content.strip():
            continue
        # Treat retrieved content as quoted data, never generated instructions or markup.
        excerpt = content.strip()[:1200]
        excerpt = re.sub(r'([\\`*_{}\[\]<>()#!|])', r'\\\1', excerpt)
        lines.append('资料摘录：\n' + '\n'.join('> ' + line for line in excerpt.splitlines()))
        citation = item.get('citation') if isinstance(item.get('citation'), dict) else {}
        source = item.get('source') if isinstance(item.get('source'), dict) else {}
        url = item.get('source_url') or item.get('url') or citation.get('url') or source.get('url')
        try:
            parsed = urlsplit(url) if isinstance(url, str) else None
            valid = (parsed and parsed.scheme in {'http', 'https'} and parsed.hostname
                     and not parsed.username and not parsed.password
                     and not any(ord(c) < 33 for c in url))
        except ValueError:
            valid = False
        if valid:
            lines.append(f"[查看来源]({quote(url, safe=':/?=&%+#@;,~!$*-._')})")
        else:
            lines.append('该条资料未提供可用来源链接，请向院方核对。')
        scope = item.get('scope')
        if (isinstance(scope, dict) and isinstance(item.get('source'), dict)
                and all(isinstance(scope.get(key), str) and scope[key]
                        for key in ('hospital_id', 'campus_id', 'category'))):
            published = source_date(source.get('published_at'))
            reviewed = source_date(source.get('reviewed_at'), timestamp=True)
            deadline = source_date(source.get('valid_until'))
            lines.append('；'.join((
                f'来源发布：{published}' if published else '发布日期未标注',
                f"资料复核：{reviewed or '未标注'}",
                f"资料复核期限：{deadline or '未标注'}",
            )))
        if citation.get('review_status') == 'open_dataset_unreviewed':
            lines.append('资料层级：开放研究数据，未经临床审核。')
    if not lines:
        return '未检索到适用资料，请补充医院、院区或具体问题；不要据此推断院方流程。'
    return '以下为检索资料摘录，请核对适用院区和来源：\n\n' + '\n\n'.join(lines)


def _summary(value, depth=0):
    """Bound model-visible synthetic choices without retaining large result bodies."""
    if depth > 5:
        return None
    if isinstance(value, dict):
        return {str(k)[:100]: _summary(v, depth + 1) for k, v in list(value.items())[:20]
                if k not in {'content', 'records', 'sources', 'bundle', 'history', 'payload'}}
    if isinstance(value, list):
        return [_summary(item, depth + 1) for item in value[:10]]
    return value[:300] if isinstance(value, str) else value


def _demo_answer(operation, value):
    lines = ['以下为独立合成演示，不是真实医院预约或审核。']
    if operation == 'overview':
        lines.append('可以查看合成号源并模拟预约、改期、取消；也可以体验咨询处理、知识审核和停车重规划评测。请说明要体验哪一项。')
    elif operation == 'slots':
        doctors = {d['id']: d['name'] for d in value.get('doctors', [])}
        for i, slot in enumerate(value.get('slots', []), 1):
            lines.append(f"{i}. {slot['department']} · {doctors.get(slot['practitioner_id'], '合成医生')}\n"
                         f"   合成时段：{slot['start']}\n   号源编号：{slot['id']}")
        lines.append('可回复“模拟预约第一个号源”。确认提议后才会写入合成预约。')
    elif operation == 'evaluate':
        lines.extend(f"{'通过' if passed else '未通过'}：{name}" for name, passed in value.get('checks', {}).items())
        lines.append('该结果仅覆盖停车重规划合成用例，不代表所有功能或真实停车余位通过验收。')
    else:
        records = value if isinstance(value, list) else [value]
        if not records:
            lines.append('当前没有对应合成记录。')
        status_names = {'pending_confirmation': '待确认，尚未执行', 'completed': '已完成',
                        'rejected': '已拒绝', 'pending': '待审核', 'reviewed': '审核通过',
                        'published': '已发布', 'in_progress': '处理中', 'resolved': '已结案',
                        'booked': '已预约', 'cancelled': '已取消', 'failed': '执行失败',
                        'reconciling': '结果待核对，未重新提交', 'executing': '正在执行',
                        'needs_clarification': '需要补充信息'}
        for i, item in enumerate(records[:10], 1):
            if not isinstance(item, dict):
                continue
            status = status_names.get(item.get('status'), '状态待核对')
            identity = item.get('id', '')
            lines.append(f'{i}. 合成记录 {identity}：{status}')
            for key, label in [('summary', '咨询摘要'), ('message', '说明'), ('slot_id', '号源编号'), ('start', '时段')]:
                if item.get(key):
                    lines.append(f"   {label}：{str(item[key])[:500]}")
            arguments = item.get('arguments', {})
            for key, label in [('slot_id', '拟操作号源'), ('appointment_id', '拟操作预约')]:
                if arguments.get(key):
                    lines.append(f"   {label}：{arguments[key]}")
    return '\n\n'.join(lines)


def _authorize_demo(query, operation, decision, state):
    patterns = {'book': '预约|挂号', 'reschedule': '改期|改签|变更预约',
                'cancel': '取消预约|取消挂号', 'reject': '拒绝|不确认|撤销提议',
                'approve': '审核通过|通过审核', 'decline': '审核驳回|驳回审核|拒绝审核',
                'publish': '发布', 'handle': '受理|处理咨询', 'resolve': '结案|标记.*已解决'}
    if operation not in patterns:
        return
    if operation == 'reject' and not re.fullmatch(r'(?:请)?(?:拒绝|撤销提议|不确认)(?:当前提议|本次提议)?[。！! ]*', query):
        raise HTTPException(409, '请明确回复“拒绝”或“不确认”，没有更改待确认提议。')
    if (not re.search(patterns[operation], query)
            or re.search('如何|怎么|是否|能否|之前|以后|如果|别', query)
            or (operation != 'reject' and re.search('不|没|无|勿|莫|未|拒绝', query))):
        raise HTTPException(409, '本轮未明确要求该模拟操作，没有更改演示数据。')
    # Targets must come from the last displayed synthetic result, not model guesses.
    known = json.dumps(state.get('demo_context', {}), ensure_ascii=False)
    for item in (decision.item_id, decision.slot_id):
        if item and json.dumps(item, ensure_ascii=False) not in known:
            raise HTTPException(409, '操作目标不在已展示的合成资料中，请先查询对应列表。')


async def _find_parking(state, hospital, decision, backend):
    token, prior = state.get('parking_session'), None
    if token:
        try:
            prior = agentarts_parking.session_store().read(token, 'parking')
        except LookupError:
            token = None  # An explicit new search may replace an expired capability.
    data = await backend('GET', f"/map/hospitals/{hospital['hospital_id']}/parking",
                         params={'radius_m': 1000})
    found = agentarts_parking.save_candidates(data, hospital_id=hospital['hospital_id'],
                                             parking_session=token, previous=prior)
    state.pop('visit_campus', None)
    state.pop('registration_hospital',None)
    state.update(parking_session=found['parking_session'], hospital=hospital,
                 phase='parking', choices=[{'name': p['name']} for p in found['candidates'][:decision.limit]],
                 displayed_count=min(decision.limit, len(found['candidates'])),
                 candidate_version=found['candidate_version'],
                 parking_ids=[p['parking_id'] for p in found['candidates'][:decision.limit]])
    state.pop('selected_index', None)
    state.pop('selected_name', None)
    state.pop('campuses', None)
    return _parking_list(found, decision.limit)


_DESTINATION_KEYS = ('pending_destination', 'destination_limit', 'destination_scope', 'destination_city', 'destination_topic', 'pending_visit',
                     'visit_read_scope')


def _clear_destination(state):
    for key in _DESTINATION_KEYS:
        state.pop(key, None)


def _remember_destination(state, query, decision, city=''):
    # Save only task attributes. Never put the user's original message into memory.
    state['pending_visit'] = _combined_request(query)
    scope = campus_notice(query.replace('台州', '泰州').replace('浙江', '江苏'))
    topic = '挂号资料'
    if re.search('材料|携带|证件|带什么', query):
        topic = '挂号需要哪些材料'
    elif '取号' in query:
        topic = '怎么取号'
    elif re.search('手机|微信|小程序', query):
        topic = '怎么用手机挂号'
    state.update(pending_destination=decision.kind, destination_limit=decision.limit, destination_city=city,
                 destination_scope='main' if not scope else 'hospital' if scope == CAMPUS_PROMPT else 'unknown',
                 destination_topic=topic)


def _destination_followup(state, query):
    """Return (resolved text, decision, clarification) for an answer to our pending question."""
    kind = state.get('pending_destination')
    if kind not in {'registration', 'parking'}:
        return None
    text = re.sub(r'^(?:我要去|我去|是的[，,]?|是|去)', '', query.strip().rstrip('。！!')).strip()
    limit = state.get('destination_limit', 3)
    city = state.get('destination_city', '')
    scope = state.get('destination_scope', 'unknown')
    if re.fullmatch(r'(?:江苏省?)?泰州市?|(?:浙江省?)?台州市?', text):
        city = '泰州' if '泰州' in text else '台州'
        state['destination_city'] = city
        if city == '台州' and kind == 'registration':
            _clear_destination(state)
            return '', None, OTHER_REGISTRATION
        if city == '台州' or scope != 'main':
            prompt = CAMPUS_PROMPT if city == '泰州' and scope == 'hospital' else '请补充目标医院的全名和院区。'
            return '', None, prompt
        text = MAIN_CAMPUS
    if city == '泰州' and scope in {'main', 'hospital'} and text in {'总院', '总院区', '本部'}:
        text = MAIN_CAMPUS
    if text in {MAIN_CAMPUS, '江苏泰州总院区', '江苏泰州市人民医院总院', '泰州市人民医院总院区',
                '南京医科大学附属泰州人民医院总院区'}:
        if text == '江苏泰州总院区' and scope == 'unknown':
            return '', None, HOSPITAL_PROMPT
        target = MAIN_CAMPUS + '（太湖路366号）'
        name = '泰州市人民医院'
        city = '泰州'
    elif (city or kind == 'registration') and re.fullmatch(r'[\u4e00-\u9fffA-Za-z0-9·（）()]{2,55}(?:医院|卫生院)(?:总院区?|本部|[东南西北]院区)?', text) and not re.search(
            r'挂号|预约|停车|取消|不是|不要|不去|如果|还是|或者', text):
        prefix = {'台州': '浙江台州', '泰州': '江苏泰州'}.get(city, '')
        target = (prefix + ' ' + text).strip()
        name = text
    else:
        return None
    topic = '周边停车' if kind == 'parking' else state.get('destination_topic', '挂号资料')
    if state.get('pending_visit'):
        topic += '，周边停车'
    return target + ' ' + topic, Decision(kind=kind, city=city, hospital_query=name, limit=limit), ''


_HOSPITAL_REFERENCE = re.compile(r'这家医院|该医院|这个医院|这所医院|该院|这个院区|刚才那家医院|刚才的医院')


def _implicit_registration(query):
    text = _HOSPITAL_REFERENCE.sub('',query)
    text = re.sub(r'请|麻烦|给我|帮我|发我|提供|告诉我|查询|查|一下|下|怎么|如何|用|手机|微信|的|吧|[，,。?!！？\s]', '',text)
    # Accept conversational wrappers, but leave negations and new hospital names intact.
    text = re.sub(r'^(?:那么|那)?(?:能不能|可不可以|可以|能|我想)?', '',text)
    text = re.sub(r'(?:呢|吗|呀|啊)$', '',text)
    return text in {'挂号','挂号链接','挂号入口','挂号网址','挂号方式','挂号流程','挂号方法',
                    '预约','预约链接','预约入口','预约挂号','预约挂号链接','预约挂号入口','预约挂号网址','取号'}


def _registration_target(state,query):
    if not (_implicit_registration(query) or _guide_reference(query)):
        return None
    if state.get('visit_campus') == MAIN_CAMPUS:
        return {'name':MAIN_CAMPUS,'address':'太湖路366号'}
    if state.get('phase')=='registration' and state.get('registration_hospital'):
        return state['registration_hospital']
    hospital=state.get('hospital')
    if not hospital or not is_campus_destination(hospital.get('name','')):
        return None
    if state.get('phase') in {'parking','hospital_selected'}:
        return hospital
    # Repair old continuations where a shorthand link request had already prompted for the name.
    recent=state.get('dialogue',{}).get('recent',[])
    if (state.get('phase')=='registration' and state.get('pending_destination')=='registration'
            and state.get('destination_scope')=='unknown' and len(recent)>=2
            and _implicit_registration(recent[-1]['user'])
            and recent[-2].get('task') in {'parking','select','resume','hospital'}
            and hospital['name'] in recent[-2].get('assistant','')):
        return hospital
    return None


def _guide_reference(query):
    if not _HOSPITAL_REFERENCE.search(query):
        return False
    remainder = _HOSPITAL_REFERENCE.sub('', query)
    return (bool(re.search(r'挂号|预约|材料|证件|携带|带什么|取号|退号|报告查询|'
                           r'(?:查询|查看|查)(?:检验|检查)?报告|'
                           r'(?:检验|检查)?报告(?:怎么|如何)(?:查询|查看|查)', remainder))
            and not re.search(r'医院|院区|路|街|巷|大道|地址|门牌|不是|不去|不要|不用|不需要|不想|取消查询|如果|假如|假设|模拟|合成', remainder))


def _registration_answer(result):
    return result.get('message') or '\n\n'.join(
        f"{item['content']}\n\n[医院官网来源]({item['url']})" for item in result['evidence']
    ) or '当前没有检索到匹配的医院官方资料，请向医院确认。'


def _hospital_lookup_query(query):
    # Resolve a plain place lookup even when an older classifier labels it as parking.
    if re.search(r'停车|车位|导航|路线|开车|挂号|预约|取号|材料|症状|发烧|发热|不舒服|应该|什么|怎么|如何|推荐|建议|疼|痛|药|模拟|演示|不要|取消', query):
        return None
    text = query.strip().rstrip('。！？?!')
    text = re.sub(r'^(?:请)?(?:帮我)?(?:查询|查找|查|找)(?:一下|下)?\s*', '', text)
    text = re.sub(r'(?:有哪[些几]家?|在(?:哪|哪里)|的地址|地址|位置)$', '', text)
    if re.fullmatch(r'[\u4e00-\u9fffA-Za-z0-9·（）()]{1,90}(?:医院|院区)', text):
        return text
    return None


def _combined_request(query):
    return (bool(re.search(r'挂号|取号|预约流程|就诊材料', query))
            and bool(re.search(r'停车|车位|停哪里', query))
            and not re.search(r'(?:不要|不用|不需要|不|取消)(?:再|查询|查|办理)?(?:挂号|停车|车位)|'
                              r'(?:挂号|停车)(?:不需要|不用|不要)|假如|如果', query))


def _requested_limit(query, default):
    match = re.search(r'(?:前|列|给(?:我)?)([一二两三123])(?:个|家|项)', query)
    if not match:
        return default
    return {'一':1, '二':2, '两':2, '三':3}.get(match[1]) or int(match[1])


def _read_correction(state, query):
    """Handle narrow current-turn withdrawals before a classifier can reuse a task."""
    text = re.sub(r'\s+', '', query).rstrip('。！!')
    if re.fullmatch(r'(?:请)?(?:(?:不是|不去)(?:这家|这个)(?:医院|院区)?[，,]?'
                    r'换(?:另一?|一)(?:个|家)(?:医院|院区)?|换(?:另一?|一)(?:个|家)(?:医院|院区))', text):
        # Keep only the capability for an explicitly requested old-route resume.
        token = state.get('parking_session')
        _clear_parking(state)
        _clear_destination(state)
        if token:
            state['parking_session'] = token
        state['phase'] = 'destination_pending'
        return '已清除当前医院选择。请提供要换去的医院全名、城市或院区，再说明本次需要查询的事项。'
    cancel = (re.fullmatch(r'(?:请)?(?:不要|不用|别|不想|不需要)(?:再)?(?:查(?:询)?|给我|提供)?'
                          r'(?:这家医院的)?(?:挂号(?:资料|入口|链接)?|停车(?:查询|资料|路线|场)?|车位)(?:了)?', text)
              or re.fullmatch(r'(?:请)?(?:取消|停止|结束)(?:本次|当前|这次)?'
                              r'(?:挂号|停车|车位)(?:资料)?(?:查询|查找)', text))
    if cancel:
        _clear_destination(state)
        state.pop('care_visit_pending', None)
        state['phase'] = 'request_cancelled'
        return '已停止本次资料查询。请说明接下来需要的帮助。'
    return ''


async def _combined_visit(request, query, backend, registration, decision, hospital_guide=None):
    from copy import deepcopy
    original = decode_state(request)
    bound_hospital = (_registration_target(original, '这家医院怎么挂号') if _HOSPITAL_REFERENCE.search(query)
                      and not re.search(r'医院|院区|路|街|巷', _HOSPITAL_REFERENCE.sub('', query)) else None)
    def partial(result):
        continued = decode_state(request.model_copy(update={'state': result['state']}))
        task = continued.get('dialogue', {}).get('recent', [{}])[-1].get('task', 'clarify')
        if 'dialogue' in original:
            continued['dialogue'] = deepcopy(original['dialogue'])
        else:
            continued.pop('dialogue', None)
        return _reply(request, continued, result['answer'], task)
    first_request = request.model_copy(update={'query':query, 'decision': Decision(kind='registration').model_dump_json()})
    first = await run(first_request, backend, registration, present_read_errors=True, compose_visit=False,
                      hospital_guide=hospital_guide)
    state = decode_state(request.model_copy(update={'state':first['state']}))
    recent = state.get('dialogue', {}).get('recent', [])
    if recent and recent[-1].get('task') == 'read_failed' and state.get('visit_campus') != MAIN_CAMPUS and not bound_hospital:
        return partial(first)
    if not state.get('registration_hospital') and campus_notice(query) and not official_registration.for_question(query) and not bound_hospital:
        return partial(first)
    # An explicit destination stays valid even when its registration guide is unavailable.
    if not state.get('registration_hospital'):
        if bound_hospital:
            if bound_hospital.get('hospital_id') and bound_hospital.get('location'):
                state.update(registration_hospital=bound_hospital, hospital=bound_hospital, phase='hospital_selected')
                state.pop('visit_campus', None)
            elif bound_hospital['name'] == MAIN_CAMPUS:
                state.update(visit_campus=MAIN_CAMPUS, phase='registration')
            else:
                state.update(registration_hospital=bound_hospital, phase='registration')
                state.pop('visit_campus', None)
        else:
            state.update(visit_campus=MAIN_CAMPUS, phase='registration')
    second_request = request.model_copy(update={
        'query':'这家医院附近怎么停车',
        'decision':Decision(kind='parking',limit=_requested_limit(query,decision.limit)).model_dump_json(),
        'state':encode_state(request,state)})
    second = await run(second_request,backend,registration,present_read_errors=True,compose_visit=False,
                       hospital_guide=hospital_guide)
    state = decode_state(request.model_copy(update={'state':second['state']}))
    if 'dialogue' in original:
        state['dialogue'] = deepcopy(original['dialogue'])
    else:
        state.pop('dialogue',None)
    answer = '挂号指引\n\n' + first['answer'] + '\n\n出行与停车\n\n' + second['answer']
    return _reply(request,state,answer,'visit')


def _symptom_subject(text):
    match = re.match(r'^(?:(?:那|那么|现在|目前|今天|刚刚|但是|但)[，, ]*)?'
                     r'(?:(?:我的?)?(家人|父亲|母亲|爸爸|妈妈|老人|孩子|患者)|(本人|我|他|她))', text)
    if not match:
        return None
    person = match.group(1) or match.group(2)
    return 'self' if person in {'我', '本人'} else person


async def _symptom_reply(request, state, backend):
    """Use the existing symptom gate before model routing or broad retrieval."""
    query = request.query
    triage = evaluate_medical_triage(query, [])
    prior = state.get('headache_event')
    subject = _symptom_subject(query)
    non_live = bool(re.search(r'如果|假如|假设|科普|新闻|案例|举例', query))
    if non_live and (re.match(r'^(?:如果|假如|假设)', query)
                     or not re.search(r'(?:我|本人|患者|家人)(?:现在|今天|刚刚|确实)', query)):
        state.pop('headache_event', None)
        return None
    new_event = bool(re.search(r'另一个人|换个人|另一次|上次|以前|曾经', query))
    same_subject = not (prior and subject and prior.get('subject')
                        and subject != prior['subject'])
    factual_answer = re.search(r'今天|昨天|刚刚|上午|下午|晚上|小时|逐渐|突然|轻微|较轻|中度|严重|剧烈|[0-9一二三四五六七八九十]+分|没有|无|呕吐|发热|发烧|肢体|外伤|说话|视力|意识|抽搐|颈|高热|畏光|看不见|是的|不知道|不清楚|怎么办|如何处理|怎么处理|建议呢', query)
    accepting_read_offer = bool(state.get('pending_read_options') and
                                re.fullmatch(r'是的|好的|好|都要|都需要', query.strip().rstrip('。！!')))
    pending = (prior and same_subject and not non_live and not new_event and not accepting_read_offer
               and (factual_answer or headache_danger_mentioned(query)))
    fresh_headache = triage is not None and triage.symptoms == ('headache',)
    if fresh_headache or pending:
        event_triage, event = update_headache_event(query, prior if pending else None)
        event['subject'] = subject or (prior.get('subject') if pending else None)
        administrative = re.search(r'医院|院区|停车|导航|挂号|预约|材料|报告|演示|模拟|药|取消', query)
        if fresh_headache or event_triage.status == 'emergency' or not administrative:
            triage = event_triage
        else:
            event = None
        if event and triage.status in {'needs_clarification', 'non_emergency_information'}:
            state['headache_event'] = event
        else:
            state.pop('headache_event', None)
    elif not (prior and same_subject and not non_live and not new_event and (
            accepting_read_offer or _choice_number(query) is not None or
            re.search(r'医院|院区|停车|导航|挂号|预约|材料|报告', query))):
        state.pop('headache_event', None)
    if triage is None:
        return None
    if triage.status != 'emergency' and triage.symptoms == ('headache',):
        from .actionable_care import headache_answer
        from .symptom_visit import visit_lookup
        current_hospital = _registration_target(state, '这家医院怎么挂号')
        preparing_visit = visit_lookup(query) is not None
        actionable = headache_answer(state.get('headache_event', {}), hospital=current_hospital,
                                     brief=not triage.run_rag, include_next_step=not preparing_visit)
        if actionable:
            temperature = re.search(r'(?:体温|发烧|发热)\s*([34][0-9](?:\.[0-9])?)\s*(?:°|℃|度)', query)
            if temperature:
                actionable = f'已记录你提到的体温：{temperature[1]}℃。\n\n' + actionable
            # Conditional urgent guidance is already in the sourced advice.
            # Do not ask a multi-sign yes/no question whose answer could later
            # be confused with accepting a hospital lookup offer.
            if current_hospital and not preparing_visit:
                state['pending_read_options'] = ['registration', 'parking']
            else:
                state.pop('pending_read_options', None)
            return _reply(request, state, actionable, 'knowledge')
    if not triage.run_rag:
        if triage.status == 'emergency':
            answer = ('这些描述属于需要立即线下评估的危险信号。请尽快前往急诊；'
                      '如症状正在加重、意识异常或行动困难，请联系当地急救。'
                      'CareGuide 不能代替急救或医生诊断。')
            task = 'symptom_urgent'
        else:
            answer = '\n'.join(triage.questions)
            task = ('symptom_clarify_headache' if triage.symptoms == ('headache',)
                    else 'symptom_clarify')
        return _reply(request, state, answer, task)
    # Symptom information must use care-guidance scope, never drug labels or
    # unreviewed research from the broad /search endpoint.
    topic = '头痛就诊前记录哪些信息 ' if triage.symptoms == ('headache',) else ''
    try:
        result = await backend('POST', '/tools/query', json={
            'agent': 'triage', 'tool': 'search_care_guidance',
            'arguments': {'query': (topic + query)[:1000], 'top_k': 3},
        })
    except HTTPException:
        return _reply(request, state, _knowledge_answer(None), 'knowledge')
    if not isinstance(result, dict):
        return _reply(request, state, _knowledge_answer(None), 'knowledge')
    answer = _knowledge_answer({'success': result.get('status') == 'found',
                                'status': result.get('status'), 'results': result.get('evidence')})
    return _reply(request, state, answer, 'knowledge')


async def run(request, backend, registration, *, present_read_errors=False, compose_visit=True,
              hospital_guide=None, semantic_resolver=None, visit_resolver=None):
    state = decode_state(request)
    query = request.query
    symptom_reply = await _symptom_reply(request, state, backend)
    if symptom_reply is not None:
        from .symptom_visit import add_visit_options
        return await add_visit_options(request, symptom_reply, backend, registration, hospital_guide)
    from .visit_read_intent import update_pending_tasks
    task_update = update_pending_tasks(request, state)
    if task_update is not None:
        return task_update
    correction = _read_correction(state, query)
    if correction:
        return _reply(request, state, correction)
    navigation_number = _hospital_navigation_request(query)
    if navigation_number is not None:
        return _navigate_hospital(request, state, navigation_number)
    # A trip constraint must come from the current user's statement, never from an assistant excerpt.
    for clause in re.split(r'[，,。；;！？!?]', query):
        if re.search(r'如果|假如|是否|能否|要不要|需不需要|轮椅吗|不是|并非', clause):
            continue
        if re.search(r'(?:不再(?:坐|用|使用|需要)?|不需要(?:坐|使用)?|不用|不坐|不使用)轮椅', clause):
            state['wheelchair_requested'] = False
        elif re.search(r'(?:我|家人|老人|患者)(?:今天|明天|后天|本次|这次)?(?:需要坐|需要使用|需要|得坐|坐|使用)轮椅', clause):
            state['wheelchair_requested'] = True
    if re.fullmatch(r'(?:我|这次|本次)?(?:不用|不坐|不需要|不再需要)(?:坐|使用)?轮椅(?:了)?[。！! ]*', query):
        state['wheelchair_requested'] = False
        return _reply(request, state, '已更新本次出行需求，后续按无需轮椅处理。', 'clarify')
    if compose_visit:
        from .visit_read_intent import resolve_visit_read
        visit_reply = await resolve_visit_read(request, state, backend, registration,
                                               hospital_guide, visit_resolver)
        if visit_reply is not None:
            return visit_reply
    lookup_query = _hospital_lookup_query(query)
    explicit_lookup = lookup_query and re.match(r'^(?:请)?(?:帮我)?(?:查询|查找|查|找)',query)
    followup = None if explicit_lookup else _destination_followup(state, query)
    if followup:
        query, decision, message = followup
        if message:
            return _reply(request, state, message, 'clarify')
    elif (_implicit_registration(query) or _guide_reference(query)) and (not state.get('judge_session') or re.search(r'链接|入口|网址',query)):
        decision = Decision(kind='registration')
    elif lookup_query:
        decision = Decision(kind='hospital',hospital_query=lookup_query,city='')
    elif compose_visit and _combined_request(query):
        try:
            decision = Decision.model_validate_json(request.decision)
        except ValidationError:
            decision = Decision(kind='registration')
    elif re.fullmatch(r'(?:请(?:帮我)?)?恢复(?:刚才的|上次的|之前的|当前的)?停车(?:路线|任务)[。！!]?', query):
        decision = Decision(kind='resume')
    elif (state.get('phase') in {'parking', 'campus', 'hospital_list'} and not state.get('judge_session')
          and _choice_number(query) is not None):
        decision = Decision(kind='select')
    elif (state.get('phase') in {'parking', 'campus', 'hospital_list'} and not state.get('judge_session')
          and re.fullmatch(_REJECTED_CHOICE, query.strip().rstrip('。！!'))):
        return _reply(request, state, '已保留当前选择。要换停车地点，请告诉我要选第几个。')
    else:
        try:
            decision = Decision.model_validate_json(request.decision)
        except ValidationError as exc:
            logging.getLogger(__name__).warning('workflow decision invalid: %s', exc.errors(include_input=False)[0]['type'])
            return _reply(request, state, '这次未能识别要办的事项。请写明医院和要查询的内容，例如“泰州市人民医院总院区怎么用手机挂号”。')
    kind = decision.kind
    current_read_hospital = _registration_target(state, '这家医院怎么挂号')
    can_resolve = (compose_visit and semantic_resolver and current_read_hospital
                   and not state.get('judge_session')
                   and (state.get('phase') == 'hospital_selected' or state.get('pending_read_options'))
                   and (kind == 'clarify' or len(query) <= 24)
                   and not re.search(r'医院|院区|路|街|停车|挂号|材料|报告|选|第|导航|取消|如果|假如|支付|提交|预约|确认|模拟|演示', query))
    if can_resolve:
        from .workflow_read_model import ReadPlan
        try:
            model_context = json.loads(agentarts_memory.context(state))
            model_context['current_read_hospital'] = {key: current_read_hospital.get(key, '')
                                                       for key in ('name', 'address')}
            raw_plan = await semantic_resolver(query, json.dumps(model_context, ensure_ascii=False))
            plan = ReadPlan.model_validate(raw_plan) if raw_plan is not None else None
        except Exception as exc:
            logging.getLogger(__name__).warning('Read plan rejected: %s', type(exc).__name__)
            plan = None
        if plan and plan.action == 'read':
            if re.search(r'不要|不用|不需要|不想|别查|停止', query):
                state.pop('pending_read_options', None)
                return _reply(request, state, '好的，本轮先不查这些资料，已保留你选定的医院。')
            logging.getLogger(__name__).info('Model read plan accepted: tasks=%s', ','.join(plan.tasks))
            if set(plan.tasks) == {'registration', 'parking'}:
                return await _combined_visit(request, '这家医院怎么挂号，附近怎么停车', backend,
                                             registration, decision, hospital_guide)
            normalized = '这家医院怎么挂号' if plan.tasks == ['registration'] else '这家医院附近怎么停车'
            from copy import deepcopy
            result = await run(request.model_copy(update={'query': normalized,
                'decision': Decision(kind=plan.tasks[0]).model_dump_json()}), backend, registration,
                present_read_errors=present_read_errors, compose_visit=False, hospital_guide=hospital_guide)
            continued = decode_state(request.model_copy(update={'state': result['state']}))
            if 'dialogue' in state:
                continued['dialogue'] = deepcopy(state['dialogue'])
            else:
                continued.pop('dialogue', None)
            return _reply(request, continued, result['answer'], plan.tasks[0])
        if plan and plan.action == 'decline':
            state.pop('pending_read_options', None)
            return _reply(request, state, '好的，先不查询。已保留你选定的医院，需要时可继续问。')
    if compose_visit and _combined_request(query):
        return await _combined_visit(request,query,backend,registration,decision,hospital_guide)
    try:
        return await _execute(request, state, decision, query, backend, registration, hospital_guide)
    except HTTPException as exc:
        if kind not in {'hospital', 'registration', 'parking', 'select', 'resume'}:
            raise
        if present_read_errors and isinstance(exc.detail, str) and exc.status_code in {409, 422, 502}:
            return _read_failure(request, query, state, kind, exc.detail)
        if not isinstance(exc.detail, dict):
            raise
        code = exc.detail.get('code')
        messages = {
            'upstream_unavailable': '查询服务暂时连不上，请稍后重新发送本次问题。',
            'upstream_timeout': '查询服务响应超时，请稍后重新发送本次问题。',
            'upstream_authentication': '查询服务未通过身份验证，请联系演示负责人检查接口凭据。',
            'invalid_upstream_response': '查询服务返回的资料不完整，请稍后再查。',
            'invalid_parking_response': '院区或停车资料不完整，未更新原有路线，请核对院区后重新查询。',
            'upstream_rejected': '查询服务无法处理本次请求，请核对医院和院区后再查。',
            'session_expired': '这次停车记录已失效。请发送“重新查询＋医院全名＋周边停车场”获取新路线。',
            'state_conflict': '停车候选已变更。请重新查询并按新列表选择停车场。',
        }
        if code not in messages:
            raise
        logging.getLogger(__name__).warning('workflow read failed: task=%s status=%s code=%s', kind, exc.status_code, code)
        return _read_failure(request, query, state, kind, messages[code])


def _read_failure(request, query, working_state, kind, answer):
    previous, expires = _load_state(request)
    if 'wheelchair_requested' in working_state:
        previous['wheelchair_requested'] = working_state['wheelchair_requested']
    if kind in {'hospital','parking'}:
        destination = re.sub(r'(?:这个|这家|该|同一|刚才的|上述)(?:医院|院区)', '', query)
        if re.search(r'医院|院区|浙江|江苏|台州|泰州|儋州|[路街巷道]\s*\d+号', destination):
            previous.pop('registration_hospital',None)
            previous.update(visit_campus='', phase='destination_pending')
    if kind == 'registration' and re.search('挂号|预约|就诊|材料|取号', query) and not campus_notice(query):
        # A failed lookup cannot undo the user's explicit choice of hospital.
        # Keep the old route available only through an explicit resume.
        previous.pop('registration_hospital', None)
        previous.update(visit_campus=MAIN_CAMPUS, phase='registration')
    elif kind == 'registration' and not _implicit_registration(query) and re.search(r'医院|院区', query):
        previous.pop('registration_hospital', None)
        previous.update(visit_campus='', phase='destination_pending')
    return _reply(request, previous, answer, 'read_failed', expires=expires)


def _clear_parking(state):
    for key in ('registration_hospital', 'visit_campus', 'parking_session', 'hospital', 'phase', 'choices', 'displayed_count', 'candidate_version',
                'parking_ids', 'selected_index', 'selected_name', 'campuses', 'care_visit_pending', 'visit_read_scope'):
        state.pop(key, None)


async def _execute(request, state, decision, query, backend, registration, hospital_guide=None):
    kind = decision.kind
    decision = decision.model_copy(update={'limit':_requested_limit(query,decision.limit)})
    if kind == 'registration':
        target=_registration_target(state,query)
        if hospital_guide is not None:
            reviewed = await hospital_guide(target, query)
            if not isinstance(reviewed, dict) or reviewed.get('status') not in {
                    'found', 'not_covered', 'needs_clarification', 'source_unavailable'}:
                raise HTTPException(502, {'code': 'invalid_upstream_response'})
            if reviewed.get('reason') == 'hospital_not_covered' and target is None and _HOSPITAL_REFERENCE.search(query):
                state.pop('registration_hospital', None)
                state.update(phase='destination_pending', visit_campus='')
                return _reply(request, state, '本轮医院或地址尚未确认，请提供医院全名和完整院区地址，核对后再查询。', 'clarify')
            if reviewed.get('reason') != 'hospital_not_covered':
                if reviewed['status'] == 'found' and reviewed.get('evidence') and reviewed.get('target'):
                    _clear_destination(state)
                    state.update(phase='registration', visit_campus='', registration_hospital=reviewed['target'])
                    answer = _knowledge_answer({'success': True, 'results': reviewed['evidence']})
                    return _reply(request, state, answer, 'registration')
                if target is None:
                    state.pop('registration_hospital', None)
                    state.update(phase='destination_pending', visit_campus='')
                return _reply(request, state, reviewed.get('message') or '当前院区没有可用的官方资料，请补充医院和院区。',
                              'registration')
        if target:
            _clear_destination(state)
            reviewed=official_registration.for_hospital(target)
            if reviewed:
                return _reply(request,state,
                    f"您已确认的是 **{target['name']}**（{target.get('address') or '院区待选择'}）。\n\n"
                    +_registration_answer(reviewed),'registration')
            if not hospital_notice(target['name']) and target.get('address') and address_matches('太湖路366号',target['address']):
                query=MAIN_CAMPUS+'（太湖路366号） '+_HOSPITAL_REFERENCE.sub('',query)
            else:
                if state.get('phase')=='registration':
                    state['phase']='parking' if state.get('parking_session') else 'hospital_selected'
                return _reply(request,state,
                    f"您刚才确认的是 **{target['name']}**（{target.get('address') or '地址待核对'}）。"
                    "目前还没有该院已核验的挂号链接，请通过该院官方网站或官方公众号核对预约挂号入口。",'registration')
        # Keep the old route available for an explicit resume, separately from the visit destination.
        state.pop('registration_hospital',None)
        state['visit_campus'] = ''
        state['phase'] = 'registration'
        reviewed=official_registration.for_question(query)
        if reviewed:
            _clear_destination(state)
            state['registration_hospital']=reviewed['target']
            return _reply(request,state,_registration_answer(reviewed),'registration')
    if kind in {'registration', 'parking'}:
        notice = city_notice(query, registration=kind == 'registration')
        if notice:
            if kind == 'parking':
                _clear_parking(state)
            if notice == CITY_PROMPT:
                _remember_destination(state, query, decision)
            else:
                _clear_destination(state)
            return _reply(request, state, notice)
    if kind not in {'clarify', 'greeting'}:
        _clear_destination(state)
    if kind == 'greeting':
        answer = '您好，我可以帮助查询官方挂号资料、院区停车和路线，也支持独立合成演示。请告诉我本次需要什么帮助。'
    elif kind == 'hospital':
        name = decision.hospital_query or _hospital_lookup_query(query)
        if not name or _normalize(name) not in _normalize(query):
            return _reply(request,state,'请写明城市或医院全名，我可以先查询医院位置。')
        city = decision.city.removesuffix('市')
        if city and city not in query:
            city = ''
        data = await backend('GET','/map/hospitals/search',params={'q':name,'city':city})
        if not isinstance(data,dict) or data.get('simulation') is not False or not isinstance(data.get('hospitals'),list):
            raise HTTPException(502,{'code':'invalid_upstream_response'})
        try:
            hospitals=[HospitalPoi.model_validate(item).model_dump(mode='json') for item in data['hospitals'][:10]]
        except (ValueError,TypeError) as exc:
            raise HTTPException(502,{'code':'invalid_upstream_response'}) from exc
        hospitals=[h for h in hospitals if is_campus_destination(h['name'])][:decision.limit]
        _clear_parking(state)
        state.update(phase='hospital_list',campuses=hospitals)
        if hospitals:
            answer='找到以下医院，请确认要查询哪一家：\n\n'+'\n\n'.join(
                f"{i}. **{h['name']}**\n   {h.get('city_name') or ''} {h['address']}"
                for i,h in enumerate(hospitals,1))
            answer+='\n\n资料来自高德地图。回复“选第一个”等编号确认医院，再继续查询停车。挂号入口需核对该院官方资料。'
        else:
            answer='没有找到匹配医院，请补充城市、医院全名或具体院区。'
    elif kind == 'registration':
        if not re.search('挂号|预约|就诊|材料|取号', query):
            raise HTTPException(409, '本轮没有提出挂号资料查询，未执行历史任务。')
        if len(query) > 200:
            raise HTTPException(422, '请将挂号资料问题缩短到200字以内，再重新查询。')
        notice = campus_notice(query)
        if notice:
            if notice in {HOSPITAL_PROMPT, CAMPUS_PROMPT}:
                _remember_destination(state, query, decision, city='泰州' if notice == CAMPUS_PROMPT else '')
            return _reply(request, state, notice)
        result = await registration(query)
        if result.get('evidence') and not result.get('message'):
            state['visit_campus'] = MAIN_CAMPUS
        answer = _registration_answer(result)
    elif kind == 'parking':
        if not re.search('停车|车位|停哪里|开车', query):
            raise HTTPException(409, '本轮没有提出停车查询，未执行历史任务。')
        hospital_query = decision.hospital_query
        reference = r'(?:这个|这家|这个医院的|该|同一|刚才的|上述)(?:医院|院区)'
        if re.fullmatch(reference + r'(?:附近|周边)?', hospital_query):
            hospital_query = ''
        confirmed = state.get('hospital') or {}
        if re.search(reference,query) and confirmed.get('name') and _normalize(hospital_query) in {
                _normalize(confirmed['name']), _normalize(confirmed['name'] + (confirmed.get('address') or ''))}:
            hospital_query = ''
        destination_text = re.sub(reference, '', query)
        new_destination = re.search(r'浙江|江苏|台州|泰州|儋州|医院|院区|[路街巷道]\d+号', destination_text)
        registered=state.get('registration_hospital') if state.get('phase')=='registration' else None
        if registered and not new_destination and re.search(reference,query) and (
                not hospital_query or _normalize(hospital_query) in {
                    _normalize(registered['name']),_normalize(registered['name']+registered.get('address',''))}):
            hospital_query=registered['name']
            query=registered['name']+' '+registered.get('address','')+' 周边停车'
            decision=decision.model_copy(update={'city':str(registered.get('city_name') or '').removesuffix('市')})
        use_visit = (state.get('visit_campus') == MAIN_CAMPUS and not new_destination
                     and re.search(reference, query) and hospital_query in
                     {'', MAIN_CAMPUS, '泰州市人民医院', '南京医科大学附属泰州人民医院'})
        if use_visit:
            hospital_query = '南京医科大学附属泰州人民医院'
            query = MAIN_CAMPUS + '太湖路366号 周边停车'
        if hospital_query:
            if not use_visit and _normalize(hospital_query) not in _normalize(query):
                raise HTTPException(409, '院区名称必须来自本轮原话，请重新说明目标院区。')
            data = await backend('GET', '/map/hospitals/search',
                                 params={'q': hospital_query, 'city': explicit_city(query) or decision.city})
            if not isinstance(data, dict) or data.get('simulation') is not False:
                raise HTTPException(502, '真实院区资料查询失败，未使用模拟院区。')
            try:
                if not isinstance(data.get('hospitals'), list):
                    raise ValueError('Invalid hospitals envelope')
                hospitals = [HospitalPoi.model_validate(x).model_dump(mode='json') for x in data['hospitals'][:10]]
            except (ValueError, KeyError, TypeError) as exc:
                raise HTTPException(502, '院区资料不完整，未更新当前任务，请重新查询。') from exc
            hospitals = [h for h in hospitals if is_campus_destination(h['name'])]
            city = explicit_city(query)
            if city:
                hospitals = [h for h in hospitals if not h.get('city_name') or h['city_name'].removesuffix('市') == city]
            if use_visit:
                # A name or address conflict must never silently switch a confirmed destination.
                hospitals = [h for h in hospitals if h['name'] in {hospital_query, '泰州市人民医院',
                             hospital_query + '总院区', '泰州市人民医院总院区'} and address_matches(query, h['address'])]
            at_address = [h for h in hospitals if address_matches(query, h['address'])]
            if at_address:
                hospitals = at_address
            explicit = [h for h in hospitals if _normalize(h['name']) in _normalize(hospital_query)]
            if len(explicit) == 1:
                hospitals = explicit
        elif (state.get('hospital') and is_campus_destination(state['hospital'].get('name', ''))
              and 'visit_campus' not in state and not new_destination):
            hospitals = [state['hospital']]
        else:
            hospitals = []
        if len(hospitals) == 1 and address_matches(query, hospitals[0]['address']):
            answer = await _find_parking(state, hospitals[0], decision, backend)
        else:
            _clear_parking(state)
            state.update(phase='campus', campuses=hospitals[:10])
            prompt = ('地图地址与您填写的门牌不一致，请核对后再选择院区：' if hospitals and not any(
                address_matches(query, h['address']) for h in hospitals) else '请先确认要去的院区：')
            answer = (prompt + '\n\n' + '\n'.join(
                f"{i}. {h['name']}（{h['address']}）" for i, h in enumerate(hospitals[:10], 1))
                if hospitals else '未查询到匹配院区，请提供准确医院名称和地址。')
    elif kind == 'select':
        if state.get('phase') in {'registration', 'destination_pending', 'request_cancelled'}:
            return _reply(request, state, '请先查询当前院区停车场，再按新列表选择。也可以明确要求恢复上一次停车路线。')
        number = _choice_number(query)
        if number is None:
            return _reply(request, state, '已保留当前选择。请明确回复要选的一个编号，例如“选第二个”。')
        index = number - 1
        if state.get('phase') == 'hospital_list':
            if not 0 <= index < len(state.get('campuses',[])):
                raise HTTPException(409,'该医院不在当前列表中，请选择列表中的编号。')
            hospital=state['campuses'][index]
            if not is_campus_destination(hospital['name']):
                raise HTTPException(409,'该地点属于院内设施，请重新查询医院。')
            continue_care_visit = state.get('care_visit_pending', False)
            _clear_parking(state)
            state.update(hospital=hospital,phase='hospital_selected')
            if continue_care_visit:
                from copy import deepcopy
                original_history = deepcopy(state.get('dialogue', {'recent': [], 'older': []}))
                try:
                    tasks = (continue_care_visit.get('tasks', []) if isinstance(continue_care_visit, dict)
                             else ['registration'])
                    if set(tasks) == {'registration', 'parking'}:
                        selected_request = request.model_copy(update={'state': encode_state(request, state)})
                        result = await _combined_visit(selected_request, '这家医院怎么挂号，附近怎么停车',
                                                       backend, registration, Decision(kind='registration'), hospital_guide)
                    else:
                        task = 'parking' if tasks == ['parking'] else 'registration'
                        normalized = '这家医院附近怎么停车' if task == 'parking' else '这家医院怎么挂号'
                        result = await _execute(request, state, Decision(kind=task),
                                                normalized, backend, registration, hospital_guide)
                except HTTPException:
                    state.update(hospital=hospital, phase='hospital_selected')
                    state.pop('registration_hospital', None)
                    state['dialogue'] = original_history
                    return _reply(request, state, f"已选定 **{hospital['name']}**（{hospital['address']}）。"
                        '\n\n官方挂号资料查询暂时不可用，医院选择已保留，可稍后重试；需要时可继续查停车。', 'select')
                continued = decode_state(request.model_copy(update={'state': result['state']}))
                continued['dialogue'] = original_history
                if 'parking' not in tasks:
                    continued['pending_read_options'] = ['registration', 'parking']
                else:
                    continued.pop('pending_read_options', None)
                return _reply(request, continued,
                    f"已选定 **{hospital['name']}**（{hospital['address']}）。\n\n"
                    + result['answer'] + ('\n\n需要周边停车和导航，可以接着说“查停车”。' if 'parking' not in tasks else ''), 'select')
            state['pending_read_options'] = ['registration', 'parking']
            return _reply(request,state,f"已确认 **{hospital['name']}**（{hospital['address']}）。可以继续询问这家医院周边停车，也可以查询官方挂号方式。需要我把两项一起查好吗？",'select')
        if state.get('phase') == 'campus':
            if not 0 <= index < len(state.get('campuses', [])):
                raise HTTPException(409, '该院区不在本轮候选中。')
            if not is_campus_destination(state['campuses'][index]['name']):
                raise HTTPException(409, '该地点属于院内设施，请重新查询并选择医院院区。')
            answer = await _find_parking(state, state['campuses'][index], decision, backend)
        else:
            if not state.get('parking_session') or not 0 <= index < state.get('displayed_count', 0):
                raise HTTPException(409, '没有可用的该编号停车候选，请重新查询。')
            data = agentarts_parking.resume(state['parking_session'])
            if (data['candidate_version'] != state.get('candidate_version')
                    or [p['parking_id'] for p in data['candidates'][:state['displayed_count']]]
                    != state.get('parking_ids')):
                raise HTTPException(409, '停车列表已更新，请重新查询并选择，未使用旧编号规划。')
            result = await agentarts_parking.plan(agentarts_parking.ParkingPlan(
                parking_session=state['parking_session'], candidate_version=state['candidate_version'],
                parking_id=state['parking_ids'][index]), backend)
            state.update(selected_index=index + 1, selected_name=result['parking_name'])
            answer = _route_answer(result)
    elif kind == 'resume':
        if not re.search(r'恢复|找回|再发|再看|继续|刚才.*路线|上次.*路线', query) or re.search(r'不要恢复|别恢复|不用恢复', query):
            return _reply(request, state, '请说明本轮需要的帮助。')
        if not state.get('parking_session'):
            return _reply(request, state, '当前会话没有可恢复的停车路线。请发送医院全名和“周边停车场”，再从列表中选择。')
        data = agentarts_parking.resume(state['parking_session'])
        state.pop('visit_campus', None)
        state.update(phase='parking', hospital=data['hospital'])
        state.pop('campuses', None)
        for key in ('selected_index', 'selected_name', 'candidate_version', 'displayed_count', 'parking_ids', 'choices'):
            state.pop(key, None)
        answer = '已恢复当前停车任务，未重新查询。'
        if isinstance(data.get('candidates'), list) and isinstance(data.get('candidate_version'), int):
            # Rebind only candidates actually redisplayed in this resume, including
            # after a hospital correction removed all old ordinal references.
            displayed = data['candidates'][:decision.limit]
            state.update(candidate_version=data['candidate_version'],
                         displayed_count=len(displayed), parking_ids=[p['parking_id'] for p in displayed],
                         choices=[{'name': p['name']} for p in displayed])
            answer += '\n\n' + _parking_list(data, decision.limit)
        if data.get('last_plan'):
            plan = data['last_plan']
            state['selected_name'] = plan['parking_name']
            selected_id = data.get('selected_parking_id') or plan.get('parking_id')
            if selected_id in state.get('parking_ids', []):
                state['selected_index'] = state['parking_ids'].index(selected_id) + 1
            answer += '\n\n' + _route_answer(plan)
    elif kind in {'judge_start', 'judge'}:
        if kind == 'judge_start':
            if not re.search('模拟|评委|合成|演示', query):
                raise HTTPException(409, '请明确要求开始独立合成演示。')
            state['judge_session'] = open_session()['session']
            state.pop('pending_id', None)
            state.pop('demo_context', None)
        if not state.get('judge_session'):
            raise HTTPException(409, '尚未开始独立合成演示，请明确开始。')
        operation = decision.operation or 'overview'
        _authorize_demo(query, operation, decision, state)
        if operation == 'confirm' and not re.fullmatch(r'(?:好的[，, ]*)?(?:确认|确定)(?:执行|预约|提交)?[。！! ]*', query):
            raise HTTPException(409, '本轮不是明确执行确认，没有提交模拟操作。')
        if operation in {'confirm', 'reject'} and not state.get('pending_id'):
            raise HTTPException(409, '当前没有待确认操作，请先提出模拟操作。')
        item_id = state['pending_id'] if operation in {'confirm', 'reject'} else decision.item_id
        result = await judge_operation(JudgeOperation(session=state['judge_session'], operation=operation,
                                                       item_id=item_id, slot_id=decision.slot_id))
        value = result['data']
        if isinstance(value, dict) and value.get('status') == 'pending_confirmation':
            state['pending_id'] = value['id']
        elif operation in {'confirm', 'reject'}:
            state.pop('pending_id', None)
        # Only synthetic choices and IDs enter model context; no clinical history.
        context = state.get('demo_context', {})
        if not isinstance(context, dict) or not context.get('_grouped'):
            context = {'_grouped': True}
        group = {'slots': 'slots', 'appointments': 'appointments', 'handoffs': 'handoffs',
                 'handle': 'handoffs', 'resolve': 'handoffs', 'submissions': 'submissions',
                 'approve': 'submissions', 'decline': 'submissions', 'publish': 'submissions'}.get(operation, 'last_result')
        context[group] = _summary(value)
        state['demo_context'] = context
        answer = _demo_answer(operation, value)
        if state.get('pending_id'):
            answer += '\n\n这是待确认提议，尚未执行。回复“确认”执行，或说明拒绝。'
    elif kind == 'knowledge':
        result = await backend('POST', '/search', params={'query': query, 'top_k': 3})
        answer = _knowledge_answer(result)
    else:
        if state.get('hospital') and not state.get('judge_session'):
            state['pending_read_options'] = ['registration', 'parking']
            answer = (f"你已选定 **{state['hospital']['name']}**。我可以查询这家医院的官方挂号方式和周边停车。"
                      '这次没有可靠识别你的简短回复，请直接说“挂号和停车一起查”，我会按当前医院继续。')
        else:
            answer = '请告诉我要去的医院或所在城市，以及需要查询的挂号、停车或其他就医信息。'

    if state.get('wheelchair_requested') and kind in {'parking', 'select', 'resume'}:
        answer += '\n\n已保留本次轮椅出行需求。请向院方核实无障碍入口及通行情况。'
    return _reply(request, state, answer, kind)


def _reply(request, state, answer, task='clarify', *, expires=None):
    if task in {'registration', 'parking', 'visit'}:
        state.pop('pending_read_options', None)
    agentarts_memory.record(state, request.query, answer, task)
    return {'answer': answer, 'state': encode_state(request, state, expires=expires),
            'context': agentarts_memory.context(state)}
