"""Run an offline 0/10/15/20 percent character overlap comparison."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from careguide.hospital_corpus.overlap_evaluation import (
    evaluate_overlap,
    load_overlap_cases,
)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--fixtures",
        type=Path,
        default=Path(__file__).resolve().parents[1]
        / "tests/fixtures/hospital_overlap_cases.json",
    )
    parser.add_argument("--top-k", type=int, default=3)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    report = evaluate_overlap(load_overlap_cases(args.fixtures), top_k=args.top_k)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "report": str(args.output),
                "query_count": report["query_count"],
                "measurement_unit": report["measurement_unit"],
                "results": [
                    {key: value for key, value in row.items() if key != "cases"}
                    for row in report["results"]
                ],
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
