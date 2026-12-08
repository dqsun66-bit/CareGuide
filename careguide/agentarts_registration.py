"""Read-only AgentArts demo gateway for the Taizhou main campus."""

import asyncio
import json
import os
import secrets
from urllib.parse import urlencode

import httpx
from fastapi import Depends, FastAPI, HTTPException
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, ConfigDict, Field

from .agentarts_destination import campus_notice, city_notice, explicit_city, registration_query
from .amap_models import RouteRequest
from .agentarts_judge import JudgeOperation, judge_operation, open_session
from . import official_registration
from . import agentarts_parking
from . import agentarts_turn
from .workflow_read_model import interpret_read_followup
from .agentarts_state import session_store
from .service_identity import identity


app = FastAPI(title="CareGuide 挂号资料查询", docs_url=None, redoc_url=None, openapi_url=None)
key_header = APIKeyHeader(name="X-CareGuide-Key", auto_error=False)


def authenticate(key: str | None = Depends(key_header)):
    expected = os.environ.get("CAREGUIDE_AGENTARTS_KEY", "")
    if not expected or not key or not secrets.compare_digest(expected.encode(), key.encode()):
        raise HTTPException(401, "插件密钥无效")


@app.get('/health', dependencies=[Depends(authenticate)])
async def startup_health():
    """Authenticated local readiness without running tools or a model."""
    return {'status': 'ok', 'identity': identity('careguide-agentarts')}


class RegistrationQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=200)


@app.post("/registration", dependencies=[Depends(authenticate)])
async def registration(request: RegistrationQuestion):
    reviewed = official_registration.for_question(request.question)
    if reviewed:
        return reviewed
    notice = campus_notice(request.question)
    if notice:
        return {"hospital": "", "evidence": [], "message": notice}
    payload = {
        "agent": "appointment",
        "tool": "lookup_hospital_guide",
        "arguments": {
            "hospital_id": "js_taizhou_001",
            "campus": "js_taizhou_001_main",
            "section": "all",
            "query": registration_query(request.question),
            "top_k": 3,
        },
    }
    result = await backend('POST', '/tools/query', json=payload)
    try:
        rows = result["evidence"]
        if not isinstance(rows, list):
            raise ValueError("Invalid evidence list")
        evidence = [
            {"title": item["title"], "content": item["content"], "url": item["source"]["url"]}
            for item in rows if item["source"]["tier"] == "hospital_official"
        ]
        if any(not all(isinstance(v, str) and v.strip() for v in row.values()) for row in evidence):
            raise ValueError("Incomplete official evidence")
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(502, {"code": "invalid_upstream_response", "retryable": False,
                                  "message": "挂号资料格式不完整"}) from exc
    for item in evidence:
        if item["url"] == "https://www.jstzhospital.com/gwrk/xwzx/yyxw/content_1772":
            item["content"] += (
                "\n微信小程序入口（项目实测的分享口令）："
                "#小程序://泰州人民医院互联网医院/1wGRDDgpEQNsJGg"
                "\n复制上一行从 # 开始的完整口令，发送到微信文件传输助手，"
                "点开发出的消息进入医院小程序首页，再选择“当日挂号”或“预约挂号”。"
            )
    return {"hospital": "南京医科大学附属泰州人民医院总院区", "evidence": evidence}


class CampusSearch(BaseModel):
    query: str = Field(min_length=1, max_length=100)
    city: str = Field(default="泰州", min_length=1, max_length=50)


class ParkingSearch(BaseModel):
    hospital_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,100}$")
    radius_m: int = Field(default=1000, ge=1, le=50000)
    parking_session: str | None = Field(default=None, pattern=r'^[A-Za-z0-9_-]{43}$')


class DemoReplan(BaseModel):
    parking_lot_id: str = Field(min_length=1, max_length=100)
    available_spaces: int = Field(ge=0)
    max_walking_distance_m: int = Field(default=1000, ge=0, le=5000)
    requires_wheelchair_access: bool = False


class KnowledgeSearch(BaseModel):
    query: str = Field(min_length=1, max_length=500)


class ToolResult(BaseModel):
    result: str = Field(description="本次查询的结构化 JSON 文本，保留来源、模拟标记及未知项")


async def backend(method, path, **kwargs):
    safe_read = method == 'GET' or (method == 'POST' and path in {'/tools/query', '/search', '/map/routes', '/hospital-guide'})
    attempts = 2 if safe_read else 1
    try:
        async with asyncio.timeout(18):
            async with httpx.AsyncClient(timeout=httpx.Timeout(8, connect=2), trust_env=False) as client:
                for attempt in range(attempts):
                    try:
                        response = await client.request(method, 'http://127.0.0.1:8010' + path, **kwargs)
                        response.raise_for_status()
                        return response.json()
                    except httpx.HTTPStatusError as exc:
                        retryable = exc.response.status_code in {502, 503, 504}
                        if retryable and attempt + 1 < attempts:
                            await asyncio.sleep(0.15)
                            continue
                        code = ('upstream_authentication' if exc.response.status_code in {401, 403}
                                else 'upstream_unavailable' if retryable else 'upstream_rejected')
                        raise HTTPException(502 if exc.response.status_code in {401, 403} else exc.response.status_code,
                                            {'code': code, 'retryable': retryable,
                                             'message': '查询服务鉴权配置异常' if code == 'upstream_authentication'
                                             else '查询服务未能完成请求'}) from exc
                    except httpx.RequestError as exc:
                        if attempt + 1 < attempts:
                            await asyncio.sleep(0.15)
                            continue
                        if isinstance(exc, httpx.TimeoutException):
                            raise HTTPException(504, {'code': 'upstream_timeout', 'retryable': safe_read,
                                                      'message': '查询服务响应超时'}) from exc
                        raise HTTPException(502, {'code': 'upstream_unavailable', 'retryable': True,
                                                  'message': '查询服务暂时不可用'}) from exc
                    except ValueError as exc:
                        raise HTTPException(502, {'code': 'invalid_upstream_response', 'retryable': False,
                                                  'message': '查询服务返回的数据无效'}) from exc
    except TimeoutError as exc:
        raise HTTPException(504, {'code': 'upstream_timeout', 'retryable': safe_read,
                                 'message': '查询超时，请稍后重试；不会重复执行确认操作'}) from exc


def tool_result(data):
    return ToolResult(result=json.dumps(data, ensure_ascii=False, separators=(",", ":")))


@app.post("/campuses", dependencies=[Depends(authenticate)], operation_id="findCampuses")
async def campuses(request: CampusSearch) -> ToolResult:
    """查询真实院区，按名称和地址向用户确认目标院区。"""
    notice = city_notice(request.query, registration=False)
    if notice:
        return tool_result({"hospitals": [], "message": notice + " 确认后请重新查询停车。"})
    city = explicit_city(request.query) or request.city
    return tool_result(await backend("GET", "/map/hospitals/search",
                                     params={"q": request.query, "city": city}))


@app.post("/parking", dependencies=[Depends(authenticate)], operation_id="findParking")
async def parking(request: ParkingSearch) -> ToolResult:
    """使用上一步已确认的真实院区 ID 查询周边停车场及驾车入口。未知余位或无障碍信息应保留。"""
    previous = None
    if request.parking_session:
        try:
            previous = session_store().read(request.parking_session, 'parking')
        except LookupError as exc:
            agentarts_parking.state_error(exc)
    data = await backend("GET", f"/map/hospitals/{request.hospital_id}/parking",
                         params={"radius_m": request.radius_m})
    return tool_result(agentarts_parking.save_candidates(
        data, hospital_id=request.hospital_id, parking_session=request.parking_session, previous=previous))


@app.post('/parking-plan', dependencies=[Depends(authenticate)], operation_id='selectParkingAndPlan')
async def parking_plan(request: agentarts_parking.ParkingPlan) -> ToolResult:
    """用户选择停车场后，用保存的候选同时返回驾车链接和停车后步行路线。"""
    return tool_result(await agentarts_parking.plan(request, backend))


@app.post('/parking-resume', dependencies=[Depends(authenticate)], operation_id='resumeParkingTask')
async def parking_resume(request: agentarts_parking.ParkingResume) -> ToolResult:
    """恢复当前对话的院区、候选版本与已选停车场，不重新执行其他任务。"""
    return tool_result(agentarts_parking.resume(request.parking_session))


@app.post('/workflow-turn', dependencies=[Depends(authenticate)])
async def workflow_turn(request: agentarts_turn.TurnRequest):
    async def lookup(question):
        return await registration(RegistrationQuestion(question=question))
    async def guide(target, question):
        target = target or {}
        return await backend('POST', '/hospital-guide', json={
            'query': question, 'hospital_name': target.get('name', ''),
            'address': target.get('address', ''), 'city': target.get('city_name') or ''})
    from .workflow_read_model import interpret_visit_request
    return await agentarts_turn.run(request, backend, lookup, present_read_errors=True,
                                   hospital_guide=guide, semantic_resolver=interpret_read_followup,
                                   visit_resolver=interpret_visit_request)


@app.post("/route", dependencies=[Depends(authenticate)], operation_id="planMapRoute")
async def route(request: RouteRequest) -> ToolResult:
    """使用上一步返回的坐标规划路线。停车后步行时，起点为停车场、终点为院区。"""
    data = await backend("POST", "/map/routes", json=request.model_dump())
    data["route"].pop("polyline", None)
    for step in data["route"].get("steps", []):
        step.pop("polyline", None)
    return tool_result(data)


@app.post("/demo-replan", dependencies=[Depends(authenticate)], operation_id="simulateParkingReplan")
async def demo_replan(request: DemoReplan) -> ToolResult:
    """在合成停车场演示车位变化后的行程重规划。回答须注明模拟。"""
    return tool_result(await backend("POST", "/demo/parking/replan", json={
        "hospital_id": "tzph-taihu-demo",
        "event": {"parking_lot_id": request.parking_lot_id, "available_spaces": request.available_spaces},
        "requires_wheelchair_access": request.requires_wheelchair_access,
        "max_walking_distance_m": request.max_walking_distance_m,
    }))


@app.post("/knowledge-search", dependencies=[Depends(authenticate)], operation_id="searchCareGuideKnowledge")
async def knowledge_search(request: KnowledgeSearch) -> ToolResult:
    """检索 CareGuide 知识库，使用检索结果及其来源回答。"""
    return tool_result(await backend("POST", "/search", params={"query": request.query, "top_k": 3}))

@app.post("/judge-start", dependencies=[Depends(authenticate)], operation_id="startJudgeDemo")
async def judge_start() -> ToolResult:
    """创建独立的合成评委会话。首次体验预约、咨询、审核或评测时调用，保留 session。"""
    return tool_result(open_session())


@app.post("/judge-operation", dependencies=[Depends(authenticate)], operation_id="runJudgeDemo")
async def judge_run(request: JudgeOperation) -> ToolResult:
    """使用当前会话的合成数据。查询后按真实返回的 ID 操作。confirm 须等待用户明确确认。"""
    return tool_result(await judge_operation(request))
