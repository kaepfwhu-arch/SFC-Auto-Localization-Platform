"""Command-line interface for packaging and validating translation work."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import zlib
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from .engine import SfclocEngineAdapter
from .capture import CaptureIntakeError, ingest_capture
from .acceptance import AcceptanceError, prepare_acceptance_report, review_acceptance_report
from .compare import CaptureComparisonError, compare_capture_packages
from .mesen2_diz import MesenCaptureError, capture_mesen2_diz
from .snes9x_stable_retro import Snes9xCaptureError, capture_snes9x_stable_retro
from .evidence import EvidenceStore, EvidenceStoreError
from .stages import StageCatalogError, normalize_stage_catalog
from .state import ProjectStore, ProjectStoreError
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


def _compare_captures(args: argparse.Namespace) -> int:
    report_path = Path(args.report).expanduser()
    diff_image_path = (
        Path(args.diff_image).expanduser()
        if args.diff_image
        else report_path.with_suffix(".diff.png")
    )
    report = compare_capture_packages(
        baseline_manifest_path=args.baseline_manifest,
        baseline_artifact_root=args.baseline_artifact_root,
        candidate_manifest_path=args.candidate_manifest,
        candidate_artifact_root=args.candidate_artifact_root,
        diff_image_path=diff_image_path,
    )
    _validate_schema(report, "capture-comparison-report.schema.json")
    _write_json(args.report, report)
    pixels = report["screenshot"]["pixel_comparison"]
    print(json.dumps({
        "status": report["status"],
        "game_id": report["game_id"],
        "scene_id": report["scene_id"],
        "screenshot_bytes_equal": report["screenshot"]["file_bytes_equal"],
        "screenshot_differing_pixels": pixels["differing_pixels"],
        "screenshot_total_pixels": pixels["total_pixels"],
        "screenshot_diff_image": pixels.get("diff_image", {}).get("file_name"),
        "vram_status": report["vram"]["status"],
        "vram_differing_bytes": report["vram"].get("differing_bytes"),
        "settings_fingerprint": report["compatibility"]["settings_fingerprint"],
        "report": str(args.report),
    }, ensure_ascii=False, sort_keys=True))
    return 0 if report["status"] == "done" else 3


def _prepare_acceptance_report(args: argparse.Namespace) -> int:
    comparison_path = Path(args.comparison_report).expanduser()
    comparison = _read_json(comparison_path)
    _validate_schema(comparison, "capture-comparison-report.schema.json")
    report = prepare_acceptance_report(
        comparison_report_path=comparison_path,
        acceptance_id=args.acceptance_id,
        output_path=args.output,
    )
    _validate_schema(report, "emulator-acceptance-report.schema.json")
    print(json.dumps({
        "status": report["status"],
        "acceptance_id": report["acceptance_id"],
        "game_id": report["game_id"],
        "scene_id": report["scene_id"],
        "comparison_sha256": report["comparison_sha256"],
        "report": str(args.output),
    }, ensure_ascii=False, sort_keys=True))
    return 0 if report["status"] == "pending_review" else 3


def _review_acceptance_report(args: argparse.Namespace) -> int:
    report = review_acceptance_report(
        acceptance_report_path=args.acceptance_report,
        comparison_report_path=args.comparison_report,
        reviewer=args.reviewer,
        decision=args.decision,
        screenshot_review=args.screenshot_review,
        vram_review=args.vram_review,
        text_legibility_review=args.text_legibility_review,
        notes=args.note,
        reviewed_at=args.reviewed_at,
    )
    _validate_schema(report, "emulator-acceptance-report.schema.json")
    print(json.dumps({
        "status": report["status"],
        "acceptance_id": report["acceptance_id"],
        "reviewer": report["human_review"]["reviewer"],
        "reviewed_at": report["human_review"]["reviewed_at"],
        "report": str(args.acceptance_report),
    }, ensure_ascii=False, sort_keys=True))
    return 0 if report["status"] == "accepted" else 3


def _capture_snes9x_stable_retro(args: argparse.Namespace) -> int:
    route = _read_json(args.route_json) if args.route_json else None
    captured = capture_snes9x_stable_retro(
        tested_rom_path=args.tested_rom,
        source_rom_sha256=args.source_rom_sha256,
        game_id=args.game_id,
        capture_id=args.capture_id,
        scene_id=args.scene_id,
        artifact_root=args.artifact_root,
        route=route,
        allow_controller_input=args.allow_controller_input,
        settings_file=args.settings_file,
    )
    record = ingest_capture(
        private_root=args.private_root,
        game_id=args.game_id,
        manifest_path=captured["manifest_path"],
        artifact_root=captured["artifact_root"],
        tested_rom_path=args.tested_rom,
    )
    print(json.dumps({
        "status": "candidate",
        "evidence_id": record["evidence_id"],
        "game_id": record["game_id"],
        "tested_rom_sha256": captured["tested_rom_sha256"],
        "frames_stepped": captured["frames_stepped"],
        "artifact_count": len(captured["artifacts"]),
        "artifact_hashes": record["artifact_hashes"],
        "vram_capture": captured["vram_capture"],
    }, ensure_ascii=False, sort_keys=True))
    return 0


def _capture_mesen2_diz(args: argparse.Namespace) -> int:
    route = _read_json(args.route_json) if args.route_json else None
    captured = capture_mesen2_diz(
        tested_rom_path=args.tested_rom,
        source_rom_sha256=args.source_rom_sha256,
        game_id=args.game_id,
        capture_id=args.capture_id,
        scene_id=args.scene_id,
        emulator_version=args.emulator_version,
        artifact_root=args.artifact_root,
        pipe_name=args.pipe_name,
        route=route,
        allow_controller_input=args.allow_controller_input,
        settings_file=args.settings_file,
    )
    record = ingest_capture(
        private_root=args.private_root,
        game_id=args.game_id,
        manifest_path=captured["manifest_path"],
        artifact_root=captured["artifact_root"],
        tested_rom_path=args.tested_rom,
    )
    print(json.dumps({
        "status": "candidate",
        "evidence_id": record["evidence_id"],
        "game_id": record["game_id"],
        "tested_rom_sha256": captured["tested_rom_sha256"],
        "frames_stepped": captured["frames_stepped"],
        "artifact_count": len(captured["artifacts"]),
        "artifact_hashes": record["artifact_hashes"],
    }, ensure_ascii=False, sort_keys=True))
    return 0


def _ingest_capture(args: argparse.Namespace) -> int:
    record = ingest_capture(
        private_root=args.private_root,
        game_id=args.game_id,
        manifest_path=args.manifest,
        artifact_root=args.artifact_root,
        tested_rom_path=args.tested_rom,
    )
    print(json.dumps({
        "status": record["status"],
        "game_id": record["game_id"],
        "evidence_id": record["evidence_id"],
        "tested_rom_sha256": record["capture"]["tested_rom_sha256"],
        "artifact_hashes": record["artifact_hashes"],
    }, ensure_ascii=False, sort_keys=True))
    return 0


def _add_evidence(args: argparse.Namespace) -> int:
    record = _read_json(args.record)
    store = EvidenceStore(args.private_root, args.game_id)
    added = store.add(record)
    print(json.dumps({
        "status": added["status"],
        "game_id": added["game_id"],
        "evidence_id": added["evidence_id"],
    }, ensure_ascii=False, sort_keys=True))
    return 0


def _review_evidence(args: argparse.Namespace) -> int:
    store = EvidenceStore(args.private_root, args.game_id)
    updated = store.review(
        args.evidence_id,
        status=args.status,
        reviewed_by=args.reviewed_by,
        reviewed_at=args.reviewed_at,
    )
    print(json.dumps({
        "status": updated["status"],
        "game_id": updated["game_id"],
        "evidence_id": updated["evidence_id"],
        "reviewed_by": updated["reviewed_by"],
        "reviewed_at": updated["reviewed_at"],
    }, ensure_ascii=False, sort_keys=True))
    return 0


def _register_stage_catalog(args: argparse.Namespace) -> int:
    engine_response = _read_json(args.engine_stage_list)
    store = ProjectStore(args.private_root)
    catalog = store.register_stage_catalog(args.game_id, engine_response)
    print(json.dumps({
        "status": "registered",
        "game_id": args.game_id,
        "engine_commit": catalog["engine"]["commit"],
        "catalog_sha256": catalog["catalog_sha256"],
        "stage_count": len(catalog["stages"]),
    }, ensure_ascii=False, sort_keys=True))
    return 0


def _register_project(args: argparse.Namespace) -> int:
    manifest = _read_json(args.manifest)
    store = ProjectStore(args.private_root)
    project = store.register(manifest)
    print(json.dumps({
        "status": "registered",
        "game_id": project["game_id"],
        "source_rom_sha256": project["rom"]["sha256"],
    }, ensure_ascii=False, sort_keys=True))
    return 0


def _crc32_file(path: Path) -> str:
    crc = 0
    try:
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                crc = zlib.crc32(chunk, crc)
    except OSError as exc:
        raise CliInputError(f"cannot read ROM file {path}: {exc}") from exc
    return f"{crc & 0xFFFFFFFF:08X}"


def _execute_stage(args: argparse.Namespace) -> int:
    store = ProjectStore(args.private_root)
    manifest = store.get_project(args.game_id)
    pinned_engine = manifest["engine"]
    adapter = SfclocEngineAdapter(
        engine_root=args.engine_root,
        repository=pinned_engine["repository"],
        commit=pinned_engine["commit"],
    )

    engine_catalog_response = adapter.list_stages()
    current_catalog = normalize_stage_catalog(manifest, engine_catalog_response)
    registered_catalog = store.get_stage_catalog(args.game_id)
    if current_catalog != registered_catalog:
        raise CliInputError(
            "installed engine stage catalog differs from the registered project catalog; "
            "review and register the catalog for the exact pinned engine before running stages"
        )

    rom_path = Path(args.rom_path).expanduser().resolve()
    if rom_path.name != manifest["rom"]["file_name"]:
        raise CliInputError(
            f"ROM filename {rom_path.name!r} does not match manifest {manifest['rom']['file_name']!r}"
        )
    try:
        size_bytes = rom_path.stat().st_size
    except OSError as exc:
        raise CliInputError(f"cannot stat ROM file {rom_path}: {exc}") from exc
    if size_bytes != manifest["rom"]["size_bytes"]:
        raise CliInputError(
            f"ROM size {size_bytes} does not match manifest {manifest['rom']['size_bytes']}"
        )
    crc32 = _crc32_file(rom_path)
    if crc32.lower() != manifest["rom"]["crc32"].lower():
        raise CliInputError("ROM CRC32 does not match the registered project manifest")

    configured_workspace = Path(manifest["workspace"]).expanduser()
    if not configured_workspace.is_absolute():
        configured_workspace = Path.cwd() / configured_workspace
    configured_workspace = configured_workspace.resolve()
    requested_workspace = Path(args.workspace).expanduser().resolve()
    if requested_workspace != configured_workspace:
        raise CliInputError(
            f"workspace path {requested_workspace} does not match project manifest {configured_workspace}"
        )

    project = {
        "project_id": args.game_id,
        "source_rom_sha256": manifest["rom"]["sha256"].lower(),
        "game_dir": str(Path(args.game_dir).expanduser().resolve()),
        "rom_path": str(rom_path),
        "workspace": str(requested_workspace),
    }
    inspected = adapter.inspect_project(project)
    if inspected["status"] != "done":
        print(json.dumps({
            "status": "failed",
            "stage_id": args.stage_id,
            "problems": inspected.get("notes", []),
        }, ensure_ascii=False, sort_keys=True))
        return 2

    rom_info = inspected.get("rom_info", {})
    actual_mapper = rom_info.get("mapping")
    expected_mapper = manifest["rom"]["mapper"].lower()
    if expected_mapper != "unknown" and actual_mapper and actual_mapper.lower() != expected_mapper.lower():
        raise CliInputError(
            f"ROM mapper {actual_mapper!r} does not match manifest {manifest['rom']['mapper']!r}"
        )

    state = store.get_state(args.game_id)
    current_record = state["stages"].get(args.stage_id)
    current_status = current_record["status"] if current_record else "pending"
    if current_status == "done":
        raise CliInputError(f"stage {args.stage_id} is already done and immutable")
    if current_status == "running":
        raise CliInputError(f"stage {args.stage_id} is already marked running; inspect its prior attempt first")

    evidence_ids = args.evidence_id or (
        current_record.get("evidence_ids", []) if current_record else []
    )
    if args.stage_id == "emulator" and not evidence_ids:
        raise CliInputError(
            "emulator stage requires at least one reviewed --evidence-id with artifact hashes"
        )
    if evidence_ids:
        EvidenceStore(args.private_root, args.game_id).validate_references(
            evidence_ids,
            require_artifacts=args.stage_id == "emulator",
        )

    if current_status != "ready":
        state = store.transition(
            args.game_id,
            stage_id=args.stage_id,
            next_status="ready",
            engine_commit=pinned_engine["commit"],
            evidence_ids=evidence_ids,
            notes=["Explicit execute-stage request accepted after prerequisite validation."],
        )

    input_hashes = {"source_rom": inspected["rom_sha256"]}
    game_config = Path(project["game_dir"]) / "game.toml"
    if game_config.is_file():
        input_hashes["game_config"] = hashlib.sha256(game_config.read_bytes()).hexdigest()

    store.transition(
        args.game_id,
        stage_id=args.stage_id,
        next_status="running",
        engine_commit=pinned_engine["commit"],
        input_hashes=input_hashes,
        evidence_ids=evidence_ids,
        command=f"sfcloc run_stage {args.stage_id}",
        notes=["Execution started through the pinned platform adapter."],
    )

    result = adapter.run_stage(project, args.stage_id)
    result_status = result.get("status", "failed")
    if result_status not in {
        "done", "failed", "blocked", "waiting", "skipped", "not_implemented"
    }:
        result_status = "failed"
    final_state = store.transition(
        args.game_id,
        stage_id=args.stage_id,
        next_status=result_status,
        engine_commit=pinned_engine["commit"],
        input_hashes=input_hashes,
        output_hashes=result.get("outputs", {}),
        evidence_ids=evidence_ids,
        notes=result.get("notes", []),
        command=f"sfcloc run_stage {args.stage_id}",
    )
    record = final_state["stages"][args.stage_id]
    print(json.dumps({
        "status": record["status"],
        "game_id": args.game_id,
        "stage_id": args.stage_id,
        "source_rom_sha256": manifest["rom"]["sha256"],
        "engine_commit": pinned_engine["commit"],
        "output_hashes": record["output_hashes"],
        "evidence_ids": record["evidence_ids"],
        "notes": record["notes"],
    }, ensure_ascii=False, sort_keys=True))
    if result_status == "done":
        return 0
    if result_status in {"waiting", "skipped", "blocked", "not_implemented"}:
        return 3
    return 2


def _invalidate_stage(args: argparse.Namespace) -> int:
    result = ProjectStore(args.private_root).invalidate_stage(
        args.game_id,
        stage_id=args.stage_id,
        reason=args.reason,
        confirmed=args.confirm,
        occurred_at=args.occurred_at,
    )
    print(json.dumps({
        "status": "invalidated",
        "game_id": result["game_id"],
        "invalidated_stage_ids": result["invalidated_stage_ids"],
        "reason": result["reason"],
        "updated_at": result["updated_at"],
    }, ensure_ascii=False, sort_keys=True))
    return 0


def _transition_stage(args: argparse.Namespace) -> int:
    store = ProjectStore(args.private_root)
    input_hashes = _read_json(args.input_hashes) if args.input_hashes else None
    output_hashes = _read_json(args.output_hashes) if args.output_hashes else None
    state = store.transition(
        args.game_id,
        stage_id=args.stage_id,
        next_status=args.status,
        engine_commit=args.engine_commit,
        input_hashes=input_hashes,
        output_hashes=output_hashes,
        notes=args.note,
        evidence_ids=args.evidence_id,
        command=args.command,
        occurred_at=args.occurred_at,
    )
    record = state["stages"][args.stage_id]
    print(json.dumps({
        "status": record["status"],
        "game_id": state["game_id"],
        "stage_id": args.stage_id,
        "updated_at": state["updated_at"],
    }, ensure_ascii=False, sort_keys=True))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m sfc_platform",
        description="Package and validate SFC localization translation jobs.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    compare = subparsers.add_parser(
        "compare-captures",
        help="Compare baseline and candidate emulator captures with matching provenance and route.",
    )
    compare.add_argument("--baseline-manifest", required=True)
    compare.add_argument("--baseline-artifact-root", required=True)
    compare.add_argument("--candidate-manifest", required=True)
    compare.add_argument("--candidate-artifact-root", required=True)
    compare.add_argument("--report", required=True)
    compare.add_argument("--diff-image", help="Optional private PNG output path; defaults beside --report.")
    compare.set_defaults(handler=_compare_captures)

    acceptance_prepare = subparsers.add_parser(
        "prepare-acceptance-report",
        help="Create a pending or blocked human acceptance record from a technical comparison report.",
    )
    acceptance_prepare.add_argument("--comparison-report", required=True)
    acceptance_prepare.add_argument("--acceptance-id", required=True)
    acceptance_prepare.add_argument("--output", required=True)
    acceptance_prepare.set_defaults(handler=_prepare_acceptance_report)

    acceptance_review = subparsers.add_parser(
        "review-acceptance-report",
        help="Record the human screenshot, VRAM and Traditional Chinese text-legibility review.",
    )
    acceptance_review.add_argument("--acceptance-report", required=True)
    acceptance_review.add_argument("--comparison-report", required=True)
    acceptance_review.add_argument("--reviewer", required=True)
    acceptance_review.add_argument("--decision", required=True, choices=["accepted", "rejected"])
    acceptance_review.add_argument("--screenshot-review", required=True, choices=["passed", "failed"])
    acceptance_review.add_argument("--vram-review", required=True, choices=["passed", "failed"])
    acceptance_review.add_argument("--text-legibility-review", required=True, choices=["passed", "failed"])
    acceptance_review.add_argument("--note", action="append", default=[], help="Repeat for review notes.")
    acceptance_review.add_argument("--reviewed-at", help="Optional ISO-8601 timestamp with timezone.")
    acceptance_review.set_defaults(handler=_review_acceptance_report)

    snes9x_capture = subparsers.add_parser(
        "capture-snes9x-stable-retro",
        help="Start a fresh local Snes9x libretro session and capture its framebuffer.",
    )
    snes9x_capture.add_argument("--private-root", required=True)
    snes9x_capture.add_argument("--game-id", required=True)
    snes9x_capture.add_argument("--tested-rom", required=True)
    snes9x_capture.add_argument("--source-rom-sha256", required=True)
    snes9x_capture.add_argument("--capture-id", required=True)
    snes9x_capture.add_argument("--scene-id", required=True)
    snes9x_capture.add_argument("--artifact-root", required=True)
    snes9x_capture.add_argument("--route-json", help="Optional {route_id, events} JSON for deterministic controller replay.")
    snes9x_capture.add_argument("--settings-file", help="Optional private emulator/core settings snapshot to fingerprint by SHA-256.")
    snes9x_capture.add_argument("--allow-controller-input", action="store_true", help="Explicitly allow route replay.")
    snes9x_capture.set_defaults(handler=_capture_snes9x_stable_retro)

    mesen_capture = subparsers.add_parser(
        "capture-mesen2-diz",
        help="Capture the currently loaded Mesen2-Diz ROM, screenshot, VRAM and CPU/PPU state.",
    )
    mesen_capture.add_argument("--private-root", required=True)
    mesen_capture.add_argument("--game-id", required=True)
    mesen_capture.add_argument("--tested-rom", required=True, help="Exact ROM file currently loaded in Mesen2-Diz.")
    mesen_capture.add_argument("--source-rom-sha256", required=True, help="Registered original source ROM SHA-256.")
    mesen_capture.add_argument("--capture-id", required=True)
    mesen_capture.add_argument("--scene-id", required=True)
    mesen_capture.add_argument("--emulator-version", required=True, help="Mesen2-Diz version shown by the local application.")
    mesen_capture.add_argument("--artifact-root", required=True, help="New/empty private directory for screenshots and dumps.")
    mesen_capture.add_argument("--pipe-name", required=True, help="Mesen2-Diz IPC pipe name.")
    mesen_capture.add_argument("--route-json", help="Optional {route_id, events} JSON for deterministic controller replay.")
    mesen_capture.add_argument("--settings-file", help="Optional private Mesen2 settings snapshot to fingerprint by SHA-256.")
    mesen_capture.add_argument("--allow-controller-input", action="store_true", help="Explicitly allow replay; may advance game state or trigger game save logic.")
    mesen_capture.set_defaults(handler=_capture_mesen2_diz)

    capture_ingest = subparsers.add_parser(
        "ingest-capture",
        help="Verify local emulator capture artifacts and add private candidate evidence.",
    )
    capture_ingest.add_argument("--private-root", required=True)
    capture_ingest.add_argument("--game-id", required=True)
    capture_ingest.add_argument("--manifest", required=True, help="Versioned emulator capture manifest JSON.")
    capture_ingest.add_argument("--artifact-root", required=True, help="Private directory containing capture artifact files.")
    capture_ingest.add_argument("--tested-rom", required=True, help="Exact ROM file loaded in the emulator; hashed but never modified.")
    capture_ingest.set_defaults(handler=_ingest_capture)

    evidence_add = subparsers.add_parser(
        "add-evidence",
        help="Add a candidate/hypothesis evidence record to a private project.",
    )
    evidence_add.add_argument("--private-root", required=True)
    evidence_add.add_argument("--game-id", required=True)
    evidence_add.add_argument("--record", required=True, help="Evidence record JSON.")
    evidence_add.set_defaults(handler=_add_evidence)

    evidence_review = subparsers.add_parser(
        "review-evidence",
        help="Explicitly confirm or reject a candidate/hypothesis evidence record.",
    )
    evidence_review.add_argument("--private-root", required=True)
    evidence_review.add_argument("--game-id", required=True)
    evidence_review.add_argument("--evidence-id", required=True)
    evidence_review.add_argument("--status", required=True, choices=["confirmed", "rejected"])
    evidence_review.add_argument("--reviewed-by", required=True)
    evidence_review.add_argument("--reviewed-at", help="Optional ISO-8601 timestamp with timezone.")
    evidence_review.set_defaults(handler=_review_evidence)

    stage_catalog = subparsers.add_parser(
        "register-stage-catalog",
        help="Register the stage dependency catalog returned by the pinned engine adapter.",
    )
    stage_catalog.add_argument("--private-root", required=True)
    stage_catalog.add_argument("--game-id", required=True)
    stage_catalog.add_argument("--engine-stage-list", required=True, help="JSON from adapter.list_stages().")
    stage_catalog.set_defaults(handler=_register_stage_catalog)

    register = subparsers.add_parser(
        "register-project",
        help="Validate and register a project manifest in a private local directory.",
    )
    register.add_argument("--manifest", required=True, help="Project manifest JSON; contains ROM identity, never ROM bytes.")
    register.add_argument("--private-root", required=True, help="Private local directory outside the public repository.")
    register.set_defaults(handler=_register_project)

    execute = subparsers.add_parser(
        "execute-stage",
        help="Verify the project ROM and run one stage through the pinned engine adapter.",
    )
    execute.add_argument("--private-root", required=True)
    execute.add_argument("--game-id", required=True)
    execute.add_argument("--engine-root", required=True, help="Local clean checkout of the pinned engine repository.")
    execute.add_argument("--game-dir", required=True, help="Private game configuration directory containing game.toml.")
    execute.add_argument("--rom-path", required=True, help="Original source ROM; it is verified and never modified.")
    execute.add_argument("--workspace", required=True, help="Private engine working directory.")
    execute.add_argument("--stage-id", required=True)
    execute.add_argument(
        "--evidence-id",
        action="append",
        default=[],
        help="Attach an existing confirmed evidence record; repeat for multiple IDs.",
    )
    execute.set_defaults(handler=_execute_stage)

    invalidate = subparsers.add_parser(
        "invalidate-stage",
        help="Explicitly invalidate a stage and its recorded downstream dependents.",
    )
    invalidate.add_argument("--private-root", required=True)
    invalidate.add_argument("--game-id", required=True)
    invalidate.add_argument("--stage-id", required=True)
    invalidate.add_argument("--reason", required=True, help="Why the upstream result is no longer valid.")
    invalidate.add_argument("--confirm", action="store_true", required=True)
    invalidate.add_argument("--occurred-at", help="Optional ISO-8601 timestamp with timezone.")
    invalidate.set_defaults(handler=_invalidate_stage)

    transition = subparsers.add_parser(
        "transition-stage",
        help="Apply one validated stage-state transition to a registered project.",
    )
    transition.add_argument("--private-root", required=True)
    transition.add_argument("--game-id", required=True)
    transition.add_argument("--stage-id", required=True)
    transition.add_argument("--status", required=True, choices=[
        "ready", "running", "done", "failed", "blocked", "waiting", "skipped", "not_implemented"
    ])
    transition.add_argument("--engine-commit", required=True)
    transition.add_argument("--input-hashes", help="JSON object of input paths to SHA-256 hashes.")
    transition.add_argument("--output-hashes", help="JSON object of output paths to SHA-256 hashes.")
    transition.add_argument("--note", action="append", default=[], help="Repeat for multiple notes.")
    transition.add_argument("--evidence-id", action="append", default=[], help="Repeat for multiple evidence IDs.")
    transition.add_argument("--command", default="")
    transition.add_argument("--occurred-at", help="Optional ISO-8601 timestamp with timezone.")
    transition.set_defaults(handler=_transition_stage)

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
    except (CliInputError, TranslationGatewayError, ProjectStoreError, EvidenceStoreError, CaptureIntakeError, AcceptanceError, MesenCaptureError, Snes9xCaptureError, CaptureComparisonError, StageCatalogError, OSError, ValueError, TypeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
