import pytest

from careguide.agentarts_turn import _knowledge_answer


def hospital_evidence(**source_fields):
    return {
        "content": "请按预约信息持就诊卡报到。",
        "scope": {
            "hospital_id": "ah_hefei_002",
            "campus_id": "ah_hefei_002_jixilu",
            "category": "appointment",
        },
        "source": {
            "url": "https://hospital.example/guide",
            "published_at": "2022-04-29",
            "reviewed_at": "2026-12-06T00:40:24.394966+08:00",
            "valid_until": "2027-01-06",
            **source_fields,
        },
    }


def answer(item):
    return _knowledge_answer({"success": True, "results": [item]})


def test_hospital_excerpts_distinguish_publication_review_and_review_deadline():
    value = answer(hospital_evidence())

    assert "来源发布：2022-04-29" in value
    assert "资料复核：2026-12-06" in value
    assert "资料复核期限：2027-01-06" in value
    assert "政策到期" not in value and "政策有效期" not in value
    assert "> 请按预约信息持就诊卡报到。" in value
    assert "[查看来源](https://hospital.example/guide)" in value


def test_null_hospital_dates_are_explicitly_unmarked():
    value = answer(hospital_evidence(
        published_at=None, reviewed_at=None, valid_until=None
    ))

    assert "发布日期未标注" in value
    assert "资料复核：未标注" in value
    assert "资料复核期限：未标注" in value
    assert "2022" not in value and "2026" not in value


@pytest.mark.parametrize("reviewed_at", [
    "2026-12-06T00:40:24+08:00", "2026-12-05T16:40:24Z"
])
def test_review_timestamp_preserves_its_calendar_date(reviewed_at):
    value = answer(hospital_evidence(reviewed_at=reviewed_at))

    assert f"资料复核：{reviewed_at[:10]}" in value


@pytest.mark.parametrize("bad_date", [
    "2022-02-30", "20220429", "2022-W17-5", "2022-04-29T00:00:00Z",
    "2022-04-29<script>alert(1)</script>", "`x`" * 10000,
    {"date": "2022-04-29"}, 20220429,
])
@pytest.mark.parametrize("field,missing", [
    ("published_at", "发布日期未标注"), ("valid_until", "资料复核期限：未标注")
])
def test_invalid_date_metadata_is_not_printed(bad_date, field, missing):
    value = answer(hospital_evidence(**{field: bad_date}))

    assert missing in value
    assert "alert(1)" not in value and "`x`" not in value
    assert len(value) < 600


@pytest.mark.parametrize("bad_timestamp", [
    "2026-02-30T00:00:00+08:00", "2026-12-06", "2026-12-06T00:00:00",
    "2026-12-06T00:00:00+99:00", "2026-12-06T00:00:00+08:99",
    "2026-12-06T00:00:00Z\n<img src=x>",
    "<script>bad</script>" * 1000, ["2026-12-06"], True,
])
def test_invalid_review_metadata_is_not_printed(bad_timestamp):
    value = answer(hospital_evidence(reviewed_at=bad_timestamp))

    assert "资料复核：未标注" in value
    assert "<script>" not in value and "<img" not in value
    assert len(value) < 600


def test_unknown_metadata_does_not_supply_missing_dates():
    item = hospital_evidence()
    item["source"] = {
        "url": "https://hospital.example/guide",
        "updated_at": "2099-01-01",
        "published_date": "2098-01-01",
    }
    value = answer(item)

    assert "发布日期未标注" in value
    assert "资料复核：未标注" in value
    assert "2099" not in value and "2098" not in value


@pytest.mark.parametrize("scope", [None, {"drug_name": "示例药"}, {
    "hospital_id": "pkufh", "campus": "本院"
}])
def test_nonhospital_and_legacy_excerpts_keep_their_existing_output(scope):
    item = hospital_evidence()
    if scope is None:
        item.pop("scope")
    else:
        item["scope"] = scope

    assert answer(item) == (
        "以下为检索资料摘录，请核对适用院区和来源：\n\n"
        "资料摘录：\n> 请按预约信息持就诊卡报到。\n\n"
        "[查看来源](https://hospital.example/guide)"
    )
