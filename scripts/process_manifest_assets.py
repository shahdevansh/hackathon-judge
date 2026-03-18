#!/usr/bin/env python3
"""Extract artifacts and transcribe presentation videos listed in a manifest."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path


def run(cmd: list[str], cwd: Path) -> None:
    subprocess.run(cmd, check=True, cwd=cwd)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--manifest",
        type=Path,
        default=Path("output/manifest/submissions_manifest.json"),
    )
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--model", default="base")
    parser.add_argument("--model-dir", type=Path, default=Path("output/models/whisper"))
    parser.add_argument("--submission-slug", action="append", default=[])
    parser.add_argument("--team-slug", action="append", default=[])
    parser.add_argument("--interval-sec", type=int, default=20)
    parser.add_argument("--offset-sec", type=int, default=10)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    repo_root = args.repo_root.resolve()
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    requested = set(args.submission_slug + args.team_slug)

    for record in manifest:
        submission_slug = record.get("team_slug") or record.get("submission_slug")
        if requested and submission_slug not in requested:
            continue

        video_path = Path(record.get("local_video_path") or record.get("video_path"))
        if not video_path.exists():
            print(f"skip {submission_slug}: missing video {video_path}")
            continue

        screenshot_dir = Path(record["screenshots_dir"])
        transcript_json = Path(record["transcript_path"])
        transcript_dir = transcript_json.parent
        transcript_dir.mkdir(parents=True, exist_ok=True)
        audio_path = record.get("local_audio_path") or record.get("audio_path")
        if not audio_path:
            raise KeyError(f"missing audio path for {submission_slug}")

        if args.force or not Path(audio_path).exists():
            metadata_path = screenshot_dir / "metadata.json"
            run(
                [
                    sys.executable,
                    "scripts/extract_video_artifacts.py",
                    str(video_path),
                    "--audio-path",
                    audio_path,
                    "--screenshot-dir",
                    record["screenshots_dir"],
                    "--metadata-path",
                    str(metadata_path),
                    "--interval-sec",
                    str(args.interval_sec),
                    "--offset-sec",
                    str(args.offset_sec),
                ],
                repo_root,
            )

        metadata_path = screenshot_dir / "metadata.json"
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        if not metadata.get("has_audio", True):
            transcript_json.write_text(
                json.dumps(
                    {
                        "status": "no_audio",
                        "submission_slug": submission_slug,
                        "language": None,
                        "text": "",
                        "segments": [],
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            print(f"processed {submission_slug} (no audio)")
            continue

        if args.force or not transcript_json.exists():
            run(
                [
                    "whisper",
                    audio_path,
                    "--model",
                    args.model,
                    "--model_dir",
                    str(args.model_dir),
                    "--output_dir",
                    str(transcript_dir),
                    "--output_format",
                    "json",
                    "--word_timestamps",
                    "True",
                    "--language",
                    "en",
                    "--verbose",
                    "False",
                ],
                repo_root,
            )
        print(f"processed {submission_slug}")


if __name__ == "__main__":
    main()
