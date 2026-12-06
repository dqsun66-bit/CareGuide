from scripts.evaluate_hospital_expansion import evidence_matches_scope


def test_same_hospital_other_campus_cannot_pass_scope_evaluation():
    result = {
        "target": {"campus_id": "js_nanjing_003_hexi"},
        "evidence": [{"scope": {
            "hospital_id": "js_nanjing_003", "campus_id": "js_nanjing_003_guangzhou",
        }}],
    }
    assert not evidence_matches_scope(result, "js_nanjing_003", "js_nanjing_003_hexi")


def test_target_and_evidence_must_both_match_independent_expected_campus():
    result = {
        "target": {"campus_id": "js_nanjing_003_guangzhou"},
        "evidence": [{"scope": {
            "hospital_id": "js_nanjing_003", "campus_id": "js_nanjing_003_guangzhou",
        }}],
    }
    assert not evidence_matches_scope(result, "js_nanjing_003", "js_nanjing_003_hexi")


def test_matching_hospital_and_campus_pass():
    result = {
        "target": {"campus_id": "ah_hefei_001_central"},
        "evidence": [{"scope": {
            "hospital_id": "ah_hefei_001", "campus_id": "ah_hefei_001_central",
        }}],
    }
    assert evidence_matches_scope(result, "ah_hefei_001", "ah_hefei_001_central")


def test_negative_case_cannot_return_unrequested_evidence():
    assert evidence_matches_scope({"evidence": []}, "", None)
    assert not evidence_matches_scope({"evidence": [{"scope": {}}]}, "", None)
