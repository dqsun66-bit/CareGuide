"""Present source-verified non-drug care as steps, without generating diagnoses."""
from datetime import date, datetime, timezone
from functools import lru_cache
import hashlib
import logging
from pathlib import Path
import re

from .corpus import Corpus
from .retrieval.knowledge_base import MedicalKnowledgeBase

ROOT = Path(__file__).resolve().parents[1] / 'data' / 'headache_advice_v1'
SOURCE_URL = 'https://www.nhs.uk/symptoms/headaches/'
SECTIONS = ('self_care', 'seek_care', 'emergency')


@lru_cache(maxsize=1)
def knowledge():
    corpus = Corpus(ROOT)
    snapshot = (ROOT / 'snapshots' / 'nhs-headaches.html').read_bytes()
    for record in corpus.records:
        citation = corpus.evidence(record)['citation']
        if (citation['url'] != SOURCE_URL or citation['review_status'] != 'developer_source_verified'
                or hashlib.sha256(snapshot).hexdigest() != citation['retrieved_sha256']):
            raise ValueError('Care source integrity mismatch')
    return MedicalKnowledgeBase(corpus, mode='bm25')


def headache_answer(event, *, today=None, hospital=None, brief=False, include_next_step=True):
    today = today or datetime.now(timezone.utc).date()
    try:
        kb = knowledge()
        found = kb.search('头痛 一般处理 自我照护 何时就医 危险信号', list(kb.corpus.records),
                          today=today, top_k=3)
    except (OSError, ValueError, RuntimeError) as exc:
        logging.getLogger(__name__).warning('Care advice unavailable: %s', type(exc).__name__)
        return None
    parts = {row['scope'].get('section'): row['content'] for row in found}
    if any(section not in parts for section in SECTIONS):
        return None
    facts = []
    for field, pattern in (
        ('timing', r'今天|昨天|刚刚|上午|下午|晚上|[0-9一二三四五六七八九十]+(?:小时|天|周)'),
        ('onset', r'逐渐|突然'),
        ('severity', r'[0-9一二三四五六七八九十]+分(?: 剧烈)?|轻微|较轻|中度|严重|剧烈'),
    ):
        value = event.get(field)
        if isinstance(value, str) and re.fullmatch(pattern, value):
            facts.append(value)
    opening = ('你刚才描述的头痛情况是：' + '、'.join(facts) + '。') if facts else '关于你提到的头痛：'
    next_step = '如果准备就医，告诉我所在城市或想去的医院，我可以接着查询官方挂号方式和周边停车。'
    if isinstance(hospital, dict) and isinstance(hospital.get('name'), str) and hospital['name'].strip():
        name = re.sub(r'[\\`*_{}\[\]<>()#!|\r\n]', '', hospital['name'])[:100]
        next_step = (f'你此前选定的是 **{name}**。如果仍打算去这家医院，我可以继续查询官方挂号方式和周边停车；'
                     '需要一起查，可以回复“都要”。')
    if brief:
        return (opening + '目前还不能确定病因。\n\n'
                + '**现在先这样做**\n\n' + parts['self_care'] + '\n\n'
                + parts['seek_care'] + '\n\n'
                + '**先留意危险信号**\n\n' + parts['emergency'] + '\n\n'
                + '[依据：NHS头痛指引](' + SOURCE_URL + ')'
                + ('\n\n' + next_step if include_next_step and hospital else ''))
    return (opening + '这些信息还不能确定病因，以下是有来源的一般处理建议。\n\n'
            + '**现在可以先做什么**\n\n' + parts['self_care'] + '\n\n'
            + '**什么情况下需要就医**\n\n' + parts['seek_care'] + '\n\n'
            + '**出现这些情况要立即求助**\n\n' + parts['emergency'] + '\n\n'
            + '[依据：NHS头痛指引](' + SOURCE_URL + ')\n\n'
            + (next_step if include_next_step else ''))
