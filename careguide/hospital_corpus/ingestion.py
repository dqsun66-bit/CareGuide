"""Local source preparation and explicit, revision-bound reviewed publication.

This module performs no HTTP requests, model calls or index updates.
"""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
from pathlib import Path, PurePosixPath
import tempfile

from pydantic import Field, model_validator

from .chunking import CHUNK_POLICY_VERSION, Section, chunk_sections
from .models import (
    KnowledgeRecord,
    RecordProvenance,
    ReviewStatus,
    Source,
    StrictModel,
    VerificationEntry,
    _require_aware,
)
from .normalize import normalize_text
from .store import HospitalCorpus, write_corpus
from .source_text import normalize_source_snapshot


def _sha(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


class ChunkCandidate(StrictModel):
    candidate_id: str = Field(min_length=1)
    hospital_id: str
    campus_id: str
    city: str
    source_id: str
    source_metadata_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    content: str = Field(min_length=1)
    provenance: RecordProvenance

    def digest(self) -> str:
        payload = json.dumps(
            self.model_dump(mode="json"),
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        return _sha(payload)


class CandidateBundle(StrictModel):
    schema_version: str = "reviewed-chunks-v1"
    source: Source
    document_id: str = Field(min_length=1)
    campus_id: str
    city: str = Field(min_length=2)
    normalized_text: str = Field(min_length=1)
    target_min: int
    target_max: int
    overlap: int
    candidates: tuple[ChunkCandidate, ...]


class CandidateReview(StrictModel):
    candidate_id: str = Field(min_length=1)
    candidate_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    decision: str = Field(pattern=r"^(approved|rejected)$")
    reviewer: str = Field(min_length=1)
    reviewed_at: datetime

    @model_validator(mode="after")
    def validate_review(self):
        _require_aware(self.reviewed_at, "reviewed_at")
        if not self.reviewer.strip():
            raise ValueError("reviewer must be explicit")
        return self


def prepare_candidates(
    snapshot: bytes,
    *,
    source: Source,
    document_id: str,
    campus_id: str,
    city: str,
    target_min: int = 250,
    target_max: int = 600,
    overlap: int = 60,
) -> CandidateBundle:
    """Prepare unapproved candidates from an explicitly supplied local snapshot."""
    if _sha(snapshot) != source.retrieved_sha256:
        raise ValueError("Source revision does not match snapshot")
    if not document_id.strip():
        raise ValueError("Explicit document_id required")
    if not campus_id.startswith(source.hospital_id + "_") or source.campus_id not in {
        None,
        campus_id,
    }:
        raise ValueError("Candidate campus scope mismatch")
    text, headings = normalize_source_snapshot(snapshot, source)
    normalized_hash = _sha(text.encode("utf-8"))
    scope = "|".join((source.hospital_id, campus_id, source.category.value))
    sections: list[Section] = []
    cursor = 0
    heading = source.title
    for position, next_heading in headings:
        body = text[cursor:position].strip("\n")
        if body:
            start = (
                cursor
                + len(text[cursor:position])
                - len(text[cursor:position].lstrip("\n"))
            )
            sections.append(
                Section(
                    scope, heading, body, document_id, source.retrieved_sha256, start
                )
            )
        cursor = position + len(next_heading)
        if cursor < len(text) and text[cursor] == "\n":
            cursor += 1
        heading = next_heading
    if cursor < len(text):
        sections.append(
            Section(
                scope,
                heading,
                text[cursor:],
                document_id,
                source.retrieved_sha256,
                cursor,
            )
        )
    policy = f"{CHUNK_POLICY_VERSION}:min{target_min}:max{target_max}:overlap{overlap}"
    candidates: list[ChunkCandidate] = []
    source_hash = _sha(
        json.dumps(
            source.model_dump(mode="json"),
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    )
    for chunk in chunk_sections(
        sections,
        target_min=target_min,
        target_max=target_max,
        overlap=overlap,
        expected_scope=scope,
    ):
        provenance = RecordProvenance(
            document_id=document_id,
            source_revision=source.retrieved_sha256,
            normalized_sha256=normalized_hash,
            start=chunk.start,
            end=chunk.end,
            heading=chunk.heading,
            policy_version=policy,
            scope_id=scope,
        )
        identity = _sha(
            f"{source.source_id}|{document_id}|{scope}|{source.retrieved_sha256}|{policy}|{chunk.ordinal}".encode()
        )[:24]
        candidates.append(
            ChunkCandidate(
                candidate_id=f"chunk_{identity}",
                hospital_id=source.hospital_id,
                campus_id=campus_id,
                city=city,
                source_id=source.source_id,
                source_metadata_sha256=source_hash,
                content=chunk.content,
                provenance=provenance,
            )
        )
    if not candidates:
        raise ValueError("Source contains no candidate body text")
    return CandidateBundle(
        source=source,
        document_id=document_id,
        campus_id=campus_id,
        city=city,
        normalized_text=text,
        target_min=target_min,
        target_max=target_max,
        overlap=overlap,
        candidates=tuple(candidates),
    )


def materialize_reviewed(
    bundle: CandidateBundle,
    *,
    reviews: tuple[CandidateReview, ...],
    source: Source,
    snapshot: bytes,
) -> tuple[KnowledgeRecord, ...]:
    """Reverify current source and every review before creating formal records."""
    if source != bundle.source or _sha(snapshot) != bundle.source.retrieved_sha256:
        raise ValueError("Source revision or metadata changed; new review required")
    expected = prepare_candidates(
        snapshot,
        source=source,
        document_id=bundle.document_id,
        campus_id=bundle.campus_id,
        city=bundle.city,
        target_min=bundle.target_min,
        target_max=bundle.target_max,
        overlap=bundle.overlap,
    )
    if expected != bundle:
        raise ValueError("Candidate slice or preparation changed; new review required")
    by_id = {review.candidate_id: review for review in reviews}
    if len(by_id) != len(reviews) or set(by_id) != {
        c.candidate_id for c in bundle.candidates
    }:
        raise ValueError(
            "Explicit review required for every candidate; duplicate/unknown reviews rejected"
        )
    if source.review_status != ReviewStatus.VERIFIED_OFFICIAL:
        raise ValueError("Formal records require verified source review")
    records: list[KnowledgeRecord] = []
    for candidate in bundle.candidates:
        review = by_id[candidate.candidate_id]
        if (
            review.candidate_sha256 != candidate.digest()
            or review.reviewed_at < source.collected_at
        ):
            raise ValueError("Stale candidate review or review date")
        if review.decision != "approved":
            continue
        p = candidate.provenance
        if bundle.normalized_text[p.start : p.end] != candidate.content:
            raise ValueError("Candidate source slice mismatch")
        records.append(
            KnowledgeRecord(
                document_id=candidate.candidate_id,
                hospital_id=candidate.hospital_id,
                campus_id=candidate.campus_id,
                city=candidate.city,
                category=source.category,
                title=p.heading or source.title,
                content=candidate.content,
                source_id=source.source_id,
                source_url=source.url,
                source_tier=source.source_tier,
                published_at=source.published_at,
                collected_at=source.collected_at,
                reviewed_at=review.reviewed_at,
                review_status=ReviewStatus.VERIFIED_OFFICIAL,
                content_hash=_sha(normalize_text(candidate.content).encode("utf-8")),
                provenance=p,
            )
        )
    return tuple(records)


def publish_reviewed_version(
    base: HospitalCorpus,
    target: Path,
    *,
    bundle: CandidateBundle,
    reviews: tuple[CandidateReview, ...],
    snapshot: bytes,
    built_at: datetime,
    replace_document_ids: tuple[str, ...] = (),
) -> HospitalCorpus:
    """Publish to a new corpus directory. Index creation remains a separate explicit operation."""
    source = bundle.source
    records = materialize_reviewed(
        bundle, reviews=reviews, source=source, snapshot=snapshot
    )
    if not records:
        raise ValueError("No approved records to publish")
    old_ids = {r.document_id for r in base.records}
    if (
        len(set(replace_document_ids)) != len(replace_document_ids)
        or not set(replace_document_ids) <= old_ids
    ):
        raise ValueError("Unknown or duplicate explicit replacement record IDs")
    old_source = next(
        (s for s in base.sources if s.source_id == source.source_id), None
    )
    if old_source is not None and old_source != source:
        raise ValueError("Changed revision requires a new source_id and snapshot_path")
    if any(
        s.snapshot_path == source.snapshot_path
        and s.retrieved_sha256 != source.retrieved_sha256
        for s in base.sources
    ):
        raise ValueError("Changed revision requires a new snapshot_path")
    entries = tuple(
        VerificationEntry(
            verification_id="review_" + c.candidate_id,
            subject_ids=(c.candidate_id,),
            status=ReviewStatus.VERIFIED_OFFICIAL,
            reason="Explicit candidate review by " + r.reviewer,
            decision="Approved candidate SHA256 " + r.candidate_sha256,
            reviewed_at=r.reviewed_at,
        )
        for c in bundle.candidates
        for r in reviews
        if r.candidate_id == c.candidate_id and r.decision == "approved"
    )
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix=".reviewed-source-", dir=target.parent
    ) as directory:
        staged = Path(directory)
        path = staged.joinpath(*PurePosixPath(source.snapshot_path).parts)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(snapshot)
        return write_corpus(
            target,
            hospitals=base.hospitals,
            sources=base.sources if old_source else (*base.sources, source),
            records=tuple(
                r for r in base.records if r.document_id not in replace_document_ids
            )
            + records,
            verification=base.verification + entries,
            built_at=built_at,
            snapshot_roots=(base.root / "snapshots", staged / "snapshots"),
            version=base.manifest.version,
            stage=base.manifest.stage,
        )
