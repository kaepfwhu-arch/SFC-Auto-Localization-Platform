"""Private evidence record storage tied to one registered source ROM."""
from __future__ import annotations

import copy
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from .state import ProjectStore, ProjectStoreError


ROOT = Path(__file__).resolve().parents[1]
EVIDENCE_SCHEMA_PATH = ROOT / "schemas" / "evidence-record.schema.json"


class EvidenceStoreError(ValueError):
    """Raised when evidence provenance or review rules are violated."""


def _timestamp(value: str | None = None) -> str:
    result = value or datetime.now(timezone.utc).isoformat(timespec="seconds")
    if not isinstance(result, str):
        raise EvidenceStoreError("timestamp must be an ISO-8601 string")
    try:
        parsed = datetime.fromisoformat(result.replace("Z", "+00:00"))
    except ValueError as exc:
        raise EvidenceStoreError(f"invalid ISO-8601 timestamp: {result}") from exc
    if parsed.tzinfo is None:
        raise EvidenceStoreError("timestamp must include a timezone")
    return result


def _validate(record: dict[str, Any]) -> None:
    try:
        schema = json.loads(EVIDENCE_SCHEMA_PATH.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
    except (OSError, json.JSONDecodeError) as exc:
        raise EvidenceStoreError(f"cannot load evidence schema: {exc}") from exc
    errors = sorted(
        Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(record),
        key=lambda error: (
            list(map(str, error.absolute_path)),
            error.message,
        ),
    )
    if errors:
        first = errors[0]
        location = "/".join(str(part) for part in first.absolute_path) or "<root>"
        raise EvidenceStoreError(f"evidence record invalid at {location}: {first.message}")


class EvidenceStore:
    """Store evidence metadata under a registered project's private directory.

    It stores JSON metadata and short raw-byte excerpts only. ROM files, screenshots,
    emulator dumps and binary artifacts remain outside this public repository.
    """

    def __init__(self, private_root: str | Path, game_id: str):
        self.projects = ProjectStore(private_root)
        self.game_id = game_id
        self.project = self.projects.get_project(game_id)
        self.evidence_dir = (self.projects.root / game_id / "evidence").resolve()
        expected_parent = (self.projects.root / game_id).resolve()
        if self.evidence_dir.parent != expected_parent:
            raise EvidenceStoreError("evidence directory escapes the private project directory")

    def _path(self, evidence_id: str) -> Path:
        if not isinstance(evidence_id, str) or not evidence_id:
            raise EvidenceStoreError("evidence_id must be a non-empty string")
        candidate = (self.evidence_dir / f"{evidence_id}.json").resolve()
        if candidate.parent != self.evidence_dir:
            raise EvidenceStoreError("evidence ID resolves outside the evidence directory")
        return candidate

    @staticmethod
    def _read(path: Path) -> dict[str, Any]:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise EvidenceStoreError(f"cannot read evidence file {path.name}: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise EvidenceStoreError(f"invalid evidence JSON in {path.name}: {exc}") from exc
        if not isinstance(value, dict):
            raise EvidenceStoreError(f"evidence file {path.name} must contain an object")
        _validate(value)
        return value

    @staticmethod
    def _write(path: Path, value: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        try:
            temporary.write_text(
                json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            os.replace(temporary, path)
        except OSError as exc:
            raise EvidenceStoreError(f"cannot persist evidence file {path.name}: {exc}") from exc
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass

    def add(self, record: dict[str, Any]) -> dict[str, Any]:
        """Add candidate/hypothesis metadata; confirmed/rejected require review()."""
        if not isinstance(record, dict):
            raise EvidenceStoreError("evidence record must be an object")
        item = copy.deepcopy(record)
        if item.get("game_id") != self.game_id:
            raise EvidenceStoreError("evidence game_id does not match the registered project")
        expected_hash = self.project["rom"]["sha256"].lower()
        source_hash = str(item.get("source_rom_sha256", "")).lower()
        if source_hash != expected_hash:
            raise EvidenceStoreError("evidence source ROM SHA-256 does not match registered source_rom")
        item["source_rom_sha256"] = source_hash
        if item.get("status") not in {"candidate", "hypothesis"}:
            raise EvidenceStoreError("new evidence must start as candidate or hypothesis; use review()")
        item.setdefault("created_at", _timestamp())
        item.pop("reviewed_by", None)
        item.pop("reviewed_at", None)
        _validate(item)
        path = self._path(item["evidence_id"])
        if path.exists():
            raise EvidenceStoreError(f"evidence ID already exists: {item['evidence_id']}")
        self._write(path, item)
        return item

    def get(self, evidence_id: str) -> dict[str, Any]:
        return self._read(self._path(evidence_id))

    def list(self) -> list[dict[str, Any]]:
        if not self.evidence_dir.exists():
            return []
        records = [self._read(path) for path in sorted(self.evidence_dir.glob("*.json"))]
        return records

    def validate_references(
        self,
        evidence_ids: list[str],
        *,
        require_artifacts: bool = False,
    ) -> list[dict[str, Any]]:
        """Validate stage provenance against this project's reviewed evidence."""
        if not isinstance(evidence_ids, list):
            raise EvidenceStoreError("evidence_ids must be an array")
        if any(not isinstance(item, str) or not item for item in evidence_ids):
            raise EvidenceStoreError("evidence_ids must contain non-empty strings")
        if len(set(evidence_ids)) != len(evidence_ids):
            raise EvidenceStoreError("evidence_ids must be unique")
        expected_hash = self.project["rom"]["sha256"].lower()
        records = []
        for evidence_id in evidence_ids:
            item = self.get(evidence_id)
            if item.get("game_id") != self.game_id:
                raise EvidenceStoreError(f"evidence {evidence_id} belongs to a different game_id")
            if str(item.get("source_rom_sha256", "")).lower() != expected_hash:
                raise EvidenceStoreError(f"evidence {evidence_id} source ROM SHA-256 differs from registered source_rom")
            if item.get("status") != "confirmed":
                raise EvidenceStoreError(f"evidence {evidence_id} must be confirmed before it can be attached to a stage")
            if require_artifacts:
                if not item.get("artifact_hashes"):
                    raise EvidenceStoreError(
                        f"evidence {evidence_id} must include artifact_hashes for emulator-stage acceptance"
                    )
                capture = item.get("capture")
                if not isinstance(capture, dict):
                    raise EvidenceStoreError(
                        f"evidence {evidence_id} must include verified emulator capture metadata"
                    )
                capture_artifacts = capture.get("artifacts", [])
                if not any(
                    isinstance(artifact, dict) and artifact.get("kind") == "screenshot"
                    for artifact in capture_artifacts
                ):
                    raise EvidenceStoreError(
                        f"evidence {evidence_id} capture metadata must include a screenshot"
                    )
                captured_hashes = {
                    artifact["path"]: artifact["sha256"]
                    for artifact in capture_artifacts
                    if isinstance(artifact, dict)
                    and isinstance(artifact.get("path"), str)
                    and isinstance(artifact.get("sha256"), str)
                }
                if captured_hashes != item["artifact_hashes"]:
                    raise EvidenceStoreError(
                        f"evidence {evidence_id} capture artifact hashes do not match artifact_hashes"
                    )
            records.append(item)
        return records

    def review(
        self,
        evidence_id: str,
        *,
        status: str,
        reviewed_by: str,
        reviewed_at: str | None = None,
    ) -> dict[str, Any]:
        if status not in {"confirmed", "rejected"}:
            raise EvidenceStoreError("review status must be confirmed or rejected")
        if not isinstance(reviewed_by, str) or not reviewed_by.strip():
            raise EvidenceStoreError("reviewed_by is required to confirm or reject evidence")
        item = self.get(evidence_id)
        if item["status"] not in {"candidate", "hypothesis"}:
            raise EvidenceStoreError(
                f"evidence cannot be reviewed from status {item['status']!r}"
            )
        updated = copy.deepcopy(item)
        updated["status"] = status
        updated["reviewed_by"] = reviewed_by.strip()
        updated["reviewed_at"] = _timestamp(reviewed_at)
        _validate(updated)
        self._write(self._path(evidence_id), updated)
        return updated
