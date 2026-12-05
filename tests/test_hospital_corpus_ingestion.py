from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import importlib

import pytest
from careguide.hospital_corpus.chunking import Section, chunk_sections
from careguide.hospital_corpus.models import Source

SCOPE = "js_taizhou_003|js_taizhou_003_main|contact"
TEXT = "医院公开咨询电话和门诊就医服务信息，患者应先核对院区及门诊时间，具体安排以医院最新公告为准。" * 3
NOW = datetime(2026, 12, 5, tzinfo=timezone.utc)


def source(raw):
    return Source(
        source_id="new_contact",
        hospital_id="js_taizhou_003",
        campus_id="js_taizhou_003_main",
        title="官方联系信息",
        url="https://www.jyry.com/guide",
        source_tier="hospital_official",
        category="contact",
        published_at=None,
        valid_until="2027-12-01",
        collected_at=NOW,
        reviewed_at=NOW,
        review_status="verified_official",
        snapshot_path="snapshots/js_taizhou_003/new_contact.html",
        http_status=200,
        content_type="text/html",
        retrieved_sha256=hashlib.sha256(raw).hexdigest(),
    )


def modules():
    assert importlib.util.find_spec(
        "careguide.hospital_corpus.ingestion"
    ), "reviewed ingestion module is required"
    return importlib.import_module("careguide.hospital_corpus.ingestion")


def test_chunk_offsets_are_exact_even_with_blank_lines_and_repeated_text():
    from careguide.hospital_corpus.normalize import normalize_text

    text = "前言说明。\n\n" + TEXT + "\n\n" + TEXT
    chunks = chunk_sections(
        [Section(SCOPE, "标题", text)], target_min=20, target_max=100, overlap=15
    )
    assert all(
        hasattr(c, "start") for c in chunks
    ), "chunks need source character intervals"
    for chunk in chunks:
        assert normalize_text(text)[chunk.start : chunk.end] == chunk.content
    assert chunks[-1].end == len(normalize_text(text))


def test_html_preparation_requires_review_and_revision_match():
    m = modules()
    raw = (
        "<nav>导航链接</nav><script>危险脚本</script><h1>联系服务</h1><p>" + TEXT + "</p>"
    ).encode()
    bundle = m.prepare_candidates(
        raw,
        source=source(raw),
        document_id="official-guide",
        campus_id="js_taizhou_003_main",
        city="泰州",
    )
    assert "导航链接" not in bundle.normalized_text and "危险脚本" not in bundle.normalized_text
    assert all(c.provenance.heading == "联系服务" for c in bundle.candidates)
    assert (
        m.prepare_candidates(
            raw,
            source=source(raw),
            document_id="official-guide",
            campus_id="js_taizhou_003_main",
            city="泰州",
        )
        == bundle
    )
    with pytest.raises(ValueError, match="review"):
        m.materialize_reviewed(bundle, reviews=(), source=source(raw), snapshot=raw)
    review = m.CandidateReview(
        candidate_id=bundle.candidates[0].candidate_id,
        candidate_sha256=bundle.candidates[0].digest(),
        decision="approved",
        reviewer="test reviewer",
        reviewed_at=NOW,
    )
    records = m.materialize_reviewed(
        bundle, reviews=(review,), source=source(raw), snapshot=raw
    )
    assert (
        records[0].content
        == bundle.normalized_text[
            records[0].provenance.start : records[0].provenance.end
        ]
    )
    with pytest.raises(ValueError, match="revision"):
        m.materialize_reviewed(
            bundle,
            reviews=(review,),
            source=source(raw + b"changed"),
            snapshot=raw + b"changed",
        )
    changed = bundle.candidates[0].model_copy(
        update={"content": bundle.candidates[0].content.replace("电话", "号码")}
    )
    with pytest.raises(ValueError, match="review|slice"):
        m.materialize_reviewed(
            bundle.model_copy(update={"candidates": (changed,)}),
            reviews=(review,),
            source=source(raw),
            snapshot=raw,
        )


def test_context_merges_only_verified_matching_intervals():
    assert importlib.util.find_spec(
        "careguide.hospital_corpus.context"
    ), "context consolidation required"
    from careguide.hospital_corpus.context import merge_evidence_context

    def row(identity, content, start, end, **extra):
        p = dict(
            document_id="guide",
            source_revision="a" * 64,
            normalized_sha256="b" * 64,
            start=start,
            end=end,
            heading="联系",
            policy_version="v1",
            scope_id=SCOPE,
        )
        p.update(extra)
        return dict(
            id=identity,
            content=content,
            provenance=p,
            scope={"hospital_id": "js_taizhou_003", "campus_id": "js_taizhou_003_main"},
            category="contact",
        )

    rows = [row("a", "abcdef", 0, 6), row("b", "defghi", 3, 9)]
    merged = merge_evidence_context(rows)
    assert len(merged) == 1 and merged[0]["content"] == "abcdefghi"
    assert merged[0]["merged_ids"] == ["a", "b"]
    assert (
        len(
            merge_evidence_context(
                [rows[0], row("c", "defghi", 3, 9, source_revision="c" * 64)]
            )
        )
        == 2
    )
    with pytest.raises(ValueError, match="interval|overlap"):
        merge_evidence_context([rows[0], row("bad", "XYZghi", 3, 9)])
    with pytest.raises(ValueError, match="interval"):
        merge_evidence_context([row("bad", "abc", 0, 9)])
    assert merge_evidence_context([{"id": "old", "content": "旧摘要"}]) == (
        {"id": "old", "content": "旧摘要"},
    )


def test_reviewed_cli_publishes_new_version_without_mutating_base(tmp_path):
    import json
    import subprocess
    import sys
    from test_hospital_corpus_store import _write_fixture
    from careguide.hospital_corpus.store import HospitalCorpus
    from careguide.hospital_corpus.retrieval import (
        corpus_fingerprint,
        hospital_collection_name,
    )

    m = modules()
    base_dir = _write_fixture(tmp_path / "base")
    base = HospitalCorpus.load(base_dir)
    original = corpus_fingerprint(base)
    raw = ("<h1>联系服务</h1><p>" + TEXT + "</p>").encode()
    snapshot = tmp_path / "new.html"
    snapshot.write_bytes(raw)
    metadata = tmp_path / "source.json"
    metadata.write_text(source(raw).model_dump_json(), encoding="utf-8")
    bundle_path = tmp_path / "candidate.json"
    script = "scripts/prepare_hospital_knowledge.py"
    prepared = subprocess.run(
        [
            sys.executable,
            script,
            "prepare",
            "--snapshot",
            str(snapshot),
            "--source",
            str(metadata),
            "--document-id",
            "official-guide",
            "--campus-id",
            "js_taizhou_003_main",
            "--city",
            "泰州",
            "--output",
            str(bundle_path),
        ],
        capture_output=True,
        text=True,
    )
    assert prepared.returncode == 0, prepared.stderr
    bundle = m.CandidateBundle.model_validate_json(
        bundle_path.read_text(encoding="utf-8")
    )
    reviews = [
        m.CandidateReview(
            candidate_id=c.candidate_id,
            candidate_sha256=c.digest(),
            decision="approved",
            reviewer="explicit test reviewer",
            reviewed_at=NOW,
        ).model_dump(mode="json")
        for c in bundle.candidates
    ]
    review_path = tmp_path / "reviews.json"
    review_path.write_text(json.dumps(reviews), encoding="utf-8")
    target = tmp_path / "reviewed-next"
    published = subprocess.run(
        [
            sys.executable,
            script,
            "publish",
            "--base-corpus",
            str(base_dir),
            "--bundle",
            str(bundle_path),
            "--reviews",
            str(review_path),
            "--snapshot",
            str(snapshot),
            "--target",
            str(target),
            "--built-at",
            NOW.isoformat(),
            "--replace-document-id",
            base.records[0].document_id,
        ],
        capture_output=True,
        text=True,
    )
    assert published.returncode == 0, published.stderr
    next_corpus = HospitalCorpus.load(target)
    assert next_corpus.validate(today=NOW.date()).valid
    assert all(r.provenance for r in next_corpus.records)
    assert corpus_fingerprint(HospitalCorpus.load(base_dir)) == original
    assert hospital_collection_name(base) != hospital_collection_name(next_corpus)
    assert not (target / "index").exists()
    with pytest.raises(FileExistsError):
        m.publish_reviewed_version(
            base,
            target,
            bundle=bundle,
            reviews=tuple(m.CandidateReview.model_validate(r) for r in reviews),
            snapshot=raw,
            built_at=NOW,
        )


def test_source_revision_and_review_digest_cannot_be_reused(tmp_path):
    m = modules()
    raw = ("<p>" + TEXT + "</p>").encode()
    bundle = m.prepare_candidates(
        raw,
        source=source(raw),
        document_id="doc",
        campus_id="js_taizhou_003_main",
        city="泰州",
    )
    review = m.CandidateReview(
        candidate_id=bundle.candidates[0].candidate_id,
        candidate_sha256="0" * 64,
        decision="approved",
        reviewer="reviewer",
        reviewed_at=NOW,
    )
    with pytest.raises(ValueError, match="Stale"):
        m.materialize_reviewed(
            bundle, reviews=(review,), source=source(raw), snapshot=raw
        )
    with pytest.raises(ValueError, match="scope"):
        m.prepare_candidates(
            raw,
            source=source(raw),
            document_id="doc",
            campus_id="js_taizhou_002_main",
            city="泰州",
        )


def test_context_scope_and_rank_id_dedup_are_preserved():
    from careguide.hospital_corpus.context import merge_evidence_context

    p = dict(
        document_id="doc",
        source_revision="a" * 64,
        normalized_sha256="b" * 64,
        start=0,
        end=3,
        heading="联系",
        policy_version="v1",
        scope_id=SCOPE,
    )
    row = {
        "id": "a",
        "content": "abc",
        "provenance": p,
        "scope": {
            "hospital_id": "js_taizhou_003",
            "campus_id": "js_taizhou_003_main",
            "category": "contact",
        },
    }
    assert len(merge_evidence_context([row, row])) == 1
    other = dict(
        row,
        id="b",
        provenance=dict(p, scope_id="js_taizhou_004|js_taizhou_004_main|contact"),
        scope={
            "hospital_id": "js_taizhou_004",
            "campus_id": "js_taizhou_004_main",
            "category": "contact",
        },
    )
    assert len(merge_evidence_context([row, other])) == 2
    changed = dict(
        row,
        id="c",
        provenance=dict(p, scope_id=SCOPE.replace("contact", "appointment")),
        scope=dict(row["scope"], category="appointment"),
    )
    assert len(merge_evidence_context([row, changed])) == 2


def test_overlap_experiment_reports_character_cost_and_boundary_answer_recall():
    assert importlib.util.find_spec(
        "careguide.hospital_corpus.overlap_evaluation"
    ), "offline overlap experiment required"
    from careguide.hospital_corpus.overlap_evaluation import (
        evaluate_overlap,
        load_overlap_cases,
    )

    cases = load_overlap_cases("tests/fixtures/hospital_overlap_cases.json")
    report = evaluate_overlap(cases)
    assert [row["overlap_chars"] for row in report["results"]] == [0, 60, 90, 120]
    assert all(
        row["raw_context_chars"] >= row["packed_context_chars"]
        for row in report["results"]
    )
    assert all(0 <= row["answer_recall"] <= 1 for row in report["results"])
    assert report["measurement_unit"] == "Unicode characters"
    assert any(
        not case["single_chunk_contains_answer"]
        for case in report["results"][0]["cases"]
    )


def test_html_body_wrapped_in_aspnet_form_stays_available_but_nav_is_excluded():
    m = modules()
    raw = (
        '<html><body><form><header><ul class="nav"><li>导航伪正文</li></ul></header><main><h2>预约说明</h2><p>'
        + TEXT
        + "</p></main></form></body></html>"
    ).encode()
    bundle = m.prepare_candidates(
        raw,
        source=source(raw),
        document_id="form-page",
        campus_id="js_taizhou_003_main",
        city="泰州",
    )
    from careguide.hospital_corpus.normalize import normalize_text

    assert normalize_text(TEXT) in bundle.normalized_text
    assert "导航伪正文" not in bundle.normalized_text


def test_review_rejects_changed_source_metadata_with_same_raw_revision():
    m = modules()
    raw = ("<h2>联系说明</h2><p>" + TEXT + "</p>").encode()
    bundle = m.prepare_candidates(
        raw,
        source=source(raw),
        document_id="doc",
        campus_id="js_taizhou_003_main",
        city="泰州",
    )
    reviews = tuple(
        m.CandidateReview(
            candidate_id=c.candidate_id,
            candidate_sha256=c.digest(),
            decision="approved",
            reviewer="reviewer",
            reviewed_at=NOW,
        )
        for c in bundle.candidates
    )
    changed_source = source(raw).model_copy(
        update={"url": "https://www.jyry.com/never-reviewed"}
    )
    new_bundle = m.prepare_candidates(
        raw,
        source=changed_source,
        document_id="doc",
        campus_id="js_taizhou_003_main",
        city="泰州",
    )
    with pytest.raises(ValueError, match="Stale|review"):
        m.materialize_reviewed(
            new_bundle, reviews=reviews, source=changed_source, snapshot=raw
        )


def test_exact_chunk_whitespace_keeps_existing_normalized_content_hash_contract():
    from careguide.hospital_corpus.normalize import normalize_text

    m = modules()
    raw = ("甲 " * 162).encode()
    metadata = source(raw).model_copy(update={"content_type": "text/plain"})
    bundle = m.prepare_candidates(
        raw,
        source=metadata,
        document_id="doc",
        campus_id="js_taizhou_003_main",
        city="泰州",
        target_min=50,
        target_max=71,
        overlap=8,
    )
    assert any(c.content.startswith(" ") for c in bundle.candidates)
    reviews = tuple(
        m.CandidateReview(
            candidate_id=c.candidate_id,
            candidate_sha256=c.digest(),
            decision="approved",
            reviewer="reviewer",
            reviewed_at=NOW,
        )
        for c in bundle.candidates
    )
    records = m.materialize_reviewed(
        bundle, reviews=reviews, source=metadata, snapshot=raw
    )
    assert all(
        r.content_hash == hashlib.sha256(normalize_text(r.content).encode()).hexdigest()
        for r in records
    )


def test_prose_overlap_never_includes_a_truncated_previous_list_item():
    text = "1. " + "a" * 80 + "\n" + "z" * 60
    chunks = chunk_sections([("预约步骤", text)], target_min=20, target_max=100, overlap=15)
    assert chunks[0].content == "1. " + "a" * 80
    assert chunks[1].content == "z" * 60


def test_html_ordered_list_preserves_complete_long_steps():
    m = modules()
    first = "预约步骤信息" * 30
    raw = ("<h2>预约说明</h2><ol><li>" + first + "</li><li>第二步核对院区和日期</li></ol>").encode()
    b = m.prepare_candidates(
        raw,
        source=source(raw),
        document_id="list-doc",
        campus_id="js_taizhou_003_main",
        city="泰州",
        target_min=20,
        target_max=80,
        overlap=8,
    )
    assert "1. " + first in b.normalized_text
    assert any(c.content == "1. " + first for c in b.candidates)
    assert "2. 第二步核对院区和日期" in b.normalized_text


def test_html_multiparagraph_list_step_is_not_split_inside_item():
    m = modules()
    first = "完整步骤内容" * 15
    second = "同一步后续说明" * 15
    raw = (
        "<h2>预约说明</h2><ol><li><p>" + first + "</p><p>" + second + "</p></li></ol>"
    ).encode()
    b = m.prepare_candidates(
        raw,
        source=source(raw),
        document_id="multi-list",
        campus_id="js_taizhou_003_main",
        city="泰州",
        target_min=20,
        target_max=80,
        overlap=8,
    )
    assert len(b.candidates) == 1
    assert first in b.candidates[0].content and second in b.candidates[0].content


def test_html_footer_classes_and_select_navigation_are_excluded():
    m = modules()
    raw = (
        "<h2>预约说明</h2><p>"
        + TEXT
        + '</p><div class="footer">页脚电话不可混入</div><select><option>友情链接不可混入</option></select>'
    ).encode()
    b = m.prepare_candidates(
        raw,
        source=source(raw),
        document_id="footer",
        campus_id="js_taizhou_003_main",
        city="泰州",
    )
    assert "不可混入" not in b.normalized_text


def test_html_layout_newlines_do_not_split_one_list_item():
    m = modules()
    first = "完整步骤内容" * 15
    second = "同一步后续说明" * 15
    raw = ("<h2>预约说明</h2><ol><li>\n" + first + "\n" + second + "\n</li></ol>").encode()
    b = m.prepare_candidates(
        raw,
        source=source(raw),
        document_id="layout-list",
        campus_id="js_taizhou_003_main",
        city="泰州",
        target_min=20,
        target_max=80,
        overlap=8,
    )
    assert len(b.candidates) == 1
    assert first in b.candidates[0].content and second in b.candidates[0].content
