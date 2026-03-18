from __future__ import annotations

import base64
import json
import re
from pathlib import Path
from statistics import mean
from typing import Any, Callable

import httpx

from app.config import Settings


CRITERION_SCHEMA_EXAMPLE = {
    "score": 4,
    "reasoning": "Short evidence-based explanation suitable for the UI.",
    "evidence_timestamps": ["00:00:18", "00:01:42"],
    "risks_or_uncertainties": ["Optional short caveat"],
}

SUMMARY_SCHEMA_EXAMPLE = {
    "overall_presentation_score": 4,
    "summary_comment": "One paragraph rationale.",
    "evidence_timestamps": ["00:00:18", "00:01:42"],
    "risks_or_uncertainties": ["Optional short caveat"],
}


def load_rubric(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _truncate_transcript(text: str, limit: int) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def _select_screenshots(metadata: dict[str, Any], limit: int) -> list[dict[str, str]]:
    screenshots = metadata.get("screenshots", [])
    return screenshots[:limit]


def _image_to_data_url(path: Path) -> str:
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def _extract_json(payload: str) -> dict[str, Any]:
    try:
        return json.loads(payload)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", payload, flags=re.DOTALL)
        if not match:
            raise ValueError("Judge response did not contain JSON.")
        return json.loads(match.group(0))


def _build_context_text(
    settings: Settings,
    rubric: dict[str, Any],
    submission_name: str,
    transcript_payload: dict[str, Any],
    metadata: dict[str, Any],
) -> str:
    criteria_lines = []
    for criterion in rubric["criteria"]:
        criteria_lines.append(
            f"- {criterion['key']}: {criterion['label']} - {criterion['description']}"
        )

    screenshot_lines = []
    for screenshot in _select_screenshots(metadata, settings.screenshot_limit):
        screenshot_lines.append(
            f"- {screenshot['timestamp_hhmmss']}: {Path(screenshot['path']).name}"
        )

    transcript_text = _truncate_transcript(
        transcript_payload.get("text", ""),
        settings.transcript_char_limit,
    )

    return "\n".join(
        [
            f"Submission: {submission_name}",
            "Rubric:",
            *criteria_lines,
            "",
            f"Video duration seconds: {metadata.get('duration_seconds', 'unknown')}",
            f"Representative frames: {metadata.get('screenshot_count', 0)}",
            "Screenshot timestamps:",
            *(screenshot_lines or ["- none"]),
            "",
            "Transcript:",
            transcript_text or "[no transcript available]",
        ]
    )


def _build_visual_content(settings: Settings, metadata: dict[str, Any]) -> list[dict[str, Any]]:
    user_content: list[dict[str, Any]] = []
    if settings.judge_enable_vision:
        for screenshot in _select_screenshots(metadata, settings.screenshot_limit):
            screenshot_path = Path(screenshot["path"])
            if not screenshot_path.exists():
                continue
            user_content.append(
                {
                    "type": "text",
                    "text": f"Frame captured at {screenshot['timestamp_hhmmss']}.",
                }
            )
            user_content.append(
                {
                    "type": "image_url",
                    "image_url": {"url": _image_to_data_url(screenshot_path)},
                }
            )
    return user_content


def _criterion_question(criterion: dict[str, Any]) -> str:
    return (
        f"How strong is the presentation on {criterion['label'].lower()}? "
        f"{criterion['description']}"
    )


def _build_criterion_messages(
    settings: Settings,
    rubric: dict[str, Any],
    submission_name: str,
    transcript_payload: dict[str, Any],
    metadata: dict[str, Any],
    criterion: dict[str, Any],
) -> list[dict[str, Any]]:
    system_prompt = "\n".join(
        [
            "You are evaluating one rubric criterion for a recorded presentation.",
            "Return valid JSON only.",
            "Score the criterion from 0 to 5.",
            "Use only observable evidence from the transcript and images.",
            "Do not reveal private chain-of-thought. Provide a concise reasoning summary instead.",
            "Use this JSON shape:",
            json.dumps(CRITERION_SCHEMA_EXAMPLE, indent=2),
        ]
    )

    criterion_block = "\n".join(
        [
            f"Criterion key: {criterion['key']}",
            f"Criterion label: {criterion['label']}",
            f"Criterion question: {_criterion_question(criterion)}",
            "",
            _build_context_text(
                settings,
                rubric,
                submission_name,
                transcript_payload,
                metadata,
            ),
        ]
    )

    user_content: list[dict[str, Any]] = [{"type": "text", "text": criterion_block}]
    user_content.extend(_build_visual_content(settings, metadata))

    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_content},
    ]


def _build_summary_messages(
    rubric: dict[str, Any],
    submission_name: str,
    assessments: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    system_prompt = "\n".join(
        [
            "You are synthesizing the final review for a recorded presentation.",
            "Return valid JSON only.",
            "Base the overall score and summary only on the completed criterion assessments.",
            "Use this JSON shape:",
            json.dumps(SUMMARY_SCHEMA_EXAMPLE, indent=2),
        ]
    )

    assessment_lines = []
    for assessment in assessments:
        assessment_lines.extend(
            [
                f"- {assessment['label']} ({assessment['key']}): {assessment['score']} / 5",
                f"  Reasoning: {assessment['reasoning']}",
                f"  Evidence timestamps: {', '.join(assessment['evidence_timestamps']) or 'none'}",
                f"  Risks: {', '.join(assessment['risks_or_uncertainties']) or 'none'}",
            ]
        )

    text_block = "\n".join(
        [
            f"Submission: {submission_name}",
            "Completed criterion assessments:",
            *(assessment_lines or ["- none"]),
        ]
    )

    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": [{"type": "text", "text": text_block}]},
    ]


def _normalize_score(score: Any, rubric: dict[str, Any]) -> int:
    try:
        return max(
            rubric["score_range"]["min"],
            min(rubric["score_range"]["max"], int(score)),
        )
    except (TypeError, ValueError):
        return 0


def _normalize_string_list(values: Any) -> list[str]:
    if not isinstance(values, list):
        return []
    return [str(value).strip() for value in values if str(value).strip()]


def _normalize_assessment(
    raw_assessment: dict[str, Any],
    criterion: dict[str, Any],
    rubric: dict[str, Any],
) -> dict[str, Any]:
    return {
        "key": criterion["key"],
        "label": criterion["label"],
        "description": criterion["description"],
        "question": _criterion_question(criterion),
        "score": _normalize_score(raw_assessment.get("score"), rubric),
        "reasoning": str(raw_assessment.get("reasoning", "")).strip(),
        "evidence_timestamps": _normalize_string_list(
            raw_assessment.get("evidence_timestamps")
        ),
        "risks_or_uncertainties": _normalize_string_list(
            raw_assessment.get("risks_or_uncertainties")
        ),
        "status": "completed",
    }


def _fallback_summary(assessments: list[dict[str, Any]], rubric: dict[str, Any]) -> dict[str, Any]:
    scores = [assessment["score"] for assessment in assessments]
    overall_score = _normalize_score(round(mean(scores)) if scores else 0, rubric)
    strongest = max(assessments, key=lambda item: item["score"], default=None)
    weakest = min(assessments, key=lambda item: item["score"], default=None)
    summary_parts = []
    if strongest:
        summary_parts.append(
            f"Strongest area: {strongest['label']} ({strongest['score']} / 5). {strongest['reasoning']}"
        )
    if weakest and weakest is not strongest:
        summary_parts.append(
            f"Main gap: {weakest['label']} ({weakest['score']} / 5). {weakest['reasoning']}"
        )
    evidence = []
    risks = []
    for assessment in assessments:
        evidence.extend(assessment["evidence_timestamps"])
        risks.extend(assessment["risks_or_uncertainties"])
    return {
        "overall_presentation_score": overall_score,
        "summary_comment": " ".join(summary_parts).strip(),
        "evidence_timestamps": list(dict.fromkeys(evidence))[:6],
        "risks_or_uncertainties": list(dict.fromkeys(risks))[:6],
    }


def _mock_assessment(
    rubric: dict[str, Any],
    criterion: dict[str, Any],
    transcript_payload: dict[str, Any],
) -> dict[str, Any]:
    transcript_length = len(transcript_payload.get("text", "").split())
    base_score = 2 if transcript_length < 50 else 3 if transcript_length < 180 else 4
    return {
        "score": base_score,
        "reasoning": (
            "Mock scoring is enabled. Configure a live evaluator to replace this with "
            f"a model judgment for {criterion['label'].lower()}."
        ),
        "evidence_timestamps": [],
        "risks_or_uncertainties": ["Mock scoring mode is enabled."],
    }


def _provider_config(settings: Settings) -> tuple[str, str, str]:
    if settings.judge_provider == "openai":
        if not settings.openai_api_key:
            raise RuntimeError("OPENAI_API_KEY is not configured.")
        if not settings.openai_model:
            raise RuntimeError("OPENAI_MODEL is not configured.")
        return (
            settings.openai_api_base_url,
            settings.openai_api_key,
            settings.openai_model,
        )
    if settings.judge_provider == "wispr":
        if not settings.wispr_api_key:
            raise RuntimeError("WISPR_API_KEY is not configured.")
        if not settings.wispr_api_base_url:
            raise RuntimeError("WISPR_API_BASE_URL is not configured.")
        if not settings.wispr_model:
            raise RuntimeError("WISPR_MODEL is not configured.")
        return (
            settings.wispr_api_base_url,
            settings.wispr_api_key,
            settings.wispr_model,
        )
    raise RuntimeError(
        f"Unsupported judge provider '{settings.judge_provider}'. Expected 'openai' or 'wispr'."
    )


def _call_judge_api(settings: Settings, messages: list[dict[str, Any]]) -> dict[str, Any]:
    base_url, api_key, model = _provider_config(settings)
    response = httpx.post(
        f"{base_url}/chat/completions",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json={
            "model": model,
            "temperature": 0.2,
            "messages": messages,
        },
        timeout=settings.request_timeout_seconds,
    )
    response.raise_for_status()
    payload = response.json()
    choices = payload.get("choices") or []
    if not choices:
        raise RuntimeError("Wispr response did not include any choices.")
    message = choices[0].get("message", {})
    content = message.get("content", "")
    if isinstance(content, list):
        content = "".join(
            item.get("text", "") for item in content if isinstance(item, dict)
        )
    if not isinstance(content, str):
        raise RuntimeError("Wispr response content had an unexpected format.")
    return _extract_json(content)


def _build_review_from_assessments(
    rubric: dict[str, Any],
    submission_slug: str,
    submission_name: str,
    assessments: list[dict[str, Any]],
    summary: dict[str, Any],
) -> dict[str, Any]:
    return {
        "submission_slug": submission_slug,
        "submission_name": submission_name,
        "status": "scored",
        "criterion_assessments": assessments,
        "criterion_scores": {
            assessment["key"]: assessment["score"] for assessment in assessments
        },
        "criterion_comments": {
            assessment["key"]: assessment["reasoning"] for assessment in assessments
        },
        "overall_presentation_score": _normalize_score(
            summary.get("overall_presentation_score"),
            rubric,
        ),
        "summary_comment": str(summary.get("summary_comment", "")).strip(),
        "evidence_timestamps": _normalize_string_list(
            summary.get("evidence_timestamps")
        ),
        "risks_or_uncertainties": _normalize_string_list(
            summary.get("risks_or_uncertainties")
        ),
    }


def score_submission(
    settings: Settings,
    submission_slug: str,
    submission_name: str,
    transcript_payload: dict[str, Any],
    metadata: dict[str, Any],
    criterion_callback: Callable[[str, dict[str, Any], int, int], None] | None = None,
) -> dict[str, Any]:
    rubric = load_rubric(settings.rubric_path)
    assessments: list[dict[str, Any]] = []
    total_criteria = len(rubric["criteria"])

    for index, criterion in enumerate(rubric["criteria"], start=1):
        criterion_state = {
            "key": criterion["key"],
            "label": criterion["label"],
            "description": criterion["description"],
            "question": _criterion_question(criterion),
            "status": "running",
        }
        if criterion_callback is not None:
            criterion_callback("starting", criterion_state, index - 1, total_criteria)

        if settings.mock_scoring:
            raw_assessment = _mock_assessment(rubric, criterion, transcript_payload)
        else:
            raw_assessment = _call_judge_api(
                settings,
                _build_criterion_messages(
                    settings,
                    rubric,
                    submission_name,
                    transcript_payload,
                    metadata,
                    criterion,
                ),
            )

        assessment = _normalize_assessment(raw_assessment, criterion, rubric)
        assessments.append(assessment)

        if criterion_callback is not None:
            criterion_callback("completed", assessment, index, total_criteria)

    if settings.mock_scoring:
        summary = _fallback_summary(assessments, rubric)
        summary["summary_comment"] = (
            "Mock scoring generated placeholder criterion reasoning for local validation."
        )
    else:
        try:
            summary = _call_judge_api(
                settings,
                _build_summary_messages(rubric, submission_name, assessments),
            )
        except Exception:  # noqa: BLE001
            summary = _fallback_summary(assessments, rubric)

    return _build_review_from_assessments(
        rubric,
        submission_slug,
        submission_name,
        assessments,
        summary,
    )
