"""Baseline/candidate emulator-capture comparison with strict provenance checks."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .capture import (
    CaptureIntakeError,
    _artifact_path,
    _load_capture_manifest,
    _sha256_file,
)


class CaptureComparisonError(ValueError):
    """Raised when two capture packages are not safely comparable."""


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _manifest_artifacts(
    manifest: dict[str, Any], root: str | Path
) -> dict[str, list[dict[str, Any]]]:
    root_input = Path(root).expanduser()
    if root_input.is_symlink():
        raise CaptureComparisonError("artifact root must not be a symbolic link")
    try:
        resolved_root = root_input.resolve(strict=True)
    except OSError as exc:
        raise CaptureComparisonError(f"artifact root does not exist: {root_input}: {exc}") from exc
    if not resolved_root.is_dir():
        raise CaptureComparisonError(f"artifact root is not a directory: {resolved_root}")

    result: dict[str, list[dict[str, Any]]] = {}
    seen_paths: set[str] = set()
    for item in manifest["artifacts"]:
        kind = item["kind"]
        relative_path = item["path"]
        if relative_path in seen_paths:
            raise CaptureComparisonError(
                f"capture contains duplicate artifact path: {relative_path}"
            )
        seen_paths.add(relative_path)
        try:
            path = _artifact_path(resolved_root, relative_path)
            digest = _sha256_file(path, label=f"{kind} artifact")
        except CaptureIntakeError as exc:
            raise CaptureComparisonError(str(exc)) from exc
        declared = item.get("sha256")
        if declared is not None and declared != digest:
            raise CaptureComparisonError(f"{kind} artifact SHA-256 mismatch: {relative_path}")
        result.setdefault(kind, []).append({
            "path": path,
            "relative_path": relative_path,
            "sha256": digest,
            "size_bytes": path.stat().st_size,
        })

    screenshots = result.get("screenshot", [])
    if len(screenshots) != 1:
        raise CaptureComparisonError(
            "each capture must contain exactly one screenshot artifact"
        )
    for kind in ("vram_dump",):
        if len(result.get(kind, [])) > 1:
            raise CaptureComparisonError(
                f"each capture may contain at most one {kind} artifact"
            )
    return result


def _single_artifact(
    artifacts: dict[str, list[dict[str, Any]]], kind: str
) -> dict[str, Any] | None:
    items = artifacts.get(kind, [])
    return items[0] if items else None


def _changed_ranges(left: bytes, right: bytes, *, max_ranges: int = 64) -> tuple[int, list[dict[str, int]], bool]:
    if len(left) != len(right):
        raise CaptureComparisonError(
            f"VRAM sizes differ: baseline={len(left)}, candidate={len(right)}"
        )
    changed = 0
    ranges: list[dict[str, int]] = []
    start: int | None = None
    previous = -2
    truncated = False
    for offset, (a, b) in enumerate(zip(left, right)):
        if a != b:
            changed += 1
            if start is None:
                start = offset
            elif offset != previous + 1:
                if len(ranges) < max_ranges:
                    ranges.append({"start_offset": start, "end_offset_exclusive": previous + 1})
                else:
                    truncated = True
                start = offset
            previous = offset
        elif start is not None:
            if len(ranges) < max_ranges:
                ranges.append({"start_offset": start, "end_offset_exclusive": previous + 1})
            else:
                truncated = True
            start = None
            previous = -2
    if start is not None:
        if len(ranges) < max_ranges:
            ranges.append({"start_offset": start, "end_offset_exclusive": previous + 1})
        else:
            truncated = True
    return changed, ranges, truncated


def _compare_screenshot_pixels(
    baseline_path: Path,
    candidate_path: Path,
    *,
    diff_image_path: str | Path | None = None,
) -> dict[str, Any]:
    try:
        from PIL import Image, ImageChops, ImageStat
    except ImportError as exc:
        raise CaptureComparisonError(
            "pixel-level screenshot comparison requires Pillow; install requirements-dev.txt"
        ) from exc

    try:
        with Image.open(baseline_path) as image:
            baseline_image = image.convert("RGB")
        with Image.open(candidate_path) as image:
            candidate_image = image.convert("RGB")
    except OSError as exc:
        raise CaptureComparisonError(f"cannot decode screenshot PNG: {exc}") from exc

    if baseline_image.size != candidate_image.size:
        raise CaptureComparisonError(
            "screenshot dimensions differ: "
            f"baseline={baseline_image.size}, candidate={candidate_image.size}"
        )

    difference = ImageChops.difference(baseline_image, candidate_image)
    width, height = baseline_image.size
    changed_pixels = sum(
        1 for pixel in difference.getdata() if pixel != (0, 0, 0)
    )
    total_pixels = width * height
    mean_channels = ImageStat.Stat(difference).mean
    max_channel_difference = max(high for _low, high in difference.getextrema())

    result: dict[str, Any] = {
        "width": width,
        "height": height,
        "total_pixels": total_pixels,
        "differing_pixels": changed_pixels,
        "differing_pixel_ratio": changed_pixels / total_pixels,
        "mean_absolute_channel_difference": sum(mean_channels) / 3,
        "max_absolute_channel_difference": int(max_channel_difference),
        "pixel_equal": changed_pixels == 0,
    }

    if diff_image_path is not None:
        output = Path(diff_image_path).expanduser()
        if output.is_symlink():
            raise CaptureComparisonError("screenshot diff output must not be a symbolic link")
        output.parent.mkdir(parents=True, exist_ok=True)
        resolved_parent = output.parent.resolve(strict=True)
        resolved_output = resolved_parent / output.name
        if resolved_output in {baseline_path.resolve(), candidate_path.resolve()}:
            raise CaptureComparisonError("screenshot diff output cannot overwrite an input screenshot")
        difference.save(resolved_output, format="PNG")
        result["diff_image"] = {
            "file_name": resolved_output.name,
            "sha256": _sha256_file(resolved_output, label="screenshot diff"),
            "size_bytes": resolved_output.stat().st_size,
        }

    return result


def compare_capture_packages(
    *,
    baseline_manifest_path: str | Path,
    baseline_artifact_root: str | Path,
    candidate_manifest_path: str | Path,
    candidate_artifact_root: str | Path,
    diff_image_path: str | Path | None = None,
) -> dict[str, Any]:
    """Compare exact artifacts only after proving the capture conditions match."""
    try:
        baseline = _load_capture_manifest(baseline_manifest_path)
        candidate = _load_capture_manifest(candidate_manifest_path)
    except CaptureIntakeError as exc:
        raise CaptureComparisonError(str(exc)) from exc

    baseline_emulator = dict(baseline["emulator"])
    candidate_emulator = dict(candidate["emulator"])
    baseline_settings_sha = baseline_emulator.pop("settings_sha256", None)
    candidate_settings_sha = candidate_emulator.pop("settings_sha256", None)

    equality_checks = {
        "game_id": baseline["game_id"] == candidate["game_id"],
        "source_rom_sha256": baseline["source_rom_sha256"] == candidate["source_rom_sha256"],
        "scene_id": baseline["scene_id"] == candidate["scene_id"],
        "emulator_identity": _canonical(baseline_emulator) == _canonical(candidate_emulator),
        "input_route": _canonical(baseline["input_route"]) == _canonical(candidate["input_route"]),
    }
    failed = [key for key, passed in equality_checks.items() if not passed]
    if failed:
        raise CaptureComparisonError(
            "baseline and candidate captures are not comparable; mismatched fields: "
            + ", ".join(failed)
        )

    if baseline_settings_sha and candidate_settings_sha:
        if baseline_settings_sha != candidate_settings_sha:
            raise CaptureComparisonError(
                "baseline and candidate settings_fingerprint values differ"
            )
        settings_fingerprint = "matched"
    else:
        # Missing a fingerprint on either side prevents a complete settings comparison.
        settings_fingerprint = "not_recorded"

    baseline_files = _manifest_artifacts(baseline, baseline_artifact_root)
    candidate_files = _manifest_artifacts(candidate, candidate_artifact_root)

    baseline_screen = _single_artifact(baseline_files, "screenshot")
    candidate_screen = _single_artifact(candidate_files, "screenshot")
    assert baseline_screen is not None and candidate_screen is not None
    screenshot = {
        "status": "compared",
        "baseline_sha256": baseline_screen["sha256"],
        "candidate_sha256": candidate_screen["sha256"],
        "baseline_size_bytes": baseline_screen["size_bytes"],
        "candidate_size_bytes": candidate_screen["size_bytes"],
        "file_bytes_equal": baseline_screen["sha256"] == candidate_screen["sha256"],
        "comparison_scope": "pixel_and_file_sha256",
        "pixel_comparison": _compare_screenshot_pixels(
            baseline_screen["path"],
            candidate_screen["path"],
            diff_image_path=diff_image_path,
        ),
    }

    baseline_vram = _single_artifact(baseline_files, "vram_dump")
    candidate_vram = _single_artifact(candidate_files, "vram_dump")
    vram: dict[str, Any]
    if baseline_vram is None and candidate_vram is None:
        vram = {
            "status": "unavailable",
            "reason": "Neither capture contains a VRAM artifact.",
        }
    elif baseline_vram is None or candidate_vram is None:
        vram = {
            "status": "not_comparable",
            "reason": "Only one capture contains a VRAM artifact.",
            "baseline_available": baseline_vram is not None,
            "candidate_available": candidate_vram is not None,
        }
    else:
        baseline_bytes = baseline_vram["path"].read_bytes()
        candidate_bytes = candidate_vram["path"].read_bytes()
        if len(baseline_bytes) != 65536 or len(candidate_bytes) != 65536:
            raise CaptureComparisonError(
                "SNES VRAM artifacts must each contain exactly 65536 bytes"
            )
        changed, ranges, truncated = _changed_ranges(baseline_bytes, candidate_bytes)
        vram = {
            "status": "compared",
            "size_bytes": len(baseline_bytes),
            "baseline_sha256": baseline_vram["sha256"],
            "candidate_sha256": candidate_vram["sha256"],
            "differing_bytes": changed,
            "differing_ranges": ranges,
            "ranges_truncated": truncated,
        }

    settings_note = (
        "The settings fingerprint is the SHA-256 of the operator-selected settings file. "
        "It proves the selected file bytes match, but does not independently prove those exact "
        "settings were loaded as effective emulator settings."
        if settings_fingerprint == "matched"
        else "A settings-file fingerprint is missing on at least one capture; emulator settings comparability is unverified."
    )
    complete = (
        vram.get("status") == "compared"
        and settings_fingerprint == "matched"
    )
    report = {
        "schema_version": 1,
        "status": "done" if complete else "partial",
        "game_id": baseline["game_id"],
        "scene_id": baseline["scene_id"],
        "baseline": {
            "capture_id": baseline["capture_id"],
            "tested_rom_sha256": baseline["tested_rom_sha256"],
        },
        "candidate": {
            "capture_id": candidate["capture_id"],
            "tested_rom_sha256": candidate["tested_rom_sha256"],
        },
        "compatibility": {
            **equality_checks,
            "tested_roms_differ": baseline["tested_rom_sha256"] != candidate["tested_rom_sha256"],
            "settings_fingerprint": settings_fingerprint,
        },
        "screenshot": screenshot,
        "vram": vram,
        "notes": [
            settings_note,
            "Screenshot metrics are pixel-level technical differences, not human legibility or visual-correctness judgments.",
            "VRAM byte differences identify changed PPU memory bytes, not their semantic meaning or visual correctness.",
            "Human inspection is still required before either capture can be accepted as a game QA result.",
        ],
    }
    return report
