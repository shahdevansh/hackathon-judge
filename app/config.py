from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


ROOT_DIR = Path(__file__).resolve().parents[1]
load_dotenv(ROOT_DIR / ".env")
VERCEL_RUNTIME_ROOT = Path("/tmp/presentation-evaluator")


def _bool_env(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _path_env(name: str, default: str) -> Path:
    raw_value = os.getenv(name, default).strip()
    path = Path(raw_value)
    if path.is_absolute():
        return path
    return ROOT_DIR / path


def _runtime_path_env(name: str, default_local: str, default_vercel: str) -> Path:
    raw_value = os.getenv(name)
    if raw_value:
        return _path_env(name, raw_value)
    if os.getenv("VERCEL"):
        return VERCEL_RUNTIME_ROOT / default_vercel
    return ROOT_DIR / default_local


@dataclass(frozen=True)
class Settings:
    root_dir: Path
    uploads_dir: Path
    output_dir: Path
    temp_dir: Path
    jobs_dir: Path
    rubric_path: Path
    max_upload_mb: int
    max_upload_bytes: int
    transcription_provider: str
    openai_transcription_model: str
    whisper_model: str
    whisper_model_dir: Path
    screenshot_interval_sec: int
    screenshot_offset_sec: int
    judge_provider: str
    judge_enable_vision: bool
    openai_api_base_url: str
    openai_model: str
    openai_api_key: str
    wispr_api_base_url: str
    wispr_model: str
    wispr_api_key: str
    mock_scoring: bool
    transcript_char_limit: int
    screenshot_limit: int
    request_timeout_seconds: int


def load_settings() -> Settings:
    max_upload_mb = int(os.getenv("MAX_UPLOAD_MB", "200"))
    temp_dir = _runtime_path_env("TMP_DIR", "tmp", "tmp")
    return Settings(
        root_dir=ROOT_DIR,
        uploads_dir=_runtime_path_env("UPLOADS_DIR", "uploads", "uploads"),
        output_dir=_runtime_path_env("OUTPUT_DIR", "output", "output"),
        temp_dir=temp_dir,
        jobs_dir=temp_dir / "jobs",
        rubric_path=_path_env("RUBRIC_PATH", "config/rubric.example.json"),
        max_upload_mb=max_upload_mb,
        max_upload_bytes=max_upload_mb * 1024 * 1024,
        transcription_provider=os.getenv("TRANSCRIPTION_PROVIDER", "openai").strip() or "openai",
        openai_transcription_model=os.getenv("OPENAI_TRANSCRIPTION_MODEL", "whisper-1").strip()
        or "whisper-1",
        whisper_model=os.getenv("WHISPER_MODEL", "base").strip() or "base",
        whisper_model_dir=_path_env("WHISPER_MODEL_DIR", "output/models/whisper"),
        screenshot_interval_sec=int(os.getenv("SCREENSHOT_INTERVAL_SEC", "20")),
        screenshot_offset_sec=int(os.getenv("SCREENSHOT_OFFSET_SEC", "10")),
        judge_provider=os.getenv("JUDGE_PROVIDER", "openai").strip() or "openai",
        judge_enable_vision=_bool_env("JUDGE_ENABLE_VISION", False),
        openai_api_base_url=os.getenv("OPENAI_API_BASE_URL", "https://api.openai.com/v1").strip().rstrip("/"),
        openai_model=os.getenv("OPENAI_MODEL", "").strip(),
        openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
        wispr_api_base_url=os.getenv("WISPR_API_BASE_URL", "").strip().rstrip("/"),
        wispr_model=os.getenv("WISPR_MODEL", "wispr-presentation-judge").strip()
        or "wispr-presentation-judge",
        wispr_api_key=os.getenv("WISPR_API_KEY", "").strip(),
        mock_scoring=_bool_env("MOCK_SCORING", False),
        transcript_char_limit=int(os.getenv("TRANSCRIPT_CHAR_LIMIT", "12000")),
        screenshot_limit=int(os.getenv("MAX_SCREENSHOTS_FOR_JUDGE", "4")),
        request_timeout_seconds=int(os.getenv("REQUEST_TIMEOUT_SECONDS", "180")),
    )
