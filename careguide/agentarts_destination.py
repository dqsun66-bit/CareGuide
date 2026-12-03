"""Destination checks shared by the AgentArts registration and parking tools."""
import re


MAIN_CAMPUS = '江苏泰州市人民医院总院区'
CITY_PROMPT = ('请确认就诊城市：江苏泰州和浙江台州是两个城市。'
               f'如果去江苏总院区，请回复“{MAIN_CAMPUS}”。'
               '如果去浙江台州，请写明“浙江台州”、医院全名和本次要查询的事项。')
OTHER_REGISTRATION = '目前的挂号资料仅覆盖江苏泰州市人民医院总院区。浙江台州的挂号入口请通过目标医院官方渠道核对。'
_ADDRESS = re.compile(r'(?:路|街|巷|道)\s*\d+\s*号')


def city_notice(query, *, registration):
    jiangsu = '江苏' in query or '泰州' in query
    zhejiang = '浙江' in query or '台州' in query
    if zhejiang and (jiangsu or '浙江' not in query or '台州' not in query):
        return CITY_PROMPT
    if '儋州' in query and (jiangsu or zhejiang or registration):
        return '请核对就诊医院的城市和全名。当前挂号资料覆盖江苏泰州市人民医院总院区，儋州是另一座城市。'
    if zhejiang and registration:
        return OTHER_REGISTRATION
    return ''


def explicit_city(query):
    for city in ('台州', '泰州', '儋州'):
        if city in query:
            return city
    return ''


def address_matches(query, address):
    """An explicit street number needs a matching street in the map address."""
    query = ''.join(query.split())
    address = ''.join(address.split())
    for match in _ADDRESS.finditer(query):
        # Compare the street name as well as the number. Accept an administrative
        # prefix in the map address and a hospital name before the user address.
        options = [address[:m.end()] for m in _ADDRESS.finditer(address) if m[0] == match[0]]
        if not any(query[:match.end()].endswith(re.split(r'[省市县区镇乡]|街道', option)[-1])
                   for option in options):
            return False
    return True

# The published guide has one source-backed hospital and campus.
_HOSPITAL_NAME = re.compile(r'南京医科大学附属泰州人民医院|泰州市?人民医院')
OTHER_HOSPITAL = '当前挂号资料仅覆盖江苏泰州市人民医院总院区。您提到的医院请以该院官方挂号渠道为准。'
_MAIN = re.compile(r'总院区?|本部')
_CAMPUS = re.compile(r'总院区?|本部|(?:海陵|迎春|东|西|南|北)院(?:区)?|院区|分院')
_NEGATED_DESTINATION = re.compile(
    r'(?:不(?:想|打算|准备|是(?:要)?)?去|不在|不是|不考虑|别去|排除|并非)\s*'
    r'(?:江苏省?)?\s*(?:(?:南京医科大学附属泰州人民医院|泰州市?人民医院)的?)?\s*$'
)
HOSPITAL_PROMPT = '请确认要去的医院全名和院区。当前挂号资料覆盖江苏泰州市人民医院总院区。'
CAMPUS_PROMPT = '要去泰州市人民医院的哪个院区？如果是太湖路366号，请回复“总院区”。'


def hospital_notice(query):
    matches = list(_HOSPITAL_NAME.finditer(query))
    if not matches:
        # A bare “总院区” or “人民医院” still needs a hospital identity.
        if re.search(r'[\u4e00-\u9fff]{2,}(?:医院|卫生院|保健院|医疗中心)', query):
            return OTHER_HOSPITAL + ' 如指江苏泰州总院区，请确认完整院名。'
        return HOSPITAL_PROMPT
    if any(_NEGATED_DESTINATION.search(query[:m.start()]) for m in matches):
        return HOSPITAL_PROMPT
    remaining = _HOSPITAL_NAME.sub('', query)
    # A new clause can refer back to the named hospital's site or app.
    remaining = re.sub(r'(?:^|[，。？！,;；\s]|这家|该)医院(?=的?(?:官网|公众号|小程序|挂号平台))', '', remaining)
    if re.search(r'医院|卫生院|保健院|医疗中心|附[一二三]院|附属', remaining):
        return OTHER_HOSPITAL
    return ''


def campus_notice(question):
    notice = city_notice(question, registration=True) or hospital_notice(question)
    if notice:
        return notice
    if not address_matches(question, '太湖路366号'):
        return '您填写的门牌与江苏泰州市人民医院总院区（太湖路366号）不一致。请核对目标医院和地址后再查询挂号。'
    main = False
    for match in _CAMPUS.finditer(question):
        negated = bool(_NEGATED_DESTINATION.search(question[:match.start()]))
        if _MAIN.fullmatch(match[0]):
            if negated:
                return '当前工具仅覆盖泰州市人民医院总院区。请通过目标院区官方渠道确认。'
            main = True
        elif not negated:
            return '当前工具仅覆盖泰州市人民医院总院区。请通过目标院区官方渠道确认。'
    return '' if main else CAMPUS_PROMPT


def registration_query(question):
    for campus in reversed(list(_CAMPUS.finditer(question))):
        prefix = _NEGATED_DESTINATION.search(question[:campus.start()])
        if prefix:
            question = question[:prefix.start()] + question[campus.end():]
    return '泰州市人民医院总院区 挂号 ' + question
