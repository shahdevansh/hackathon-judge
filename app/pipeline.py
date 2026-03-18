from __future__ import annotations

import json
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Any, Callable
from uuid import uuid4

import httpx

from app.config import Settings
from app.scoring import load_rubric, score_submission


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "presentation"


def _run_command(cmd: list[str], cwd: Path) -> None:
    result = subprocess.run(
        cmd,
        cwd=cwd,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        stderr = result.stderr.strip()
        stdout = result.stdout.strip()
        detail = stderr or stdout or "command failed"
        raise RuntimeError(f"{' '.join(cmd)}: {detail}")


@dataclass
class JobState:
    job_id: str
    status: str
    stage: str
    progress: int
    created_at: str
    updated_at: str
    original_filename: str
    message: str
    live_state: dict[str, Any]
    result: dict[str, Any] | None = None
    error: str | None = None


class JobStore:
    def __init__(self, jobs_dir: Path) -> None:
        self._jobs_dir = jobs_dir
        self._jobs_dir.mkdir(parents=True, exist_ok=True)
        self._lock = Lock()
        self._jobs: dict[str, JobState] = {}

    def create(self, original_filename: str) -> JobState:
        now = datetime.now(timezone.utc).isoformat()
        job = JobState(
            job_id=uuid4().hex,
            status="queued",
            stage="queued",
            progress=5,
            created_at=now,
            updated_at=now,
            original_filename=original_filename,
            message="Upload received. Waiting to start evaluation.",
            live_state=_initial_live_state(original_filename),
        )
        with self._lock:
            self._jobs[job.job_id] = job
            self._persist(job)
        return job

    def get(self, job_id: str) -> JobState | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job:
                return job
        path = self._jobs_dir / f"{job_id}.json"
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        data.setdefault(
            "live_state",
            _initial_live_state(data.get("original_filename", "presentation")),
        )
        job = JobState(**data)
        with self._lock:
            self._jobs[job_id] = job
        return job

    def update(
        self,
        job_id: str,
        *,
        status: str | None = None,
        stage: str | None = None,
        progress: int | None = None,
        message: str | None = None,
        live_state: dict[str, Any] | None = None,
        result: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> JobState:
        with self._lock:
            job = self._jobs[job_id]
            if status is not None:
                job.status = status
            if stage is not None:
                job.stage = stage
            if progress is not None:
                job.progress = progress
            if message is not None:
                job.message = message
            if live_state is not None:
                job.live_state = json.loads(json.dumps(live_state))
            if result is not None:
                job.result = result
            if error is not None:
                job.error = error
            job.updated_at = datetime.now(timezone.utc).isoformat()
            self._persist(job)
            return job

    def _persist(self, job: JobState) -> None:
        path = self._jobs_dir / f"{job.job_id}.json"
        path.write_text(json.dumps(asdict(job), indent=2), encoding="utf-8")


def _initial_live_state(original_filename: str) -> dict[str, Any]:
    return {
        "submission_name": Path(original_filename).stem or original_filename,
        "transcription": {
            "status": "pending",
            "headline": "Waiting for extraction to prepare screenshots and transcript context.",
            "rows": [],
            "row_count": 0,
            "has_audio": True,
        },
        "evaluation": {
            "status": "pending",
            "headline": "Waiting for transcript before rubric scoring starts.",
            "criteria": [],
            "active_key": None,
            "completed_count": 0,
            "total_count": 0,
        },
    }


def _format_timestamp(seconds: float | int | None) -> str:
    if seconds is None:
        return "--:--:--"
    total_seconds = max(0, int(round(float(seconds))))
    hours, remainder = divmod(total_seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def _artifact_url(settings: Settings, path: Path) -> str:
    relative_path = path.relative_to(settings.output_dir).as_posix()
    return f"/artifacts/{relative_path}"


def _text_excerpt(text: str, fallback: str) -> str:
    normalized = re.sub(r"\s+", " ", text).strip()
    return normalized or fallback


def _transcript_excerpt_for_timestamp(
    segments: list[dict[str, Any]],
    timestamp_seconds: float,
    window_seconds: int,
) -> str:
    if not segments:
        return "Transcript text will appear here once speech extraction finishes."

    lower_bound = max(0.0, timestamp_seconds - window_seconds)
    upper_bound = timestamp_seconds + window_seconds
    matching_segments = [
        _text_excerpt(segment.get("text", ""), "")
        for segment in segments
        if float(segment.get("end", 0.0)) >= lower_bound
        and float(segment.get("start", 0.0)) <= upper_bound
    ]
    merged = " ".join(part for part in matching_segments if part)
    if merged:
        return merged

    nearest = min(
        segments,
        key=lambda item: abs(float(item.get("start", 0.0)) - timestamp_seconds),
    )
    return _text_excerpt(
        str(nearest.get("text", "")),
        "No spoken excerpt was available for this frame.",
    )


def _build_transcription_rows(
    settings: Settings,
    metadata: dict[str, Any],
    transcript_payload: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    transcript_payload = transcript_payload or {}
    segments = transcript_payload.get("segments") or []
    has_audio = metadata.get("has_audio", True)
    window_seconds = max(6, settings.screenshot_interval_sec // 2)

    rows = []
    for screenshot in metadata.get("screenshots", []):
        timestamp_seconds = float(screenshot.get("timestamp_seconds", 0))
        screenshot_path = Path(str(screenshot.get("path", "")))
        if transcript_payload:
            if has_audio:
                transcript_excerpt = _transcript_excerpt_for_timestamp(
                    segments,
                    timestamp_seconds,
                    window_seconds,
                )
            else:
                transcript_excerpt = "No audio track was detected in the uploaded file."
        else:
            transcript_excerpt = "Transcription is in progress for this moment in the video."

        rows.append(
            {
                "timestamp": str(
                    screenshot.get("timestamp_hhmmss")
                    or _format_timestamp(timestamp_seconds)
                ),
                "timestamp_seconds": timestamp_seconds,
                "screenshot_url": (
                    _artifact_url(settings, screenshot_path)
                    if screenshot_path.exists()
                    else None
                ),
                "transcript_excerpt": transcript_excerpt,
            }
        )

    if rows:
        return rows

    # If the video yielded no screenshots, still surface transcript content in one row.
    transcript_text = _text_excerpt(
        str(transcript_payload.get("text", "")),
        "No screenshots or transcript rows were generated.",
    )
    return [
        {
            "timestamp": "--:--:--",
            "timestamp_seconds": 0,
            "screenshot_url": None,
            "transcript_excerpt": transcript_text,
        }
    ]


def _build_transcription_state(
    settings: Settings,
    metadata: dict[str, Any],
    transcript_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    has_audio = metadata.get("has_audio", True)
    rows = _build_transcription_rows(settings, metadata, transcript_payload)
    if transcript_payload:
        headline = (
            "Transcript rows are paired with representative screenshots for the reviewer."
            if has_audio
            else "No audio track was found, so the table is showing screenshots only."
        )
        status = "complete"
    else:
        headline = (
            "Screenshots are ready. Transcript text will populate beside each frame once Whisper finishes."
            if has_audio
            else "The uploaded file has no audio track. Screenshots are ready for visual review."
        )
        status = "processing"

    return {
        "status": status,
        "headline": headline,
        "rows": rows,
        "row_count": len(rows),
        "has_audio": has_audio,
    }


def _upsert_criterion_state(
    criteria: list[dict[str, Any]],
    criterion_state: dict[str, Any],
) -> list[dict[str, Any]]:
    updated = list(criteria)
    for index, item in enumerate(updated):
        if item.get("key") == criterion_state.get("key"):
            updated[index] = criterion_state
            return updated
    updated.append(criterion_state)
    return updated


def build_submission_record(settings: Settings, job_id: str, source_path: Path) -> dict[str, Any]:
    submission_slug = (
        f"{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}-"
        f"{_slugify(source_path.stem)}-{job_id[:8]}"
    )
    return {
        "submission_index": 1,
        "submission_name": source_path.stem,
        "submission_slug": submission_slug,
        "presenter_label": "",
        "notes": "",
        "video_path": str(source_path),
        "local_audio_path": str(settings.output_dir / "audio" / f"{submission_slug}.wav"),
        "screenshots_dir": str(settings.output_dir / "screenshots" / submission_slug),
        "transcript_path": str(settings.output_dir / "transcripts" / f"{submission_slug}.json"),
        "review_path": str(settings.output_dir / "reviews" / f"{submission_slug}.json"),
    }


def _write_no_audio_transcript(transcript_path: Path, submission_slug: str) -> dict[str, Any]:
    transcript_payload = {
        "status": "no_audio",
        "submission_slug": submission_slug,
        "language": None,
        "text": "",
        "segments": [],
    }
    transcript_path.parent.mkdir(parents=True, exist_ok=True)
    transcript_path.write_text(json.dumps(transcript_payload, indent=2), encoding="utf-8")
    return transcript_payload


def _run_whisper(settings: Settings, audio_path: Path, transcript_path: Path, cwd: Path) -> None:
    transcript_path.parent.mkdir(parents=True, exist_ok=True)
    _run_command(
        [
            "whisper",
            str(audio_path),
            "--model",
            settings.whisper_model,
            "--model_dir",
            str(settings.whisper_model_dir),
            "--output_dir",
            str(transcript_path.parent),
            "--output_format",
            "json",
            "--word_timestamps",
            "True",
            "--language",
            "en",
            "--verbose",
            "False",
        ],
        cwd,
    )


def _run_openai_transcription(settings: Settings, audio_path: Path, transcript_path: Path) -> None:
    if not settings.openai_api_key:
        raise RuntimeError("OPENAI_API_KEY is not configured for transcription.")

    transcript_path.parent.mkdir(parents=True, exist_ok=True)
    with audio_path.open("rb") as audio_handle:
        response = httpx.post(
            f"{settings.openai_api_base_url}/audio/transcriptions",
            headers={"Authorization": f"Bearer {settings.openai_api_key}"},
            data={
                "model": settings.openai_transcription_model,
                "response_format": "verbose_json",
                "timestamp_granularities[]": "segment",
            },
            files={"file": (audio_path.name, audio_handle, "audio/wav")},
            timeout=settings.request_timeout_seconds,
        )
    response.raise_for_status()
    transcript_path.write_text(
        json.dumps(response.json(), indent=2),
        encoding="utf-8",
    )


def _load_transcript_output(transcript_path: Path, audio_path: Path) -> dict[str, Any]:
    if transcript_path.exists():
        return json.loads(transcript_path.read_text(encoding="utf-8"))

    fallback_path = transcript_path.parent / f"{audio_path.stem}.json"
    if not fallback_path.exists():
        raise RuntimeError("Transcript JSON was not generated.")

    payload = json.loads(fallback_path.read_text(encoding="utf-8"))
    if fallback_path != transcript_path:
        transcript_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return payload


def run_evaluation(
    settings: Settings,
    job_id: str,
    source_path: Path,
    progress_callback: Callable[[str, int, str, dict[str, Any] | None], None] | None = None,
) -> dict[str, Any]:
    rubric = load_rubric(settings.rubric_path)
    live_state = _initial_live_state(source_path.name)

    def report(
        stage: str,
        progress: int,
        message: str,
        live_state_snapshot: dict[str, Any] | None = None,
    ) -> None:
        if progress_callback is not None:
            progress_callback(stage, progress, message, live_state_snapshot)

    record = build_submission_record(settings, job_id, source_path)
    submission_slug = record["submission_slug"]
    audio_path = Path(record["local_audio_path"])
    screenshots_dir = Path(record["screenshots_dir"])
    transcript_path = Path(record["transcript_path"])

    report("extracting", 20, "Extracting audio and screenshots from the uploaded video.")
    _run_command(
        [
            sys.executable,
            "scripts/extract_video_artifacts.py",
            str(source_path),
            "--audio-path",
            str(audio_path),
            "--screenshot-dir",
            str(screenshots_dir),
            "--metadata-path",
            str(screenshots_dir / "metadata.json"),
            "--interval-sec",
            str(settings.screenshot_interval_sec),
            "--offset-sec",
            str(settings.screenshot_offset_sec),
        ],
        settings.root_dir,
    )

    metadata_path = Path(record["screenshots_dir"]) / "metadata.json"
    review_path = Path(record["review_path"])
    if not metadata_path.exists():
        raise RuntimeError("Video metadata was not generated.")

    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    live_state["transcription"] = _build_transcription_state(settings, metadata)
    live_state["evaluation"] = {
        "status": "pending",
        "headline": "Transcript evidence is being prepared before rubric scoring starts.",
        "criteria": [
            {
                "key": criterion["key"],
                "label": criterion["label"],
                "description": criterion["description"],
                "question": (
                    f"How strong is the presentation on {criterion['label'].lower()}? "
                    f"{criterion['description']}"
                ),
                "status": "pending",
            }
            for criterion in rubric["criteria"]
        ],
        "active_key": None,
        "completed_count": 0,
        "total_count": len(rubric["criteria"]),
    }
    report(
        "extracting",
        35,
        "Screenshots are ready. Preparing transcription view.",
        live_state,
    )

    if metadata.get("has_audio", True):
        report("transcribing", 50, "Generating transcript with timestamps.", live_state)
        if settings.transcription_provider == "openai":
            _run_openai_transcription(settings, audio_path, transcript_path)
        elif settings.transcription_provider == "whisper_cli":
            _run_whisper(settings, audio_path, transcript_path, settings.root_dir)
        else:
            raise RuntimeError(
                f"Unsupported transcription provider '{settings.transcription_provider}'. "
                "Expected 'openai' or 'whisper_cli'."
            )
        transcript_payload = _load_transcript_output(transcript_path, audio_path)
    else:
        report(
            "transcribing",
            50,
            "No audio track found. Continuing without transcript text.",
            live_state,
        )
        transcript_payload = _write_no_audio_transcript(transcript_path, submission_slug)

    live_state["transcription"] = _build_transcription_state(
        settings,
        metadata,
        transcript_payload,
    )
    report(
        "transcribing",
        68,
        "Transcript table is ready with screenshot-aligned excerpts.",
        live_state,
    )

    def report_criterion(
        event: str,
        criterion_state: dict[str, Any],
        completed_count: int,
        total_count: int,
    ) -> None:
        if event == "starting":
            live_state["evaluation"]["status"] = "processing"
            live_state["evaluation"]["headline"] = (
                f"Scoring {criterion_state['label']} against the transcript and screenshots."
            )
            live_state["evaluation"]["active_key"] = criterion_state["key"]
            criteria = []
            for item in live_state["evaluation"]["criteria"]:
                updated_item = dict(item)
                if updated_item["key"] == criterion_state["key"]:
                    updated_item.update(criterion_state)
                elif updated_item.get("status") == "running":
                    updated_item["status"] = "pending"
                criteria.append(updated_item)
            live_state["evaluation"]["criteria"] = criteria
            progress = 72 + int(((completed_count) / max(total_count, 1)) * 18)
            report(
                "evaluating",
                progress,
                live_state["evaluation"]["headline"],
                live_state,
            )
            return

        completed_state = dict(criterion_state)
        completed_state["status"] = "completed"
        live_state["evaluation"]["criteria"] = _upsert_criterion_state(
            live_state["evaluation"]["criteria"],
            completed_state,
        )
        live_state["evaluation"]["completed_count"] = completed_count
        live_state["evaluation"]["total_count"] = total_count
        live_state["evaluation"]["active_key"] = None
        live_state["evaluation"]["headline"] = (
            f"Completed {criterion_state['label']} with a score of {criterion_state['score']} / 5."
        )
        progress = 72 + int((completed_count / max(total_count, 1)) * 18)
        report(
            "evaluating",
            progress,
            live_state["evaluation"]["headline"],
            live_state,
        )

    report(
        "evaluating",
        72,
        "Running the evaluator one rubric question at a time.",
        live_state,
    )
    review = score_submission(
        settings,
        submission_slug,
        record["submission_name"],
        transcript_payload,
        metadata,
        criterion_callback=report_criterion,
    )
    live_state["evaluation"]["status"] = "complete"
    live_state["evaluation"]["headline"] = "All rubric questions have been scored."
    live_state["evaluation"]["active_key"] = None
    report("finalizing", 95, "Saving the structured evaluation result.", live_state)
    review_path.parent.mkdir(parents=True, exist_ok=True)
    review_path.write_text(json.dumps(review, indent=2), encoding="utf-8")

    return {
        "submission": {
            "name": record["submission_name"],
            "slug": submission_slug,
            "video_path": record["video_path"],
        },
        "artifacts": {
            "audio_path": record["local_audio_path"],
            "screenshots_dir": record["screenshots_dir"],
            "transcript_path": record["transcript_path"],
            "review_path": record["review_path"],
        },
        "live_state": live_state,
        "review": review,
    }
