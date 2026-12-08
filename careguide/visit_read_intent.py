"""Grounded city/registration planning, independent of the cloud's single label."""
from copy import deepcopy
import logging
import re
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field


class VisitReadPlan(BaseModel):
    model_config = ConfigDict(extra='forbid')
    action: Literal['find_hospitals', 'none']
    source: Literal['current', 'pending', 'recent'] = 'current'
    city: str = Field(default='', max_length=30)
    hospital_name: str = Field(default='', max_length=100)
    tasks: list[Literal['registration', 'parking']] = Field(default_factory=list, max_length=2)


_BLOCKED = re.compile(r'如果|假如|假设|模拟|演示|支付|付款|提交|取消|停止|别查|不要查|不用查|'
                      r'(?:不想|不需要|不要|不用|不去|没准备|不准备)[^，,。；;]{0,6}(?:去|医院|挂号|查询|查)')
_ADMIN = re.compile(r'医院|挂号|就医|看病|预约入口|预约方式')
_SHORT_CONTINUE = re.compile(r'^(?:我让你给我|直接给我|给我(?:看看|啊|吧)?|继续|继续查|你帮我查|你给我推荐)[。！! ]*$')


def _city(query):
    def normalize(value):
        value = re.sub(r'^.*?(?:省|自治区)', '', value)
        value = re.sub(r'^(?:黑龙江|内蒙古|安徽|福建|甘肃|广东|广西|贵州|海南|河北|河南|湖北|湖南|'
                       r'吉林|江苏|江西|辽宁|宁夏|青海|山东|山西|陕西|四川|西藏|新疆|云南|浙江)', '', value)
        return value
    municipal = re.search(r'(?:人在|我在|位于|所在城市是|就诊城市是)([\u4e00-\u9fff]{2,18}?)市', query)
    if municipal:
        return normalize(municipal[1])
    match = re.search(r'(?:人在|我在|位于|所在城市是|就诊城市是)'
                      r'([\u4e00-\u9fff]{2,6}?)(?:市)?(?=[，,。；;\s]|有点|想|要|$)', query)
    return normalize(match[1]) if match else ''


def _tasks(text):
    tasks = []
    for task, pattern in (('registration', r'挂号|预约入口|预约方式'), ('parking', r'停车|车位')):
        for clause in re.split(r'[，,。；;]|但是|不过', text):
            match = re.search(pattern, clause)
            if not match:
                continue
            negated = (re.search(r'(?:不用|不要|不需要|不想|别)[^，,。；;]{0,8}$|'
                                r'(?:不|不预约|不再|不去)(?:再|预约|办理|查)?$', clause[:match.start()])
                       or re.search(r'都(?:不用|不需要|不要)', clause)
                       or re.match(r'(?:不需要|不用|不要)', clause[match.end():]))
            if negated:
                tasks = [item for item in tasks if item != task]
            elif task not in tasks:
                tasks.append(task)
    return tasks


def _named_target(text):
    match = re.search(r'(?:去|到|前往|查找|查询|找)\s*'
                      r'(?P<name>[^\s，,。；;]{1,60}?(?:医院|卫生院)'
                      r'(?:[^\s，,。；;]{1,20}院区)?)', text)
    generic = r'(?:这家|这个|该|(?:一|两|几)?(?:家|个|所)?(?:大|合适的|附近的|当地的)?)(?:医院|卫生院)'
    if match and not re.fullmatch(generic, match['name']):
        return match['name']
    return ''


def _source(request, state, source):
    if source == 'current':
        return request.query
    if source == 'pending':
        pending = state.get('visit_read_scope')
        return ' '.join((pending.get('city', ''), pending.get('hospital_name', ''),
                         '挂号' if 'registration' in pending.get('tasks', []) else '',
                         '停车' if 'parking' in pending.get('tasks', []) else '')) if pending else ''
    # Recover only an immediately unresolved user request, not old completed work
    # or assistant passages retrieved from the knowledge base.
    recent = state.get('dialogue', {}).get('recent', [])
    for row in reversed(recent):
        if row.get('task') not in {'hospital', 'clarify', 'read_failed'}:
            break
        user = row.get('user', '')
        if _ADMIN.search(user):
            return user
        if not _SHORT_CONTINUE.fullmatch(user):
            break
    return ''


def _grounded(plan, request, state):
    text = _source(request, state, plan.source)
    if plan.action != 'find_hospitals' or not text or _BLOCKED.search(text):
        return False
    if plan.source != 'current':
        if _city(request.query) or re.search(r'(?:去|找|查)[^，,。；;\s]{1,40}医院', request.query):
            return False
        if not (_SHORT_CONTINUE.fullmatch(request.query) or state.get('visit_read_scope')):
            return False
    if plan.city and (not re.fullmatch(r'[\u4e00-\u9fff]{2,20}', plan.city)
                      or plan.city.removesuffix('市') not in text):
        return False
    if plan.hospital_name and (plan.hospital_name not in text
                               or not re.search(r'医院|卫生院', plan.hospital_name)
                               or plan.hospital_name in {'医院', '这家医院', '该医院'}):
        return False
    named = _named_target(text)
    if named and (not plan.hospital_name or named not in plan.hospital_name):
        return False
    if len(plan.tasks) != len(set(plan.tasks)) or any(task not in _tasks(text) for task in plan.tasks):
        return False
    return bool(plan.city or plan.hospital_name)


def _options(scope, hospitals):
    location = scope.get('city') or scope.get('hospital_name')
    requested = scope.get('tasks', [])
    purpose = ('想了解挂号方式和周边停车' if len(requested) == 2 else
               '想了解挂号方式' if 'registration' in requested else
               '想查周边停车' if 'parking' in requested else '想查医院位置')
    lines = [f'你已说明在 **{location}**，{purpose}。先给你以下医院供选择：']
    for i, row in enumerate(hospitals, 1):
        lines.append(f"{i}. **{row['name']}**\n   {row.get('city_name') or ''} {row['address']}")
    next_step = ('继续查询你需要的挂号/停车资料' if requested else '确认这家医院并提供后续查询选项')
    lines.append('地点来自高德地图，不代表临床适配排名或实时号源。'
                 f'回复医院编号，我会按你的选择{next_step}。')
    return '\n\n'.join(lines)


def update_pending_tasks(request, state):
    """Apply explicit task edits before generic cancellation or model routing."""
    from . import agentarts_turn as turn
    scope = state.get('visit_read_scope')
    query = request.query
    if (not scope or state.get('phase') != 'hospital_list' or not state.get('campuses')
            or state.get('judge_session') or _city(query)
            or re.search(r'医院|卫生院|院区|如果|假如|假设|支付|付款|提交|取消', query)
            or not re.search(r'不要|不用|不需要|不想|不查|别查|只(?:要|查|需要)', query)):
        return None
    mentioned = [task for task, pattern in (('registration', r'挂号|预约入口|预约方式'),
                                            ('parking', r'停车|车位')) if re.search(pattern, query)]
    if not mentioned:
        return None
    requested = _tasks(query)
    tasks = [task for task in scope.get('tasks', []) if task not in mentioned or task in requested]
    for task in requested:
        if task not in tasks:
            tasks.append(task)
    if re.search(r'只(?:要|查|需要)', query):
        tasks = requested
    scope = {**scope, 'tasks': tasks}
    if tasks:
        state['visit_read_scope'] = scope
        state['care_visit_pending'] = {'tasks': tasks}
    else:
        state.pop('visit_read_scope', None)
        state.pop('care_visit_pending', None)
    return turn._reply(request, state, '已更新本次资料查询需求。\n\n' + _options(scope, state['campuses']), 'hospital')


async def resolve_visit_read(request, state, backend, registration, hospital_guide, resolver=None):
    from . import agentarts_turn as turn

    query = request.query
    if state.get('judge_session') or _BLOCKED.search(query):
        return None
    if turn._choice_number(query) is not None:
        return None  # A literal numbered choice belongs to the existing selection path.
    short = bool(_SHORT_CONTINUE.fullmatch(query))
    pending = state.get('visit_read_scope')
    if not _ADMIN.search(query) and not short and not (pending and len(query) <= 80):
        return None
    # Complete names and confirmed-hospital references already have scoped paths.
    if turn._registration_target(state, query) or turn._hospital_lookup_query(query):
        return None
    if short and pending and state.get('phase') == 'hospital_list' and state.get('campuses'):
        return turn._reply(request, state, _options(pending, state['campuses']), 'hospital')
    city = _city(query)
    named_destination = _named_target(query)
    plan = None
    if city and not named_destination and re.search(r'(?:去|找|查|推荐).*医院|挂号|预约入口|预约方式', query):
        plan = VisitReadPlan(action='find_hospitals', city=city, tasks=_tasks(query))
    if plan is None and short:
        unresolved = _source(request, state, 'recent')
        previous_city = _city(unresolved)
        previous_target = _named_target(unresolved)
        if (previous_city or previous_target) and not _BLOCKED.search(unresolved):
            plan = VisitReadPlan(action='find_hospitals', source='recent',
                                 city='' if previous_target else previous_city,
                                 hospital_name=previous_target, tasks=_tasks(unresolved))
    if plan is None and resolver:
        context = {'pending': pending, 'unresolved_user_request': _source(request, state, 'recent')}
        try:
            raw = await resolver(query, context)
            plan = VisitReadPlan.model_validate(raw) if raw is not None else None
        except Exception as exc:
            logging.getLogger(__name__).warning('Visit plan rejected: %s', type(exc).__name__)
            plan = None
    if plan is None or not _grounded(plan, request, state):
        return None
    scope = {'city': plan.city, 'hospital_name': plan.hospital_name, 'tasks': plan.tasks}
    if (plan.source == 'pending' and pending == scope and state.get('phase') == 'hospital_list'
            and state.get('campuses')):
        return turn._reply(request, state, _options(scope, state['campuses']), 'hospital')
    lookup = plan.hospital_name or plan.city + '医院'
    original_history = deepcopy(state.get('dialogue', {'recent': [], 'older': []}))
    try:
        result = await turn._execute(request, state,
            turn.Decision(kind='hospital', hospital_query=lookup, city=plan.city, limit=2),
            lookup, backend, registration, hospital_guide)
        continued = turn.decode_state(request.model_copy(update={'state': result['state']}))
        continued['dialogue'] = original_history
        hospitals = continued.get('campuses', [])
        if plan.city:
            hospitals = [row for row in hospitals
                         if (row.get('city_name') or '').removesuffix('市') == plan.city.removesuffix('市')]
            continued['campuses'] = hospitals
        continued['visit_read_scope'] = scope
        if hospitals:
            continued['care_visit_pending'] = {'tasks': plan.tasks} if plan.tasks else False
            return turn._reply(request, continued, _options(scope, hospitals), 'hospital')
        return turn._reply(request, continued,
            f"已保留你要查询的地点：{plan.city or plan.hospital_name}；本轮没有找到可核对的医院地点，可提供具体医院或院区继续查询。", 'hospital')
    except HTTPException:
        old_route = state.get('parking_session')
        turn._clear_parking(state)
        turn._clear_destination(state)
        if old_route:
            state['parking_session'] = old_route
        state.update(phase='destination_pending', visit_read_scope=scope, dialogue=original_history)
        return turn._reply(request, state,
            f"已记住你在{plan.city or plan.hospital_name}的医院查询需求。位置服务暂时不可用，可回复“继续查”重试，不用重复城市。", 'read_failed')
