"""Read-only bridge from confirmed map identities to scoped official retrieval."""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .agentarts_destination import address_matches
from .tools import HospitalGuideArgs, result


class HospitalGuideLookup(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: str = Field(min_length=1, max_length=1000)
    hospital_name: str = Field(default="", max_length=160)
    address: str = Field(default="", max_length=300)
    city: str = Field(default="", max_length=50)
    section: Literal[
        "channels", "process", "materials", "cancellation", "followup", "all"
    ] = "all"


def _normalized(value):
    return re.sub(r"[\W_]+", "", value).casefold()


def lookup_official_guide(request: HospitalGuideLookup, registry):
    knowledge = registry.hospital_knowledge
    if knowledge is None:
        return result(
            "source_unavailable",
            "官方医院知识检索尚未启用，请稍后重试。",
            reason="hospital_retrieval_unavailable",
        )
    corpus = knowledge.corpus
    common = {"hospital_corpus_version": corpus.manifest.version}
    named = _normalized(request.hospital_name)
    text = _normalized(request.query)
    matches = []
    unknown_named_scope = set()
    for hospital in corpus.hospitals:
        aliases = (hospital.official_name, *hospital.aliases)
        # Existing map name for the verified Taizhou Taihu Road campus.
        if hospital.hospital_id == "js_taizhou_001":
            aliases += ("泰州市人民医院",)
        keys = {_normalized(alias) for alias in aliases}
        forms = keys | {
            key + _normalized(c.official_name)
            for key in keys
            for c in hospital.campuses
        }
        base_named = named and any(named.startswith(key) for key in keys)
        if base_named and named not in forms:
            unknown_named_scope.add(hospital.hospital_id)
        if base_named or (not named and any(key in text for key in keys)):
            matches.append(hospital)
    if not matches:
        return result(
            "not_covered", "当前官方医院库未覆盖这家医院。", reason="hospital_not_covered", **common
        )
    if len(matches) != 1 or re.search(
        r"不(?:想|打算|准备|要)?去|不在|不是|不考虑|别去|排除|并非|如果|假如", request.query
    ):
        return result(
            "needs_clarification",
            "请明确本次要查询的医院全名、院区和地址。",
            reason="hospital_identity_ambiguous",
            **common,
        )
    hospital = matches[0]
    if hospital.hospital_id in unknown_named_scope:
        return result(
            "needs_clarification",
            "该医院的院区名称尚未匹配，请核对完整院区名称和地址。",
            reason="campus_required_or_conflict",
            **common,
        )
    city = request.city.removesuffix("市")
    address = request.address or request.query
    address_without_province = re.sub(r"^[\u4e00-\u9fff]{2,5}省", "", address)
    address_city = re.match(r"([\u4e00-\u9fff]{2,4})市", address_without_province)
    if (
        (city and city != hospital.city.removesuffix("市"))
        or (address_city and address_city[1] != hospital.city.removesuffix("市"))
    ):
        return result(
            "needs_clarification",
            "医院名称与城市不一致，请核对目标医院和院区。",
            reason="hospital_identity_conflict",
            **common,
        )
    explicit_campuses = [
        c for c in hospital.campuses if _normalized(c.official_name) in (named + text)
    ]
    scope_text = request.query + " " + request.hospital_name
    scope_aliases = (
        hospital.official_name,
        *hospital.aliases,
        "泰州市人民医院" if hospital.hospital_id == "js_taizhou_001" else "",
    )
    hospital_phrases = "|".join(
        re.escape(_normalized(alias))
        for alias in sorted(scope_aliases, key=len, reverse=True) if alias
    )
    short_scopes = re.findall(
        rf"(?:{hospital_phrases}|(?:这家|该|这个|这所)医院)的?([南北东西中新老]区)",
        _normalized(scope_text),
    )
    unknown_short_scope = any(
        label not in {campus.official_name for campus in hospital.campuses}
        for label in short_scopes
    )
    for alias in sorted(scope_aliases, key=len, reverse=True):
        if alias:
            scope_text = scope_text.replace(alias, "")
    scope_text = re.sub(r"(?:这家|该|这个|这所)(?:医院|院区)", "", scope_text)
    for campus in sorted(
        hospital.campuses, key=lambda c: len(c.official_name), reverse=True
    ):
        scope_text = scope_text.replace(campus.official_name, "")
    if unknown_short_scope or re.search(r"院区|分院|总院|本部", scope_text):
        return result(
            "needs_clarification",
            "当前资料未匹配您提到的院区，请核对院区和地址。",
            reason="campus_required_or_conflict",
            **common,
        )
    location_text = scope_text + " " + request.address
    for phrase in re.findall(r"[\u4e00-\u9fff]{2,12}市", location_text):
        location_city = re.split(r"省|自治区|请|查询|查|位于|地址|在|去|到", phrase[:-1])[-1]
        if location_city != hospital.city.removesuffix("市"):
            return result(
                "needs_clarification",
                "医院与您写明的城市不一致，请核对城市和院区地址。",
                reason="hospital_identity_conflict",
                **common,
            )
    numbered = bool(re.search(r"(?:路|街|巷|道)\s*\d+\s*号", address))
    campuses = [
        c
        for c in hospital.campuses
        if (not numbered or address_matches(address, c.address))
        and address_matches(scope_text, c.address)
        and (not explicit_campuses or c in explicit_campuses)
    ]
    # The current query and saved address constrain the campus independently.
    streets = re.findall(
        r"[\u4e00-\u9fff]{2,12}(?:路|街|巷)(?=怎么|如何|挂号|[，,。\s]|$)", location_text
    )
    campuses = [c for c in campuses if all(street in c.address for street in streets)]
    if len(campuses) != 1 or not (numbered or explicit_campuses):
        return result(
            "needs_clarification",
            "请核对医院和院区地址；请完整回复医院名称及以下院区或门牌："
            + "；".join(
                c.official_name + "（" + c.address + "）" for c in hospital.campuses
            ),
            reason="campus_required_or_conflict",
            **common,
        )
    campus = campuses[0]
    from datetime import datetime, timezone

    section = request.section
    if section == "all" and re.search(r"挂号|预约", request.query):
        section = (
            "materials" if re.search(r"材料|证件|携带|带什么", request.query) else "channels"
        )
    answer = registry.lookup_hospital_guide(
        HospitalGuideArgs(
            hospital_id=hospital.hospital_id,
            campus=campus.campus_id,
            query=hospital.official_name
            + " "
            + campus.official_name
            + " "
            + request.query,
            section=section,
            top_k=3,
        ),
        datetime.now(timezone.utc).date(),
    )
    answer["target"] = {
        "hospital_id": hospital.hospital_id,
        "campus_id": campus.campus_id,
        "name": hospital.official_name,
        "address": campus.address,
        "city_name": hospital.city,
    }
    if answer["status"] != "found":
        answer["reason"] = "official_information_not_covered"
    return answer
