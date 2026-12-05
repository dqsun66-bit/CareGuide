"""Offline character-overlap comparison on curated synthetic boundary fixtures."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from careguide.retrieval.bm25_index import BM25Index
from .chunking import Section, chunk_sections
from .context import merge_evidence_context
from .normalize import normalize_text


def load_overlap_cases(path: Path | str) -> tuple[dict, ...]:
    payload = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(payload, list) or not payload:
        raise ValueError("A nonempty fixture list is required")
    seen = set()
    for case in payload:
        if (
            case["review_status"] != "reviewed_synthetic"
            or not case["review_note"]
            or case["case_id"] in seen
            or not case["query"]
            or not case["answer"]
        ):
            raise ValueError(
                "Cases require unique identities and explicit fixture review"
            )
        text = normalize_text(case["text"])
        if text[case["answer_start"] : case["answer_end"]] != case["answer"]:
            raise ValueError("Fixture answer interval mismatch")
        seen.add(case["case_id"])
    return tuple(payload)


def evaluate_overlap(cases: tuple[dict, ...], *, top_k: int = 3) -> dict:
    if top_k <= 0:
        raise ValueError("top_k must be positive")
    results = []
    for overlap in (0, 60, 90, 120):
        rows: dict[str, dict] = {}
        index = BM25Index()
        candidate_answer_count = 0
        indexed_chars = 0
        indexed_unique_chars = 0
        for case in cases:
            text = normalize_text(case["text"])
            revision = hashlib.sha256(text.encode("utf-8")).hexdigest()
            chunks = chunk_sections(
                [
                    Section(
                        case["scope_id"],
                        case["heading"],
                        text,
                        case["case_id"],
                        revision,
                    )
                ],
                overlap=overlap,
            )
            intervals = []
            for chunk in chunks:
                identity = f"{case['case_id']}_{chunk.ordinal}"
                rows[identity] = {
                    "id": identity,
                    "content": chunk.content,
                    "provenance": {
                        "scope_id": chunk.scope_id,
                        "document_id": chunk.document_id,
                        "source_revision": revision,
                        "normalized_sha256": revision,
                        "start": chunk.start,
                        "end": chunk.end,
                        "heading": chunk.heading,
                        "policy_version": f"{chunk.policy_version}:{overlap}",
                    },
                }
                intervals.append((chunk.start, chunk.end))
                indexed_chars += len(chunk.content)
            frontier = -1
            for start, end in sorted(intervals):
                indexed_unique_chars += max(0, end - max(start, frontier))
                frontier = max(frontier, end)
            candidate_answer_count += any(
                case["answer"] in chunk.content for chunk in chunks
            )
            index.upsert(
                [
                    {
                        "chunk_id": identity,
                        "content": row["content"],
                        "retrieval_text": row["content"],
                        "metadata": {},
                    }
                    for identity, row in rows.items()
                    if row["provenance"]["document_id"] == case["case_id"]
                ]
            )
        details = []
        raw_chars = packed_chars = recalled = single_chunk_recalled = 0
        for case in cases:
            eligible = {
                identity
                for identity, row in rows.items()
                if row["provenance"]["scope_id"] == case["scope_id"]
            }
            hits = index.search(case["query"], top_k=top_k, eligible_ids=eligible)
            raw = [rows[hit.chunk_id] for hit in hits]
            packed = merge_evidence_context(raw)
            contains = lambda row: (
                row["provenance"]["document_id"] == case["case_id"]
                and case["answer"] in row["content"]
            )
            single = any(contains(row) for row in raw)
            found = any(contains(row) for row in packed)
            before, after = sum(len(row["content"]) for row in raw), sum(
                len(row["content"]) for row in packed
            )
            raw_chars += before
            packed_chars += after
            recalled += found
            single_chunk_recalled += single
            details.append(
                {
                    "case_id": case["case_id"],
                    "retrieved_ids": [hit.chunk_id for hit in hits],
                    "single_chunk_contains_answer": single,
                    "packed_context_contains_answer": found,
                    "raw_context_chars": before,
                    "packed_context_chars": after,
                    "duplicate_context_chars": before - after,
                }
            )
        count = len(cases)
        results.append(
            {
                "overlap_chars": overlap,
                "overlap_percent": overlap / 600 * 100,
                "chunk_count": len(rows),
                "indexed_chars": indexed_chars,
                "indexed_duplicate_chars": indexed_chars - indexed_unique_chars,
                "candidate_answer_coverage": candidate_answer_count / count,
                "single_chunk_answer_recall": single_chunk_recalled / count,
                "answer_recall": recalled / count,
                "raw_context_chars": raw_chars,
                "packed_context_chars": packed_chars,
                "duplicate_context_chars": raw_chars - packed_chars,
                "cases": details,
            }
        )
    fixture_hash = hashlib.sha256(
        json.dumps(cases, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()
    return {
        "method": "BM25 with explicit scope filter; exact answer substring in retrieved source context",
        "measurement_unit": "Unicode characters",
        "max_chars": 600,
        "top_k": top_k,
        "query_count": len(cases),
        "fixture_sha256": fixture_hash,
        "limitations": [
            "Curated synthetic fixtures, not official hospital policy or held-out real questions.",
            "Conditioned on correct scope; no dense retrieval, reranking or model answer generation.",
            "Exact substring recall does not establish clinical correctness or universal optimal overlap.",
            "Context costs count content characters only, not model tokens or serialized metadata.",
        ],
        "results": results,
    }
