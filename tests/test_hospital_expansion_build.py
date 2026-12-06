"""Local, explicit-review gates for publishing an expanded hospital corpus."""
from datetime import datetime, timezone
from copy import deepcopy
import hashlib
import importlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from careguide.hospital_corpus.source_text import normalize_source_snapshot
from careguide.hospital_corpus.normalize import normalize_text
from careguide.hospital_corpus.store import HospitalCorpus
from test_hospital_corpus_store import _write_fixture


BUILT_AT = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)
TEXT = (
    "泰州市第二人民医院预约挂号流程说明：患者可通过医院官方预约入口选择门诊科室，"
    "确认就诊日期后提交预约信息，到院时携带有效身份证件并按预约提示完成报到。"
)
OTHER_TEXT = (
    "复诊患者办理预约时需核对既往病历中的姓名及身份信息，特殊检查项目由门诊医师"
    "确认安排。预约成功后应仔细阅读当次提示，如需取消预约请及时使用原办理渠道。"
)


def _dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def _module():
    assert importlib.util.find_spec("scripts.build_hospital_expansion"), "local reviewed expansion builder required"
    return importlib.import_module("scripts.build_hospital_expansion")


@pytest.fixture
def inputs(tmp_path):
    base = _write_fixture(tmp_path / "base")
    snapshot = tmp_path / "evidence.txt"
    snapshot.write_text(TEXT + "\n\n" + OTHER_TEXT, encoding="utf-8")
    research = tmp_path / "research.json"
    payload = {
        "hospitals": [{
            "hospital_id": "js_taizhou_003", "name": "泰州市第二人民医院",
            "city": "泰州", "existing": True, "campus_id": "js_taizhou_003_main",
            "campus_name": "主院区", "address": "江苏省泰州市姜堰区健康路27号",
            "official_domains": ["www.jyry.com"],
        }],
        "sources": [{
            "hospital_id": "js_taizhou_003", "campus_id": "js_taizhou_003_main",
            "url": "https://www.jyry.com/booking", "title": "医院预约挂号流程",
            "category": "appointment", "published_at": None,
            "acquisition_method": "direct_http", "http_status": 200,
            "snapshot_path": str(snapshot), "content_type": "text/plain; charset=utf-8",
            "retrieved_sha256": hashlib.sha256(snapshot.read_bytes()).hexdigest(),
            "collected_at": "2026-12-05T12:00:00+00:00", "acquisition_limitations": None,
            "facts": [{"title": "预约办理流程", "content": TEXT, "kind": "exact_excerpt",
                       "evidence_excerpt": TEXT, "scope_basis": "泰州市第二人民医院主院区官方办理流程"}],
        }],
        "gaps": [{"hospital_id": "js_taizhou_003", "category": "parking", "reason": "缺少官方依据"}],
    }
    review = {
        "reviewer": "Codex 来源核验者", "reviewed_at": "2026-12-06T11:00:00+00:00",
        "valid_until": "2027-01-31", "research_sha256": {},
        "approved_facts": [{"research_file": research.name, "source_index": 0, "fact_index": 0}],
        "hospital_decisions": [],
    }
    return dict(base=base, snapshot=snapshot, research=research, payload=payload,
                review=review, reviews=tmp_path / "reviews.json", target=tmp_path / "expanded")


def _save(inputs):
    _dump(inputs["research"], inputs["payload"])
    inputs["review"]["research_sha256"] = {
        inputs["research"].name: hashlib.sha256(inputs["research"].read_bytes()).hexdigest()
    }
    _dump(inputs["reviews"], inputs["review"])


def _build(inputs):
    return _module().build_expansion(
        base_corpus=inputs["base"], research_files=[inputs["research"]],
        reviews=inputs["reviews"], target=inputs["target"], built_at=BUILT_AT,
    )


def test_build_preserves_base_and_creates_exact_provenance(inputs):
    _save(inputs)
    before = (inputs["base"] / "manifest.json").read_bytes()
    corpus = _build(inputs)
    assert corpus.manifest.version == "jiangsu-hefei-hospitals-v3"
    assert corpus.manifest.stage == "official_evidence_expansion"
    assert len(corpus.records) == 2
    assert corpus.records[0] == HospitalCorpus.load(inputs["base"]).records[0]
    record = corpus.records[-1]
    source = corpus.source(record.source_id)
    text, _ = normalize_source_snapshot((corpus.root / source.snapshot_path).read_bytes(), source)
    assert text[record.provenance.start:record.provenance.end] == record.content == normalize_text(TEXT)
    assert corpus.validate(today=BUILT_AT.date()).valid
    assert (inputs["base"] / "manifest.json").read_bytes() == before
    assert (corpus.root / "snapshots/js_taizhou_003/src_tz2_contact.html").is_file()
    audit = json.loads((corpus.root / "expansion_review.json").read_text(encoding="utf-8"))
    assert audit["reviewer"] == "Codex 来源核验者"
    assert audit["approved_fact_count"] == 1
    assert json.loads((corpus.root / "expansion_gaps.json").read_text(encoding="utf-8"))[0]["category"] == "parking"


def test_missing_review_is_never_automatic_approval(inputs):
    _dump(inputs["research"], inputs["payload"])
    with pytest.raises(ValueError, match="reviews"):
        _build(inputs)
    assert not inputs["target"].exists()


def test_unapproved_facts_are_not_published_or_copied(inputs):
    inputs["review"]["approved_facts"] = []
    _save(inputs)
    with pytest.raises(ValueError, match="approved"):
        _build(inputs)
    assert not inputs["target"].exists()


def test_research_metadata_change_invalidates_review(inputs):
    _save(inputs)
    inputs["payload"]["sources"][0]["url"] += "?changed=1"
    _dump(inputs["research"], inputs["payload"])
    with pytest.raises(ValueError, match="research.*SHA|research.*hash"):
        _build(inputs)


def test_snapshot_change_invalidates_review(inputs):
    _save(inputs)
    inputs["snapshot"].write_text(TEXT + "改动", encoding="utf-8")
    with pytest.raises(ValueError, match="snapshot.*hash|snapshot.*SHA"):
        _build(inputs)


@pytest.mark.parametrize("field", ["scope_basis", "evidence_excerpt"])
def test_selected_fact_requires_scope_and_support(inputs, field):
    inputs["payload"]["sources"][0]["facts"][0].pop(field)
    _save(inputs)
    with pytest.raises(ValueError, match=field):
        _build(inputs)


def test_fabricated_exact_excerpt_is_rejected(inputs):
    inputs["payload"]["sources"][0]["facts"][0]["content"] = OTHER_TEXT + "未经证实。"
    _save(inputs)
    with pytest.raises(ValueError, match="exact_excerpt"):
        _build(inputs)


def test_summary_keeps_support_without_fabricated_coordinates(inputs):
    fact = inputs["payload"]["sources"][0]["facts"][0]
    fact.update(kind="summary", content=OTHER_TEXT)
    _save(inputs)
    corpus = _build(inputs)
    assert corpus.records[-1].provenance is None
    assert corpus.records[-1].content == normalize_text(OTHER_TEXT)


def test_unselected_source_is_not_loaded_or_copied(inputs):
    inputs["payload"]["sources"].append({"snapshot_path": "missing", "facts": []})
    _save(inputs)
    assert len(_build(inputs).sources) == 3


def test_multiple_facts_share_a_source(inputs):
    inputs["payload"]["sources"][0]["facts"].append({
        "title": "复诊预约要求", "content": OTHER_TEXT, "kind": "exact_excerpt",
        "evidence_excerpt": OTHER_TEXT, "scope_basis": "泰州市第二人民医院复诊办理流程",
    })
    inputs["review"]["approved_facts"].append({"research_file": "research.json", "source_index": 0, "fact_index": 1})
    _save(inputs)
    corpus = _build(inputs)
    assert len(corpus.sources) == 3
    assert len(corpus.records) == 3
    assert corpus.records[-1].source_id == corpus.records[-2].source_id


def test_existing_hospital_sources_select_two_registered_campuses(inputs):
    def second_campus(hospitals, _sources, _records, _verification, _root):
        hospitals[0]["campuses"].append({
            "campus_id": "js_taizhou_003_east", "official_name": "东院区",
            "address": "江苏省泰州市示例路一号", "address_source_id": "src_tz2_grade",
        })
    inputs["base"] = _write_fixture(inputs["base"].parent / "multicampus", second_campus)
    second = deepcopy(inputs["payload"]["sources"][0])
    second["campus_id"] = "js_taizhou_003_east"
    inputs["payload"]["sources"].append(second)
    inputs["review"]["approved_facts"].append({"research_file": "research.json", "source_index": 1, "fact_index": 0})
    _save(inputs)
    corpus = _build(inputs)
    assert len(corpus.records) == 3
    assert {record.campus_id for record in corpus.records[1:]} == {
        "js_taizhou_003_main", "js_taizhou_003_east",
    }
    assert corpus.validate(today=BUILT_AT.date()).valid


@pytest.mark.parametrize("campus_id", ["js_taizhou_003_unknown", "js_nanjing_001_main"])
def test_existing_hospital_source_rejects_unknown_or_foreign_campus(inputs, campus_id):
    inputs["payload"]["sources"][0]["campus_id"] = campus_id
    _save(inputs)
    with pytest.raises(ValueError, match="campus|Campus"):
        _build(inputs)
    assert not inputs["target"].exists()


def test_hospital_wide_source_uses_registered_default_campus(inputs):
    inputs["payload"]["sources"][0]["campus_id"] = None
    _save(inputs)
    assert _build(inputs).records[-1].campus_id == "js_taizhou_003_main"


def test_existing_target_is_never_overwritten(inputs):
    _save(inputs)
    inputs["target"].mkdir()
    sentinel = inputs["target"] / "sentinel.txt"
    sentinel.write_text("keep", encoding="utf-8")
    with pytest.raises(FileExistsError, match="overwrite"):
        _build(inputs)
    assert sentinel.read_text(encoding="utf-8") == "keep"


@pytest.mark.parametrize("relative_target", ["nested/expanded", "snapshots/expanded"])
def test_nested_target_is_rejected_before_any_staging(inputs, monkeypatch, relative_target):
    _save(inputs)
    module = _module()
    inputs["target"] = inputs["base"] / relative_target
    def inventory():
        return {str(path.relative_to(inputs["base"])): hashlib.sha256(path.read_bytes()).hexdigest()
                if path.is_file() else None for path in inputs["base"].rglob("*")}
    before = inventory()
    def forbidden_staging(*_args, **_kwargs):
        raise AssertionError("Nested target reached temporary staging")
    monkeypatch.setattr(module.tempfile, "TemporaryDirectory", forbidden_staging)
    with pytest.raises(ValueError, match="outside.*base|nested"):
        _build(inputs)
    assert inventory() == before
    assert not inputs["target"].exists()


def test_new_hospital_requires_selected_identity_source(inputs):
    hospital = inputs["payload"]["hospitals"][0]
    hospital.update(hospital_id="ah_hefei_001", name="合肥示例医院", city="合肥", existing=False,
                    campus_id="ah_hefei_001_main", grade="三级甲等", hospital_type="general")
    inputs["payload"]["sources"][0].update(hospital_id="ah_hefei_001", campus_id="ah_hefei_001_main")
    inputs["review"]["hospital_decisions"] = [{
        "hospital_id": "ah_hefei_001", "grade_source_url": "https://www.jyry.com/booking",
        "address_source_url": "https://www.jyry.com/booking", "approved_domains": ["www.jyry.com"],
    }]
    _save(inputs)
    with pytest.raises(ValueError, match="identity"):
        _build(inputs)


def test_existing_hospital_domain_requires_explicit_decision(inputs):
    inputs["payload"]["sources"][0]["url"] = "https://new.example.com/booking"
    inputs["payload"]["hospitals"][0]["official_domains"].append("new.example.com")
    _save(inputs)
    with pytest.raises(ValueError, match="domain|host"):
        _build(inputs)
    inputs["review"]["hospital_decisions"] = [{
        "hospital_id": "js_taizhou_003", "approved_domains": ["new.example.com"],
        "grade_source_url": None, "address_source_url": None,
    }]
    _save(inputs)
    assert "new.example.com" in _build(inputs).hospitals[0].official_domains


def test_new_hospital_is_authorized_by_selected_identity_evidence(inputs):
    text = "合肥示例医院是三级甲等综合医院，主院区地址为安徽省合肥市示例路一号。医院公开官方预约渠道及联系信息，患者就诊前应核对院区和门诊安排，并携带有效身份证件及相关病历材料。"
    inputs["snapshot"].write_text(text, encoding="utf-8")
    hospital = inputs["payload"]["hospitals"][0]
    hospital.update(hospital_id="ah_hefei_001", name="合肥示例医院", city="合肥", existing=False,
                    campus_id="ah_hefei_001_main", grade="三级甲等", hospital_type="general",
                    address="安徽省合肥市示例路一号")
    source = inputs["payload"]["sources"][0]
    source.update(hospital_id="ah_hefei_001", campus_id="ah_hefei_001_main", category="identity",
                  retrieved_sha256=hashlib.sha256(inputs["snapshot"].read_bytes()).hexdigest())
    source["facts"][0].update(content=text, evidence_excerpt=text, scope_basis="合肥示例医院官方介绍")
    inputs["review"]["hospital_decisions"] = [{
        "hospital_id": "ah_hefei_001", "grade_source_url": source["url"],
        "address_source_url": source["url"], "approved_domains": ["www.jyry.com"],
    }]
    _save(inputs)
    corpus = _build(inputs)
    assert len(corpus.hospitals) == 2
    assert corpus.hospitals[-1].grade_source_id == corpus.sources[-1].source_id
    assert corpus.validate(today=BUILT_AT.date()).valid


def test_explicit_record_retirement_is_audited_without_modifying_base(inputs):
    document_id = "js_taizhou_003_contact_0001"
    inputs["review"]["retire_records"] = [{"document_id": document_id, "reason": "新证据替代旧规则"}]
    _save(inputs)
    corpus = _build(inputs)
    assert len(corpus.records) == 1
    assert corpus.records[0].document_id != document_id
    assert HospitalCorpus.load(inputs["base"]).record(document_id)
    audit = json.loads((corpus.root / "expansion_review.json").read_text(encoding="utf-8"))
    assert audit["retire_records"][0]["document_id"] == document_id


@pytest.mark.parametrize("retirement", [
    {"document_id": "missing", "reason": "旧记录不存在"},
    {"document_id": "js_taizhou_003_contact_0001", "reason": " "},
])
def test_retirement_requires_existing_record_and_reason(inputs, retirement):
    inputs["review"]["retire_records"] = [retirement]
    _save(inputs)
    with pytest.raises(ValueError, match="retir|reason"):
        _build(inputs)


def test_retirement_preserves_the_last_identity_record(inputs):
    def identity_record(_hospitals, _sources, records, _verification, _root):
        records[0].update(category="identity", source_id="src_tz2_grade",
                          source_url="https://wjw.taizhou.gov.cn/grade-notice",
                          source_tier="health_authority")
    inputs["base"] = _write_fixture(inputs["base"].parent / "identitybase", identity_record)
    inputs["review"]["retire_records"] = [{"document_id": "js_taizhou_003_contact_0001", "reason": "旧记录待替换"}]
    _save(inputs)
    with pytest.raises(ValueError, match="last identity"):
        _build(inputs)
    assert not inputs["target"].exists()


def test_cli_accepts_repeated_research_option(inputs):
    _save(inputs)
    second = inputs["research"].with_name("second-research.json")
    _dump(second, {"hospitals": [], "sources": [], "gaps": []})
    inputs["review"]["research_sha256"][second.name] = hashlib.sha256(second.read_bytes()).hexdigest()
    _dump(inputs["reviews"], inputs["review"])
    _module()
    result = subprocess.run([
        sys.executable, str(Path(__file__).resolve().parents[1] / "scripts/build_hospital_expansion.py"),
        "--base-corpus", str(inputs["base"]), "--research-files", str(inputs["research"]),
        "--research-files", str(second),
        "--reviews", str(inputs["reviews"]), "--target", str(inputs["target"]),
        "--built-at", BUILT_AT.isoformat(),
    ], capture_output=True, text=True, encoding="utf-8")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["version"] == "jiangsu-hefei-hospitals-v3"
