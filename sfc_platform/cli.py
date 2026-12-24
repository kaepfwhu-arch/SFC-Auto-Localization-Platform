"""Command-line interface for packaging and validating translation work."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from .translation import (
    TranslationGatewayError,
    package_engine_export,
    validate_translation_result,
)


ROOT = Path(__file__).resolve().parents[1]


class CliInputError(ValueError):
    """Raised for invalid or unreadable CLI input."""


def _read_json(path: str | Path) -> Any:
    source = Path(path)
    try:
        return json.loads(source.read_text(encoding="utf-8"))
    except OSError as exc:
        raise CliInputError(f"cannot read {source}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise CliInputError(f"invalid JSON in {source}: {exc}") from exc


def _write_json(path: str | Path, value: Any) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    try:
        temporary.write_text(
            json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        temporary.replace(target)
    except OSError as exc:
        raise CliInputError(f"cannot write {target}: {exc}") from exc
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def _validate_schema(value: Any, filename: str) -> None:
    schema_path = ROOT / "schemas" / filename
    schema = _read_json(schema_path)
    Draft202012Validator.check_schema(schema)
    errors = sorted(
        Draft202012Validator(schema).iter_errors(value),
        key=lambda error: list(map(str, error.absolute_path)),
    )
    if errors:
        first = errors[0]
        location = "/".join(str(part) for part in first.absolute_path) or "<root>"
        raise CliInputError(f"{filename} validation failed at {location}: {first.message}")


def _safe_filename(job_id: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", job_id).strip("._")
    if not cleaned:
        raise CliInputError("job ID cannot be converted to a safe filename")
    digest = hashlib.sha256(job_id.encode("utf-8")).hexdigest()[:10]
    return f"{cleaned[:100]}-{digest}.job.json"


def _package_export(args: argparse.Namespace) -> int:
    project = _read_json(args.project_meta)
    engine = _read_json(args.engine_identity)
    export = _read_json(args.engine_export)
    packaged = package_engine_export(project, engine, export)
    if packaged["status"] != "done":
        summary = {
            "status": packaged["status"],
            "jobs_written": 0,
            "problems": packaged.get("problems", []),
        }
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
        return 3 if packaged["status"] in {"waiting", "skipped", "blocked", "not_implemented"} else 2

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest_jobs = []
    for job in packaged["jobs"]:
        _validate_schema(job, "translation-job.schema.json")
        filename = _safe_filename(job["job_id"])
        destination = output_dir / filename
        _write_json(destination, job)
        manifest_jobs.append({
            "job_id": job["job_id"],
            "file": filename,
            "sha256": hashlib.sha256(destination.read_bytes()).hexdigest(),
        })

    manifest = {
        "schema_version": 1,
        "status": "done",
        "jobs": manifest_jobs,
    }
    _write_json(output_dir / "manifest.json", manifest)
    print(json.dumps({
        "status": "done",
        "jobs_written": len(manifest_jobs),
        "manifest": str(output_dir / "manifest.json"),
    }, ensure_ascii=False, sort_keys=True))
    return 0


def _validate_result(args: argparse.Namespace) -> int:
    job = _read_json(args.job)
    response = _read_json(args.result)
    engine_validation = _read_json(args.engine_validation)
    _validate_schema(job, "translation-job.schema.json")
    _validate_schema(response, "translation-result.schema.json")
    report = validate_translation_result(job, response, engine_validation)
    _validate_schema(report, "translation-validation-report.schema.json")
    _write_json(args.report, report)
    print(json.dumps({
        "status": report["status"],
        "job_id": report["job_id"],
        "accepted_count": len(report["accepted"]),
        "problem_count": len(report["problems"]),
        "report": str(args.report),
    }, ensure_ascii=False, sort_keys=True))
    return 0 if report["status"] == "done" else 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m sfc_platform",
        description="Package and validate SFC localization translation jobs.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    package = subparsers.add_parser(
        "package-export",
        help="Wrap an sfcloc adapter export in versioned translation job envelopes.",
    )
    package.add_argument("--project-meta", required=True, help="JSON with project ID, source hash and languages.")
    package.add_argument("--engine-identity", required=True, help="JSON with engine name, version, repository and commit.")
    package.add_argument("--engine-export", required=True, help="JSON returned by adapter.export_translation_jobs().")
    package.add_argument("--output-dir", required=True, help="Directory for portable job JSON files.")
    package.set_defaults(handler=_package_export)

    validate = subparsers.add_parser(
        "validate-result",
        help="Validate a returned translation envelope against the exact job and engine result.",
    )
    validate.add_argument("--job", required=True, help="The exact exported .job.json file.")
    validate.add_argument("--result", required=True, help="Translator response envelope JSON.")
    validate.add_argument("--engine-validation", required=True, help="JSON returned by adapter.validate_translation_results().")
    validate.add_argument("--report", required=True, help="Output path for deterministic validation report.")
    validate.set_defaults(handler=_validate_result)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.handler(args))
    except (CliInputError, TranslationGatewayError, OSError, ValueError, TypeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
