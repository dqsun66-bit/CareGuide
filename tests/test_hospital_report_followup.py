import asyncio
import json

import pytest

from careguide import agentarts_turn as turn


HOSPITAL = {
    "hospital_id": "ah_hefei_001",
    "campus_id": "ah_hefei_001_central",
    "name": "中国科学技术大学附属第一医院(安徽省立医院)",
    "address": "安徽省合肥市庐阳区庐江路17号",
    "city_name": "合肥市",
}
REPORT_QUERIES = [
    "这家医院怎么查询报告",
    "这家医院怎么查报告",
    "这家医院报告怎么查",
    "这家医院如何查看检验报告",
]


@pytest.fixture(autouse=True)
def signing_key(monkeypatch):
    monkeypatch.setenv("CAREGUIDE_AGENTARTS_KEY", "report-followup-test-key")


def request(query, kind="clarify", **state):
    req = turn.TurnRequest(
        query=query,
        user_id="report-user",
        conversation_id="same-hospital-report",
        decision=json.dumps({"kind": kind}),
    )
    req.state = turn.encode_state(req, {
        "phase": "registration",
        "registration_hospital": HOSPITAL,
        **state,
    })
    return req


@pytest.mark.parametrize("query", REPORT_QUERIES)
@pytest.mark.parametrize("kind", ["clarify", "registration"])
def test_report_followup_reuses_signed_hospital_and_preserves_coverage_gap(query, kind):
    req = request(query, kind)
    calls = []

    async def guide(target, current_query):
        assert target == HOSPITAL
        calls.append(current_query)
        return {
            "status": "not_covered",
            "reason": "official_information_not_covered",
            "message": "当前医院院区的官方资料未覆盖报告查询流程，无法核实。",
            "target": target,
            "evidence": [],
        }

    response = asyncio.run(turn.run(req, None, None, hospital_guide=guide))

    assert calls == [query]
    assert "未覆盖报告查询流程" in response["answer"]
    assert "本轮医院或地址尚未确认" not in response["answer"]
    state = turn.decode_state(req.model_copy(update={"state": response["state"]}))
    assert state["registration_hospital"] == HOSPITAL
    assert state["phase"] == "registration"


@pytest.mark.parametrize("query", [
    "不是这家医院怎么查询报告",
    "这家医院广州路72号怎么查询报告",
    "这家医院南京鼓楼医院怎么查询报告",
    "假设这家医院报告怎么查",
    "如果这家医院报告怎么查",
    "假如这家医院报告怎么查",
    "怎么查询报告",
])
def test_negated_hypothetical_or_new_destination_report_query_cannot_reuse_hospital(query):
    req = request(query, "registration")
    calls = []

    async def guide(target, current_query):
        assert target is None
        calls.append(current_query)
        return {
            "status": "not_covered",
            "reason": "hospital_not_covered",
            "evidence": [],
        }

    async def no_legacy_lookup(*args, **kwargs):
        pytest.fail("An unresolved report destination must not use legacy registration")

    response = asyncio.run(turn.run(
        req, no_legacy_lookup, no_legacy_lookup, hospital_guide=guide,
        present_read_errors=True,
    ))

    assert calls == [query]
    assert "资料摘录" not in response["answer"]


@pytest.mark.parametrize("query", REPORT_QUERIES)
def test_report_reference_does_not_override_active_judge_task(query):
    req = request(query, judge_session="existing-synthetic-judge-task")

    async def forbidden(*args, **kwargs):
        pytest.fail("A report reference must not override an active judge task")

    response = asyncio.run(turn.run(req, forbidden, forbidden, hospital_guide=forbidden))

    state = turn.decode_state(req.model_copy(update={"state": response["state"]}))
    assert state["judge_session"] == "existing-synthetic-judge-task"


@pytest.mark.parametrize("query", [
    "这家医院报告是否正常",
    "这家医院帮我解读检验报告",
])
def test_clinical_report_interpretation_is_not_an_administrative_report_reference(query):
    assert not turn._guide_reference(query)
