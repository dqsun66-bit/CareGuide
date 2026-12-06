from datetime import date
from types import SimpleNamespace

import pytest

from careguide.corpus import Corpus
from careguide.domain import AgentType
from careguide.hospital_corpus.retrieval import (
    HospitalRetrievalReport,
    HospitalRetrievalResult,
)
from careguide.retrieval.knowledge_base import MedicalKnowledgeBase
from careguide.tools import MedicalToolRegistry


TODAY = date(2026, 12, 6)


class ScopedHospitalKnowledge:
    def __init__(self, categories):
        self.categories = categories
        self.calls = []
        self.corpus = SimpleNamespace(manifest=SimpleNamespace(version="test-corpus"))
        self.campus = SimpleNamespace(
            campus_id="ah_hefei_001_central", official_name="中区"
        )
        self.hospital = SimpleNamespace(
            hospital_id="ah_hefei_001", campuses=(self.campus,)
        )

    def resolve_hospital(self, identity):
        assert identity == self.hospital.hospital_id
        return self.hospital

    def resolve_campus(self, hospital, identity):
        assert hospital is self.hospital
        assert identity == self.campus.campus_id
        return self.campus

    def search_with_report(self, query, hospital, *, category, **kwargs):
        self.calls.append(category)
        evidence = tuple(
            {
                "id": f"record-{item}",
                "content": (
                    "请携带本人有效身份证件及就诊卡。"
                    if item == "visit_preparation"
                    else "可通过医院官方微信公众号预约挂号。"
                ),
                "scope": {
                    "hospital_id": hospital,
                    "campus_id": self.campus.campus_id,
                    "category": item,
                },
                "source": {"url": f"https://hospital.example/{item}"},
            }
            for item in sorted(self.categories)
            if category is None or item in category
        )
        return HospitalRetrievalResult(
            evidence,
            HospitalRetrievalReport("bm25", len(evidence), 0, len(evidence), False, 0, len(evidence)),
        )


def lookup(categories, *, query=None, section="materials"):
    knowledge = ScopedHospitalKnowledge(categories)
    registry = MedicalToolRegistry(
        MedicalKnowledgeBase(Corpus()), hospital_knowledge=knowledge
    )
    response = registry.query(
        AgentType.APPOINTMENT,
        "lookup_hospital_guide",
        {
            "hospital_id": knowledge.hospital.hospital_id,
            "campus": knowledge.campus.campus_id,
            "section": section,
            **({"query": query} if query is not None else {}),
        },
        today=TODAY,
    )
    return response, knowledge


@pytest.mark.parametrize("query", [None, "挂号需要带哪些证件材料", "预约需要携带什么材料"])
def test_materials_without_preparation_evidence_is_not_covered(query):
    response, _ = lookup({"appointment"}, query=query)

    assert response["status"] == "not_covered"
    assert response["evidence"] == []
    assert response["missing_categories"] == ["visit_preparation"]


def test_materials_returns_only_preparation_evidence_when_appointments_also_exist():
    response, _ = lookup({"appointment", "visit_preparation"})

    assert response["status"] == "found"
    assert {item["scope"]["category"] for item in response["evidence"]} == {
        "visit_preparation"
    }


@pytest.mark.parametrize("query", ["挂号需要带哪些证件材料", "预约需要携带什么材料", "挂专家号需要带什么"])
def test_materials_query_does_not_expand_search_to_appointment(query):
    response, knowledge = lookup({"appointment", "visit_preparation"}, query=query)

    assert knowledge.calls == [{"visit_preparation"}]
    assert response["requested_categories"] == ["visit_preparation"]


@pytest.mark.parametrize("section", ["channels", "process", "all"])
def test_other_sections_keep_query_category_inference(section):
    response, knowledge = lookup(
        {"appointment", "visit_preparation"},
        query="挂号需要带什么材料",
        section=section,
    )

    assert response["status"] == "found"
    assert {"appointment", "visit_preparation"} <= knowledge.calls[0]
