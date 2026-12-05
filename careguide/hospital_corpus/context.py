"""Consolidate retrieved source intervals without inventing missing source text."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from copy import deepcopy

from .models import RecordProvenance


def merge_evidence_context(evidence: Iterable[Mapping]) -> tuple[dict, ...]:
    """Deduplicate ranked IDs, then merge matching adjacent/overlapping ranges.

    Old summary evidence has no coordinates and passes through unchanged. Invalid
    coordinates or disagreeing overlapping text fail explicitly. Scope, document,
    both source hashes, policy, heading and source attribution must all agree.
    The earliest retrieved rank determines each combined span's output position.
    """
    groups: dict[tuple, list[tuple[int, dict, RecordProvenance]]] = {}
    passthrough: list[tuple[int, dict]] = []
    identities: dict[str, dict] = {}
    for rank, raw in enumerate(evidence):
        row = deepcopy(dict(raw))
        identity = row.get("id")
        if identity is not None:
            if identity in identities:
                if identities[identity] != row:
                    raise ValueError("Conflicting evidence for duplicate ID")
                continue
            identities[identity] = row
        if row.get("provenance") is None:
            passthrough.append((rank, row))
            continue
        provenance = RecordProvenance.model_validate(row["provenance"])
        if (
            not isinstance(row.get("content"), str)
            or len(row["content"]) != provenance.end - provenance.start
        ):
            raise ValueError("Invalid evidence interval length")
        scope = row.get("scope", {})
        category = scope.get("category", row.get("category"))
        if category is not None and scope.get("hospital_id") and scope.get("campus_id"):
            if (
                "|".join((scope["hospital_id"], scope["campus_id"], category))
                != provenance.scope_id
            ):
                raise ValueError("Evidence interval scope mismatch")
        source = row.get("source", {})
        key = (
            provenance.scope_id,
            provenance.document_id,
            provenance.source_revision,
            provenance.normalized_sha256,
            provenance.policy_version,
            provenance.heading,
            scope.get("hospital_id"),
            scope.get("campus_id"),
            category,
            source.get("source_id"),
            source.get("url"),
        )
        groups.setdefault(key, []).append((rank, row, provenance))
    output = list(passthrough)
    for spans in groups.values():
        spans.sort(key=lambda span: (span[2].start, span[2].end, span[0]))
        merged: list[tuple[int, dict, RecordProvenance, list[tuple[int, str]]]] = []
        for rank, row, p in spans:
            members = [(rank, row["id"])] if row.get("id") is not None else []
            if not merged or p.start > merged[-1][2].end:
                merged.append((rank, row, p, members))
                continue
            old_rank, old_row, previous, old_members = merged[-1]
            overlap = min(previous.end, p.end) - p.start
            offset = p.start - previous.start
            if (
                old_row["content"][offset : offset + overlap]
                != row["content"][:overlap]
            ):
                raise ValueError("Conflicting source interval overlap")
            content = old_row["content"] + row["content"][overlap:]
            # Preserve attribution/presentation fields from the earliest rank.
            template = old_row if old_rank <= rank else row
            combined = deepcopy(template)
            combined["content"] = content
            combined_p = previous.model_copy(update={"end": max(previous.end, p.end)})
            combined["provenance"] = combined_p.model_dump(mode="json")
            merged[-1] = (
                min(old_rank, rank),
                combined,
                combined_p,
                old_members + members,
            )
        for rank, row, p, members in merged:
            row["provenance"] = p.model_dump(mode="json")
            row["merged_ids"] = [identity for _, identity in sorted(members)]
            output.append((rank, row))
    return tuple(row for _, row in sorted(output, key=lambda item: item[0]))
