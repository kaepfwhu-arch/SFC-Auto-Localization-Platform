"""Private emulator-capture manifest validation and artifact hash intake.

This module never launches an emulator and never copies artifact or ROM bytes.
It verifies local files, then stores only hashes and capture metadata privately.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path, PurePosixPath
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from .evidence import EvidenceStore, EvidenceStoreError


ROOT = Path(__file__).resolve().parents[1]
CAPTURE_SCHEMA_PATH = ROOT / "schemas" / "emulator-capture.schema.json"


class CaptureIntakeError(ValueError):
    """Raised when a capture manifest or its private artifacts are unsafe."""


def _load_capture_manifest(path: str | Path) -> dict[str, Any]:
    source = Path(path).expanduser()
    try:
        value = json.loads(source.read_text(encoding="utf-8"))
    except OSError as exc:
        raise CaptureIntakeError(f"cannot read capture manifest {source}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise CaptureIntakeError(f"invalid capture manifest JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise CaptureIntakeError("capture manifest must be a JSON object")
    try:
        schema = json.loads(CAPTURE_SCHEMA_PATH.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
    except (OSError, json.JSONDecodeError) as exc:
        raise CaptureIntakeError(f"cannot load capture manifest schema: {exc}") from exc
    errors = sorted(
        Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(value),
        key=lambda error: (
            list(map(str, error.absolute_path)),
            error.message,
        ),
    )
    if errors:
        first = errors[0]
        location = "/".join(str(part) for part in first.absolute_path) or "<root>"
        raise CaptureIntakeError(
            f"emulator-capture.schema.json validation failed at {location}: {first.message}"
        )
    return value


def _sha256_file(path: Path, *, label: str) -> str:
    if path.is_symlink():
        raise CaptureIntakeError(f"{label} must not be a symbolic link: {path}")
    try:
        if not path.is_file():
            raise CaptureIntakeError(f"{label} is not a regular file: {path}")
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError as exc:
        raise CaptureIntakeError(f"cannot hash {label} {path}: {exc}") from exc


def _artifact_path(root: Path, relative_path: str) -> Path:
    if not isinstance(relative_path, str) or not relative_path:
        raise CaptureIntakeError("artifact path must be a non-empty relative path")
    if "\\\\" in relative_path:
        raise CaptureIntakeError(f"artifact path must use relative POSIX separators: {relative_path!r}")
    relative = PurePosixPath(relative_path)
    if relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts):
        raise CaptureIntakeError(f"artifact path escapes the configured artifact root: {relative_path!r}")
    if relative_path.startswith(("/", "\\\\")) or (len(relative_path) >= 2 and relative_path[1] == ":"):
        raise CaptureIntakeError(f"artifact path must be relative: {relative_path!r}")

    candidate = root.joinpath(*relative.parts)
    cursor = root
    for part in relative.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise CaptureIntakeError(f"artifact path must not traverse symbolic links: {relative_path!r}")
    try:
        resolved = candidate.resolve(strict=True)
    except OSError as exc:
        raise CaptureIntakeError(f"artifact file does not exist: {relative_path!r}: {exc}") from exc
    if not resolved.is_relative_to(root):
        raise CaptureIntakeError(f"artifact path escapes the configured artifact root: {relative_path!r}")
    if not resolved.is_file():
        raise CaptureIntakeError(f"artifact is not a regular file: {relative_path!r}")
    return resolved


def ingest_capture(
    *,
    private_root: str | Path,
    game_id: str,
    manifest_path: str | Path,
    artifact_root: str | Path,
    tested_rom_path: str | Path,
) -> dict[str, Any]:
    """Verify a local capture package and add it as unreviewed private evidence."""
    manifest = _load_capture_manifest(manifest_path)
    store = EvidenceStore(private_root, game_id)
    project = store.project

    if manifest["game_id"] != game_id:
        raise CaptureIntakeError("capture game_id does not match the requested project")
    registered_hash = project["rom"]["sha256"].lower()
    if manifest["source_rom_sha256"] != registered_hash:
        raise CaptureIntakeError("capture source_rom_sha256 differs from the registered source ROM")

    test_path_input = Path(tested_rom_path).expanduser()
    if test_path_input.is_symlink():
        raise CaptureIntakeError("tested ROM must not be a symbolic link")
    try:
        test_path = test_path_input.resolve(strict=True)
    except OSError as exc:
        raise CaptureIntakeError(f"tested ROM does not exist: {test_path_input}: {exc}") from exc
    actual_tested_hash = _sha256_file(test_path, label="tested ROM")
    if actual_tested_hash != manifest["tested_rom_sha256"]:
        raise CaptureIntakeError("tested ROM SHA-256 does not match capture manifest")

    route = manifest["input_route"]
    previous_end = -1
    for index, event in enumerate(route["events"]):
        frame = event["frame"]
        if frame < previous_end:
            raise CaptureIntakeError(
                f"input route events overlap or are out of order at event {index}"
            )
        previous_end = frame + event["duration_frames"]

    root_input = Path(artifact_root).expanduser()
    if root_input.is_symlink():
        raise CaptureIntakeError("artifact root must not be a symbolic link")
    try:
        root = root_input.resolve(strict=True)
    except OSError as exc:
        raise CaptureIntakeError(f"artifact root does not exist: {root_input}: {exc}") from exc
    if not root.is_dir():
        raise CaptureIntakeError(f"artifact root is not a directory: {root}")

    artifact_records = []
    artifact_hashes: dict[str, str] = {}
    for artifact in manifest["artifacts"]:
        relative = artifact["path"]
        if relative in artifact_hashes:
            raise CaptureIntakeError(f"duplicate artifact path: {relative}")
        local_path = _artifact_path(root, relative)
        actual_hash = _sha256_file(local_path, label=f"artifact {relative}")
        declared_hash = artifact.get("sha256")
        if declared_hash is not None and declared_hash != actual_hash:
            raise CaptureIntakeError(f"artifact SHA-256 mismatch: {relative}")
        artifact_hashes[relative] = actual_hash
        artifact_records.append({
            "kind": artifact["kind"],
            "path": relative,
            "sha256": actual_hash,
            **({"description": artifact["description"]} if "description" in artifact else {}),
        })

    if not any(item["kind"] == "screenshot" for item in artifact_records):
        raise CaptureIntakeError("capture must include at least one screenshot artifact")

    capture = {
        "schema_version": 1,
        "tested_rom_sha256": actual_tested_hash,
        "captured_at": manifest["captured_at"],
        "scene_id": manifest["scene_id"],
        "emulator": copy.deepcopy(manifest["emulator"]),
        "input_route": copy.deepcopy(route),
        "artifacts": artifact_records,
        **({"scene_description": manifest["scene_description"]} if "scene_description" in manifest else {}),
        **({"notes": list(manifest["notes"])} if "notes" in manifest else {}),
    }
    record = {
        "schema_version": 1,
        "evidence_id": manifest["capture_id"],
        "game_id": game_id,
        "source_rom_sha256": registered_hash,
        "status": "candidate",
        "claim": (
            f"Emulator capture for scene {manifest['scene_id']} using "
            f"{manifest['emulator']['name']} {manifest['emulator']['version']}."
        ),
        "method": "Local capture-manifest intake; tested ROM and every artifact SHA-256 were verified in place.",
        "tool": {
            "name": manifest["emulator"]["name"],
            "version": manifest["emulator"]["version"],
        },
        "scene": manifest["scene_id"],
        "command": "sfc_platform ingest-capture",
        "created_at": manifest["captured_at"],
        "artifact_hashes": artifact_hashes,
        "capture": capture,
    }
    try:
        return store.add(record)
    except EvidenceStoreError as exc:
        raise CaptureIntakeError(str(exc)) from exc
