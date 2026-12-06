"""Compatibility boundaries for the Jiangsu and Hefei official corpus."""
import pytest
from pydantic import ValidationError

from careguide.hospital_corpus.models import CorpusManifest
from test_hospital_corpus_models import (
    valid_campus,
    valid_hospital,
    valid_record,
    valid_source,
)
from test_hospital_corpus_v2_contract import _manifest


HEFEI_ID = "ah_hefei_001"
HEFEI_CAMPUS_ID = f"{HEFEI_ID}_main"


def test_hefei_hospital_and_campus_use_scoped_identities():
    campus = valid_campus(
        campus_id=HEFEI_CAMPUS_ID,
        address="安徽省合肥市示例路一号",
    )
    hospital = valid_hospital(
        hospital_id=HEFEI_ID,
        official_name="合肥示例医院",
        city="合肥",
        campuses=(campus,),
    )
    assert hospital.hospital_id == HEFEI_ID
    assert hospital.campuses[0].campus_id == HEFEI_CAMPUS_ID


@pytest.mark.parametrize("factory", [valid_source, valid_record])
def test_hefei_source_and_record_accept_scoped_identities(factory):
    item = factory(hospital_id=HEFEI_ID, campus_id=HEFEI_CAMPUS_ID)
    assert item.hospital_id == HEFEI_ID
    assert item.campus_id == HEFEI_CAMPUS_ID


@pytest.mark.parametrize("campus_id", [None, HEFEI_CAMPUS_ID])
def test_hefei_source_keeps_hospital_wide_and_campus_scope(campus_id):
    assert valid_source(hospital_id=HEFEI_ID, campus_id=campus_id).campus_id == campus_id


@pytest.mark.parametrize(
    "hospital_id",
    ["ah_wuhu_001", "ah_001", "zj_hangzhou_001", "hefei_001", "ah_hefei_01", "ah_hefei_0001"],
)
@pytest.mark.parametrize("factory", [valid_hospital, valid_source, valid_record])
def test_expansion_rejects_unapproved_or_malformed_hospital_ids(factory, hospital_id):
    with pytest.raises(ValidationError, match="String should match pattern"):
        factory(hospital_id=hospital_id)


@pytest.mark.parametrize(
    "campus_id",
    ["ah_wuhu_001_main", "zj_hangzhou_001_main", "ah_hefei_001", "ah_hefei_001_main-branch"],
)
def test_expansion_rejects_unapproved_or_malformed_campus_ids(campus_id):
    with pytest.raises(ValidationError, match="String should match pattern"):
        valid_campus(campus_id=campus_id)


@pytest.mark.parametrize("factory", [valid_source, valid_record])
@pytest.mark.parametrize("hospital_id", ["js_taizhou_003", HEFEI_ID])
def test_source_and_record_reject_malformed_campus_suffix(factory, hospital_id):
    with pytest.raises(ValidationError, match="String should match pattern"):
        factory(hospital_id=hospital_id, campus_id=f"{hospital_id}_main-branch")


@pytest.mark.parametrize("factory", [valid_source, valid_record])
@pytest.mark.parametrize("campus_id", ["js_taizhou_003_main", "ah_hefei_002_main"])
def test_hefei_source_and_record_reject_foreign_campus(factory, campus_id):
    with pytest.raises(ValidationError, match="Campus does not belong"):
        factory(hospital_id=HEFEI_ID, campus_id=campus_id)


def test_hefei_hospital_rejects_foreign_campus():
    with pytest.raises(ValidationError, match="Campus does not belong"):
        valid_hospital(hospital_id=HEFEI_ID, campuses=(valid_campus(),))


def test_jiangsu_identities_are_preserved():
    for item in (valid_hospital(), valid_source(), valid_record()):
        assert item.hospital_id == "js_taizhou_003"
    assert valid_campus().campus_id == "js_taizhou_003_main"


@pytest.mark.parametrize(
    "version, stage",
    [
        ("jiangsu-hospitals-v1", "pilot_taizhou_3_of_15"),
        ("jiangsu-hospitals-v2", "expanded_core_15_of_15"),
        ("jiangsu-hefei-hospitals-v3", "official_evidence_expansion"),
    ],
)
def test_manifest_accepts_existing_and_expanded_contracts(version, stage):
    payload = _manifest().model_dump()
    payload.update(version=version, stage=stage)
    manifest = CorpusManifest.model_validate(payload)
    assert (manifest.version, manifest.stage) == (version, stage)


@pytest.mark.parametrize(
    "changes",
    [{"version": "all-hospitals-v3"}, {"stage": "unreviewed_expansion"}],
)
def test_manifest_rejects_unapproved_contract_names(changes):
    payload = _manifest().model_dump()
    payload.update(changes)
    with pytest.raises(ValidationError, match="Input should be"):
        CorpusManifest.model_validate(payload)


@pytest.mark.parametrize(
    "factory, url_field", [(valid_source, "url"), (valid_record, "source_url")],
)
def test_hefei_evidence_still_requires_public_https(factory, url_field):
    with pytest.raises(ValidationError, match="public HTTPS"):
        factory(
            hospital_id=HEFEI_ID,
            campus_id=HEFEI_CAMPUS_ID,
            **{url_field: "http://hospital.example.com/contact"},
        )


def test_hefei_record_still_requires_official_review():
    with pytest.raises(ValidationError, match="verified_official"):
        valid_record(
            hospital_id=HEFEI_ID,
            campus_id=HEFEI_CAMPUS_ID,
            review_status="needs_review",
            reviewed_at=None,
        )


def test_hefei_hospital_still_requires_grade_and_grade_evidence():
    campus = valid_campus(campus_id=HEFEI_CAMPUS_ID)
    for changes in ({"grade": "三级乙等"}, {"grade_source_id": ""}):
        with pytest.raises(ValidationError):
            valid_hospital(hospital_id=HEFEI_ID, campuses=(campus,), **changes)
