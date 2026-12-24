"""Versioned translation job envelopes and deterministic import validation.

This module never calls an AI provider. It packages engine batches for any external
agent and validates returned data before it can be handed back to sfcloc.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

_CONTROL_TOKEN = re.compile(r"<[^<>\n]+>")
TRANSLATION_SCHEMA_VERSION = 1
SUPPORTED_TRANSLATION_SCHEMA_VERSIONS = frozenset({TRANSLATION_SCHEMA_VERSION})


class TranslationGatewayError(ValueError):
    """Raised when a translation job cannot be represented safely."""


def require_supported_schema_version(value: Any, *, document: str) -> int:
    """Reject unknown envelope versions rather than guessing their meaning."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise TranslationGatewayError(f"{document} schema_version must be an integer")
    if value not in SUPPORTED_TRANSLATION_SCHEMA_VERSIONS:
        supported = ", ".join(str(v) for v in sorted(SUPPORTED_TRANSLATION_SCHEMA_VERSIONS))
        raise TranslationGatewayError(
            f"unsupported {document} schema_version {value}; supported: {supported}"
        )
    return value


def build_translation_job(
    project: dict[str, Any],
    engine: dict[str, Any],
    batch: dict[str, Any],
) -> dict[str, Any]:
    """Wrap one sfcloc batch in a portable, versioned, ROM-byte-free envelope."""
    required_project = ("project_id", "source_rom_sha256", "source_language", "target_language")
    missing = [key for key in required_project if not project.get(key)]
    if missing:
        raise TranslationGatewayError("project missing fields: " + ", ".join(missing))

    digest = str(project["source_rom_sha256"]).lower()
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise TranslationGatewayError("source_rom_sha256 must be a 64-character SHA-256")

    required_engine = ("name", "version", "repository", "commit")
    missing = [key for key in required_engine if not engine.get(key)]
    if missing:
        raise TranslationGatewayError("engine identity missing fields: " + ", ".join(missing))
    commit = str(engine["commit"]).lower()
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise TranslationGatewayError("engine commit must be a full 40-character SHA")

    batch_id = batch.get("batch_id")
    instructions = batch.get("instructions")
    glossary = batch.get("glossary", {})
    items = batch.get("items")
    if not isinstance(batch_id, str) or not batch_id:
        raise TranslationGatewayError("batch_id must be a non-empty string")
    if not isinstance(instructions, str) or not instructions:
        raise TranslationGatewayError("instructions must be a non-empty string")
    if not isinstance(glossary, dict) or any(
        not isinstance(k, str) or not isinstance(v, str) for k, v in glossary.items()
    ):
        raise TranslationGatewayError("glossary must map source terms to translated terms")
    if not isinstance(items, list) or not items:
        raise TranslationGatewayError("batch.items must be a non-empty list")

    normalized_items = []
    seen_ids: set[str] = set()
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise TranslationGatewayError(f"batch.items[{index}] must be an object")
        item_id, source = item.get("id"), item.get("ja")
        if not isinstance(item_id, str) or not item_id:
            raise TranslationGatewayError(f"batch.items[{index}].id must be a non-empty string")
        if item_id in seen_ids:
            raise TranslationGatewayError(f"duplicate source item ID: {item_id}")
        seen_ids.add(item_id)
        if not isinstance(source, str):
            raise TranslationGatewayError(f"batch.items[{index}].ja must be a string")
        row = {"id": item_id, "ja": source}
        if "max_cells" in item:
            value = item["max_cells"]
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0
            ):
                raise TranslationGatewayError(f"invalid max_cells for item {item_id}")
            row["max_cells"] = value
        if "max_bytes" in item:
            value = item["max_bytes"]
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise TranslationGatewayError(f"invalid max_bytes for item {item_id}")
            row["max_bytes"] = value
        normalized_items.append(row)

    project_id = str(project["project_id"])
    batch_payload = {
        "batch_id": batch_id,
        "instructions": instructions,
        "glossary": dict(sorted(glossary.items())),
        "items": normalized_items,
    }
    canonical_batch = json.dumps(
        batch_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    batch_sha256 = hashlib.sha256(canonical_batch).hexdigest()
    return {
        "schema_version": TRANSLATION_SCHEMA_VERSION,
        "job_id": f"{project_id}:{batch_id}:{digest[:12]}:{batch_sha256[:12]}",
        "batch_sha256": batch_sha256,
        "project": {
            "project_id": project_id,
            "source_rom_sha256": digest,
            "source_language": str(project["source_language"]),
            "target_language": str(project["target_language"]),
        },
        "engine": {
            "name": str(engine["name"]),
            "version": str(engine["version"]),
            "repository": str(engine["repository"]),
            "commit": commit,
        },
        "batch": batch_payload,
    }


def package_engine_export(
    project: dict[str, Any],
    engine: dict[str, Any],
    export_response: dict[str, Any],
) -> dict[str, Any]:
    """Turn adapter.export_translation_jobs output into portable job envelopes."""
    if not isinstance(export_response, dict):
        return {"status": "failed", "jobs": [], "problems": ["invalid engine export response"]}
    export_status = export_response.get("status")
    if export_status != "done":
        return {
            "status": export_status if export_status in {"waiting", "skipped", "blocked", "failed", "not_implemented"} else "failed",
            "jobs": [],
            "problems": [str(note) for note in export_response.get("notes", [])],
        }
    rows = export_response.get("jobs")
    if not isinstance(rows, list):
        return {"status": "failed", "jobs": [], "problems": ["engine export jobs must be an array"]}
    jobs = []
    problems = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict) or not isinstance(row.get("content"), dict):
            problems.append(f"export[{index}]: invalid batch record")
            continue
        file_hash = row.get("sha256")
        if not isinstance(file_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", file_hash):
            problems.append(f"export[{index}]: missing or invalid batch file SHA-256")
            continue
        try:
            job = build_translation_job(project, engine, row["content"])
        except TranslationGatewayError as exc:
            problems.append(f"export[{index}]: {exc}")
            continue
        job["engine_batch_file_sha256"] = file_hash
        file_name = row.get("file_name")
        if isinstance(file_name, str) and file_name:
            job["engine_batch_file_name"] = file_name
        jobs.append(job)
    if problems:
        return {"status": "failed", "jobs": [], "problems": sorted(problems)}
    return {"status": "done" if jobs else "waiting", "jobs": jobs, "problems": []}


def build_translation_result(
    job: dict[str, Any],
    results: list[dict[str, Any]],
) -> dict[str, Any]:
    """Create a result envelope that is tied to one exact job and source ROM."""
    require_supported_schema_version(job.get("schema_version"), document="job")
    project = job["project"]
    batch = job["batch"]
    return {
        "schema_version": TRANSLATION_SCHEMA_VERSION,
        "job_id": job["job_id"],
        "project_id": project["project_id"],
        "batch_id": batch["batch_id"],
        "batch_sha256": job["batch_sha256"],
        "source_rom_sha256": project["source_rom_sha256"],
        "results": results,
    }


def _cell_width(text: str) -> float:
    return 0.5 if text.isascii() and text.isprintable() else 1.0


def validate_translation_result(
    job: dict[str, Any],
    response: dict[str, Any],
    engine_validation: dict[str, Any],
) -> dict[str, Any]:
    """Validate envelope metadata, unique IDs, glossary, line width and engine findings.

    Encoded byte budgets and full project terminology checks remain downstream
    sfcloc build/terminology gates because they require the target encoding table
    and the project's complete glossary/policy.
    """
    problems: list[str] = []
    if not isinstance(response, dict):
        response = {}
        problems.append("result-envelope: expected an object")

    job_version = job.get("schema_version")
    try:
        require_supported_schema_version(job_version, document="job")
    except TranslationGatewayError as exc:
        problems.append(str(exc))
    response_version = response.get("schema_version")
    try:
        require_supported_schema_version(response_version, document="result")
    except TranslationGatewayError as exc:
        problems.append(str(exc))

    project = job.get("project", {})
    batch = job.get("batch", {})
    job_version_is_supported = (
        isinstance(job_version, int)
        and not isinstance(job_version, bool)
        and job_version in SUPPORTED_TRANSLATION_SCHEMA_VERSIONS
    )
    expected_meta = {
        "schema_version": job_version if job_version_is_supported else TRANSLATION_SCHEMA_VERSION,
        "job_id": job.get("job_id"),
        "project_id": project.get("project_id"),
        "batch_id": batch.get("batch_id"),
        "batch_sha256": job.get("batch_sha256"),
        "source_rom_sha256": project.get("source_rom_sha256"),
    }
    for key, expected in expected_meta.items():
        if response.get(key) != expected:
            problems.append(f"metadata-mismatch:{key}")

    raw_results = response.get("results")
    if not isinstance(raw_results, list):
        raw_results = []
        problems.append("results: expected an array")

    expected_items = batch.get("items", [])
    expected_by_id = {item["id"]: item for item in expected_items}
    seen: set[str] = set()
    translations: dict[str, str] = {}

    for index, row in enumerate(raw_results):
        if not isinstance(row, dict):
            problems.append(f"result[{index}]: expected an object")
            continue
        item_id = row.get("id")
        zh = row.get("zh")
        if not isinstance(item_id, str) or not item_id:
            problems.append(f"result[{index}]: missing ID")
            continue
        if item_id in seen:
            problems.append(f"duplicate-id:{item_id}")
            continue
        seen.add(item_id)
        if item_id not in expected_by_id:
            problems.append(f"unknown-id:{item_id}")
            continue
        if not isinstance(zh, str) or not zh.strip():
            problems.append(f"empty-translation:{item_id}")
            continue

        source_item = expected_by_id[item_id]
        source_tags = _CONTROL_TOKEN.findall(source_item["ja"])
        target_tags = _CONTROL_TOKEN.findall(zh)
        if source_tags != target_tags:
            problems.append(f"control-code-order-mismatch:{item_id}")

        max_cells = source_item.get("max_cells")
        if max_cells:
            normalized = _CONTROL_TOKEN.sub("", zh.replace("<LF>", "\n"))
            for line_number, line in enumerate(normalized.split("\n"), 1):
                width = sum(_cell_width(char) for char in line)
                if width > max_cells:
                    problems.append(
                        f"line-overflow:{item_id}:line-{line_number}:{width}>{max_cells}"
                    )

        for source_term, target_term in batch.get("glossary", {}).items():
            if source_term in source_item["ja"] and target_term not in zh:
                problems.append(f"glossary-mismatch:{item_id}:{source_term}")

        translations[item_id] = zh

    for item_id in expected_by_id:
        if item_id not in seen:
            problems.append(f"missing-id:{item_id}")

    engine_problems = engine_validation.get("problems", []) if isinstance(engine_validation, dict) else []
    for problem in engine_problems:
        value = str(problem)
        if value not in problems:
            problems.append(value)
    if not isinstance(engine_validation, dict) or engine_validation.get("status") != "done":
        if not engine_problems:
            status = engine_validation.get("status") if isinstance(engine_validation, dict) else "missing"
            problems.append(f"engine-validation:{status}")
    elif engine_validation.get("accepted") != translations:
        problems.append("engine-accepted-result-mismatch")

    # Stable deterministic ordering makes CI reports and handoffs reproducible.
    problems = sorted(set(problems))
    ok = not problems
    deferred = []
    if any("max_bytes" in item for item in expected_items):
        deferred.append("encoded byte budgets are checked by the sfcloc build gate")
    if batch.get("glossary"):
        deferred.append("complete glossary and Taiwan-usage checks remain in the sfcloc terminology gate")
    return {
        "status": "done" if ok else "failed",
        "job_id": job.get("job_id"),
        "accepted": translations if ok else {},
        "problems": problems,
        "deferred_checks": deferred,
    }
