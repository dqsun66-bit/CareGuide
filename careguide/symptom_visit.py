"""Join current symptom help with explicitly requested, read-only visit planning."""
from copy import deepcopy
import re

from fastapi import HTTPException


def visit_lookup(query):
    """Extract a literal destination, never a classifier's default city.

    Conservative fallback for the single-label cloud classifier: a current
    symptom turn can still explicitly request a hospital in the same sentence.
    """
    if re.search(r'如果|假如|假设', query):
        return None
    location = re.search(r'(?:人在|我在|目前在|现在在|在)'
                         r'(?P<city>[\u4e00-\u9fff]{2,8}?)(?:市)?'
                         r'(?=[\s，,。；;]|头痛|头疼|$)', query)
    for clause in reversed(re.split(r'[，,。；;！？?]|但是|不过', query)):
        if re.search(r'(?:不|没|未|别)(?:需要|准备|打算|计划|想|要)?'
                     r'(?:带我)?(?:去|到|前往|查找|查询|推荐|介绍|找)|不用查|不要查|别查', clause):
            return None  # A newer withdrawal cannot revive an older request.
        match = re.search(r'(?:准备|打算|计划|想|要)?(?:去|到|前往|查找|查询|推荐|介绍|找)'
                          r'(?:[一二两三123]家)?'
                          r'(?P<place>[^\s，,。；;！？?]{0,60}?(?:医院|卫生院)'
                          r'(?:[^\s，,。；;！？?]{1,20}院区)?)', clause)
        if not match:
            if location and re.search(r'(?:准备|计划|想|要)(?:去)?(?:就医|看病)', clause):
                return location['city'] + '医院'
            continue
        place = match['place']
        if place in {'这家医院', '该医院', '这个医院', '医院'}:
            return location['city'] + '医院' if location else None
        if not re.search(r'不要|不去|怎么|方案|头痛|头疼', place):
            return place
    return None


async def add_visit_options(request, symptom_result, backend, registration, hospital_guide):
    from . import agentarts_turn as turn

    state = turn.decode_state(request.model_copy(update={'state': symptom_result['state']}))
    recent = state.get('dialogue', {}).get('recent', [])
    if not recent or recent[-1]['task'] == 'symptom_urgent':
        return symptom_result
    lookup = visit_lookup(request.query)
    if not lookup:
        return symptom_result
    # The symptom answer is not a separate conversation turn. Only the final,
    # combined answer is written to memory using the original user utterance.
    original_history = deepcopy(turn.decode_state(request).get('dialogue', {'recent': [], 'older': []}))
    state['dialogue'] = deepcopy(original_history)
    care_text = symptom_result['answer']
    try:
        result = await turn._execute(request, state,
            turn.Decision(kind='hospital', hospital_query=lookup, city='', limit=2),
            lookup, backend, registration, hospital_guide)
        continued = turn.decode_state(request.model_copy(update={'state': result['state']}))
        continued['dialogue'] = original_history
        if continued.get('campuses'):
            continued['care_visit_pending'] = True
        hospital_text = result['answer']
        # Listing here supports a choice, not clinical ranking or nearest-POI claims.
        hospital_text = hospital_text.replace('找到以下医院，请确认要查询哪一家：',
            '你也准备去医院，先给你这些就医地点供选择（不代表距离或临床适配排序）：')
        hospital_text = hospital_text.replace(
            '回复“选第一个”等编号确认医院，再继续查询停车。挂号入口需核对该院官方资料。',
            '选定一家后，我会继续查该院官方挂号方式；需要时再提供周边停车和导航。')
        return turn._reply(request, continued,
            care_text + '\n\n**就医地点**\n\n' + hospital_text, 'symptom_visit')
    except HTTPException:
        # A location outage must not erase verified advice or be labelled "no match".
        old_route = state.get('parking_session')
        turn._clear_parking(state)
        turn._clear_destination(state)
        state.pop('pending_read_options', None)
        if old_route:
            state['parking_session'] = old_route
        state['phase'] = 'destination_pending'
        return turn._reply(request, state, care_text +
            '\n\n医院位置查询暂时不可用，处理建议已保留；可稍后重试医院查询。', 'symptom_visit')
