import pytest
from fastapi.testclient import TestClient

from careguide.agentarts_registration import app, campus_notice


def test_gateway_health_requires_key_and_does_not_call_backend(monkeypatch):
    from careguide import agentarts_registration as gateway
    from careguide.service_identity import identity
    monkeypatch.setenv('CAREGUIDE_AGENTARTS_KEY', 'test-key')

    async def forbidden(*args, **kwargs):
        raise AssertionError('Readiness must not run a tool or a model')

    monkeypatch.setattr(gateway, 'backend', forbidden)
    with TestClient(app) as client:
        assert client.get('/health').status_code == 401
        response = client.get('/health', headers={'X-CareGuide-Key': 'test-key'})
    assert response.json() == {'status': 'ok', 'identity': identity('careguide-agentarts')}


@pytest.mark.parametrize("question", [
    "我只去泰州市人民医院海陵院区，怎么挂号？",
    "我不去总院区，去海陵院区。",
    "总院区和海陵院区都怎么挂号？",
    "我要去迎春院区，怎么挂号？",
    "我想去人民医院，怎么挂号？",
])
def test_gateway_withholds_main_campus_evidence(monkeypatch, question):
    monkeypatch.setenv("CAREGUIDE_AGENTARTS_KEY", "test-key")
    with TestClient(app) as client:
        response = client.post("/registration", json={"question": question},
                               headers={"X-CareGuide-Key": "test-key"})
    assert response.status_code == 200
    result = response.json()
    assert result["evidence"] == [] and not result["hospital"]
    assert "总院区" in result["message"]


@pytest.mark.parametrize("question", [
    "我想用手机挂泰州市人民医院总院区的号，怎么操作？",
    "泰州市人民医院总院区，医院公众号怎么挂号？",
    "我去泰州市人民医院总院区，不去海陵院区，挂号要带什么？",
    "泰州市人民医院，不是海陵院区，是总院区，怎么预约？",
])
def test_main_campus_can_proceed(question):
    assert campus_notice(question) == ""

@pytest.mark.parametrize('query', ['浙江台州市人民医院总院区挂号', '台州市人民医院总院区怎么挂号',
                                   '泰州市人民医院总院区五路300号怎么挂号'])
def test_conflicting_registration_returns_no_links(monkeypatch, query):
    monkeypatch.setenv('CAREGUIDE_AGENTARTS_KEY', 'test')
    with TestClient(app) as client:
        data = client.post('/registration', headers={'X-CareGuide-Key': 'test'}, json={'question': query}).json()
    assert data['message'] and not data['evidence']

@pytest.mark.parametrize('question', [
    '北京协和医院总院区怎么用手机挂号？', '泰州市中医院总院怎么挂号',
    '泰州市人民医院和北京协和医院总院区怎么挂号', '我不是去泰州市人民医院总院区，怎么挂号？',
    '总院区怎么预约？', '人民医院总院区怎么取号',
])
def test_registration_requires_supported_hospital_identity(monkeypatch, question):
    from careguide import agentarts_registration as gateway
    async def forbidden(*args, **kwargs):
        pytest.fail('Other or unconfirmed hospital must not query Taizhou registration')
    monkeypatch.setattr(gateway, 'backend', forbidden)
    monkeypatch.setenv('CAREGUIDE_AGENTARTS_KEY', 'test')
    with TestClient(app) as client:
        result = client.post('/registration', headers={'X-CareGuide-Key':'test'},
                             json={'question': question}).json()
    assert result['message'] and result['evidence'] == [] and '#小程序' not in result['message']


@pytest.mark.parametrize('name', ['泰州市人民医院','南京医科大学附属泰州人民医院','泰州人民医院'])
def test_supported_hospital_aliases(name):
    assert campus_notice(name + '总院区怎么挂号') == ''

@pytest.mark.parametrize('question', [
    '安徽省立医院怎么挂号','中国科学技术大学附属第一医院挂号入口',
    '中国科学技术大学附属第一医院（安徽省立医院）庐江路17号挂号链接',
])
def test_anhui_official_entry_is_available_through_registration_tool(monkeypatch,question):
    from careguide import agentarts_registration as gateway
    async def forbidden(*args,**kwargs):
        pytest.fail('Reviewed public source must not query Taizhou backend')
    monkeypatch.setattr(gateway,'backend',forbidden)
    result=__import__('asyncio').run(gateway.registration(gateway.RegistrationQuestion(question=question)))
    assert '安徽省立医院' in result['hospital']
    assert 'https://www.ahslyy.com.cn/jyb/col1258/index' in result['evidence'][0]['content']
    assert '#小程序' not in str(result)


@pytest.mark.parametrize('question',['安徽医科大学第一附属医院怎么挂号','浙江省立医院挂号',
                                    '不是安徽省立医院怎么挂号','安徽省立医院和北京协和医院挂号'])
def test_anhui_source_never_matches_other_or_conflicting_hospitals(question):
    from careguide import official_registration
    assert official_registration.for_question(question) is None
