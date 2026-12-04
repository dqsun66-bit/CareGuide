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
_CAMPUSES = (
    {
        'name': '安徽医科大学第一附属医院',
        'aliases': ('安徽医科大学第一附属医院', '安医大一附院'),
        'campus': '绩溪路院区',
        'address': '绩溪路218号',
        'district': '蜀山区',
        'address_prefixes': (),
        'url': 'https://www.ayfy.com/info/1552/20663.htm',
        'content': ('[查看医院官网预约挂号指引](https://www.ayfy.com/info/1552/20663.htm)\n\n'
                    '您要去的是绩溪路院区（合肥市绩溪路218号）。'
                    '官网列明可关注“安徽医科大学第一附属医院”公众号进行预约。'
                    '进入院方预约渠道后核对绩溪路院区，再按提示实名登记、选择科室和医生。'
                    '\n\n[打开官网就医服务网](https://www.ayfy.com/fuwu/)'
                    '\n号源、证件、取号及就诊要求以预约页面和院方最新通知为准。'),
    },
    {
        'name': '安徽省儿童医院',
        'aliases': ('安徽省儿童医院',),
        'campus': '望江路院区',
        'address': '望江东路39号',
        'district': '包河区',
        'address_prefixes': ('芜湖路街道',),
        'url': 'http://www.ahetyy.com/spinfo_7.html',
        'content': ('[查看医院官网网上预约指引](http://www.ahetyy.com/spinfo_7.html)\n\n'
                    '您要去的是望江路院区（合肥市望江东路39号）。'
                    '官网列明可关注“安徽省儿童医院”或“健康安徽”公众号，'
                    '注册登录后进行实名制预约；也可按官网说明进入“健康安徽服务平台”。'
                    '选择安徽省儿童医院后核对望江路院区，再选择科室和医生。'
                    '\n\n号源、证件、取号及就诊要求以预约页面和院方最新通知为准。'),
    },
)
_OTHER_CAMPUS = re.compile(r'高新|肥西|深圳路|三里庵|长江路|科教楼|[东西南北](?:区|院区)|分院')
_QUESTION_WORDS = re.compile(
    r'(?:能不能|可不可以|请问|麻烦|帮我|给我|一下|谢谢|我想|我要|准备|打算|'
    r'查询|查|看看|怎么|如何|操作|进行|预约|挂号|取号|官方|网站|官网|公众号|'
    r'手机|微信|小程序|链接|入口|网址|流程|方式|方法|指南|就诊|材料|证件|'
    r'带什么|需要|今天|明天|后天|下周|周末|周一|周二|周三|周四|周五|周六|周日|'
    r'附近|周边|哪里|停车场|停车|前两个|方便|轮椅|无障碍|家人|开车|送|坐|儿科|皮肤科|'
    r'能|可以|请|我|想|要|去|到|在|的|呢|吗|呀|啊)')


def _without_campus_identity(text, source):
    for token in (*source['aliases'], source['campus'], source['address'],
                  '安徽省', '安徽', '合肥市', '合肥', source['district']):
        text = text.replace(token, '')
    return text


def _campus_location_matches(text, source):
    if _OTHER_CAMPUS.search(text):
        return False
    if '市' in text.replace('合肥市', ''):
        return False
    remaining = text.replace(source['campus'], '')
    if re.search(r'院区|院部|分院|本部|总院|新院|老院|[中主新老]区', remaining):
        return False
    # Erase the complete verified street and number, then reject any other
    # numbered street, including a different street with the same number.
    if re.search(r'[路街巷道]\d+', text.replace(source['address'], '')):
        return False
    return source['campus'] in text or source['address'] in text


def _campus_result(source, address=''):
    name = f"{source['name']}（{source['campus']}）"
    return {'hospital': name, 'evidence': [{'title': '医院官网预约挂号指引',
            'content': source['content'], 'url': source['url']}], 'checked_on': CHECKED_ON,
            'target': {'name': name, 'address': address or source['address'], 'city_name': '合肥市'}}


def _normalize(text):
    return re.sub(r'[\W_]+', '', text)


def for_hospital(hospital):
    name = _normalize(hospital.get('name', ''))
    city = hospital.get('city_name')
    if city and city.removesuffix('市') != '合肥':
        return None
    address = hospital.get('address') or ''
    for source in _CAMPUSES:
        names = (*source['aliases'], *(alias + source['campus'] for alias in source['aliases']))
        address_remainder = _without_campus_identity(_normalize(address), source)
        for prefix in source['address_prefixes']:
            address_remainder = address_remainder.removeprefix(prefix)
        if (name in names and _campus_location_matches(name + _normalize(address), source)
                and not address_remainder):
            return _campus_result(source, address)
    if name not in _ALIASES:
        return None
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
    for source in _CAMPUSES:
        if not any(alias in text for alias in source['aliases']):
            continue
        if re.search(r'不(?:想|打算|准备|是要)?去|不是|不要|不在|不考虑|排除|别去|并非', text):
            return None
        remainder = text
        for alias in source['aliases']:
            remainder = remainder.replace(alias, '')
        if re.search(r'医院|卫生院|保健院|医疗中心|附属|附[一二三]院', remainder):
            return None
        if not _campus_location_matches(text, source):
            return None
        # Unknown place names remain visible here; do not grow a city blacklist
        # or assume that any word before a known hospital is harmless context.
        # Consume bounded tokens once; repeated overlapping alternatives under
        # fullmatch(...*) would backtrack exponentially on an unknown suffix.
        if _QUESTION_WORDS.sub('', _without_campus_identity(text, source)):
            return None
        return _campus_result(source)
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
