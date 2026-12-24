"""Create a private BPS release manifest only after human acceptance and patch verification."""
from __future__ import annotations

import hashlib
import json
import re
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class ReleaseManifestError(ValueError):
    """Raised when release gates or artifact identities do not match."""


def _read_json(path: str | Path, *, label: str) -> tuple[dict[str, Any], bytes]:
    source = Path(path).expanduser()
    try:
        raw = source.read_bytes()
    except OSError as exc:
        raise ReleaseManifestError(f"cannot read {label} {source}: {exc}") from exc
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ReleaseManifestError(f"invalid {label} JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise ReleaseManifestError(f"{label} must be a JSON object")
    return value, raw


def _file_record(path: str | Path, *, label: str, include_crc32: bool = False) -> dict[str, Any]:
    source = Path(path).expanduser()
    if source.is_symlink():
        raise ReleaseManifestError(f"{label} must not be a symbolic link")
    try:
        resolved = source.resolve(strict=True)
    except OSError as exc:
        raise ReleaseManifestError(f"{label} does not exist: {source}: {exc}") from exc
    if not resolved.is_file():
        raise ReleaseManifestError(f"{label} is not a regular file: {resolved}")

    digest = hashlib.sha256()
    crc = 0
    size = 0
    try:
        with resolved.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
                crc = zlib.crc32(chunk, crc)
                size += len(chunk)
    except OSError as exc:
        raise ReleaseManifestError(f"cannot read {label} {resolved}: {exc}") from exc
    if size <= 0:
        raise ReleaseManifestError(f"{label} is empty: {resolved}")
    result = {
        "file_name": resolved.name,
        "size_bytes": size,
        "sha256": digest.hexdigest(),
    }
    if include_crc32:
        result["crc32"] = f"{crc & 0xFFFFFFFF:08X}"
    return result


def _verify_acceptance(
    acceptance: dict[str, Any],
    *,
    comparison_sha256: str,
    game_id: str,
) -> None:
    if acceptance.get("status") != "accepted":
        raise ReleaseManifestError("release requires a human-reviewed acceptance report with status accepted")
    if acceptance.get("game_id") != game_id:
        raise ReleaseManifestError("acceptance report game_id does not match registered project")
    if acceptance.get("comparison_sha256") != comparison_sha256:
        raise ReleaseManifestError("acceptance report is not bound to this exact comparison report")
    review = acceptance.get("human_review", {})
    if (
        not isinstance(review, dict)
        or not isinstance(review.get("reviewer"), str)
        or not review["reviewer"].strip()
        or not review.get("reviewed_at")
    ):
        raise ReleaseManifestError("acceptance report is missing reviewer identity or review timestamp")
    for field in ("screenshot", "vram", "text_legibility"):
        if review.get(field) != "passed":
            raise ReleaseManifestError(
                f"release requires human {field} review to be passed"
            )


def _verify_engine_result(
    verification: dict[str, Any],
    *,
    engine: dict[str, Any],
    base_sha256: str,
    patch_sha256: str,
    target_sha256: str,
) -> None:
    if verification.get("status") != "done" or verification.get("verified") is not True:
        raise ReleaseManifestError("pinned sfcloc BPS verification did not pass")
    identity = verification.get("engine", {})
    if (
        identity.get("name") != "sfcloc"
        or identity.get("repository") != engine.get("repository")
        or identity.get("commit") != engine.get("commit")
    ):
        raise ReleaseManifestError("BPS verification was not performed by the project's pinned sfcloc engine")
    expected_hashes = {
        "base_rom_sha256": base_sha256,
        "patch_sha256": patch_sha256,
        "actual_target_sha256": target_sha256,
        "expected_target_sha256": target_sha256,
    }
    for field, expected in expected_hashes.items():
        if verification.get(field) != expected:
            raise ReleaseManifestError(
                f"pinned engine verification {field} does not match the local release artifact"
            )


def build_release_manifest(
    *,
    project_manifest: dict[str, Any],
    acceptance_report_path: str | Path,
    comparison_report_path: str | Path,
    base_rom_path: str | Path,
    target_rom_path: str | Path,
    patch_path: str | Path,
    patch_verification: dict[str, Any],
    release_id: str,
    output_path: str | Path,
) -> dict[str, Any]:
    """Build release metadata after acceptance and exact base/patch/target checks."""
    if not isinstance(release_id, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9._-]{1,95}", release_id
    ):
        raise ReleaseManifestError("release_id must be 2–96 safe identifier characters")

    game_id = project_manifest.get("game_id")
    rom_meta = project_manifest.get("rom", {})
    engine = project_manifest.get("engine", {})
    if not game_id or not isinstance(rom_meta, dict) or not isinstance(engine, dict):
        raise ReleaseManifestError("registered project manifest is missing game_id, rom or engine metadata")

    acceptance, _acceptance_bytes = _read_json(
        acceptance_report_path, label="acceptance report"
    )
    comparison, comparison_bytes = _read_json(
        comparison_report_path, label="comparison report"
    )
    comparison_sha = hashlib.sha256(comparison_bytes).hexdigest()
    _verify_acceptance(
        acceptance,
        comparison_sha256=comparison_sha,
        game_id=game_id,
    )

    if comparison.get("schema_version") != 1 or comparison.get("status") != "done":
        raise ReleaseManifestError("release requires a complete schema-v1 comparison report")
    if comparison.get("game_id") != game_id:
        raise ReleaseManifestError("comparison report game_id does not match registered project")
    if comparison.get("compatibility", {}).get("settings_fingerprint") != "matched":
        raise ReleaseManifestError("release requires matching emulator settings fingerprints")

    base = _file_record(base_rom_path, label="base ROM", include_crc32=True)
    target = _file_record(target_rom_path, label="target ROM")
    patch = _file_record(patch_path, label="BPS patch")

    registered_sha = str(rom_meta.get("sha256", "")).lower()
    baseline_sha = comparison.get("baseline", {}).get("tested_rom_sha256")
    candidate_sha = comparison.get("candidate", {}).get("tested_rom_sha256")
    if base["sha256"] != registered_sha:
        raise ReleaseManifestError("base ROM SHA-256 does not match the registered original ROM")
    if base["file_name"] != rom_meta.get("file_name"):
        raise ReleaseManifestError("base ROM filename does not match the registered project manifest")
    if base["size_bytes"] != rom_meta.get("size_bytes"):
        raise ReleaseManifestError("base ROM size does not match the registered project manifest")
    if base.get("crc32", "").lower() != str(rom_meta.get("crc32", "")).lower():
        raise ReleaseManifestError("base ROM CRC32 does not match the registered project manifest")
    if baseline_sha != base["sha256"]:
        raise ReleaseManifestError("comparison baseline ROM does not match the BPS base ROM")
    if candidate_sha != target["sha256"]:
        raise ReleaseManifestError("candidate ROM does not match the comparison candidate SHA-256")

    _verify_engine_result(
        patch_verification,
        engine=engine,
        base_sha256=base["sha256"],
        patch_sha256=patch["sha256"],
        target_sha256=target["sha256"],
    )

    engine_result = patch_verification["engine"]
    result = {
        "schema_version": 1,
        "release_id": release_id,
        "status": "ready",
        "game_id": game_id,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "base_rom": base,
        "target_rom": target,
        "bps_patch": patch,
        "acceptance": {
            "acceptance_id": acceptance["acceptance_id"],
            "status": "accepted",
            "sha256": hashlib.sha256(
                Path(acceptance_report_path).expanduser().read_bytes()
            ).hexdigest(),
            "reviewer": acceptance["human_review"]["reviewer"],
            "reviewed_at": acceptance["human_review"]["reviewed_at"],
        },
        "comparison": {
            "sha256": comparison_sha,
            "scene_id": comparison["scene_id"],
            "status": "done",
        },
        "patch_verification": {
            "verified": True,
            "engine_name": "sfcloc",
            "engine_version": str(engine_result.get("version", "unknown")),
            "engine_repository": engine_result["repository"],
            "engine_commit": engine_result["commit"],
            "base_rom_sha256": base["sha256"],
            "patch_sha256": patch["sha256"],
            "target_rom_sha256": target["sha256"],
        },
        "notes": [
            "The base ROM, target ROM and BPS patch are referenced by filename and SHA-256 only; no binary bytes are copied into this manifest.",
            "BPS application and target-hash verification were performed by the exact project-pinned sfcloc engine.",
            "The human acceptance record is bound to the exact comparison-report SHA-256.",
        ],
    }

    output = Path(output_path).expanduser()
    if output.is_symlink():
        raise ReleaseManifestError("release manifest output must not be a symbolic link")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return result
