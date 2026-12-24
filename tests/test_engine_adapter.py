"""Contract tests for the platform-to-sfcloc boundary."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import zlib
import unittest
from unittest.mock import patch
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

from sfc_platform.engine import SfclocEngineAdapter
from sfc_platform.state import ProjectStore, ProjectStoreError
from sfc_platform.evidence import EvidenceStore
from sfc_platform.cli import main as platform_main
from sfc_platform.translation import (
    build_translation_result,
    package_engine_export,
    validate_translation_result,
)


ENGINE_REPOSITORY = "sierbttoto/sfc-localization-harness-ci"
ENGINE_COMMIT = "5c212c2f27583024f18d13d679ee508bfc158010"


def synthetic_lorom() -> bytes:
    """Build a 64 KiB synthetic LoROM with a valid internal header/checksum."""
    rom = bytearray(b"\xff" * 0x10000)
    header = 0x7FC0
    title = b"SYNTHETIC FIXTURE"
    rom[header:header + 21] = title.ljust(21, b" ")
    rom[header + 0x15] = 0x20
    rom[header + 0x16] = 0x00
    rom[header + 0x17] = 0x06
    rom[header + 0x18] = 0x00
    rom[header + 0x19] = 0x01
    rom[header + 0x1B] = 0x00
    rom[header + 0x3A:header + 0x3C] = (0x8010).to_bytes(2, "little")
    rom[header + 0x3C:header + 0x3E] = (0x8000).to_bytes(2, "little")
    rom[header + 0x1C:header + 0x20] = b"\xff\xff\x00\x00"
    checksum = sum(rom) & 0xFFFF
    complement = checksum ^ 0xFFFF
    rom[header + 0x1C:header + 0x1E] = complement.to_bytes(2, "little")
    rom[header + 0x1E:header + 0x20] = checksum.to_bytes(2, "little")
    return bytes(rom)


class AdapterUnitTests(unittest.TestCase):
    def test_missing_engine_checkout_fails_closed(self):
        adapter = SfclocEngineAdapter(
            Path(tempfile.gettempdir()) / "sfcloc-engine-does-not-exist",
            ENGINE_REPOSITORY, ENGINE_COMMIT,
        )
        result = adapter.doctor()
        self.assertEqual(result["status"], "failed")
        self.assertIn("not found", result["notes"][0])
        self.assertEqual(result["engine"]["commit"], ENGINE_COMMIT)

    def test_invalid_commit_pin_fails_closed(self):
        adapter = SfclocEngineAdapter(
            Path(tempfile.gettempdir()), ENGINE_REPOSITORY, "main",
        )
        result = adapter.list_stages()
        self.assertEqual(result["status"], "failed")
        self.assertIn("full 40-character SHA", result["notes"][0])


class PinnedEngineIntegrationTests(unittest.TestCase):
    """Runs only in CI, where the exact public engine checkout is supplied."""

    def test_synthetic_rom_identify_analyze_and_truthful_not_implemented_state(self):
        engine_root_value = os.environ.get("SFCLOC_ENGINE_ROOT")
        if not engine_root_value:
            self.skipTest("SFCLOC_ENGINE_ROOT is not configured")
        engine_root = Path(engine_root_value).resolve()
        adapter = SfclocEngineAdapter(
            engine_root, ENGINE_REPOSITORY, ENGINE_COMMIT,
        )

        doctor = adapter.doctor()
        self.assertEqual(doctor["status"], "done", doctor["notes"])
        self.assertEqual(doctor["engine"]["version"], "0.1.0")
        stage_list = adapter.list_stages()
        self.assertEqual(stage_list["status"], "done")
        self.assertIn("locate_text", {row["id"] for row in stage_list["stages"]})

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            game_dir = root / "game"
            workspace = root / "workspace"
            game_dir.mkdir()
            rom_path = root / "synthetic-only.sfc"
            original = synthetic_lorom()
            rom_path.write_bytes(original)
            rom_path.chmod(0o444)
            digest = hashlib.sha256(original).hexdigest()
            (game_dir / "game.toml").write_text(
                '[game]\nid = "synthetic-fixture"\ntitle = "Synthetic Fixture"\n'
                f'\n[rom]\nsha256 = "{digest}"\n',
                encoding="utf-8",
            )
            project = {
                "project_id": "synthetic-fixture",
                "source_rom_sha256": digest,
                "game_dir": str(game_dir),
                "rom_path": str(rom_path),
                "workspace": str(workspace),
            }

            inspected = adapter.inspect_project(project)
            self.assertEqual(inspected["status"], "done", inspected["notes"])
            self.assertEqual(inspected["rom_sha256"], digest)
            self.assertEqual(inspected["rom_info"]["mapping"], "lorom")

            identified = adapter.run_stage(project, "identify")
            self.assertEqual(identified["status"], "done", identified["notes"])
            self.assertEqual(identified["stage_id"], "identify")
            self.assertTrue(identified["outputs"])

            analyzed = adapter.run_stage(project, "analyze")
            self.assertEqual(analyzed["status"], "done", analyzed["notes"])
            self.assertIn("rom_info.json", " ".join(analyzed["outputs"].keys()))

            located = adapter.run_stage(project, "locate_text")
            self.assertEqual(located["status"], "not_implemented")
            self.assertNotEqual(located["status"], "done")

            state = adapter.get_state(project)
            self.assertEqual(state["status"], "done")
            stages = state["state"]["stages"]
            self.assertEqual(stages["identify"]["status"], "done")
            self.assertEqual(stages["analyze"]["status"], "done")
            self.assertEqual(stages["locate_text"]["status"], "not_implemented")
            self.assertEqual(hashlib.sha256(rom_path.read_bytes()).hexdigest(), digest)
            self.assertEqual(rom_path.stat().st_mode & 0o222, 0)

    def test_missing_python_interpreter_fails_closed(self):
        engine_root_value = os.environ.get("SFCLOC_ENGINE_ROOT")
        if not engine_root_value:
            self.skipTest("SFCLOC_ENGINE_ROOT is not configured")
        adapter = SfclocEngineAdapter(
            Path(engine_root_value).resolve(),
            ENGINE_REPOSITORY,
            ENGINE_COMMIT,
            python_executable=str(Path(tempfile.gettempdir()) / "python-that-does-not-exist"),
        )
        result = adapter.doctor()
        self.assertEqual(result["status"], "failed")
        self.assertTrue(any("could not run" in note for note in result["notes"]))

    def test_missing_optional_font_libraries_are_reported_without_failing_doctor(self):
        engine_root_value = os.environ.get("SFCLOC_ENGINE_ROOT")
        if not engine_root_value:
            self.skipTest("SFCLOC_ENGINE_ROOT is not configured")
        engine_root = Path(engine_root_value).resolve()

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            empty_path = root / "empty-bin"
            empty_path.mkdir()
            wrapper = root / "python-without-site-packages"
            wrapper.write_text(
                "#!/bin/sh\nexec " + sys.executable + " -S \"$@\"\n",
                encoding="utf-8",
            )
            wrapper.chmod(0o755)
            adapter = SfclocEngineAdapter(
                engine_root,
                ENGINE_REPOSITORY,
                ENGINE_COMMIT,
                python_executable=str(wrapper),
            )
            # Validate the engine checkout while Git is reachable. The isolated
            # child interpreter then runs with no PATH entries or site packages.
            identity = adapter._identity()
            adapter._identity = lambda: identity

            with patch.dict(os.environ, {"PATH": str(empty_path), "SFCLOC_MESEN_AGENT": ""}):
                result = adapter.doctor()
            self.assertEqual(result["status"], "done", result["notes"])
            optional = result["optional_tools"]
            self.assertFalse(optional["pillow"])
            self.assertFalse(optional["fonttools"])
            self.assertFalse(optional["asar"])
            self.assertFalse(optional["flips"])
            self.assertFalse(optional["mesen_agent"])

    def test_missing_mesen_agent_remains_skipped(self):
        engine_root_value = os.environ.get("SFCLOC_ENGINE_ROOT")
        if not engine_root_value:
            self.skipTest("SFCLOC_ENGINE_ROOT is not configured")
        adapter = SfclocEngineAdapter(
            Path(engine_root_value).resolve(), ENGINE_REPOSITORY, ENGINE_COMMIT,
        )
        # Verify the pin before hiding PATH; then isolate the subprocess from any
        # optional assembler, patcher or emulator binaries on the runner.
        identity = adapter._identity()
        adapter._identity = lambda: identity

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            empty_path = root / "empty-bin"
            empty_path.mkdir()
            game_dir = root / "game"
            workspace = root / "workspace"
            game_dir.mkdir()
            rom_path = root / "synthetic-only.sfc"
            original = synthetic_lorom()
            rom_path.write_bytes(original)
            digest = hashlib.sha256(original).hexdigest()
            (game_dir / "game.toml").write_text(
                f'''[game]
id = "synthetic-fixture"

[rom]
sha256 = "{digest}"

[emulator]
lua = ["scripts/acceptance.lua"]
''',
                encoding="utf-8",
            )
            project = {
                "project_id": "synthetic-fixture",
                "source_rom_sha256": digest,
                "game_dir": str(game_dir),
                "rom_path": str(rom_path),
                "workspace": str(workspace),
            }
            workspace.mkdir()
            (workspace / "state.json").write_text(json.dumps({
                "game": "synthetic-fixture",
                "stages": {"qa": {"status": "done"}},
            }), encoding="utf-8")

            with patch.dict(os.environ, {"PATH": str(empty_path), "SFCLOC_MESEN_AGENT": ""}):
                diagnosis = adapter.doctor(project)
                optional = diagnosis["optional_tools"]
                self.assertFalse(optional["asar"])
                self.assertFalse(optional["flips"])
                self.assertFalse(optional["mesen_agent"])

                result = adapter.run_stage(project, "emulator")
                self.assertEqual(result["status"], "skipped")
                self.assertIn("NOT performed", result["notes"][0])

            self.assertEqual(hashlib.sha256(rom_path.read_bytes()).hexdigest(), digest)

    def test_real_pinned_engine_catalog_gates_actual_stage_dependencies(self):
        engine_root_value = os.environ.get("SFCLOC_ENGINE_ROOT")
        if not engine_root_value:
            self.skipTest("SFCLOC_ENGINE_ROOT is not configured")
        adapter = SfclocEngineAdapter(
            Path(engine_root_value).resolve(), ENGINE_REPOSITORY, ENGINE_COMMIT,
        )
        catalog_response = adapter.list_stages()
        self.assertEqual(catalog_response["status"], "done", catalog_response["notes"])
        by_id = {row["id"]: row for row in catalog_response["stages"]}
        self.assertIn("locate_text", by_id)
        self.assertIn("analyze", by_id["locate_text"]["requires"])

        original = synthetic_lorom()
        digest = hashlib.sha256(original).hexdigest()
        manifest = {
            "schema_version": 1,
            "game_id": "engine-catalog-fixture",
            "title": "Pinned Engine Catalog Fixture",
            "source_language": "ja-JP",
            "target_language": "zh-Hant-TW",
            "rom": {
                "file_name": "synthetic-only.sfc",
                "size_bytes": len(original),
                "crc32": f"{zlib.crc32(original) & 0xFFFFFFFF:08X}",
                "sha256": digest,
                "mapper": "LoROM",
            },
            "engine": {
                "repository": ENGINE_REPOSITORY,
                "commit": ENGINE_COMMIT,
                "engine_name": "sfcloc",
            },
            "workspace": "./private-workspace/engine-catalog-fixture",
        }
        with tempfile.TemporaryDirectory() as temp:
            store = ProjectStore(Path(temp) / "private-projects")
            store.register(manifest)
            registered = store.register_stage_catalog(
                manifest["game_id"], catalog_response,
            )
            self.assertEqual(registered["engine"]["commit"], ENGINE_COMMIT)
            self.assertEqual(registered["catalog_sha256"], store.get_stage_catalog(
                manifest["game_id"]
            )["catalog_sha256"])

            with self.assertRaisesRegex(
                ProjectStoreError, "requires done prerequisites: analyze"
            ):
                store.transition(
                    manifest["game_id"],
                    stage_id="locate_text",
                    next_status="ready",
                    engine_commit=ENGINE_COMMIT,
                )

            def complete(stage_id: str, stamp: str):
                store.transition(
                    manifest["game_id"], stage_id=stage_id, next_status="ready",
                    engine_commit=ENGINE_COMMIT, occurred_at=stamp,
                )
                store.transition(
                    manifest["game_id"], stage_id=stage_id, next_status="running",
                    engine_commit=ENGINE_COMMIT,
                    input_hashes={"source_rom": digest}, occurred_at=stamp,
                )
                store.transition(
                    manifest["game_id"], stage_id=stage_id, next_status="done",
                    engine_commit=ENGINE_COMMIT,
                    input_hashes={"source_rom": digest}, occurred_at=stamp,
                )

            complete("identify", "2026-12-24T05:10:00Z")
            with self.assertRaisesRegex(
                ProjectStoreError, "requires done prerequisites: analyze"
            ):
                store.transition(
                    manifest["game_id"],
                    stage_id="locate_text",
                    next_status="ready",
                    engine_commit=ENGINE_COMMIT,
                )
            complete("analyze", "2026-12-24T05:11:00Z")
            updated = store.transition(
                manifest["game_id"],
                stage_id="locate_text",
                next_status="ready",
                engine_commit=ENGINE_COMMIT,
                occurred_at="2026-12-24T05:12:00Z",
            )
            self.assertEqual(updated["stages"]["identify"]["status"], "done")
            self.assertEqual(updated["stages"]["analyze"]["status"], "done")
            self.assertEqual(updated["stages"]["locate_text"]["status"], "ready")

    def test_execute_stage_cli_runs_pinned_engine_and_enforces_real_prerequisites(self):
        engine_root_value = os.environ.get("SFCLOC_ENGINE_ROOT")
        if not engine_root_value:
            self.skipTest("SFCLOC_ENGINE_ROOT is not configured")
        engine_root = Path(engine_root_value).resolve()
        adapter = SfclocEngineAdapter(
            engine_root, ENGINE_REPOSITORY, ENGINE_COMMIT,
        )
        stage_response = adapter.list_stages()
        self.assertEqual(stage_response["status"], "done", stage_response["notes"])

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            private_root = root / "private-projects"
            game_dir = root / "game-config"
            workspace = root / "engine-workspace"
            game_dir.mkdir()
            rom_path = root / "synthetic-only.sfc"
            original = synthetic_lorom()
            rom_path.write_bytes(original)
            digest = hashlib.sha256(original).hexdigest()
            crc = f"{zlib.crc32(original) & 0xFFFFFFFF:08X}"
            (game_dir / "game.toml").write_text(
                f'''[game]
id = "execute-stage-fixture"
title = "Execute Stage Fixture"

[rom]
sha256 = "{digest}"
''',
                encoding="utf-8",
            )
            manifest = {
                "schema_version": 1,
                "game_id": "execute-stage-fixture",
                "title": "Execute Stage Fixture",
                "source_language": "ja-JP",
                "target_language": "zh-Hant-TW",
                "rom": {
                    "file_name": rom_path.name,
                    "size_bytes": len(original),
                    "crc32": crc,
                    "sha256": digest,
                    "mapper": "LoROM",
                },
                "engine": {
                    "repository": ENGINE_REPOSITORY,
                    "commit": ENGINE_COMMIT,
                    "engine_name": "sfcloc",
                },
                "workspace": str(workspace),
            }
            manifest_path = root / "project.json"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            stage_list_path = root / "engine-stage-list.json"
            stage_list_path.write_text(json.dumps(stage_response), encoding="utf-8")

            self.assertEqual(platform_main([
                "register-project",
                "--manifest", str(manifest_path),
                "--private-root", str(private_root),
            ]), 0)
            self.assertEqual(platform_main([
                "register-stage-catalog",
                "--private-root", str(private_root),
                "--game-id", manifest["game_id"],
                "--engine-stage-list", str(stage_list_path),
            ]), 0)

            common = [
                "execute-stage",
                "--private-root", str(private_root),
                "--game-id", manifest["game_id"],
                "--engine-root", str(engine_root),
                "--game-dir", str(game_dir),
                "--rom-path", str(rom_path),
                "--workspace", str(workspace),
            ]

            wrong_workspace_error = StringIO()
            wrong_workspace_command = list(common)
            wrong_workspace_command[wrong_workspace_command.index("--workspace") + 1] = str(root / "unregistered-workspace")
            with redirect_stderr(wrong_workspace_error):
                wrong_workspace_code = platform_main(
                    wrong_workspace_command + ["--stage-id", "identify"]
                )
            self.assertEqual(wrong_workspace_code, 2)
            self.assertIn("does not match project manifest", wrong_workspace_error.getvalue())
            self.assertEqual(
                ProjectStore(private_root).get_state(manifest["game_id"])["stages"],
                {},
            )

            identify_output = StringIO()
            with redirect_stdout(identify_output):
                identify_code = platform_main(common + ["--stage-id", "identify"])
            self.assertEqual(identify_code, 0, identify_output.getvalue())
            identify_state = ProjectStore(private_root).get_state(manifest["game_id"])
            self.assertEqual(identify_state["stages"]["identify"]["status"], "done")

            blocked_error = StringIO()
            with redirect_stderr(blocked_error):
                blocked_code = platform_main(common + ["--stage-id", "extract"])
            self.assertEqual(blocked_code, 2)
            self.assertIn("requires done prerequisites: analyze", blocked_error.getvalue())

            evidence_store = EvidenceStore(private_root, manifest["game_id"])
            evidence_store.add({
                "schema_version": 1,
                "evidence_id": "synthetic-execution-evidence",
                "game_id": manifest["game_id"],
                "source_rom_sha256": digest,
                "status": "candidate",
                "claim": "Synthetic integration-test evidence metadata.",
                "method": "synthetic integration test fixture",
                "tool": {"name": "platform-ci-test", "version": "1.0"},
                "created_at": "2026-12-24T06:00:00Z",
                "artifact_hashes": {"synthetic-evidence.json": "b" * 64},
            })
            evidence_store.review(
                "synthetic-execution-evidence",
                status="confirmed",
                reviewed_by="synthetic-ci-reviewer",
                reviewed_at="2026-12-24T06:01:00Z",
            )
            analyze_output = StringIO()
            with redirect_stdout(analyze_output):
                analyze_code = platform_main(common + [
                    "--stage-id", "analyze",
                    "--evidence-id", "synthetic-execution-evidence",
                ])
            self.assertEqual(analyze_code, 0, analyze_output.getvalue())
            state = ProjectStore(private_root).get_state(manifest["game_id"])
            self.assertEqual(state["stages"]["analyze"]["status"], "done")
            self.assertEqual(
                state["stages"]["analyze"]["evidence_ids"],
                ["synthetic-execution-evidence"],
            )

            codec_output = StringIO()
            with redirect_stdout(codec_output):
                codec_code = platform_main(common + ["--stage-id", "analyze_codecs"])
            self.assertEqual(codec_code, 3, codec_output.getvalue())
            final_state = ProjectStore(private_root).get_state(manifest["game_id"])
            self.assertEqual(final_state["stages"]["analyze_codecs"]["status"], "not_implemented")
            self.assertEqual(
                hashlib.sha256(rom_path.read_bytes()).hexdigest(),
                digest,
            )

    def test_translation_job_export_and_result_validation(self):
        engine_root_value = os.environ.get("SFCLOC_ENGINE_ROOT")
        if not engine_root_value:
            self.skipTest("SFCLOC_ENGINE_ROOT is not configured")
        adapter = SfclocEngineAdapter(
            Path(engine_root_value).resolve(), ENGINE_REPOSITORY, ENGINE_COMMIT,
        )
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            game_dir = root / "game"
            workspace = root / "workspace"
            game_dir.mkdir()
            rom_path = root / "synthetic-only.sfc"
            original = synthetic_lorom()
            rom_path.write_bytes(original)
            digest = hashlib.sha256(original).hexdigest()
            (game_dir / "game.toml").write_text(
                """[game]
id = "synthetic-fixture"
""",
                encoding="utf-8",
            )
            project = {
                "project_id": "synthetic-fixture",
                "source_rom_sha256": digest,
                "game_dir": str(game_dir),
                "rom_path": str(rom_path),
                "workspace": str(workspace),
                "source_language": "ja-JP",
                "target_language": "zh-Hant-TW",
            }

            batch_dir = workspace / "text" / "batches"
            batch_dir.mkdir(parents=True)
            batch = {
                "batch_id": "0000",
                "instructions": "Translate into Taiwanese Traditional Chinese.",
                "glossary": {"あい": "愛"},
                "items": [{"id": "msg:001", "ja": "あい<END>",
                           "max_cells": 10, "max_bytes": 16}],
            }
            batch_file = batch_dir / "batch_0000.json"
            batch_file.write_text(json.dumps(batch, ensure_ascii=False), encoding="utf-8")

            exported = adapter.export_translation_jobs(project)
            self.assertEqual(exported["status"], "done", exported["notes"])
            self.assertEqual(len(exported["jobs"]), 1)
            self.assertEqual(exported["jobs"][0]["content"], batch)
            self.assertEqual(
                exported["jobs"][0]["sha256"],
                hashlib.sha256(batch_file.read_bytes()).hexdigest(),
            )

            packaged = package_engine_export(project, exported["engine"], exported)
            self.assertEqual(packaged["status"], "done")
            self.assertEqual(len(packaged["jobs"]), 1)
            job = packaged["jobs"][0]
            self.assertEqual(job["engine_batch_file_sha256"], exported["jobs"][0]["sha256"])

            response_rows = [{"id": "msg:001", "zh": "愛<END>"}]
            accepted = adapter.validate_translation_results(
                project, job["batch"], response_rows,
            )
            self.assertEqual(accepted["status"], "done", accepted["notes"])
            self.assertEqual(accepted["accepted"], {"msg:001": "愛<END>"})
            envelope = build_translation_result(job, response_rows)
            report = validate_translation_result(job, envelope, accepted)
            self.assertEqual(report["status"], "done", report["problems"])
            self.assertEqual(report["accepted"], accepted["accepted"])

            rejected = adapter.validate_translation_results(
                project, batch, [{"id": "msg:001", "zh": "愛"}],
            )
            self.assertEqual(rejected["status"], "failed")
            self.assertTrue(any("control-code-mismatch" in issue
                                for issue in rejected["problems"]))

    def test_bps_verification_checks_base_and_target_hashes(self):
        engine_root_value = os.environ.get("SFCLOC_ENGINE_ROOT")
        if not engine_root_value:
            self.skipTest("SFCLOC_ENGINE_ROOT is not configured")
        engine_root = Path(engine_root_value).resolve()
        adapter = SfclocEngineAdapter(
            engine_root, ENGINE_REPOSITORY, ENGINE_COMMIT,
        )
        # Build the fixture patch with the exact pinned engine implementation.
        sys.path.insert(0, str(engine_root / "nextgen"))
        try:
            from sfcloc.patch import create_bps
        finally:
            sys.path.pop(0)

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            game_dir = root / "game"
            game_dir.mkdir()
            original = synthetic_lorom()
            rom_path = root / "synthetic-only.sfc"
            rom_path.write_bytes(original)
            rom_path.chmod(0o444)
            digest = hashlib.sha256(original).hexdigest()
            (game_dir / "game.toml").write_text(
                """[game]
id = "synthetic-fixture"
""",
                encoding="utf-8",
            )
            project = {
                "project_id": "synthetic-fixture",
                "source_rom_sha256": digest,
                "game_dir": str(game_dir),
                "rom_path": str(rom_path),
                "workspace": str(root / "workspace"),
            }

            target = bytearray(original)
            target[0x100:0x104] = b"TEST"
            target_bytes = bytes(target)
            target_sha = hashlib.sha256(target_bytes).hexdigest()
            patch_path = root / "synthetic-only.bps"
            patch_path.write_bytes(create_bps(original, target_bytes))

            verified = adapter.verify_patch(project, patch_path, target_sha)
            self.assertEqual(verified["status"], "done", verified["notes"])
            self.assertTrue(verified["verified"])
            self.assertEqual(verified["base_rom_sha256"], digest)
            self.assertEqual(verified["actual_target_sha256"], target_sha)
            self.assertEqual(
                verified["patch_sha256"],
                hashlib.sha256(patch_path.read_bytes()).hexdigest(),
            )

            wrong_target = adapter.verify_patch(project, patch_path, "0" * 64)
            self.assertEqual(wrong_target["status"], "failed")
            self.assertFalse(wrong_target["verified"])

            altered_base = root / "wrong-base.sfc"
            altered = bytearray(original)
            altered[0x200] ^= 0x01
            altered_base.write_bytes(altered)
            wrong_base = adapter.verify_patch(
                project, patch_path, target_sha, base_rom_path=altered_base,
            )
            self.assertEqual(wrong_base["status"], "failed")
            self.assertIn("base ROM SHA-256", wrong_base["notes"][0])
            self.assertEqual(hashlib.sha256(rom_path.read_bytes()).hexdigest(), digest)

    def test_source_hash_mismatch_blocks_inspection(self):
        engine_root_value = os.environ.get("SFCLOC_ENGINE_ROOT")
        if not engine_root_value:
            self.skipTest("SFCLOC_ENGINE_ROOT is not configured")
        adapter = SfclocEngineAdapter(
            Path(engine_root_value).resolve(), ENGINE_REPOSITORY, ENGINE_COMMIT,
        )
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            game_dir = root / "game"
            game_dir.mkdir()
            rom_path = root / "synthetic-only.sfc"
            rom_path.write_bytes(synthetic_lorom())
            (game_dir / "game.toml").write_text(
                '[game]\nid = "synthetic-fixture"\n', encoding="utf-8"
            )
            project = {
                "project_id": "synthetic-fixture",
                "source_rom_sha256": "0" * 64,
                "game_dir": str(game_dir),
                "rom_path": str(rom_path),
                "workspace": str(root / "workspace"),
            }
            result = adapter.inspect_project(project)
            self.assertEqual(result["status"], "failed")
            self.assertIn("does not match", result["notes"][0])


if __name__ == "__main__":
    unittest.main()
