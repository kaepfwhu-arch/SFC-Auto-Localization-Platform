"""Human-reviewed acceptance records for emulator comparison reports."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class AcceptanceError(ValueError):
    """Raised when an emulator acceptance report cannot be safely prepared/reviewed."""


def _read_json(path: str | Path, *, label: str) -> tuple[dict[str, Any], bytes]:
    source = Path(path).expanduser()
    try:
        raw = source.read_bytes()
    except OSError as exc:
        raise AcceptanceError(f"cannot read {label} {source}: {exc}") from exc
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AcceptanceError(f"invalid {label} JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise AcceptanceError(f"{label} must be a JSON object")
    return value, raw


def _write_json(path: str | Path, value: dict[str, Any]) -> None:
    output = Path(path).expanduser()
    if output.is_symlink():
        raise AcceptanceError(f"refusing to overwrite a symbolic link: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    output.write_text(payload, encoding="utf-8")


def prepare_acceptance_report(
    *,
    comparison_report_path: str | Path,
    acceptance_id: str,
    output_path: str | Path,
) -> dict[str, Any]:
    """Create a pending or blocked acceptance record bound to exact comparison bytes."""
    comparison, raw = _read_json(comparison_report_path, label="comparison report")
    required = {
        "schema_version", "status", "game_id", "scene_id",
        "baseline", "candidate", "compatibility", "screenshot", "vram",
    }
    missing = sorted(required - set(comparison))
    if missing:
        raise AcceptanceError(
            "comparison report is missing required fields: " + ", ".join(missing)
        )
    if comparison.get("schema_version") != 1:
        raise AcceptanceError("unsupported comparison report schema_version")
    if comparison["status"] not in {"done", "partial"}:
        raise AcceptanceError("comparison report status must be done or partial")

    result = {
        "schema_version": 1,
        "acceptance_id": acceptance_id,
        "game_id": comparison["game_id"],
        "scene_id": comparison["scene_id"],
        "comparison_sha256": hashlib.sha256(raw).hexdigest(),
        "comparison_status": comparison["status"],
        "baseline": comparison["baseline"],
        "candidate": comparison["candidate"],
        "status": "pending_review" if comparison["status"] == "done" else "blocked",
        "human_review": {
            "reviewer": None,
            "reviewed_at": None,
            "screenshot": "pending",
            "vram": "pending",
            "text_legibility": "pending",
            "notes": [],
        },
        "notes": [
            "This report records a human decision; technical comparison metrics do not themselves establish game acceptance.",
            "The reviewer must inspect the private baseline/candidate screenshots and VRAM evidence, and assess Traditional Chinese text legibility.",
        ],
    }
    if comparison["status"] != "done":
        result["notes"].append(
            "Acceptance is blocked because the technical comparison report is partial."
        )
    _write_json(output_path, result)
    return result


def review_acceptance_report(
    *,
    acceptance_report_path: str | Path,
    comparison_report_path: str | Path,
    reviewer: str,
    decision: str,
    screenshot_review: str,
    vram_review: str,
    text_legibility_review: str,
    notes: list[str] | None = None,
    reviewed_at: str | None = None,
) -> dict[str, Any]:
    """Record a human review, enforcing every required pass for acceptance."""
    acceptance, _ = _read_json(acceptance_report_path, label="acceptance report")
    comparison, comparison_bytes = _read_json(comparison_report_path, label="comparison report")

    actual_comparison_sha = hashlib.sha256(comparison_bytes).hexdigest()
    if acceptance.get("comparison_sha256") != actual_comparison_sha:
        raise AcceptanceError(
            "comparison report SHA-256 changed after acceptance report preparation"
        )
    if acceptance.get("status") != "pending_review":
        raise AcceptanceError(
            f"acceptance report status is {acceptance.get('status')!r}; only pending_review can be reviewed"
        )
    if comparison.get("status") != "done" or acceptance.get("comparison_status") != "done":
        raise AcceptanceError("a partial technical comparison cannot be accepted or reviewed as complete")
    if not isinstance(reviewer, str) or not reviewer.strip():
        raise AcceptanceError("reviewer must be a non-empty string")
    if decision not in {"accepted", "rejected"}:
        raise AcceptanceError("decision must be accepted or rejected")

    values = {
        "screenshot": screenshot_review,
        "vram": vram_review,
        "text_legibility": text_legibility_review,
    }
    for name, value in values.items():
        if value not in {"passed", "failed"}:
            raise AcceptanceError(
                f"{name}_review must be passed or failed for a final decision"
            )

    if decision == "accepted" and any(value != "passed" for value in values.values()):
        raise AcceptanceError(
            "acceptance requires screenshot, VRAM and text-legibility reviews all to pass"
        )
    if decision == "rejected" and all(value == "passed" for value in values.values()):
        raise AcceptanceError(
            "a rejected decision requires at least one failed human-review item"
        )

    timestamp = reviewed_at or datetime.now(timezone.utc).isoformat(timespec="seconds")
    review_notes = notes or []
    if any(not isinstance(item, str) for item in review_notes):
        raise AcceptanceError("review notes must be strings")

    acceptance["status"] = decision
    acceptance["human_review"] = {
        "reviewer": reviewer.strip(),
        "reviewed_at": timestamp,
        **values,
        "notes": list(review_notes),
    }
    _write_json(acceptance_report_path, acceptance)
    return acceptance
