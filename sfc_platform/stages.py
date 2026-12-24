"""Pinned engine stage-catalog validation and dependency graph utilities."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker


_STAGE_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")


class StageCatalogError(ValueError):
    """Raised when a stage catalog is stale, ambiguous or unsafe."""


def _canonical_sha256(value: Any) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _validate_graph(stages: list[dict[str, Any]]) -> None:
    by_id = {stage["id"]: stage for stage in stages}
    for stage in stages:
        dependencies = stage["requires"]
        if len(dependencies) != len(set(dependencies)):
            raise StageCatalogError(f"stage {stage['id']} has duplicate dependencies")
        for dependency in dependencies:
            if dependency not in by_id:
                raise StageCatalogError(
                    f"stage {stage['id']} requires unknown stage {dependency}"
                )
            if dependency == stage["id"]:
                raise StageCatalogError(f"stage {stage['id']} cannot depend on itself")

    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(stage_id: str, trail: list[str]) -> None:
        if stage_id in visiting:
            cycle_start = trail.index(stage_id) if stage_id in trail else 0
            cycle = trail[cycle_start:] + [stage_id]
            raise StageCatalogError("stage dependency cycle: " + " -> ".join(cycle))
        if stage_id in visited:
            return
        visiting.add(stage_id)
        trail.append(stage_id)
        for dependency in by_id[stage_id]["requires"]:
            visit(dependency, trail)
        trail.pop()
        visiting.remove(stage_id)
        visited.add(stage_id)

    for stage_id in sorted(by_id):
        visit(stage_id, [])


def normalize_stage_catalog(
    project: dict[str, Any],
    engine_response: dict[str, Any],
) -> dict[str, Any]:
    """Validate an adapter.list_stages() response against the project's engine pin."""
    if not isinstance(engine_response, dict):
        raise StageCatalogError("engine stage-list response must be an object")
    if engine_response.get("status") != "done":
        status = engine_response.get("status", "missing")
        raise StageCatalogError(f"engine stage catalog is not ready: {status}")

    project_engine = project.get("engine", {})
    engine = engine_response.get("engine")
    if not isinstance(engine, dict):
        raise StageCatalogError("engine stage-list response is missing engine identity")
    required_engine_fields = ("name", "version", "repository", "commit")
    missing = [field for field in required_engine_fields if not engine.get(field)]
    if missing:
        raise StageCatalogError("engine identity missing fields: " + ", ".join(missing))

    expected_repo = project_engine.get("repository")
    expected_commit = str(project_engine.get("commit", "")).lower()
    if engine["repository"] != expected_repo:
        raise StageCatalogError(
            f"stage catalog repository {engine['repository']!r} differs from project pin {expected_repo!r}"
        )
    if not _COMMIT_RE.fullmatch(expected_commit):
        raise StageCatalogError("project engine commit is not a full lowercase SHA")
    actual_commit = str(engine["commit"]).lower()
    if actual_commit != expected_commit:
        raise StageCatalogError(
            f"stage catalog commit {actual_commit} differs from project pin {expected_commit}"
        )
    expected_name = project_engine.get("engine_name", "sfcloc")
    if engine["name"] != expected_name:
        raise StageCatalogError(
            f"stage catalog engine name {engine['name']!r} differs from project pin {expected_name!r}"
        )

    raw_stages = engine_response.get("stages")
    if not isinstance(raw_stages, list) or not raw_stages:
        raise StageCatalogError("engine stage-list response must include a non-empty stages array")

    stages = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_stages):
        if not isinstance(raw, dict):
            raise StageCatalogError(f"stage catalog item {index} must be an object")
        stage_id = raw.get("id")
        if not isinstance(stage_id, str) or not _STAGE_ID_RE.fullmatch(stage_id):
            raise StageCatalogError(f"invalid stage ID at index {index}: {stage_id!r}")
        if stage_id in seen:
            raise StageCatalogError(f"duplicate stage ID: {stage_id}")
        seen.add(stage_id)
        requires = raw.get("requires", [])
        description = raw.get("description", "")
        if not isinstance(requires, list) or any(
            not isinstance(item, str) or not _STAGE_ID_RE.fullmatch(item)
            for item in requires
        ):
            raise StageCatalogError(f"stage {stage_id} requires must be an array of stage IDs")
        if not isinstance(description, str):
            raise StageCatalogError(f"stage {stage_id} description must be a string")
        stages.append({
            "id": stage_id,
            "requires": sorted(requires),
            "description": description,
        })

    stages.sort(key=lambda stage: stage["id"])
    _validate_graph(stages)
    engine_identity = {
        "name": engine["name"],
        "version": engine["version"],
        "repository": engine["repository"],
        "commit": actual_commit,
    }
    digest_payload = {"schema_version": 1, "engine": engine_identity, "stages": stages}
    catalog = {
        **digest_payload,
        "catalog_sha256": _canonical_sha256(digest_payload),
    }
    return catalog


def validate_catalog_schema(catalog: dict[str, Any], schema: dict[str, Any]) -> None:
    Draft202012Validator.check_schema(schema)
    errors = sorted(
        Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(catalog),
        key=lambda error: (
            list(map(str, error.absolute_path)),
            error.message,
        ),
    )
    if errors:
        first = errors[0]
        location = "/".join(str(part) for part in first.absolute_path) or "<root>"
        raise StageCatalogError(f"stage catalog invalid at {location}: {first.message}")


def dependencies_ready(
    catalog: dict[str, Any],
    state: dict[str, Any],
    stage_id: str,
) -> tuple[bool, list[str]]:
    """Return whether every declared prerequisite has a done state."""
    by_id = {stage["id"]: stage for stage in catalog["stages"]}
    if stage_id not in by_id:
        raise StageCatalogError(f"unknown stage ID: {stage_id}")
    stages_state = state.get("stages", {})
    missing = [
        dependency
        for dependency in by_id[stage_id]["requires"]
        if stages_state.get(dependency, {}).get("status") != "done"
    ]
    return not missing, missing
