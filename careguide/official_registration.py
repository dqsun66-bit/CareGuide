"""Reviewed public registration sources, with explicit hospital identity matching."""
import re

NAME = '中国科学技术大学附属第一医院（安徽省立医院）'
BOOKING_URL = 'https://www.ahslyy.com.cn/jyb/col1258/index'
NOTICE_URL = 'https://www.ahslyy.com.cn/col205/873009'
CHECKED_ON = '2026-12-03'
_ALIASES = (
    '中国科学技术大学附属第一医院安徽省立医院',
    '中国科学技术大学附属第一医院',
    '中国科大附一院安徽省立医院',
    '中科大附一院安徽省立医院',
    '安徽省立医院',
)


def _normalize(text):
    return re.sub(r'[\W_]+', '', text)


def for_hospital(hospital):
    name = _normalize(hospital.get('name', ''))
    if name not in _ALIASES:
        return None
    city = hospital.get('city_name')
    if city and city.removesuffix('市') != '合肥':
        return None
    address = hospital.get('address') or ''
    central = '庐江路17号' in _normalize(address)
    instructions = ('当前已确认地址为庐江路17号，对应官网的“中区”，请在预约页面选择中区。'
                    if central else '请先在预约页面选择实际要去的院区，再选择科室和医生。')
    content = (f'[打开医院官网预约挂号页面]({BOOKING_URL})\n\n'
               + instructions + '\n按院方页面提示登录、填写就诊信息并完成预约。'
               + f'\n\n[查看官网预约须知]({NOTICE_URL})'
               + '\n院区、号源及就诊要求以医院页面和预约通知为准。')
    return {'hospital': NAME, 'evidence': [{'title':'医院官网预约挂号入口',
            'content':content, 'url':BOOKING_URL}], 'checked_on':CHECKED_ON,
            'target':{'name':NAME, 'address':address, 'city_name':'合肥市'}}


def for_question(question):
    text = _normalize(question)
    names = [name for name in _ALIASES if name in text]
    if not names:
        return None
    for name in names:
        at = text.find(name)
        if re.search(r'不(?:想|打算|准备|是要)?去|不是|不要|不在|不考虑|排除', text[max(0,at-6):at]):
            return None
    remainder = text
    for name in _ALIASES:
        remainder = remainder.replace(name, '')
    if re.search(r'医院|卫生院|保健院|医疗中心|附属|北京|上海|江苏|浙江|泰州|台州', remainder):
        return None
    address = '庐江路17号' if ('庐江路17号' in text and not re.search(
        r'[东西南北](?:区|院区)|感院|感染病院|滨湖|望湖城',text)) else ''
    return for_hospital({'name':NAME, 'address':address})
