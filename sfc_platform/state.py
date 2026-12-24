"""Local project registry and explicit stage-state transition rules.

This module stores manifests and state metadata only. It never copies, opens or
writes ROM bytes. Use a private directory outside the public Git repository.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from .stages import (
    StageCatalogError,
    dependencies_ready,
    normalize_stage_catalog,
    validate_catalog_schema,
)


ROOT = Path(__file__).resolve().parents[1]
PROJECT_SCHEMA = ROOT / "schemas" / "project.schema.json"
STATE_SCHEMA = ROOT / "schemas" / "stage-state.schema.json"
STAGE_CATALOG_SCHEMA = ROOT / "schemas" / "stage-catalog.schema.json"

_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
_STAGE_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,62}$")

_ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "pending": frozenset({"ready", "blocked", "skipped", "not_implemented"}),
    "ready": frozenset({"running", "blocked", "skipped", "not_implemented"}),
    "running": frozenset({"done", "failed", "blocked", "waiting", "skipped", "not_implemented"}),
    "waiting": frozenset({"ready", "blocked", "skipped"}),
    "blocked": frozenset({"ready", "skipped", "not_implemented"}),
    "failed": frozenset({"ready"}),
    "skipped": frozenset({"ready", "not_implemented"}),
    "not_implemented": frozenset({"ready"}),
    "invalidated": frozenset({"ready"}),
    "done": frozenset(),
}


class ProjectStoreError(ValueError):
    """Raised when a project manifest or stage-state operation is unsafe."""


def _load_schema(path: Path) -> dict[str, Any]:
    try:
        schema = json.loads(path.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
        return schema
    except (OSError, json.JSONDecodeError) as exc:
        raise ProjectStoreError(f"cannot load schema {path.name}: {exc}") from exc


def _validate(value: Any, schema: dict[str, Any], label: str) -> None:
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
        raise ProjectStoreError(f"{label} invalid at {location}: {first.message}")


def _timestamp(value: str | None = None) -> str:
    result = value or datetime.now(timezone.utc).isoformat(timespec="seconds")
    if not isinstance(result, str):
        raise ProjectStoreError("timestamp must be an ISO-8601 string")
    try:
        parsed = datetime.fromisoformat(result.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ProjectStoreError(f"invalid ISO-8601 timestamp: {result}") from exc
    if parsed.tzinfo is None:
        raise ProjectStoreError("timestamp must include a timezone")
    return result


def _hash_map(value: dict[str, str] | None, label: str) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ProjectStoreError(f"{label} must be an object mapping paths to SHA-256")
    result: dict[str, str] = {}
    for key, digest in value.items():
        if not isinstance(key, str) or not key:
            raise ProjectStoreError(f"{label} contains an empty/non-string path")
        if not isinstance(digest, str) or not _HASH_RE.fullmatch(digest):
            raise ProjectStoreError(f"{label}[{key!r}] is not a lowercase SHA-256")
        result[key] = digest
    return dict(sorted(result.items()))


def new_project_state(manifest: dict[str, Any], *, updated_at: str | None = None) -> dict[str, Any]:
    """Create an empty stage-state document tied to one exact source ROM."""
    _validate(manifest, _load_schema(PROJECT_SCHEMA), "project manifest")
    digest = manifest["rom"]["sha256"].lower()
    state = {
        "schema_version": 1,
        "game_id": manifest["game_id"],
        "source_rom_sha256": digest,
        "stages": {},
        "updated_at": _timestamp(updated_at),
    }
    _validate(state, _load_schema(STATE_SCHEMA), "stage state")
    return state


def transition_stage(
    state: dict[str, Any],
    *,
    stage_id: str,
    next_status: str,
    engine_commit: str,
    input_hashes: dict[str, str] | None = None,
    output_hashes: dict[str, str] | None = None,
    notes: list[str] | None = None,
    evidence_ids: list[str] | None = None,
    command: str | None = None,
    occurred_at: str | None = None,
) -> dict[str, Any]:
    """Return a validated new state after one permitted status transition.

    Completed stages remain immutable. A separate, explicitly confirmed
    invalidation operation records the reason and invalidates dependent stages.
    """
    _validate(state, _load_schema(STATE_SCHEMA), "current stage state")
    if not isinstance(stage_id, str) or not _STAGE_ID_RE.fullmatch(stage_id):
        raise ProjectStoreError(f"invalid stage ID: {stage_id!r}")
    if next_status not in _ALLOWED_TRANSITIONS:
        raise ProjectStoreError(f"unknown stage status: {next_status!r}")
    if not isinstance(engine_commit, str) or not _COMMIT_RE.fullmatch(engine_commit):
        raise ProjectStoreError("engine_commit must be a 40-character lowercase SHA")

    current_record = state["stages"].get(stage_id)
    current_status = current_record["status"] if current_record else "pending"
    allowed = _ALLOWED_TRANSITIONS[current_status]
    if next_status not in allowed:
        choices = ", ".join(sorted(allowed)) or "none (completed stage is immutable)"
        raise ProjectStoreError(
            f"illegal transition for {stage_id}: {current_status} -> {next_status}; allowed: {choices}"
        )

    old_source_hash = state["source_rom_sha256"]
    if input_hashes is None and current_record:
        input_hashes = current_record.get("input_hashes", {})
    normalized_inputs = _hash_map(input_hashes, "input_hashes")
    normalized_outputs = _hash_map(output_hashes, "output_hashes")

    if normalized_inputs.get("source_rom") not in (None, old_source_hash):
        raise ProjectStoreError("stage input source_rom hash differs from registered source_rom SHA-256")
    if next_status in {"running", "done"} and normalized_inputs.get("source_rom") != old_source_hash:
        raise ProjectStoreError(f"{next_status} stage must record the registered source_rom SHA-256")

    if notes is None:
        notes = []
    if not isinstance(notes, list) or any(not isinstance(item, str) for item in notes):
        raise ProjectStoreError("notes must be an array of strings")
    if evidence_ids is None:
        evidence_ids = current_record.get("evidence_ids", []) if current_record else []
    if (
        not isinstance(evidence_ids, list)
        or any(not isinstance(item, str) or not item for item in evidence_ids)
        or len(set(evidence_ids)) != len(evidence_ids)
    ):
        raise ProjectStoreError("evidence_ids must be unique, non-empty strings")

    at = _timestamp(occurred_at)
    attempts = copy.deepcopy(current_record.get("attempts", [])) if current_record else []
    invalidation_events = (
        copy.deepcopy(current_record.get("invalidation_events", []))
        if current_record else []
    )
    if next_status == "running":
        started_at = at
        completed_at = None
    elif next_status == "ready":
        started_at = None
        completed_at = None
    else:
        started_at = current_record.get("started_at") if current_record else None
        completed_at = at

    if current_status == "running" and next_status not in {"ready", "running"}:
        attempts.append({
            "attempt": len(attempts) + 1,
            "status": next_status,
            "engine_commit": engine_commit,
            "started_at": current_record.get("started_at"),
            "completed_at": at,
            "command": current_record.get("command", ""),
            "input_hashes": current_record.get("input_hashes", {}),
            "output_hashes": normalized_outputs,
            "evidence_ids": list(evidence_ids),
            "notes": list(notes),
        })

    record = {
        "status": next_status,
        "engine_commit": engine_commit,
        "started_at": started_at,
        "completed_at": completed_at,
        "command": command or (current_record.get("command", "") if current_record else ""),
        "input_hashes": normalized_inputs,
        "output_hashes": normalized_outputs,
        "evidence_ids": list(evidence_ids),
        "notes": list(notes),
        "attempts": attempts,
        "invalidation_events": invalidation_events,
    }
    if next_status != "ready" and current_record:
        for field in ("invalidated_at", "invalidation_reason"):
            if field in current_record:
                record[field] = current_record[field]
    result = copy.deepcopy(state)
    result["stages"][stage_id] = record
    result["updated_at"] = at
    _validate(result, _load_schema(STATE_SCHEMA), "updated stage state")
    return result


class ProjectStore:
    """Persist project manifests and state JSON under a private local directory."""

    def __init__(self, private_root: str | Path):
        self.root = Path(private_root).expanduser().resolve()

    def _project_dir(self, game_id: str) -> Path:
        if not isinstance(game_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,62}", game_id):
            raise ProjectStoreError(f"invalid game_id: {game_id!r}")
        candidate = (self.root / game_id).resolve()
        if candidate.parent != self.root:
            raise ProjectStoreError("project directory escapes the configured private root")
        return candidate

    @staticmethod
    def _atomic_write(path: Path, value: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        try:
            temporary.write_text(
                json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            os.replace(temporary, path)
        except OSError as exc:
            raise ProjectStoreError(f"cannot persist {path.name}: {exc}") from exc
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass

    @staticmethod
    def _read(path: Path) -> Any:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise ProjectStoreError(f"cannot read {path.name}: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise ProjectStoreError(f"invalid JSON in {path.name}: {exc}") from exc

    def register(self, manifest: dict[str, Any]) -> dict[str, Any]:
        """Register metadata only; never read or copy the ROM itself."""
        normalized = copy.deepcopy(manifest)
        _validate(normalized, _load_schema(PROJECT_SCHEMA), "project manifest")
        normalized["rom"]["sha256"] = normalized["rom"]["sha256"].lower()
        normalized["engine"]["commit"] = normalized["engine"]["commit"].lower()
        directory = self._project_dir(normalized["game_id"])
        project_path = directory / "project.json"
        state_path = directory / "state.json"

        if project_path.exists():
            existing = self._read(project_path)
            if existing != normalized:
                raise ProjectStoreError(
                    "project_id is already registered with different metadata; use a new game_id or explicit migration"
                )
            if not state_path.exists():
                self._atomic_write(state_path, new_project_state(normalized))
            return existing

        state = new_project_state(normalized)
        self._atomic_write(project_path, normalized)
        self._atomic_write(state_path, state)
        return normalized

    def register_stage_catalog(
        self,
        game_id: str,
        engine_response: dict[str, Any],
    ) -> dict[str, Any]:
        """Persist the exact stage catalog returned by the project-pinned engine."""
        project = self.get_project(game_id)
        try:
            catalog = normalize_stage_catalog(project, engine_response)
            validate_catalog_schema(catalog, _load_schema(STAGE_CATALOG_SCHEMA))
        except StageCatalogError as exc:
            raise ProjectStoreError(str(exc)) from exc

        path = self._project_dir(game_id) / "stage-catalog.json"
        if path.exists():
            existing = self.get_stage_catalog(game_id)
            if existing != catalog:
                raise ProjectStoreError(
                    "a different stage catalog is already registered for this engine pin; "
                    "update the project engine commit explicitly before replacing it"
                )
            return existing
        self._atomic_write(path, catalog)
        return catalog

    def get_stage_catalog(self, game_id: str) -> dict[str, Any]:
        project = self.get_project(game_id)
        path = self._project_dir(game_id) / "stage-catalog.json"
        catalog = self._read(path)
        try:
            validate_catalog_schema(catalog, _load_schema(STAGE_CATALOG_SCHEMA))
        except StageCatalogError as exc:
            raise ProjectStoreError(str(exc)) from exc

        digest_payload = {
            "schema_version": catalog["schema_version"],
            "engine": catalog["engine"],
            "stages": catalog["stages"],
        }
        canonical = json.dumps(
            digest_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        actual_sha = hashlib.sha256(canonical).hexdigest()
        if actual_sha != catalog["catalog_sha256"]:
            raise ProjectStoreError("stored stage catalog SHA-256 mismatch")
        if catalog["engine"]["repository"] != project["engine"]["repository"]:
            raise ProjectStoreError("stored stage catalog repository differs from project engine pin")
        if catalog["engine"]["commit"] != project["engine"]["commit"]:
            raise ProjectStoreError("stored stage catalog commit differs from project engine pin")
        expected_name = project["engine"].get("engine_name", "sfcloc")
        if catalog["engine"]["name"] != expected_name:
            raise ProjectStoreError("stored stage catalog engine name differs from project engine pin")
        return catalog

    def get_project(self, game_id: str) -> dict[str, Any]:
        path = self._project_dir(game_id) / "project.json"
        project = self._read(path)
        _validate(project, _load_schema(PROJECT_SCHEMA), "stored project manifest")
        return project

    def get_state(self, game_id: str) -> dict[str, Any]:
        path = self._project_dir(game_id) / "state.json"
        state = self._read(path)
        _validate(state, _load_schema(STATE_SCHEMA), "stored stage state")
        return state

    def invalidate_stage(
        self,
        game_id: str,
        *,
        stage_id: str,
        reason: str,
        confirmed: bool,
        occurred_at: str | None = None,
    ) -> dict[str, Any]:
        """Invalidate one stage and every recorded downstream dependent stage."""
        if confirmed is not True:
            raise ProjectStoreError("stage invalidation requires explicit confirmation")
        if not isinstance(reason, str) or not reason.strip():
            raise ProjectStoreError("invalidation reason must be a non-empty string")

        state = self.get_state(game_id)
        catalog = self.get_stage_catalog(game_id)
        by_id = {stage["id"]: stage for stage in catalog["stages"]}
        if stage_id not in by_id:
            raise ProjectStoreError(f"unknown stage ID for pinned engine: {stage_id}")

        affected = {stage_id}
        changed = True
        while changed:
            changed = False
            for item in catalog["stages"]:
                if item["id"] not in affected and set(item["requires"]) & affected:
                    affected.add(item["id"])
                    changed = True

        at = _timestamp(occurred_at)
        clean_reason = reason.strip()
        updated = copy.deepcopy(state)
        invalidated_ids = []
        for affected_id in sorted(affected):
            current = updated["stages"].get(affected_id)
            if not current or current["status"] in {"pending", "invalidated"}:
                continue
            record = copy.deepcopy(current)
            attempts = copy.deepcopy(record.get("attempts", []))
            note = f"Invalidated by explicit upstream-change review: {clean_reason}"
            if record["status"] == "running":
                attempts.append({
                    "attempt": len(attempts) + 1,
                    "status": "invalidated",
                    "engine_commit": record["engine_commit"],
                    "started_at": record.get("started_at"),
                    "completed_at": at,
                    "command": record.get("command", ""),
                    "input_hashes": record.get("input_hashes", {}),
                    "output_hashes": record.get("output_hashes", {}),
                    "evidence_ids": record.get("evidence_ids", []),
                    "notes": list(record.get("notes", [])) + [note],
                })
            events = copy.deepcopy(record.get("invalidation_events", []))
            events.append({"occurred_at": at, "reason": clean_reason})
            record.update({
                "status": "invalidated",
                "started_at": None,
                "completed_at": at,
                "attempts": attempts,
                "invalidation_events": events,
                "invalidated_at": at,
                "invalidation_reason": clean_reason,
                "notes": list(record.get("notes", [])) + [note],
            })
            updated["stages"][affected_id] = record
            invalidated_ids.append(affected_id)

        if not invalidated_ids:
            raise ProjectStoreError("no recorded stages were eligible for invalidation")
        updated["updated_at"] = at
        _validate(updated, _load_schema(STATE_SCHEMA), "invalidated stage state")
        self._atomic_write(self._project_dir(game_id) / "state.json", updated)
        return {
            "game_id": game_id,
            "invalidated_stage_ids": invalidated_ids,
            "reason": clean_reason,
            "updated_at": at,
        }

    def transition(
        self,
        game_id: str,
        *,
        stage_id: str,
        next_status: str,
        engine_commit: str,
        input_hashes: dict[str, str] | None = None,
        output_hashes: dict[str, str] | None = None,
        notes: list[str] | None = None,
        evidence_ids: list[str] | None = None,
        command: str | None = None,
        occurred_at: str | None = None,
    ) -> dict[str, Any]:
        project = self.get_project(game_id)
        if engine_commit != project["engine"]["commit"]:
            raise ProjectStoreError("stage engine_commit differs from the project-pinned engine commit")
        state = self.get_state(game_id)
        catalog = self.get_stage_catalog(game_id)
        catalog_stage_ids = {stage["id"] for stage in catalog["stages"]}
        if stage_id not in catalog_stage_ids:
            raise ProjectStoreError(f"unknown stage ID for pinned engine: {stage_id}")
        if next_status in {"ready", "running", "done"}:
            try:
                ready, missing = dependencies_ready(catalog, state, stage_id)
            except StageCatalogError as exc:
                raise ProjectStoreError(str(exc)) from exc
            if not ready:
                raise ProjectStoreError(
                    f"stage {stage_id} requires done prerequisites: {', '.join(missing)}"
                )

        current_record = state["stages"].get(stage_id)
        effective_evidence_ids = (
            evidence_ids
            if evidence_ids is not None
            else (current_record.get("evidence_ids", []) if current_record else [])
        )
        require_emulator_artifacts = stage_id == "emulator" and next_status == "done"
        if require_emulator_artifacts and not effective_evidence_ids:
            raise ProjectStoreError(
                "emulator stage requires at least one confirmed artifact evidence ID before completion"
            )
        if effective_evidence_ids:
            # Local import avoids a module cycle: EvidenceStore itself uses ProjectStore.
            from .evidence import EvidenceStore, EvidenceStoreError
            try:
                EvidenceStore(self.root, game_id).validate_references(
                    effective_evidence_ids,
                    require_artifacts=require_emulator_artifacts,
                )
            except EvidenceStoreError as exc:
                raise ProjectStoreError(f"invalid stage evidence: {exc}") from exc

        updated = transition_stage(
            state,
            stage_id=stage_id,
            next_status=next_status,
            engine_commit=engine_commit,
            input_hashes=input_hashes,
            output_hashes=output_hashes,
            notes=notes,
            evidence_ids=evidence_ids,
            command=command,
            occurred_at=occurred_at,
        )
        self._atomic_write(self._project_dir(game_id) / "state.json", updated)
        return updated
