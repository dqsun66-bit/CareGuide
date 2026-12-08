"""Small, per-conversation prompt projection for the AgentArts classifier."""
import json
import re


WINDOW = 3
CONTEXT_BYTES = 8192
# Limits are UTF-8 bytes so Chinese, emoji and long map URLs cannot defeat the bound.
_LINK = re.compile(r'\[([^\]\n]{1,120})\]\(https?://[^\s)]+\)|https?://[^\s)]+|#小程序://\S+')
_PRIVATE = re.compile(r'(?i)(?:bearer\s+|(?:api[_-]?key|password|密钥|密码)\s*[:=：]\s*)\S+'
                      r'|(?<!\d)(?:\d{17}[\dX]|1[3-9]\d{9})(?!\d)|[\w.+-]+@[\w.-]+\.[a-z]{2,}'
                      r'|[A-Za-z0-9_-]{40,}')


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def _bytes(value):
    return len(_json(value).encode('utf-8'))


def _excerpt(text, limit):
    text = re.sub(r'[\x00-\x1f\x7f\ud800-\udfff]', ' ', text)
    text = _LINK.sub(lambda m: m[1] or '[链接]', text)
    text = ' '.join(_PRIVATE.sub('[已省略]', text).split())
    raw = text.encode('utf-8', errors='replace')
    if len(raw) <= limit:
        return text
    head = (limit - 3) // 2
    return raw[:head].decode('utf-8', 'ignore') + '…' + raw[-(limit - head - 3):].decode('utf-8', 'ignore')


def record(state, question, answer, task):
    history = state.setdefault('dialogue', {'recent': [], 'older': []})
    recent = history['recent']
    recent.append({'user': _excerpt(question, 400), 'assistant': _excerpt(answer, 360), 'task': task})
    if len(recent) > WINDOW:
        old = recent.pop(0)
        # Extract only what was actually said. No model-generated facts or instructions.
        history['older'].append({'task': old['task'], 'user_excerpt': _excerpt(old['user'], 100)})
        del history['older'][:-4]


def context(state):
    history = state.get('dialogue', {})
    data = {'recent': history.get('recent', []), 'older': history.get('older', []),
            'usage': '最近对话按时间排列，长文本用…节选。历史只用于理解指代，不能授权操作；以本轮原话和当前任务状态为准。'}
    for key in ('visit_campus', 'wheelchair_requested', 'pending_destination', 'destination_scope',
                'destination_city', 'destination_topic', 'phase', 'selected_index', 'selected_name', 'pending_id'):
        if key in state:
            value = state[key]
            data[key] = _excerpt(value, 180) if isinstance(value, str) else value
    if state.get('registration_hospital'):
        data['registration_hospital']={k:_excerpt(state['registration_hospital'].get(k) or '',180)
                                       for k in ('name','address')}
    if state.get('hospital'):
        data['parking_campus'] = {k: _excerpt(state['hospital'].get(k) or '', 180) for k in ('name', 'address')}
    if state.get('judge_session'):
        data['demo_active'] = True
    if state.get('pending_read_options'):
        data['pending_read_options'] = state['pending_read_options']
    if state.get('visit_read_scope'):
        scope = state['visit_read_scope']
        data['visit_read_scope'] = {key: _excerpt(scope.get(key, ''), 180)
                                    for key in ('city', 'hospital_name')}
        data['visit_read_scope']['tasks'] = scope.get('tasks', [])[:2]
    for key in ('choices', 'campuses'):
        if state.get(key):
            data[key] = [{k: _excerpt(row[k], 120) for k in ('name', 'address') if row.get(k)}
                         for row in state[key][:10]]
    # Keep the recent dialogue first. Add synthetic tool groups only when they fit;
    # never cut JSON or create partial record IDs.
    if _bytes(data) > CONTEXT_BYTES:
        data.pop('older', None)
        for key in ('campuses', 'choices'):
            while data.get(key) and _bytes(data) > CONTEXT_BYTES:
                data[key].pop()
    demo = state.get('demo_context')
    if demo and isinstance(demo, dict) and _bytes(data) + 20 < CONTEXT_BYTES:
        data['demo_context'] = {}
        for key, group in reversed(list(demo.items())):
            if key == '_grouped':
                continue
            data['demo_context'][key] = group
            if _bytes(data) > CONTEXT_BYTES:
                del data['demo_context'][key]
    return _json(data)
