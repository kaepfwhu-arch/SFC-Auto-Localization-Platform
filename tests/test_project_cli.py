"""CLI tests for private project registration and stage transitions."""
from __future__ import annotations

import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

from sfc_platform.cli import main
from sfc_platform.state import ProjectStore


ENGINE_COMMIT = "5c212c2f27583024f18d13d679ee508bfc158010"
ROM_SHA = "a" * 64
MANIFEST = {
    "schema_version": 1,
    "game_id": "cli-project",
    "title": "CLI Synthetic Project",
    "source_language": "ja-JP",
    "target_language": "zh-Hant-TW",
    "rom": {
        "file_name": "synthetic-only.sfc",
        "size_bytes": 65536,
        "crc32": "00000000",
        "sha256": ROM_SHA,
        "mapper": "LoROM",
    },
    "engine": {
        "repository": "sierbttoto/sfc-localization-harness-ci",
        "commit": ENGINE_COMMIT,
    },
    "workspace": "./private-workspace/cli-project",
}
STAGE_LIST = {
    "status": "done",
    "engine": {
        "name": "sfcloc",
        "version": "0.1.0",
        "repository": "sierbttoto/sfc-localization-harness-ci",
        "commit": ENGINE_COMMIT,
    },
    "stages": [
        {"id": "identify", "requires": [], "description": "Identify ROM"},
        {"id": "analyze", "requires": [], "description": "Analyze ROM"},
        {"id": "extract", "requires": ["analyze"], "description": "Extract text"},
    ],
}



def write_json(path: Path, value) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


class ProjectCliTests(unittest.TestCase):
    def test_register_project_cli_writes_only_manifest_and_state_metadata(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            manifest = write_json(root / "manifest.json", MANIFEST)
            private_root = root / "private-projects"
            stdout = StringIO()
            with redirect_stdout(stdout):
                code = main([
                    "register-project",
                    "--manifest", str(manifest),
                    "--private-root", str(private_root),
                ])

            self.assertEqual(code, 0, stdout.getvalue())
            project_dir = private_root / MANIFEST["game_id"]
            self.assertEqual(
                sorted(path.name for path in project_dir.iterdir()),
                ["project.json", "state.json"],
            )
            self.assertEqual(
                ProjectStore(private_root).get_state(MANIFEST["game_id"])["stages"],
                {},
            )
            self.assertFalse((project_dir / "synthetic-only.sfc").exists())

    def test_transition_stage_cli_requires_hashes_and_persists_state(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            manifest = write_json(root / "manifest.json", MANIFEST)
            private_root = root / "private-projects"
            code = main([
                "register-project",
                "--manifest", str(manifest),
                "--private-root", str(private_root),
            ])
            self.assertEqual(code, 0)
            stage_list_path = write_json(root / "engine-stages.json", STAGE_LIST)
            self.assertEqual(main([
                "register-stage-catalog",
                "--private-root", str(private_root),
                "--game-id", MANIFEST["game_id"],
                "--engine-stage-list", str(stage_list_path),
            ]), 0)

            common = [
                "transition-stage",
                "--private-root", str(private_root),
                "--game-id", MANIFEST["game_id"],
                "--stage-id", "analyze",
                "--engine-commit", ENGINE_COMMIT,
            ]
            self.assertEqual(main(common + [
                "--status", "ready",
                "--occurred-at", "2026-12-24T02:00:00Z",
            ]), 0)

            input_hashes = write_json(root / "inputs.json", {"source_rom": ROM_SHA})
            self.assertEqual(main(common + [
                "--status", "running",
                "--input-hashes", str(input_hashes),
                "--occurred-at", "2026-12-24T02:01:00Z",
            ]), 0)

            output_hashes = write_json(root / "outputs.json", {"analysis/rom_info.json": "b" * 64})
            self.assertEqual(main(common + [
                "--status", "done",
                "--input-hashes", str(input_hashes),
                "--output-hashes", str(output_hashes),
                "--note", "Synthetic analysis passed.",
                "--occurred-at", "2026-12-24T02:02:00Z",
            ]), 0)
            state = ProjectStore(private_root).get_state(MANIFEST["game_id"])
            self.assertEqual(state["stages"]["analyze"]["status"], "done")
            self.assertEqual(state["stages"]["analyze"]["output_hashes"]["analysis/rom_info.json"], "b" * 64)

    def test_register_stage_catalog_and_block_dependent_stage(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            private_root = root / "private-projects"
            manifest = write_json(root / "manifest.json", MANIFEST)
            self.assertEqual(main([
                "register-project",
                "--manifest", str(manifest),
                "--private-root", str(private_root),
            ]), 0)
            stage_list_path = write_json(root / "engine-stages.json", STAGE_LIST)
            output = StringIO()
            with redirect_stdout(output):
                code = main([
                    "register-stage-catalog",
                    "--private-root", str(private_root),
                    "--game-id", MANIFEST["game_id"],
                    "--engine-stage-list", str(stage_list_path),
                ])
            self.assertEqual(code, 0, output.getvalue())
            catalog = ProjectStore(private_root).get_stage_catalog(MANIFEST["game_id"])
            self.assertEqual(catalog["engine"]["commit"], ENGINE_COMMIT)
            self.assertEqual(len(catalog["stages"]), 3)

            stderr = StringIO()
            with redirect_stderr(stderr):
                blocked = main([
                    "transition-stage",
                    "--private-root", str(private_root),
                    "--game-id", MANIFEST["game_id"],
                    "--stage-id", "extract",
                    "--status", "ready",
                    "--engine-commit", ENGINE_COMMIT,
                ])
            self.assertEqual(blocked, 2)
            self.assertIn("requires done prerequisites: analyze", stderr.getvalue())

    def test_invalidate_stage_cli_cascades_after_explicit_confirmation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            private_root = root / "private-projects"
            ProjectStore(private_root).register(MANIFEST)
            ProjectStore(private_root).register_stage_catalog(
                MANIFEST["game_id"],
                {
                    **STAGE_LIST,
                    "stages": [
                        {"id": "analyze", "requires": [], "description": "Analyze"},
                        {"id": "extract", "requires": ["analyze"], "description": "Extract"},
                    ],
                },
            )
            store = ProjectStore(private_root)
            for stage_id, stamp in (
                ("analyze", "2026-12-24T03:00:00Z"),
                ("extract", "2026-12-24T03:01:00Z"),
            ):
                store.transition(
                    MANIFEST["game_id"], stage_id=stage_id, next_status="ready",
                    engine_commit=ENGINE_COMMIT, occurred_at=stamp,
                )
                store.transition(
                    MANIFEST["game_id"], stage_id=stage_id, next_status="running",
                    engine_commit=ENGINE_COMMIT,
                    input_hashes={"source_rom": ROM_SHA}, occurred_at=stamp,
                )
                store.transition(
                    MANIFEST["game_id"], stage_id=stage_id, next_status="done",
                    engine_commit=ENGINE_COMMIT,
                    input_hashes={"source_rom": ROM_SHA}, occurred_at=stamp,
                )

            output = StringIO()
            with redirect_stdout(output):
                code = main([
                    "invalidate-stage",
                    "--private-root", str(private_root),
                    "--game-id", MANIFEST["game_id"],
                    "--stage-id", "analyze",
                    "--reason", "upstream parser changed",
                    "--confirm",
                    "--occurred-at", "2026-12-24T03:02:00Z",
                ])
            self.assertEqual(code, 0, output.getvalue())
            self.assertEqual(
                ProjectStore(private_root).get_state(MANIFEST["game_id"])["stages"]["extract"]["status"],
                "invalidated",
            )
            self.assertIn("analyze", output.getvalue())
            self.assertIn("extract", output.getvalue())

    def test_transition_stage_cli_rejects_illegal_direct_completion(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            manifest = write_json(root / "manifest.json", MANIFEST)
            private_root = root / "private-projects"
            self.assertEqual(main([
                "register-project",
                "--manifest", str(manifest),
                "--private-root", str(private_root),
            ]), 0)
            stage_list_path = write_json(root / "engine-stages.json", STAGE_LIST)
            self.assertEqual(main([
                "register-stage-catalog",
                "--private-root", str(private_root),
                "--game-id", MANIFEST["game_id"],
                "--engine-stage-list", str(stage_list_path),
            ]), 0)

            stderr = StringIO()
            with redirect_stderr(stderr):
                code = main([
                    "transition-stage",
                    "--private-root", str(private_root),
                    "--game-id", MANIFEST["game_id"],
                    "--stage-id", "analyze",
                    "--status", "done",
                    "--engine-commit", ENGINE_COMMIT,
                ])
            self.assertEqual(code, 2)
            self.assertIn("illegal transition", stderr.getvalue())
            self.assertEqual(
                ProjectStore(private_root).get_state(MANIFEST["game_id"])["stages"],
                {},
            )


if __name__ == "__main__":
    unittest.main()
