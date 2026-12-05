"""Prepare local source candidates or publish explicitly reviewed chunks to a new corpus."""
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from careguide.hospital_corpus.ingestion import (
    CandidateBundle,
    CandidateReview,
    prepare_candidates,
    publish_reviewed_version,
)
from careguide.hospital_corpus.models import Source
from careguide.hospital_corpus.store import HospitalCorpus


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    prepare = sub.add_parser(
        "prepare", help="Create unapproved candidates; never assigns review decisions"
    )
    prepare.add_argument("--snapshot", type=Path, required=True)
    prepare.add_argument(
        "--source", type=Path, required=True, help="One Source JSON object"
    )
    prepare.add_argument("--document-id", required=True)
    prepare.add_argument("--campus-id", required=True)
    prepare.add_argument("--city", required=True)
    prepare.add_argument("--output", type=Path, required=True)
    prepare.add_argument("--max-chars", type=int, default=600)
    prepare.add_argument("--min-chars", type=int, default=250)
    prepare.add_argument("--overlap-chars", type=int, default=60)
    publish = sub.add_parser(
        "publish", help="Publish reviewed candidate bundle; never builds an index"
    )
    publish.add_argument("--base-corpus", type=Path, required=True)
    publish.add_argument("--bundle", type=Path, required=True)
    publish.add_argument("--reviews", type=Path, required=True)
    publish.add_argument("--snapshot", type=Path, required=True)
    publish.add_argument("--target", type=Path, required=True)
    publish.add_argument("--built-at", type=datetime.fromisoformat, required=True)
    publish.add_argument("--replace-document-id", action="append", default=[])
    args = parser.parse_args(argv)
    if args.command == "prepare":
        source = Source.model_validate_json(args.source.read_text(encoding="utf-8-sig"))
        bundle = prepare_candidates(
            args.snapshot.read_bytes(),
            source=source,
            document_id=args.document_id,
            campus_id=args.campus_id,
            city=args.city,
            target_min=args.min_chars,
            target_max=args.max_chars,
            overlap=args.overlap_chars,
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        # Refuse accidental replacement of a reviewable artifact.
        with args.output.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(bundle.model_dump_json(indent=2) + "\n")
        print(
            json.dumps(
                {
                    "candidate_count": len(bundle.candidates),
                    "approved_count": 0,
                    "source_revision": source.retrieved_sha256,
                    "bundle": str(args.output),
                }
            )
        )
        return 0
    bundle = CandidateBundle.model_validate_json(
        args.bundle.read_text(encoding="utf-8-sig")
    )
    payload = json.loads(args.reviews.read_text(encoding="utf-8-sig"))
    if not isinstance(payload, list):
        raise ValueError("Reviews must be an explicit JSON list")
    reviews = tuple(CandidateReview.model_validate(review) for review in payload)
    corpus = publish_reviewed_version(
        HospitalCorpus.load(args.base_corpus),
        args.target,
        bundle=bundle,
        reviews=reviews,
        snapshot=args.snapshot.read_bytes(),
        built_at=args.built_at,
        replace_document_ids=tuple(args.replace_document_id),
    )
    print(
        json.dumps(
            {
                "corpus": str(corpus.root),
                "records": len(corpus.records),
                "index_built": False,
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
