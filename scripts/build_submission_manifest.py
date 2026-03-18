#!/usr/bin/env python3
"""Build a generic submission manifest and blank review scaffold."""

from __future__ import annotations

import argparse
import csv
import json
import re
from pathlib import Path


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "submission"


def build_records(rows: list[dict[str, str]], repo_root: Path) -> list[dict[str, str]]:
    records: list[dict[str, str]] = []
    for index, row in enumerate(rows, start=1):
        submission_name = row["submission_name"].strip()
        submission_slug = f"{index:02d}-{slugify(submission_name)}"
        video_path = row["video_path"].strip()
        records.append(
            {
                "submission_index": index,
                "submission_name": submission_name,
                "submission_slug": submission_slug,
                "presenter_label": row.get("presenter_label", "").strip(),
                "notes": row.get("notes", "").strip(),
                "video_path": video_path,
                "local_audio_path": str(repo_root / "output" / "audio" / f"{submission_slug}.wav"),
                "screenshots_dir": str(repo_root / "output" / "screenshots" / submission_slug),
                "transcript_path": str(repo_root / "output" / "transcripts" / f"{submission_slug}.json"),
                "review_path": str(repo_root / "output" / "reviews" / f"{submission_slug}.json"),
            }
        )
    return records


def write_csv(path: Path, rows: list[dict[str, object]], fieldnames: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("input_csv", type=Path)
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="Repository root for output path generation.",
    )
    args = parser.parse_args()

    with args.input_csv.open(newline="", encoding="utf-8-sig") as handle:
        rows = list(csv.DictReader(handle))

    records = build_records(rows, args.repo_root.resolve())

    manifest_json = args.repo_root / "output" / "manifest" / "submissions_manifest.json"
    scaffold_csv = args.repo_root / "output" / "reviews" / "presentation_review_scaffold.csv"

    manifest_json.parent.mkdir(parents=True, exist_ok=True)
    with manifest_json.open("w", encoding="utf-8") as handle:
        json.dump(records, handle, indent=2)

    scaffold_fields = [
        "submission_index",
        "submission_name",
        "submission_slug",
        "presenter_label",
        "notes",
        "video_path",
        "local_audio_path",
        "screenshots_dir",
        "transcript_path",
        "review_path",
        "clarity_score",
        "clarity_comment",
        "fluidity_score",
        "fluidity_comment",
        "ease_of_understanding_score",
        "ease_of_understanding_comment",
        "visual_representation_score",
        "visual_representation_comment",
        "presentation_score",
        "presentation_score_rationale",
        "evidence_timestamps",
        "judge_status",
        "audit_notes",
    ]
    scaffold_rows = []
    for record in records:
        scaffold_row = dict(record)
        scaffold_row.update({field: "" for field in scaffold_fields if field not in scaffold_row})
        scaffold_rows.append(scaffold_row)
    write_csv(scaffold_csv, scaffold_rows, scaffold_fields)

    print(f"Wrote {len(records)} manifest rows to {manifest_json}")
    print(f"Wrote review scaffold to {scaffold_csv}")


if __name__ == "__main__":
    main()
