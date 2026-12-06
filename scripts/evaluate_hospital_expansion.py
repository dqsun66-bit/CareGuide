"""Offline black-box checks for newly reviewed hospital administrative evidence."""
from __future__ import annotations

import argparse
from datetime import date
import json
from pathlib import Path
import sys

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from careguide.corpus import Corpus
from careguide.hospital_corpus.retrieval import HospitalKnowledgeBase, corpus_fingerprint
from careguide.hospital_corpus.store import HospitalCorpus
from careguide.hospital_guide import HospitalGuideLookup, lookup_official_guide
from careguide.retrieval.knowledge_base import MedicalKnowledgeBase
from careguide.tools import MedicalToolRegistry


CASES = [
    ("省立中区实名凭证", "安徽省立医院", "庐江路17号", "合肥", "挂号需要哪些证件材料", "found", "身份证号码", "ah_hefei_001", "visit_preparation"),
    ("省立中区取消", "安徽省立医院", "庐江路17号", "合肥", "如何取消预约退号", "found", "23:30", "ah_hefei_001", "appointment"),
    ("省立中区官网入口", "安徽省立医院", "庐江路17号", "合肥", "官方怎么预约挂号", "found", "院区选择", "ah_hefei_001", "appointment"),
    ("安医绩溪实名", "安医大一附院", "绩溪路218号", "合肥", "挂号需要带什么材料", "found", "个人信息", "ah_hefei_002", "visit_preparation"),
    ("安医报告", "安医大一附院", "绩溪路218号", "合肥", "报告怎么领取", "found", "条形码", "ah_hefei_002", "report"),
    ("南京儿童广州材料", "南京市儿童医院", "广州路72号", "南京", "挂号需要哪些证件材料", "found", "陪同家长", "js_nanjing_003", "visit_preparation"),
    ("南京儿童河西材料", "南京市儿童医院", "江东南路8号", "南京", "挂号需要哪些证件材料", "found", "陪同家长", "js_nanjing_003", "visit_preparation"),
    ("南京儿童广州停车", "南京市儿童医院", "广州路72号", "南京", "官网停车入口在哪里", "found", "东门", "js_nanjing_003", "parking"),
    ("南京儿童河西停车", "南京市儿童医院", "江东南路8号", "南京", "官网停车入口在哪里", "found", "保东路", "js_nanjing_003", "parking"),
    ("姜堰报告", "泰州市第二人民医院", "健康路27号", "泰州", "报告如何领取打印", "found", "条形码", "js_taizhou_003", "report"),
    ("姜堰材料", "泰州市第二人民医院", "健康路27号", "泰州", "挂号要带哪些证件材料", "found", "身份证", "js_taizhou_003", "visit_preparation"),
    ("苏大附二材料", "苏州大学附属第二医院", "三香路1055号", "苏州", "挂号要带哪些证件材料", "found", "医保卡", "js_suzhou_002", "visit_preparation"),
    ("苏大附儿病历", "苏州大学附属儿童医院", "钟南街92号", "苏州", "看病需要携带什么材料", "found", "病历卡", "js_suzhou_003", "visit_preparation"),
    ("南通西院材料", "南通大学附属医院", "西寺路20号", "南通", "挂号需要携带什么材料", "found", "身份证", "js_nantong_001", "visit_preparation"),
    ("苏北报告", "江苏省苏北人民医院", "南通西路98号", "扬州", "报告如何打印", "found", "健康卡", "js_yangzhou_001", "report"),
    ("鼓楼材料缺口", "南京鼓楼医院", "中山路321号", "南京", "挂号需要带什么证件材料", "not_covered", "", "js_nanjing_002", ""),
    ("省立跨城市", "安徽省立医院", "庐江路17号", "南京", "怎么挂号", "needs_clarification", "", "", ""),
    ("省立错门牌", "安徽省立医院", "庐江路170号", "合肥", "怎么挂号", "needs_clarification", "", "", ""),
    ("安医其他院区", "安医大一附院高新院区", "绩溪路218号", "合肥", "怎么挂号", "needs_clarification", "", "", ""),
    ("儿童跨院区", "南京市儿童医院河西院区", "广州路72号", "南京", "怎么挂号", "needs_clarification", "", "", ""),
    ("鼓楼冲突街道", "南京鼓楼医院", "广州路321号", "南京", "怎么挂号", "needs_clarification", "", "", ""),
    ("未收录医院", "合肥未知测试医院", "测试路999号", "合肥", "怎么挂号", "not_covered", "", "", ""),
]


EXPECTED_CAMPUSES = {
    "省立中区实名凭证": "ah_hefei_001_central",
    "省立中区取消": "ah_hefei_001_central",
    "省立中区官网入口": "ah_hefei_001_central",
    "安医绩溪实名": "ah_hefei_002_jixilu",
    "安医报告": "ah_hefei_002_jixilu",
    "南京儿童广州材料": "js_nanjing_003_guangzhou",
    "南京儿童河西材料": "js_nanjing_003_hexi",
    "南京儿童广州停车": "js_nanjing_003_guangzhou",
    "南京儿童河西停车": "js_nanjing_003_hexi",
    "姜堰报告": "js_taizhou_003_main",
    "姜堰材料": "js_taizhou_003_main",
    "苏大附二材料": "js_suzhou_002_main",
    "苏大附儿病历": "js_suzhou_003_main",
    "南通西院材料": "js_nantong_001_main",
    "苏北报告": "js_yangzhou_001_main",
}


def evidence_matches_scope(result: dict, hospital_id: str, expected_campus: str | None) -> bool:
    evidence = result.get("evidence", [])
    if not hospital_id:
        return not evidence
    if expected_campus is not None and result.get("target", {}).get("campus_id") != expected_campus:
        return False
    return all(
        item.get("scope", {}).get("hospital_id") == hospital_id
        and (expected_campus is None or item.get("scope", {}).get("campus_id") == expected_campus)
        for item in evidence
    )


def evaluate(corpus_dir: Path) -> dict:
    corpus = HospitalCorpus.load(corpus_dir)
    validation = corpus.validate(today=date(2026, 12, 6))
    if not validation.valid:
        raise ValueError("Corpus is invalid: " + "; ".join(validation.errors))
    registry = MedicalToolRegistry(
        MedicalKnowledgeBase(Corpus()),
        hospital_knowledge=HospitalKnowledgeBase(corpus, mode="bm25"),
    )
    rows = []
    for name, hospital, address, city, query, expected, phrase, hid, category in CASES:
        result = lookup_official_guide(HospitalGuideLookup(
            query=query, hospital_name=hospital, address=address, city=city,
        ), registry)
        evidence = result.get("evidence", [])
        expected_campus = EXPECTED_CAMPUSES.get(name)
        if expected == "found" and expected_campus is None:
            raise ValueError("Positive case needs an independently declared campus")
        scoped = evidence_matches_scope(result, hid, expected_campus)
        status_ok = result["status"] == expected
        phrase_ok = not phrase or any(phrase in e["content"] for e in evidence)
        category_ok = not category or any(e["scope"]["category"] == category for e in evidence)
        materials_ok = "材料" not in query or not evidence or all(e["scope"]["category"] == "visit_preparation" for e in evidence)
        rows.append({
            "case": name, "query": query, "hospital": hospital, "address": address,
            "expected_status": expected, "actual_status": result["status"],
            "expected_campus": expected_campus,
            "actual_target_campus": result.get("target", {}).get("campus_id"),
            "evidence_campuses": [e["scope"]["campus_id"] for e in evidence],
            "passed": status_ok and phrase_ok and scoped and category_ok and materials_ok,
            "status_ok": status_ok, "expected_phrase_found": phrase_ok,
            "scope_ok": scoped, "category_ok": category_ok, "materials_only": materials_ok,
            "record_ids": [e["id"] for e in evidence],
            "sources": [e["source"]["url"] for e in evidence],
        })
    return {
        "date": "2026-12-06", "mode": "bm25", "external_calls": 0,
        "corpus_fingerprint": corpus_fingerprint(corpus),
        "cases": rows, "case_count": len(rows),
        "passed": sum(row["passed"] for row in rows),
        "scope_violations": sum(not row["scope_ok"] for row in rows),
        "limitations": "Reviewed fixed administrative examples; not a held-out real-user accuracy estimate, clinical validation, hybrid comparison or phone test.",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus-dir", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    report = evaluate(args.corpus_dir)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "cases"}, ensure_ascii=False))
    for row in report["cases"]:
        if not row["passed"]:
            print(json.dumps(row, ensure_ascii=False))
    return 0 if report["passed"] == report["case_count"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
