"""Publish a new hospital corpus from local evidence and explicit Codex reviews.

Reviews bind each complete research JSON by SHA-256. Selected sources must carry
retrieved_sha256 so changing a snapshot also invalidates the approved evidence.
This command performs no network, embedding, or index operations.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from urllib.parse import urlparse

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pydantic import BaseModel, ConfigDict, Field, model_validator

from careguide.hospital_corpus.models import (
    Category, Hospital, KnowledgeRecord, RecordProvenance, Source, VerificationEntry,
)
from careguide.hospital_corpus.normalize import normalize_text
from careguide.hospital_corpus.source_text import normalize_source_snapshot
from careguide.hospital_corpus.store import HospitalCorpus, write_corpus


class ReviewModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FactApproval(ReviewModel):
    research_file: str = Field(min_length=1)
    source_index: int = Field(ge=0, strict=True)
    fact_index: int = Field(ge=0, strict=True)


class HospitalDecision(ReviewModel):
    hospital_id: str = Field(min_length=1)
    grade_source_url: str | None = None
    address_source_url: str | None = None
    approved_domains: tuple[str, ...]


class RecordRetirement(ReviewModel):
    document_id: str = Field(min_length=1)
    reason: str = Field(min_length=1)

    @model_validator(mode="after")
    def validate_reason(self):
        _text(self.reason, "retirement reason")
        return self


class ExpansionReview(ReviewModel):
    reviewer: str = Field(min_length=1)
    reviewed_at: datetime
    valid_until: date
    research_sha256: dict[str, str]
    approved_facts: tuple[FactApproval, ...] = Field(min_length=1)
    hospital_decisions: tuple[HospitalDecision, ...]
    retire_records: tuple[RecordRetirement, ...] = ()

    @model_validator(mode="after")
    def validate_reviewer(self):
        _text(self.reviewer, "reviewer")
        _aware(self.reviewed_at, "reviewed_at")
        return self


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _aware(value: datetime, label: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{label} must be timezone-aware")


def _text(value, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Explicit {label} required")
    return value


def _dump(path: Path, value) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _load_research(paths: list[Path], review: ExpansionReview):
    documents = {}
    used_keys = set()
    for path in paths:
        if path.name in documents:
            raise ValueError("research files require unique basenames")
        keys = {str(path), str(path.resolve()), path.name} & review.research_sha256.keys()
        if not keys:
            raise ValueError(f"research SHA-256 review missing: {path.name}")
        raw = path.read_bytes()
        digest = _sha(raw)
        if any(review.research_sha256[key] != digest for key in keys):
            raise ValueError(f"research SHA-256 mismatch: {path.name}")
        used_keys.update(keys)
        payload = json.loads(raw.decode("utf-8-sig"))
        if not isinstance(payload, dict) or not isinstance(payload.get("hospitals"), list) or not isinstance(payload.get("sources"), list):
            raise ValueError(f"Invalid research document: {path.name}")
        if not isinstance(payload.get("gaps", []), list):
            raise ValueError("research gaps must be a list")
        documents[path.name] = (digest, payload)
    if set(review.research_sha256) != used_keys:
        raise ValueError("research SHA-256 review contains files not supplied")
    return documents


def _selected_facts(documents, review):
    selected = {}
    seen = set()
    for approval in review.approved_facts:
        key = (approval.research_file, approval.source_index, approval.fact_index)
        if key in seen:
            raise ValueError("Duplicate approved fact")
        seen.add(key)
        if approval.research_file not in documents:
            raise ValueError("approved fact references unknown research file")
        digest, research = documents[approval.research_file]
        try:
            source = research["sources"][approval.source_index]
            fact = source["facts"][approval.fact_index]
        except (IndexError, KeyError, TypeError) as exc:
            raise ValueError("approved fact references unknown source or fact") from exc
        selected.setdefault((approval.research_file, approval.source_index), (digest, source, []))[2].append((approval.fact_index, fact))
    return selected


def _make_source(metadata, identity, review):
    snapshot = Path(_text(metadata.get("snapshot_path"), "snapshot_path"))
    if not snapshot.is_absolute() or snapshot.is_symlink() or not snapshot.is_file():
        raise ValueError("snapshot_path must be an absolute local regular file")
    raw = snapshot.read_bytes()
    expected = _text(metadata.get("retrieved_sha256"), "retrieved_sha256")
    if _sha(raw) != expected:
        raise ValueError("snapshot SHA-256 hash mismatch")
    source_id = "src_exp_" + identity
    host = urlparse(metadata["url"]).hostname or ""
    source = Source(
        source_id=source_id, hospital_id=metadata["hospital_id"],
        campus_id=metadata.get("campus_id"), title=metadata["title"], url=metadata["url"],
        source_tier=metadata.get("source_tier", "government" if host.endswith(".gov.cn") else "hospital_official"),
        category=metadata["category"], published_at=metadata.get("published_at"),
        valid_until=review.valid_until, collected_at=metadata["collected_at"],
        reviewed_at=review.reviewed_at, review_status="verified_official",
        snapshot_path=f"snapshots/{metadata['hospital_id']}/{source_id}.snapshot",
        acquisition_method=metadata["acquisition_method"],
        acquisition_provider=metadata.get("acquisition_provider"),
        acquisition_limitations=metadata.get("acquisition_limitations"),
        http_status=metadata["http_status"], content_type=metadata["content_type"],
        retrieved_sha256=expected,
    )
    return source, raw, normalize_source_snapshot(raw, source)[0]


def _make_record(fact, *, source, text, hospital, campus_id, identity):
    _text(fact.get("scope_basis"), "scope_basis")
    excerpt = normalize_text(_text(fact.get("evidence_excerpt"), "evidence_excerpt"))
    if not excerpt or excerpt not in text:
        raise ValueError("evidence_excerpt is absent from normalized snapshot")
    content = normalize_text(_text(fact.get("content"), "content"))
    kind = fact.get("kind")
    provenance = None
    document_id = "rec_exp_" + identity
    if kind == "exact_excerpt":
        start = text.find(content)
        if start < 0 or content not in excerpt:
            raise ValueError("exact_excerpt content is not an exact supported source slice")
        provenance = RecordProvenance(
            document_id=document_id, source_revision=source.retrieved_sha256,
            normalized_sha256=_sha(text.encode("utf-8")), start=start, end=start + len(content),
            heading=fact["title"], policy_version="reviewed-official-excerpt-v1",
            scope_id="|".join((source.hospital_id, campus_id, source.category.value)),
        )
    elif kind != "summary":
        raise ValueError("fact kind must be exact_excerpt or summary")
    return KnowledgeRecord(
        document_id=document_id, hospital_id=source.hospital_id, campus_id=campus_id,
        city=hospital.city, category=source.category, title=fact["title"], content=content,
        source_id=source.source_id, source_url=source.url, source_tier=source.source_tier,
        published_at=source.published_at, collected_at=source.collected_at,
        reviewed_at=source.reviewed_at, review_status="verified_official",
        content_hash=_sha(content.encode("utf-8")), provenance=provenance,
    )


def _new_hospital(metadata, decision, selected_sources):
    if decision is None:
        raise ValueError("new hospital requires explicit identity and address decisions")
    identity = next((item for item in selected_sources
                     if item[0].url == decision.grade_source_url and item[0].category == Category.IDENTITY), None)
    address = next((item for item in selected_sources
                    if item[0].url == decision.address_source_url
                    and item[0].category in {Category.IDENTITY, Category.CAMPUS, Category.CONTACT}), None)
    if identity is None or address is None:
        raise ValueError("new hospital identity/address evidence must be selected and authoritative")
    grade = metadata.get("grade")
    name = _text(metadata.get("name"), "hospital name")
    location = _text(metadata.get("address"), "campus address")
    if not grade or normalize_text(grade) not in identity[2] or normalize_text(name) not in identity[2]:
        raise ValueError("new hospital identity evidence must contain the name and grade")
    if normalize_text(location) not in address[2]:
        raise ValueError("new hospital address evidence must contain the campus address")
    declared = set(metadata.get("official_domains", []))
    if not declared <= set(decision.approved_domains):
        raise ValueError("new hospital official domains require explicit approval")
    return Hospital(
        hospital_id=metadata["hospital_id"], official_name=name,
        aliases=metadata.get("aliases", ()), city=metadata["city"],
        hospital_type=metadata.get("hospital_type", "general"), grade=grade,
        grade_source_id=identity[0].source_id, official_domains=decision.approved_domains,
        campuses=({"campus_id": metadata["campus_id"], "official_name": metadata["campus_name"],
                   "address": location, "address_source_id": address[0].source_id},),
    )


def build_expansion(*, base_corpus: Path, research_files: list[Path], reviews: Path,
                    target: Path, built_at: datetime) -> HospitalCorpus:
    """Verify selected local evidence, then atomically publish to a fresh directory."""
    target, reviews = Path(target), Path(reviews)
    if target.resolve().is_relative_to(Path(base_corpus).resolve()):
        raise ValueError("Expansion target must be outside the base corpus directory")
    if target.exists():
        raise FileExistsError(f"Refusing to overwrite corpus: {target}")
    if not reviews.is_file():
        raise ValueError("Explicit reviews file required")
    _aware(built_at, "built_at")
    review = ExpansionReview.model_validate(json.loads(reviews.read_text(encoding="utf-8-sig")))
    if review.reviewed_at > built_at or review.valid_until < built_at.date():
        raise ValueError("Review dates must cover the build date")
    documents = _load_research([Path(path) for path in research_files], review)
    selected = _selected_facts(documents, review)
    base = HospitalCorpus.load(base_corpus)
    report = base.validate(today=built_at.date())
    if not report.valid:
        raise ValueError("Base corpus validation failed: " + "; ".join(report.errors))
    retired = {item.document_id for item in review.retire_records}
    if len(retired) != len(review.retire_records) or not retired <= {record.document_id for record in base.records}:
        raise ValueError("Record retirement references duplicate or unknown base records")
    hospitals = {hospital.hospital_id: hospital for hospital in base.hospitals}
    metadata = {}
    for _, research in documents.values():
        for hospital in research["hospitals"]:
            hospital_id = hospital["hospital_id"]
            if hospital_id in metadata and metadata[hospital_id] != hospital:
                raise ValueError("Conflicting research hospital metadata")
            metadata[hospital_id] = hospital
    decisions = {decision.hospital_id: decision for decision in review.hospital_decisions}
    if len(decisions) != len(review.hospital_decisions):
        raise ValueError("Duplicate hospital decisions")
    if not set(decisions) <= set(metadata):
        raise ValueError("Hospital decision references unknown research hospital")
    sources, material = [], {}
    for key, (digest, source_metadata, facts) in selected.items():
        identity = _sha(f"{digest}|{key[1]}".encode())[:24]
        source, raw, text = _make_source(source_metadata, identity, review)
        if source.hospital_id not in metadata:
            raise ValueError("Selected source requires hospital metadata")
        material[key] = (source, raw, text, facts)
        sources.append(source)
    selected_hospitals = {source.hospital_id for source in sources}
    for hospital_id in selected_hospitals:
        item, decision = metadata[hospital_id], decisions.get(hospital_id)
        if hospital_id in hospitals:
            old = hospitals[hospital_id]
            if item.get("existing") is not True:
                raise ValueError("Research existing flag disagrees with base hospital")
            if item["campus_id"] not in {campus.campus_id for campus in old.campuses}:
                raise ValueError("Existing hospital cannot acquire an unreviewed new campus")
            if decision:
                payload = old.model_dump()
                payload["official_domains"] = tuple(dict.fromkeys((*old.official_domains, *decision.approved_domains)))
                hospitals[hospital_id] = Hospital.model_validate(payload)
        else:
            if item.get("existing") is not False:
                raise ValueError("New hospital requires existing=false")
            hospitals[hospital_id] = _new_hospital(
                item, decision, [value for value in material.values() if value[0].hospital_id == hospital_id]
            )
    records, entries = [], []
    for key, (source, raw, text, facts) in material.items():
        hospital = hospitals[source.hospital_id]
        campus_id = metadata[source.hospital_id]["campus_id"]
        if metadata[source.hospital_id]["existing"]:
            campus_id = source.campus_id or campus_id
            if campus_id not in {campus.campus_id for campus in hospital.campuses}:
                raise ValueError("Selected source campus is not registered to the existing hospital")
        elif source.campus_id not in {None, campus_id}:
            raise ValueError("Selected source campus scope differs from research hospital")
        for fact_index, fact in facts:
            record = _make_record(
                fact, source=source, text=text, hospital=hospital, campus_id=campus_id,
                identity=_sha(f"{source.source_id}|{fact_index}".encode())[:24],
            )
            records.append(record)
            entries.append(VerificationEntry(
                verification_id="review_" + record.document_id,
                subject_ids=(record.document_id, source.source_id), status="verified_official",
                reason="Explicit source verification by " + review.reviewer,
                decision=json.dumps({"research_file": key[0], "source_index": key[1],
                                     "fact_index": fact_index, "kind": fact["kind"],
                                     "scope_basis": fact["scope_basis"],
                                     "evidence_excerpt": fact["evidence_excerpt"],
                                     "research_sha256": documents[key[0]][0]}, ensure_ascii=False),
                reviewed_at=review.reviewed_at,
            ))
    retained = tuple(record for record in base.records if record.document_id not in retired)
    final_records = (*retained, *records)
    for hospital in base.hospitals:
        if any(record.hospital_id == hospital.hospital_id for record in base.records) and not any(
            record.hospital_id == hospital.hospital_id for record in final_records
        ):
            raise ValueError("Record retirement cannot remove every record for a hospital")
    protected_scopes = {
        (record.hospital_id, record.campus_id, record.category) for record in base.records
        if record.category in {Category.IDENTITY, Category.CAMPUS}
    }
    final_scopes = {(record.hospital_id, record.campus_id, record.category) for record in final_records}
    if not protected_scopes <= final_scopes:
        raise ValueError("Record retirement cannot remove the last identity or campus record for a scope")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".hospital-expansion-", dir=target.parent) as directory:
        staged = Path(directory)
        for source, raw, _, _ in material.values():
            snapshot = staged / source.snapshot_path
            snapshot.parent.mkdir(parents=True, exist_ok=True)
            snapshot.write_bytes(raw)
        published = staged / "published"
        corpus = write_corpus(
            published, hospitals=tuple(hospitals.values()), sources=(*base.sources, *sources),
            records=final_records, verification=(*base.verification, *entries),
            built_at=built_at, snapshot_roots=(base.root / "snapshots", staged / "snapshots"),
            version="jiangsu-hefei-hospitals-v3", stage="official_evidence_expansion",
        )
        audit = review.model_dump(mode="json")
        audit.update(approved_fact_count=len(records), selected_source_count=len(sources),
                     base_manifest_sha256=_sha((base.root / "manifest.json").read_bytes()),
                     validity_note="valid_until is the verifier's recheck deadline, not an official policy expiry; unknown publication dates remain null")
        _dump(corpus.root / "expansion_review.json", audit)
        _dump(corpus.root / "expansion_gaps.json", [gap for _, research in documents.values() for gap in research.get("gaps", [])])
        if target.exists():
            raise FileExistsError(f"Refusing to overwrite corpus: {target}")
        published.rename(target)
    return HospitalCorpus.load(target)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-corpus", type=Path, required=True)
    parser.add_argument("--research-files", type=Path, action="append", required=True)
    parser.add_argument("--reviews", type=Path, required=True)
    parser.add_argument("--target", type=Path, required=True)
    parser.add_argument("--built-at", type=datetime.fromisoformat, required=True)
    args = parser.parse_args()
    corpus = build_expansion(**vars(args))
    print(json.dumps(corpus.manifest.model_dump(mode="json"), ensure_ascii=False))


if __name__ == "__main__":
    main()
