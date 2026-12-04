import pytest
import subprocess
import sys

from careguide import official_registration as sources


@pytest.mark.parametrize('name,address,campus,url', [
    ('安徽医科大学第一附属医院(绩溪路院区)', '合肥市蜀山区绩溪路218号',
     '绩溪路院区', 'https://www.ayfy.com/info/1552/20663.htm'),
    ('安徽医科大学第一附属医院', '绩溪路218号',
     '绩溪路院区', 'https://www.ayfy.com/info/1552/20663.htm'),
    ('安医大一附院（绩溪路院区）', '',
     '绩溪路院区', 'https://www.ayfy.com/info/1552/20663.htm'),
    ('安徽省儿童医院（望江路院区）', '安徽省合肥市望江东路39号',
     '望江路院区', 'http://www.ahetyy.com/spinfo_7.html'),
    ('安徽省儿童医院', '望江东路39号',
     '望江路院区', 'http://www.ahetyy.com/spinfo_7.html'),
    ('安徽省儿童医院(望江路院区)', '芜湖路街道望江东路39号',
     '望江路院区', 'http://www.ahetyy.com/spinfo_7.html'),
])
def test_reviewed_campus_matches_map_identity(name, address, campus, url):
    result = sources.for_hospital({'name': name, 'address': address, 'city_name': '合肥市'})
    assert result is not None
    assert campus in result['hospital']
    assert result['checked_on'] == '2026-12-03'
    assert result['target']['city_name'] == '合肥市'
    assert campus in result['target']['name']
    assert url in result['evidence'][0]['content']
    assert '公众号' in result['evidence'][0]['content']
    assert '#小程序' not in str(result)


@pytest.mark.parametrize('question,campus', [
    ('安徽医科大学第一附属医院绩溪路院区怎么挂号', '绩溪路院区'),
    ('安医大一附院绩溪路218号预约入口', '绩溪路院区'),
    ('安徽省儿童医院望江路院区挂号链接', '望江路院区'),
    ('合肥安徽省儿童医院望江东路39号怎么预约', '望江路院区'),
    ('请问我想去合肥的安徽省儿童医院望江路院区，能帮我查一下手机挂号入口吗？', '望江路院区'),
    ('麻烦给我安徽医科大学第一附属医院绩溪路院区的官方预约网址，谢谢', '绩溪路院区'),
    ('明天去安徽医科大学第一附属医院绩溪路院区怎么挂号，附近哪里停车', '绩溪路院区'),
    ('我坐轮椅去安徽省儿童医院望江路院区怎么挂号，家人开车送我哪里停车', '望江路院区'),
    ('安徽省儿童医院望江路院区儿科怎么挂号，给我前两个停车场', '望江路院区'),
])
def test_explicit_campus_question_has_reviewed_guide(question, campus):
    result = sources.for_question(question)
    assert result is not None and campus in result['hospital']


@pytest.mark.parametrize('hospital', [
    {'name': '安徽医科大学第一附属医院'},
    {'name': '安徽省儿童医院'},
    {'name': '安徽医科大学第一附属医院（高新院区）', 'address': '绩溪路218号'},
    {'name': '安徽省儿童医院（深圳路院区）', 'address': '望江东路39号'},
    {'name': '安徽省儿童医院（望江路院区）', 'city_name': '泰州市'},
    {'name': '安徽医科大学第一附属医院（绩溪路院区）', 'address': '长江路218号'},
    {'name': '安徽医科大学第一附属医院（绩溪路院区）', 'address': '绩溪路2180号'},
    {'name': '安徽省儿童医院（望江路院区）', 'address': '望江东路139号'},
    {'name': '安徽省儿童医院（望江路院区）', 'address': '望江东路139'},
    {'name': '安徽省儿童医院门诊部', 'address': '望江东路39号'},
    {'name': '安徽省儿童医院（望江路院区）', 'address': '望江东路39号或芜湖路39号'},
    {'name': '安徽医科大学第一附属医院（绩溪路院区）', 'address': '绩溪路218号或新路218号'},
])
def test_unknown_or_conflicting_campus_has_no_reviewed_match(hospital):
    assert sources.for_hospital(hospital) is None


@pytest.mark.parametrize('question', [
    '安徽医科大学第一附属医院怎么挂号',
    '安徽省儿童医院怎么挂号',
    '不是安徽省儿童医院望江路院区，给我挂号链接',
    '我不想去安徽医科大学第一附属医院绩溪路院区，怎么挂号',
    '安徽省儿童医院望江路院区和安徽省立医院怎么挂号',
    '安徽医科大学第一附属医院绩溪路院区和北京协和医院挂号',
    '泰州安徽省儿童医院望江路院区预约',
    '浙江安徽医科大学第一附属医院绩溪路218号挂号',
    '安徽省儿童医院望江路院区深圳路院区挂号',
    '安徽医科大学第一附属医院绩溪路院区高新院区挂号',
    '安徽医科大学第一附属医院绩溪路院区绩溪路2180号挂号',
    '安徽省儿童医院望江路院区望江东路139号挂号',
    '安徽省儿童医院望江路院区望江东路139挂号',
    '安徽省儿童医院望江路院区未来院区挂号',
    '芜湖市安徽省儿童医院望江路院区怎么挂号',
    '我不去合肥的安徽省儿童医院望江路院区怎么挂号',
    '安徽省儿童医院望江路院区望江东路39号或芜湖路39号挂号',
    '安徽医科大学第一附属医院绩溪路院区绩溪路218号或新路218号挂号',
    '芜湖安徽省儿童医院望江路院区怎么挂号',
    '蚌埠安徽医科大学第一附属医院绩溪路院区挂号入口',
    '安徽省儿童医院望江路院区中区怎么挂号',
])
def test_question_never_crosses_hospitals_cities_or_campuses(question):
    assert sources.for_question(question) is None


def test_existing_provincial_hospital_guide_is_unchanged():
    result = sources.for_question('安徽省立医院庐江路17号怎么挂号')
    assert result['hospital'] == sources.NAME
    assert sources.BOOKING_URL in result['evidence'][0]['content']
    assert '选择中区' in result['evidence'][0]['content']


def test_repeated_conversational_prefix_rejects_without_backtracking_delay():
    subprocess.run([sys.executable, '-c',
        "from careguide import official_registration as s; "
        "assert s.for_question('我想' * 40 + 'X安徽省儿童医院望江路院区挂号') is None"],
        check=True, timeout=4)
