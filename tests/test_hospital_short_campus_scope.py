"""Short campus labels must not be authorized by a matching street number."""
from pathlib import Path

import pytest

from careguide.corpus import Corpus
from careguide.hospital_corpus.models import Hospital
from careguide.hospital_corpus.retrieval import HospitalKnowledgeBase
from careguide.hospital_corpus.store import HospitalCorpus
from careguide.hospital_guide import HospitalGuideLookup, lookup_official_guide
from careguide.retrieval.knowledge_base import MedicalKnowledgeBase
from careguide.tools import MedicalToolRegistry
from test_hospital_corpus_models import valid_record, valid_source


@pytest.fixture(scope="module")
def registry():
    base = HospitalCorpus.load(Path("data/jiangsu_hospitals_v2"))
    hospitals, sources, records = list(base.hospitals), list(base.sources), list(base.records)
    for hospital_id, name, alias, campus_name, address in (
        ("ah_hefei_001", "中国科学技术大学附属第一医院(安徽省立医院)", "安徽省立医院", "中区", "安徽省合肥市庐阳区庐江路17号"),
        ("ah_hefei_002", "安徽医科大学第一附属医院", "安医大一附院", "绩溪路院区", "合肥市绩溪路218号"),
    ):
        campus_id, source_id = hospital_id + "_main", "src_" + hospital_id
        hospitals.append(Hospital.model_validate({
            "hospital_id": hospital_id, "official_name": name, "aliases": [alias], "city": "合肥",
            "hospital_type": "general", "grade": "三级甲等", "grade_source_id": source_id,
            "official_domains": ["hospital.example.com"],
            "campuses": [{"campus_id": campus_id, "official_name": campus_name,
                          "address": address, "address_source_id": source_id}],
        }))
        sources.append(valid_source(source_id=source_id, hospital_id=hospital_id, campus_id=campus_id,
                                    category="appointment", url="https://hospital.example.com/appointment"))
        records.append(valid_record(
            document_id=hospital_id + "_appointment", hospital_id=hospital_id, campus_id=campus_id,
            city="合肥", category="appointment", source_id=source_id,
            source_url="https://hospital.example.com/appointment", title="医院预约挂号办理渠道",
            content="医院官方提供预约挂号渠道，患者可根据官网提示选择科室并核对就诊院区，准备有效身份证件和相关病历材料，具体办理方式以当次官方预约提示为准。",
        ))
    sources.append(valid_source(source_id="src_yangzhou_report_test", hospital_id="js_yangzhou_001",
                                campus_id="js_yangzhou_001_main", category="report"))
    records.append(valid_record(
        document_id="yangzhou_report_test", hospital_id="js_yangzhou_001", campus_id="js_yangzhou_001_main",
        city="扬州", category="report", source_id="src_yangzhou_report_test", title="检查报告如何打印",
        content="医院提供检查报告查询打印服务，患者可携带有效身份证件和检查凭证，按照官方公布的报告领取时间及地点办理。报告是否已经生成以及具体办理要求，请以医院当次通知为准。",
    ))
    # Scope resolution and BM25 run against real models; these synthetic entries
    # are local fixtures and are never published as verified corpus assets.
    corpus = HospitalCorpus(base.root, base.manifest, tuple(hospitals), tuple(sources), tuple(records), base.verification)
    return MedicalToolRegistry(MedicalKnowledgeBase(Corpus()), hospital_knowledge=HospitalKnowledgeBase(corpus, mode="bm25"))


def lookup(registry, **fields):
    return lookup_official_guide(HospitalGuideLookup(**fields), registry)


@pytest.mark.parametrize("campus", ["南区", "北区", "东区", "西区", "新区", "老区"])
@pytest.mark.parametrize("hospital, street", [("安徽省立医院", "庐江路17号"), ("安医大一附院", "绩溪路218号")])
def test_unknown_short_campus_never_uses_the_known_campus_address(registry, campus, hospital, street):
    answer = lookup(registry, query=hospital + campus + street + "怎么挂号")
    assert answer["status"] == "needs_clarification"
    assert answer["reason"] == "campus_required_or_conflict"
    assert answer["evidence"] == []


@pytest.mark.parametrize("campus", ["南区", "北区", "东区", "西区", "新区", "老区"])
def test_current_short_campus_overrides_a_saved_central_destination(registry, campus):
    answer = lookup(registry, query="这家医院" + campus + "怎么挂号",
                    hospital_name="安徽省立医院", address="庐江路17号", city="合肥")
    assert answer["status"] == "needs_clarification"
    assert answer["evidence"] == []


@pytest.mark.parametrize("campus", ["南区", "北区", "东区", "西区", "新区", "老区"])
def test_map_hospital_name_with_unknown_short_campus_is_rejected(registry, campus):
    answer = lookup(registry, query="怎么挂号", hospital_name="安徽省立医院" + campus,
                    address="庐江路17号", city="合肥")
    assert answer["status"] == "needs_clarification"
    assert answer["evidence"] == []


@pytest.mark.parametrize("query", [
    "安徽省立医院的南区庐江路17号怎么挂号",
    "安徽省立医院（南区）庐江路17号怎么挂号",
    "中国科学技术大学附属第一医院(安徽省立医院)南区庐江路17号怎么挂号",
    "中国科学技术大学附属第一医院（安徽省立医院）南区庐江路17号怎么挂号",
])
def test_short_campus_after_explicit_hospital_phrases_is_rejected(registry, query):
    answer = lookup(registry, query=query)
    assert answer["status"] == "needs_clarification"
    assert answer["evidence"] == []


@pytest.mark.parametrize("fields, expected_hospital", [
    ({"query": "安徽省立医院中区庐江路17号怎么挂号"}, "ah_hefei_001"),
    ({"query": "这家医院中区怎么挂号", "hospital_name": "安徽省立医院", "address": "庐江路17号"}, "ah_hefei_001"),
    ({"query": "泰州市人民医院江苏省泰州市医药高新区太湖路366号怎么挂号"}, "js_taizhou_001"),
    ({"query": "这家医院怎么挂号", "hospital_name": "泰州市人民医院", "address": "江苏省泰州市医药高新区太湖路366号"}, "js_taizhou_001"),
    ({"query": "泰州市第二人民医院主院区健康路27号怎么挂号"}, "js_taizhou_003"),
])
def test_registered_campuses_and_administrative_addresses_still_resolve(registry, fields, expected_hospital):
    answer = lookup(registry, **fields)
    assert answer["status"] == "found"
    assert answer["target"]["hospital_id"] == expected_hospital


def test_registered_street_named_after_another_city_is_not_a_city_conflict(registry):
    answer = lookup(registry, query="报告如何打印", hospital_name="江苏省苏北人民医院",
                    address="南通西路98号", city="扬州")
    assert answer["status"] == "found"
    assert answer["target"]["hospital_id"] == "js_yangzhou_001"


@pytest.mark.parametrize("address, city", [
    ("南通西路98号", "南通"),
    ("南通市南通西路98号", "扬州"),
    ("江苏省南京市南通西路98号", "扬州"),
    ("南通西路99号", "扬州"),
])
def test_city_and_street_number_conflicts_remain_rejected(registry, address, city):
    answer = lookup(registry, query="报告如何打印", hospital_name="江苏省苏北人民医院",
                    address=address, city=city)
    assert answer["status"] == "needs_clarification"
    assert answer["evidence"] == []
