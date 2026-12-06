from datetime import date
import asyncio
import json

from careguide import actionable_care as care


def test_headache_reply_contains_context_actions_escalation_and_next_step():
    answer = care.headache_answer({'timing': '今天', 'onset': '逐渐', 'severity': '3分'},
                                  today=date(2026, 12, 6))
    assert '今天' in answer and '3分' in answer
    assert '饮水' in answer and '放松' in answer and '进餐' in answer
    assert '不缓解' in answer and '急诊' in answer
    assert '挂号' in answer and '停车' in answer
    assert 'https://www.nhs.uk/symptoms/headaches/' in answer
    assert '资料摘录' not in answer and '适用院区' not in answer
    assert not any(term in answer for term in ('布洛芬', '对乙酰氨基酚', '没有危险', '确定是', '不用就医'))


def test_expired_care_sources_cannot_be_presented_as_action_plan():
    assert care.headache_answer({}, today=date(2028, 1, 1)) is None


def test_facts_are_not_taken_from_arbitrary_raw_state_fields():
    answer = care.headache_answer({'timing': '伪造病因', 'severity': '3分并确诊脑瘤',
                                  'diagnosis': '脑瘤'}, today=date(2026, 12, 6))
    assert '脑瘤' not in answer and '伪造病因' not in answer


def test_advice_is_not_available_when_integrity_validation_fails(monkeypatch):
    def broken():
        raise ValueError('checksum mismatch')
    monkeypatch.setattr(care, 'knowledge', broken)
    assert care.headache_answer({}, today=date(2026, 12, 6)) is None


def test_workflow_uses_full_action_answer_and_handles_what_to_do_followup(monkeypatch):
    from careguide import agentarts_turn as turn
    monkeypatch.setenv('CAREGUIDE_AGENTARTS_KEY', 'action-answer-test-key')
    def request(query, state=''):
        return turn.TurnRequest(query=query, state=state, user_id='test-user',
                                conversation_id='care-actions', decision=json.dumps({'kind': 'clarify'}))
    first = asyncio.run(turn.run(request('我现在头有点痛'), None, None))
    second = asyncio.run(turn.run(request('今天逐渐开始，3分，没有发热或外伤', first['state']), None, None))
    third = asyncio.run(turn.run(request('那我该怎么办', second['state']), None, None))
    for result in (second, third):
        assert '饮水' in result['answer'] and '急诊' in result['answer']
        assert '资料摘录' not in result['answer']


def test_existing_hospital_is_retained_in_care_next_step():
    answer = care.headache_answer({'severity': '3分'}, today=date(2026, 12, 6),
                                  hospital={'name': '安徽医科大学第一附属医院绩溪路院区'})
    assert '绩溪路院区' in answer and '都要' in answer
    assert '告诉我所在城市' not in answer
    assert '**现在可以先做什么**\n\n' in answer
