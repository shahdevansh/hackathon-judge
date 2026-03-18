#!/usr/bin/env python3
"""Merge per-submission review JSON files into the review scaffold CSV."""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path


SCORE_FIELDS = [
    "clarity",
    "fluidity",
    "ease_of_understanding",
    "visual_representation",
]


def load_reviews(review_dir: Path) -> dict[str, dict]:
    reviews: dict[str, dict] = {}
    for path in sorted(review_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        submission_slug = data.get("submission_slug") or data.get("team_slug")
        if submission_slug:
            reviews[submission_slug] = data
    return reviews


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scaffold", type=Path, default=Path("output/reviews/presentation_review_scaffold.csv"))
    parser.add_argument("--review-dir", type=Path, default=Path("output/reviews"))
    parser.add_argument("--output", type=Path, default=Path("output/reviews/presentation_review_filled.csv"))
    args = parser.parse_args()

    reviews = load_reviews(args.review_dir)

    with args.scaffold.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
        fieldnames = rows[0].keys() if rows else []

    for row in rows:
        review = reviews.get(row.get("submission_slug") or row.get("team_slug", ""))
        if not review:
            continue

        criterion_scores = review.get("criterion_scores", {})
        criterion_comments = review.get("criterion_comments", {})
        for key in SCORE_FIELDS:
            row[f"{key}_score"] = criterion_scores.get(key, "")
            row[f"{key}_comment"] = criterion_comments.get(key, "")

        row["presentation_score"] = review.get("overall_presentation_score", "")
        row["presentation_score_rationale"] = review.get("summary_comment", "")
        row["evidence_timestamps"] = " | ".join(review.get("evidence_timestamps", []))
        row["judge_status"] = review.get("status", "scored")
        risks = review.get("risks_or_uncertainties", [])
        if risks:
            row["audit_notes"] = " | ".join(risks)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    print(f"Wrote merged review CSV to {args.output}")


if __name__ == "__main__":
    main()
