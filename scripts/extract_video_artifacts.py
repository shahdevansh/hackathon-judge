#!/usr/bin/env python3
"""Extract a 16k mono WAV and periodic screenshots from a demo video."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
from pathlib import Path

import imageio_ffmpeg


def run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, check=True, text=True, capture_output=True)


def ffmpeg_binary() -> str:
    custom_binary = os.getenv("FFMPEG_BINARY")
    if custom_binary:
        return custom_binary
    if shutil.which("ffmpeg"):
        return "ffmpeg"
    return imageio_ffmpeg.get_ffmpeg_exe()


def probe_duration(video_path: Path) -> float:
    result = subprocess.run(
        [ffmpeg_binary(), "-i", str(video_path)],
        check=False,
        text=True,
        capture_output=True,
    )
    match = re.search(r"Duration:\s+(\d+):(\d+):(\d+(?:\.\d+)?)", result.stderr)
    if not match:
        raise KeyError(f"Unable to determine duration for {video_path}")
    hours = int(match.group(1))
    minutes = int(match.group(2))
    seconds = float(match.group(3))
    return hours * 3600 + minutes * 60 + seconds


def has_audio_stream(video_path: Path) -> bool:
    result = subprocess.run(
        [ffmpeg_binary(), "-i", str(video_path)],
        check=False,
        text=True,
        capture_output=True,
    )
    return " Audio: " in result.stderr


def collect_timestamps(duration: float, interval_sec: int, offset_sec: int) -> list[int]:
    if duration <= 0:
        return [0]
    timestamps = []
    cursor = min(offset_sec, max(0, math.floor(duration / 2)))
    while cursor < duration:
        timestamps.append(cursor)
        cursor += interval_sec
    if not timestamps:
        timestamps.append(0)
    return timestamps


def format_clock(seconds: int) -> str:
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def extract_audio(video_path: Path, audio_path: Path) -> None:
    audio_path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            ffmpeg_binary(),
            "-y",
            "-i",
            str(video_path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            str(audio_path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )


def extract_screenshots(video_path: Path, screenshot_dir: Path, timestamps: list[int]) -> list[dict[str, str]]:
    screenshot_dir.mkdir(parents=True, exist_ok=True)
    screenshots = []
    for index, timestamp in enumerate(timestamps, start=1):
        out_path = screenshot_dir / f"frame_{index:02d}_{format_clock(timestamp).replace(':', '-')}.png"
        subprocess.run(
            [
                ffmpeg_binary(),
                "-y",
                "-ss",
                str(timestamp),
                "-i",
                str(video_path),
                "-frames:v",
                "1",
                str(out_path),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        screenshots.append(
            {
                "timestamp_seconds": timestamp,
                "timestamp_hhmmss": format_clock(timestamp),
                "path": str(out_path),
            }
        )
    return screenshots


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("video_path", type=Path)
    parser.add_argument("--audio-path", type=Path, required=True)
    parser.add_argument("--screenshot-dir", type=Path, required=True)
    parser.add_argument("--interval-sec", type=int, default=20)
    parser.add_argument("--offset-sec", type=int, default=10)
    parser.add_argument("--metadata-path", type=Path)
    args = parser.parse_args()

    duration = probe_duration(args.video_path)
    has_audio = has_audio_stream(args.video_path)
    timestamps = collect_timestamps(duration, args.interval_sec, args.offset_sec)
    if has_audio:
        extract_audio(args.video_path, args.audio_path)
    screenshots = extract_screenshots(args.video_path, args.screenshot_dir, timestamps)

    metadata = {
        "video_path": str(args.video_path),
        "audio_path": str(args.audio_path) if has_audio else None,
        "has_audio": has_audio,
        "duration_seconds": duration,
        "screenshot_count": len(screenshots),
        "screenshots": screenshots,
    }
    if args.metadata_path:
        args.metadata_path.parent.mkdir(parents=True, exist_ok=True)
        args.metadata_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    print(json.dumps(metadata, indent=2))


if __name__ == "__main__":
    main()
