import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from careguide import agentarts_turn as turn
from careguide.corpus import Corpus
from careguide.hospital_corpus.retrieval import HospitalKnowledgeBase
from careguide.hospital_corpus.store import HospitalCorpus
from careguide.retrieval.knowledge_base import MedicalKnowledgeBase
from careguide.tools import MedicalToolRegistry


@pytest.fixture
def registry():
    corpus = HospitalCorpus.load(Path("data/jiangsu_hospitals_v2"))
    return MedicalToolRegistry(
        MedicalKnowledgeBase(Corpus()),
        hospital_knowledge=HospitalKnowledgeBase(corpus, mode="bm25"),
    )


def lookup(registry, **fields):
    from careguide.hospital_guide import HospitalGuideLookup, lookup_official_guide

    return lookup_official_guide(HospitalGuideLookup(**fields), registry)


def test_confirmed_map_hospital_uses_scoped_official_records(registry):
    result = lookup(
        registry,
        query="这家医院怎么挂号",
        hospital_name="南京鼓楼医院",
        address="中山路321号",
        city="南京市",
    )
    assert result["status"] == "found"
    assert result["hospital_corpus_version"] == "jiangsu-hospitals-v2"
    assert result["target"]["hospital_id"] == "js_nanjing_002"
    assert all(
        e["scope"]["hospital_id"] == "js_nanjing_002" for e in result["evidence"]
    )


def test_explicit_hospital_and_address_resolve_without_old_state(registry):
    result = lookup(registry, query="南京鼓楼医院中山路321号怎么挂号")
    assert result["status"] == "found"


@pytest.mark.parametrize(
    "fields",
    [
        {"hospital_name": "南京鼓楼医院", "city": "合肥市", "address": "中山路321号"},
        {"hospital_name": "南京鼓楼医院", "city": "南京", "address": "中山路3210号"},
        {"hospital_name": "南京鼓楼医院", "city": "南京", "address": "广州路321号"},
        {"hospital_name": "南京市儿童医院", "city": "南京", "address": ""},
        {"hospital_name": "南京市儿童医院河西院区", "city": "南京", "address": "广州路72号"},
        {"hospital_name": "南京鼓楼医院", "city": "南京", "address": "合肥市中山路321号"},
        {"hospital_name": "南京鼓楼医院江北院区", "city": "南京", "address": "中山路321号"},
        {"hospital_name": "泰州市人民医院南院区", "city": "泰州", "address": "太湖路366号"},
        {"hospital_name": "南京鼓楼医院本部", "city": "南京", "address": "广州路"},
    ],
)
def test_identity_conflicts_and_missing_campus_never_fall_back_to_another_hospital(
    registry, fields
):
    result = lookup(registry, query="怎么挂号", **fields)
    assert result["status"] == "needs_clarification"
    assert result["evidence"] == []
    assert result["reason"] != "hospital_not_covered"


@pytest.mark.parametrize(
    "query",
    [
        "不是南京鼓楼医院，我想查挂号",
        "南京鼓楼医院还是江苏省人民医院怎么挂号",
        "如果去南京鼓楼医院怎么挂号",
        "不考虑南京鼓楼医院本部怎么挂号",
        "南京鼓楼医院江北院区中山路321号怎么挂号",
        "南京鼓楼医院本部广州路怎么挂号",
        "不想去南京鼓楼医院本部怎么挂号",
        "南京鼓楼医院本部合肥市中山路321号怎么挂号",
    ],
)
def test_ambiguous_or_negated_query_does_not_authorize_destination(registry, query):
    result = lookup(registry, query=query)
    assert result["evidence"] == []


def test_unknown_hospital_is_explicit_not_covered(registry):
    result = lookup(
        registry, query="这家医院挂号", hospital_name="安徽省立医院", address="庐江路17号", city="合肥"
    )
    assert result["reason"] == "hospital_not_covered"


def test_api_is_read_only_and_exposes_official_scoped_results(registry):
    from careguide.api import app, get_registry

    app.dependency_overrides[get_registry] = lambda: registry
    try:
        client = TestClient(app)
        response = client.post(
            "/hospital-guide",
            json={
                "query": "怎么挂号",
                "hospital_name": "南京鼓楼医院",
                "address": "中山路321号",
                "city": "南京",
            },
        )
        assert response.status_code == 200
        assert response.json()["status"] == "found"
        assert response.json()["side_effects"] == []
    finally:
        app.dependency_overrides.pop(get_registry, None)


def test_agentarts_saved_hospital_calls_corpus_and_preserves_parking_task(monkeypatch):
    monkeypatch.setenv("CAREGUIDE_AGENTARTS_KEY", "guide-test-key")
    req = turn.TurnRequest(
        query="这家医院怎么挂号",
        user_id="u",
        conversation_id="c",
        decision=json.dumps({"kind": "registration"}),
    )
    req.state = turn.encode_state(
        req,
        {
            "phase": "hospital_selected",
            "hospital": {
                "hospital_id": "MAP1",
                "name": "南京鼓楼医院",
                "address": "中山路321号",
                "city_name": "南京市",
            },
            "parking_session": "old-parking-token",
        },
    )
    seen = []

    async def guide(target, query):
        seen.append((target["name"], query))
        return {
            "status": "found",
            "target": target,
            "evidence": [
                {
                    "content": "官网公布的预约挂号指引。",
                    "source": {"url": "https://www.njglyy.com/guide"},
                }
            ],
        }

    result = asyncio.run(turn.run(req, None, None, hospital_guide=guide))
    assert seen == [("南京鼓楼医院", req.query)]
    assert "官网公布的预约挂号指引" in result["answer"]
    state = turn.decode_state(req.model_copy(update={"state": result["state"]}))
    assert state["parking_session"] == "old-parking-token"


def test_material_followup_reuses_signed_official_hospital_even_if_classifier_clarifies(
    monkeypatch,
):
    monkeypatch.setenv("CAREGUIDE_AGENTARTS_KEY", "guide-test-key")
    req = turn.TurnRequest(
        query="这家医院挂号需要带哪些证件和材料",
        user_id="u",
        conversation_id="c",
        decision=json.dumps({"kind": "clarify"}),
    )
    req.state = turn.encode_state(
        req,
        {
            "phase": "registration",
            "registration_hospital": {
                "name": "南京鼓楼医院",
                "address": "中山路321号",
                "city_name": "南京",
            },
        },
    )
    seen = []

    async def guide(target, query):
        seen.append(target["name"])
        return {
            "status": "not_covered",
            "reason": "official_information_not_covered",
            "message": "当前来源未说明完整材料清单。",
            "evidence": [],
        }

    result = asyncio.run(turn.run(req, None, None, hospital_guide=guide))
    assert seen == ["南京鼓楼医院"]
    assert "未说明完整材料清单" in result["answer"]


def test_agentarts_does_not_hide_corpus_coverage_gap_with_old_static_success(
    monkeypatch,
):
    monkeypatch.setenv("CAREGUIDE_AGENTARTS_KEY", "guide-test-key")
    req = turn.TurnRequest(
        query="泰州市人民医院总院区太湖路366号怎么挂号",
        user_id="u",
        conversation_id="c",
        decision=json.dumps({"kind": "registration"}),
    )

    async def guide(target, query):
        return {
            "status": "not_covered",
            "reason": "official_information_not_covered",
            "message": "当前院区没有可用的有效官方资料。",
            "evidence": [],
        }

    async def forbidden(*args, **kwargs):
        pytest.fail("A covered-corpus failure must not become old static success")

    result = asyncio.run(turn.run(req, forbidden, forbidden, hospital_guide=guide))
    assert "没有可用的有效官方资料" in result["answer"]


def test_production_gateway_supplies_official_guide_adapter(monkeypatch):
    from careguide import agentarts_registration as gateway

    monkeypatch.setenv("CAREGUIDE_AGENTARTS_KEY", "guide-test-key")

    async def run(request, backend, registration, **kwargs):
        assert callable(kwargs.get("hospital_guide"))
        return {"answer": "ok", "state": "", "context": ""}

    monkeypatch.setattr(gateway.agentarts_turn, "run", run)
    response = TestClient(gateway.app).post(
        "/workflow-turn",
        headers={"X-CareGuide-Key": "guide-test-key"},
        json={"query": "你好", "user_id": "u", "conversation_id": "c", "decision": ""},
    )
    assert response.status_code == 200


def test_corpus_service_failure_is_explicit_and_does_not_expose_exception(
    registry, monkeypatch
):
    from careguide.api import app, get_registry

    def fail(*args, **kwargs):
        raise RuntimeError("provider-private-detail")

    monkeypatch.setattr(registry, "lookup_hospital_guide", fail)
    app.dependency_overrides[get_registry] = lambda: registry
    try:
        response = TestClient(app).post(
            "/hospital-guide",
            json={"query": "怎么挂号", "hospital_name": "南京鼓楼医院", "address": "中山路321号"},
        )
        assert response.status_code == 502
        assert "provider-private-detail" not in response.text
    finally:
        app.dependency_overrides.pop(get_registry, None)


def test_failed_new_hospital_combined_request_never_parks_at_old_hospital(monkeypatch):
    from fastapi import HTTPException

    monkeypatch.setenv("CAREGUIDE_AGENTARTS_KEY", "guide-test-key")
    req = turn.TurnRequest(
        query="苏州大学附属第一医院平海路899号怎么挂号，周边停车",
        user_id="u",
        conversation_id="c",
        decision=json.dumps({"kind": "registration"}),
    )
    old = {"name": "南京鼓楼医院", "address": "中山路321号", "city_name": "南京市"}
    req.state = turn.encode_state(
        req,
        {
            "phase": "registration",
            "registration_hospital": old,
            "hospital": old,
            "parking_session": "old-route",
        },
    )

    async def guide(*args):
        raise HTTPException(502, {"code": "upstream_unavailable"})

    async def forbidden(*args, **kwargs):
        pytest.fail("A failed new-hospital guide must not execute old-hospital parking")

    result = asyncio.run(
        turn.run(
            req, forbidden, forbidden, hospital_guide=guide, present_read_errors=True
        )
    )
    assert "稍后" in result["answer"]
    state = turn.decode_state(req.model_copy(update={"state": result["state"]}))
    assert "registration_hospital" not in state
    assert state["phase"] == "destination_pending"
    assert state["parking_session"] == "old-route"


def test_failed_explicit_taizhou_guide_can_only_continue_with_current_taihu_destination(
    monkeypatch,
):
    from fastapi import HTTPException

    monkeypatch.setenv("CAREGUIDE_AGENTARTS_KEY", "guide-test-key")
    req = turn.TurnRequest(
        query="泰州市人民医院总院区太湖路366号怎么挂号，周边停车",
        user_id="u",
        conversation_id="c",
        decision=json.dumps({"kind": "registration"}),
    )
    req.state = turn.encode_state(
        req,
        {
            "phase": "registration",
            "registration_hospital": {
                "name": "南京鼓楼医院",
                "address": "中山路321号",
                "city_name": "南京",
            },
        },
    )

    async def guide(*args):
        raise HTTPException(502, {"code": "upstream_unavailable"})

    calls = []

    async def backend(method, path, **kwargs):
        calls.append(kwargs["params"]["q"])
        assert kwargs["params"]["q"] == "南京医科大学附属泰州人民医院"
        return {"simulation": False, "hospitals": []}

    result = asyncio.run(
        turn.run(req, backend, None, hospital_guide=guide, present_read_errors=True)
    )
    assert calls and "出行与停车" in result["answer"]


@pytest.mark.parametrize("query", ["这家医院广州路怎么挂号", "这家医院广州路321号怎么挂号"])
def test_current_street_cannot_be_overridden_by_saved_address(registry, query):
    assert not turn._guide_reference(query)
    value = lookup(
        registry, query=query, hospital_name="南京鼓楼医院", address="中山路321号", city="南京"
    )
    assert value["status"] == "needs_clarification"
    assert value["evidence"] == []


def test_unresolved_reference_asks_for_current_identity_without_old_coverage_claim(
    monkeypatch,
):
    monkeypatch.setenv("CAREGUIDE_AGENTARTS_KEY", "guide-test-key")
    req = turn.TurnRequest(
        query="这家医院广州路321号怎么挂号",
        user_id="u",
        conversation_id="c",
        decision=json.dumps({"kind": "registration"}),
    )
    req.state = turn.encode_state(
        req,
        {
            "phase": "registration",
            "registration_hospital": {
                "name": "南京鼓楼医院",
                "address": "中山路321号",
                "city_name": "南京",
            },
        },
    )

    async def guide(target, query):
        assert target is None
        return {
            "status": "not_covered",
            "reason": "hospital_not_covered",
            "evidence": [],
        }

    result = asyncio.run(turn.run(req, None, None, hospital_guide=guide))
    assert "仅覆盖" not in result["answer"]
    assert "地址" in result["answer"]
    state = turn.decode_state(req.model_copy(update={"state": result["state"]}))
    assert state["phase"] == "destination_pending"
