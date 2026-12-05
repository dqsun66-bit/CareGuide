"""Scoped duplication and request-time hospital evidence validity regressions."""
from copy import deepcopy
from datetime import date, timedelta
import hashlib

import pytest

from careguide.corpus import Corpus
from careguide.domain import AgentType
from careguide.hospital_corpus.dedup import duplicate_groups
from careguide.hospital_corpus.normalize import normalize_text
from careguide.hospital_corpus.retrieval import HospitalKnowledgeBase, hospital_evidence
from careguide.hospital_corpus.store import HospitalCorpus, _json_value, write_corpus
from careguide.retrieval.knowledge_base import MedicalKnowledgeBase
from careguide.tools import MedicalToolRegistry
from test_hospital_corpus_store import NOW, _write_fixture
from test_hospital_runtime import FakeCollection


TODAY = NOW.date()
HOSPITAL = "js_taizhou_003"
CAMPUS = HOSPITAL + "_main"


@pytest.mark.parametrize("dimension", ["hospital", "campus", "category"])
def test_identical_text_in_distinct_scopes_is_preserved(tmp_path, dimension):
    def duplicate(hospitals, sources, records, _verification, _root):
        other = dict(records[0], document_id="other")
        if dimension == "category":
            other["category"] = "campus"  # Contact evidence can authorize campus facts.
        elif dimension == "campus":
            other["campus_id"] = HOSPITAL + "_east"
            hospitals[0]["campuses"].append(dict(
                hospitals[0]["campuses"][0], campus_id=other["campus_id"],
                official_name="东院区"))
            sources[1]["campus_id"] = None
        else:
            other_hospital = deepcopy(hospitals[0])
            other_hospital.update(hospital_id="js_taizhou_004", official_name="测试医院", aliases=[])
            other_hospital["campuses"][0].update(campus_id="js_taizhou_004_main", address_source_id="other-contact")
            other_hospital["grade_source_id"] = "other-grade"
            hospitals.append(other_hospital)
            sources.extend([dict(sources[0], source_id="other-grade", hospital_id="js_taizhou_004"),
                            dict(sources[1], source_id="other-contact", hospital_id="js_taizhou_004", campus_id="js_taizhou_004_main")])
            other.update(hospital_id="js_taizhou_004", campus_id="js_taizhou_004_main", source_id="other-contact")
        records.append(other)

    corpus = HospitalCorpus.load(_write_fixture(tmp_path / "corpus", duplicate))
    report = corpus.validate(today=TODAY)
    assert report.errors == ()
    assert report.duplicate_groups == ()
    assert len(corpus.records) == 2


def test_same_scope_exact_duplicate_blocks_publication(tmp_path):
    def duplicate(_h, _s, records, _v, _p):
        records.append(dict(records[0], document_id="duplicate"))

    corpus = HospitalCorpus.load(_write_fixture(tmp_path / "input", duplicate))
    with pytest.raises(ValueError, match="duplicate groups"):
        write_corpus(tmp_path / "published", hospitals=corpus.hospitals,
                     sources=corpus.sources, records=corpus.records,
                     verification=(), built_at=NOW, snapshot_root=corpus.root / "snapshots")
    assert not (tmp_path / "published").exists()


@pytest.mark.parametrize("changed", ["提前8天", "不允许取消", "仅限本院初诊"])
def test_changed_numbers_negations_or_conditions_require_review(tmp_path, changed):
    common = "预约前请认真核对医院及院区信息，携带本人有效身份证件并按规定时间前往，具体服务内容与流程应查阅官方网站的就诊公告。"
    original = common + "提前7天，允许取消，适用本院初诊。" + common
    variant = original.replace("提前7天", changed) if "天" in changed else original.replace(
        "允许取消" if "取消" in changed else "适用本院初诊", changed)
    assert duplicate_groups([("a", original), ("b", variant)], threshold=0.90) == ()

    def conflicting(_h, _s, records, _v, _p):
        records[0].update(content=original, content_hash=hashlib.sha256(normalize_text(original).encode()).hexdigest())
        records.append(dict(records[0], document_id="changed", content=variant,
                            content_hash=hashlib.sha256(normalize_text(variant).encode()).hexdigest()))

    corpus = HospitalCorpus.load(_write_fixture(tmp_path / "corpus", conflicting))
    report = corpus.validate(today=TODAY)
    assert report.duplicate_groups == ()
    assert any("conflict" in error and "review" in error for error in report.errors)


class CountingEmbedding:
    model = "bge-m3"
    dimensions = 1024

    def __init__(self):
        self.calls = 0

    def embed_query(self, query):
        self.calls += 1
        return [1.0] * self.dimensions


@pytest.mark.parametrize("invalid", ["expired_primary", "expired_support", "future_record", "future_source", "future_support"])
def test_invalid_evidence_is_filtered_before_query_embedding(tmp_path, invalid):
    def mutate(_h, sources, records, _v, _p):
        if invalid == "expired_primary":
            sources[1]["valid_until"] = (TODAY - timedelta(days=1)).isoformat()
        elif invalid == "expired_support":
            sources.append(dict(sources[1], source_id="support", valid_until=(TODAY - timedelta(days=1)).isoformat()))
            records[0]["supporting_source_ids"] = ["support"]
        elif invalid == "future_record":
            records[0]["published_at"] = TODAY.isoformat()
        elif invalid == "future_support":
            sources.append(dict(sources[1], source_id="support", published_at=TODAY.isoformat()))
            records[0]["supporting_source_ids"] = ["support"]
        else:
            sources[1]["published_at"] = TODAY.isoformat()

    corpus = HospitalCorpus.load(_write_fixture(tmp_path / "corpus", mutate))
    embedding = CountingEmbedding()
    knowledge = HospitalKnowledgeBase(corpus, collection=FakeCollection(corpus), embedding=embedding)
    query_day = TODAY - timedelta(days=1) if invalid.startswith("future") else TODAY
    result = knowledge.search_with_report("医院预约咨询", HOSPITAL, campus=CAMPUS, today=query_day)
    assert result.evidence == ()
    assert result.report.degraded_reason == "official_sources_unavailable"
    assert embedding.calls == 0


def test_dense_request_excludes_expired_records_but_keeps_healthy_scope(tmp_path):
    def mutate(_h, sources, records, _v, _p):
        sources[1]["valid_until"] = (TODAY - timedelta(days=1)).isoformat()
        sources.append(dict(sources[1], source_id="healthy", valid_until="2027-12-31"))
        records.append(dict(records[0], document_id="healthy-record", source_id="healthy"))

    corpus = HospitalCorpus.load(_write_fixture(tmp_path / "corpus", mutate))

    class Collection(FakeCollection):
        def query(self, **kwargs):
            assert kwargs["where"]["$and"][0] == {"record_id": {"$in": ["healthy-record"]}}
            # Retrieval must also reject stale IDs if a provider returns extra rows.
            return {"ids": [[corpus.records[0].document_id, "healthy-record"]],
                    "distances": [[0.0, 0.1]]}

    embedding = CountingEmbedding()
    knowledge = HospitalKnowledgeBase(corpus, collection=Collection(corpus), embedding=embedding)
    result = knowledge.search_with_report("医院预约咨询", HOSPITAL, campus=CAMPUS, today=TODAY)
    assert [row["id"] for row in result.evidence] == ["healthy-record"]
    assert embedding.calls == 1


def test_long_lived_knowledge_rechecks_freshness_and_keeps_healthy_results(tmp_path):
    def mutate(_h, sources, records, _v, _p):
        sources[1]["valid_until"] = TODAY.isoformat()
        sources.append(dict(sources[1], source_id="healthy", valid_until="2027-12-31"))
        records.append(dict(records[0], document_id="healthy-record", source_id="healthy"))

    corpus = HospitalCorpus.load(_write_fixture(tmp_path / "corpus", mutate))
    knowledge = HospitalKnowledgeBase(corpus, mode="bm25")
    first = knowledge.search_with_report("医院预约咨询", HOSPITAL, campus=CAMPUS, today=TODAY)
    later = knowledge.search_with_report("医院预约咨询", HOSPITAL, campus=CAMPUS, today=TODAY + timedelta(days=1))
    assert len(first.evidence) == 2
    assert [row["id"] for row in later.evidence] == ["healthy-record"]


def test_registry_passes_request_day_to_hospital_knowledge(tmp_path):
    corpus = HospitalCorpus.load(_write_fixture(tmp_path / "corpus"))
    registry = MedicalToolRegistry(MedicalKnowledgeBase(Corpus()),
                                   hospital_knowledge=HospitalKnowledgeBase(corpus, mode="bm25"))
    response = registry.query(AgentType.APPOINTMENT, "lookup_hospital_guide", {
        "hospital_id": HOSPITAL, "campus": CAMPUS, "query": "医院咨询电话"},
        today=date(2030, 1, 1))
    assert response["evidence"] == []
    assert response["status"] == "source_unavailable"


def _add_provenance(_h, sources, records, _v, root):
    record = records[0]
    record["content"] = normalize_text(record["content"])
    snapshot = record["content"].encode("utf-8")
    (root / sources[1]["snapshot_path"]).write_bytes(snapshot)
    sources[1]["retrieved_sha256"] = hashlib.sha256(snapshot).hexdigest()
    record["provenance"] = {
        "document_id": "official-guide", "source_revision": sources[1]["retrieved_sha256"],
        "normalized_sha256": record["content_hash"], "start": 0, "end": len(record["content"]),
        "heading": "医院咨询", "policy_version": "test-policy-v1",
        "scope_id": "|".join((record["hospital_id"], record["campus_id"], record["category"])),
    }


def test_optional_provenance_is_omitted_from_legacy_serialization(tmp_path):
    corpus = HospitalCorpus.load(_write_fixture(tmp_path / "corpus"))
    assert "provenance" not in _json_value(corpus.records[0])
    assert "provenance" not in hospital_evidence(corpus, corpus.records[0])


def test_evidence_retains_reviewed_provenance(tmp_path):
    corpus = HospitalCorpus.load(_write_fixture(tmp_path / "corpus", _add_provenance))
    evidence = hospital_evidence(corpus, corpus.records[0])
    assert evidence["provenance"] == corpus.records[0].provenance.model_dump(mode="json")
    assert evidence["source"]["valid_until"] == "2027-02-02"


def test_provenance_from_another_source_revision_blocks_publication(tmp_path):
    def stale(hospitals, sources, records, verification, root):
        _add_provenance(hospitals, sources, records, verification, root)
        records[0]["provenance"]["source_revision"] = "0" * 64

    corpus = HospitalCorpus.load(_write_fixture(tmp_path / "corpus", stale))
    assert any("provenance source revision mismatch" in error
               for error in corpus.validate(today=TODAY).errors)


def test_authentic_provenance_slice_passes_publication_validation(tmp_path):
    corpus = HospitalCorpus.load(_write_fixture(tmp_path / "corpus", _add_provenance))
    assert corpus.validate(today=TODAY).errors == ()


@pytest.mark.parametrize("forgery, expected", [
    ("hash", "provenance normalized hash mismatch"),
    ("offset", "provenance source slice mismatch"),
    ("content", "provenance source slice mismatch"),
])
def test_direct_publication_rejects_forged_provenance(tmp_path, forgery, expected):
    def forged(hospitals, sources, records, verification, root):
        _add_provenance(hospitals, sources, records, verification, root)
        record = records[0]
        provenance = record["provenance"]
        if forgery == "hash":
            provenance["normalized_sha256"] = "0" * 64
        elif forgery == "offset":
            provenance.update(start=1_000_000, end=1_000_000 + len(record["content"]))
        else:
            record["content"] = record["content"].replace("27", "28")
            record["content_hash"] = hashlib.sha256(record["content"].encode()).hexdigest()

    corpus = HospitalCorpus.load(_write_fixture(tmp_path / "input", forged))
    with pytest.raises(ValueError, match=expected):
        write_corpus(tmp_path / "published", hospitals=corpus.hospitals,
                     sources=corpus.sources, records=corpus.records, verification=(),
                     built_at=NOW, snapshot_root=corpus.root / "snapshots")
    assert not (tmp_path / "published").exists()


def test_registry_merges_reviewed_overlaps_and_reports_raw_retrieval_count(tmp_path):
    full_text = []

    def overlapping(hospitals, sources, records, verification, root):
        _add_provenance(hospitals, sources, records, verification, root)
        text = records[0]["content"] * 3
        full_text.append(text)
        for index, (start, end) in enumerate(((0, 100), (70, 170))):
            record = deepcopy(records[0])
            record.update(document_id=f"chunk-{index}", content=text[start:end],
                          content_hash=hashlib.sha256(text[start:end].encode()).hexdigest())
            record["provenance"].update(start=start, end=end,
                normalized_sha256=hashlib.sha256(text.encode()).hexdigest())
            if index == 0:
                records[0] = record
            else:
                records.append(record)

    corpus = HospitalCorpus.load(_write_fixture(tmp_path / "corpus", overlapping))
    registry = MedicalToolRegistry(MedicalKnowledgeBase(Corpus()),
                                   hospital_knowledge=HospitalKnowledgeBase(corpus, mode="bm25"))
    response = registry.query(AgentType.APPOINTMENT, "lookup_hospital_guide", {
        "hospital_id": HOSPITAL, "campus": CAMPUS, "query": "医院咨询电话"}, today=TODAY)
    assert len(response["evidence"]) == 1
    assert response["evidence"][0]["content"] == full_text[0][:170]
    assert response["retrieval"]["final_count"] == 2
    assert response["context_count"] == 1
