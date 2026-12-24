"""Private project registry and stage transition tests use metadata only."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from sfc_platform.state import ProjectStore, ProjectStoreError, transition_stage


GAME_ID = "synthetic-fixture"
ENGINE_COMMIT = "5c212c2f27583024f18d13d679ee508bfc158010"
ROM_SHA = "a" * 64
OUTPUT_SHA = "b" * 64

MANIFEST = {
    "schema_version": 1,
    "game_id": GAME_ID,
    "title": "Synthetic Fixture Only",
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
        "engine_name": "sfcloc",
    },
    "workspace": "./private-workspace/synthetic-fixture",
}


class ProjectStoreTests(unittest.TestCase):
    def test_register_persists_metadata_only_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "private-projects"
            store = ProjectStore(root)
            first = store.register(MANIFEST)
            second = store.register(MANIFEST)

            self.assertEqual(first, second)
            project_dir = root / GAME_ID
            self.assertEqual(
                sorted(path.name for path in project_dir.iterdir()),
                ["project.json", "state.json"],
            )
            persisted = store.get_project(GAME_ID)
            self.assertEqual(persisted["rom"]["sha256"], ROM_SHA)
            self.assertFalse((project_dir / "synthetic-only.sfc").exists())
            state = store.get_state(GAME_ID)
            self.assertEqual(state["source_rom_sha256"], ROM_SHA)
            self.assertEqual(state["stages"], {})

    def test_registration_rejects_metadata_changes_under_same_game_id(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ProjectStore(Path(temp) / "projects")
            store.register(MANIFEST)
            changed = json.loads(json.dumps(MANIFEST))
            changed["rom"]["sha256"] = "c" * 64
            with self.assertRaisesRegex(ProjectStoreError, "different metadata"):
                store.register(changed)
            self.assertEqual(store.get_project(GAME_ID)["rom"]["sha256"], ROM_SHA)

    def test_registration_rejects_invalid_project_manifest(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ProjectStore(Path(temp) / "projects")
            invalid = json.loads(json.dumps(MANIFEST))
            invalid["rom"]["sha256"] = "not-a-hash"
            with self.assertRaisesRegex(ProjectStoreError, "project manifest invalid"):
                store.register(invalid)
            self.assertFalse((Path(temp) / "projects" / GAME_ID).exists())

    def test_valid_stage_lifecycle_persists_hashes_and_timestamps(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ProjectStore(Path(temp) / "projects")
            store.register(MANIFEST)

            ready = store.transition(
                GAME_ID,
                stage_id="analyze",
                next_status="ready",
                engine_commit=ENGINE_COMMIT,
                notes=["Synthetic prerequisites are available."],
                occurred_at="2026-12-24T01:00:00Z",
            )
            self.assertEqual(ready["stages"]["analyze"]["status"], "ready")

            running = store.transition(
                GAME_ID,
                stage_id="analyze",
                next_status="running",
                engine_commit=ENGINE_COMMIT,
                input_hashes={"source_rom": ROM_SHA},
                command="sfcloc analyze --synthetic",
                occurred_at="2026-12-24T01:01:00Z",
            )
            self.assertEqual(running["stages"]["analyze"]["started_at"], "2026-12-24T01:01:00Z")
            self.assertIsNone(running["stages"]["analyze"]["completed_at"])

            done = store.transition(
                GAME_ID,
                stage_id="analyze",
                next_status="done",
                engine_commit=ENGINE_COMMIT,
                input_hashes={"source_rom": ROM_SHA},
                output_hashes={"analysis/rom_info.json": OUTPUT_SHA},
                evidence_ids=["synthetic-header-check"],
                notes=["Synthetic analysis fixture passed."],
                occurred_at="2026-12-24T01:02:00Z",
            )
            record = done["stages"]["analyze"]
            self.assertEqual(record["status"], "done")
            self.assertEqual(record["input_hashes"]["source_rom"], ROM_SHA)
            self.assertEqual(record["output_hashes"]["analysis/rom_info.json"], OUTPUT_SHA)
            self.assertEqual(record["evidence_ids"], ["synthetic-header-check"])
            self.assertEqual(record["completed_at"], "2026-12-24T01:02:00Z")
            self.assertEqual(store.get_state(GAME_ID), done)

    def test_done_stage_is_immutable_without_explicit_invalidation(self):
        state = {
            "schema_version": 1,
            "game_id": GAME_ID,
            "source_rom_sha256": ROM_SHA,
            "stages": {
                "analyze": {
                    "status": "done",
                    "engine_commit": ENGINE_COMMIT,
                    "input_hashes": {"source_rom": ROM_SHA},
                    "output_hashes": {},
                    "notes": [],
                }
            },
        }
        with self.assertRaisesRegex(ProjectStoreError, "completed stage is immutable"):
            transition_stage(
                state,
                stage_id="analyze",
                next_status="running",
                engine_commit=ENGINE_COMMIT,
                input_hashes={"source_rom": ROM_SHA},
                occurred_at="2026-12-24T01:03:00Z",
            )

    def test_retry_requires_return_to_ready_and_records_current_attempt(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ProjectStore(Path(temp) / "projects")
            store.register(MANIFEST)
            store.transition(
                GAME_ID, stage_id="extract", next_status="ready",
                engine_commit=ENGINE_COMMIT, occurred_at="2026-12-24T01:00:00Z",
            )
            store.transition(
                GAME_ID, stage_id="extract", next_status="running",
                engine_commit=ENGINE_COMMIT, input_hashes={"source_rom": ROM_SHA},
                occurred_at="2026-12-24T01:01:00Z",
            )
            failed = store.transition(
                GAME_ID, stage_id="extract", next_status="failed",
                engine_commit=ENGINE_COMMIT, input_hashes={"source_rom": ROM_SHA},
                notes=["Synthetic extraction failure."],
                occurred_at="2026-12-24T01:02:00Z",
            )
            self.assertEqual(failed["stages"]["extract"]["status"], "failed")

            with self.assertRaisesRegex(ProjectStoreError, "illegal transition"):
                store.transition(
                    GAME_ID, stage_id="extract", next_status="running",
                    engine_commit=ENGINE_COMMIT, input_hashes={"source_rom": ROM_SHA},
                    occurred_at="2026-12-24T01:03:00Z",
                )

            ready_again = store.transition(
                GAME_ID, stage_id="extract", next_status="ready",
                engine_commit=ENGINE_COMMIT, notes=["Retry explicitly requested."],
                occurred_at="2026-12-24T01:04:00Z",
            )
            self.assertEqual(ready_again["stages"]["extract"]["status"], "ready")

    def test_transition_rejects_wrong_engine_or_source_rom_hash(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ProjectStore(Path(temp) / "projects")
            store.register(MANIFEST)
            with self.assertRaisesRegex(ProjectStoreError, "engine_commit differs"):
                store.transition(
                    GAME_ID, stage_id="analyze", next_status="ready",
                    engine_commit="d" * 40,
                    occurred_at="2026-12-24T01:00:00Z",
                )
            store.transition(
                GAME_ID, stage_id="analyze", next_status="ready",
                engine_commit=ENGINE_COMMIT,
                occurred_at="2026-12-24T01:00:00Z",
            )
            with self.assertRaisesRegex(ProjectStoreError, "registered source_rom SHA-256"):
                store.transition(
                    GAME_ID, stage_id="analyze", next_status="running",
                    engine_commit=ENGINE_COMMIT,
                    input_hashes={"source_rom": "c" * 64},
                    occurred_at="2026-12-24T01:01:00Z",
                )

    def test_running_stage_requires_exact_source_rom_hash(self):
        state = {
            "schema_version": 1,
            "game_id": GAME_ID,
            "source_rom_sha256": ROM_SHA,
            "stages": {"locate_text": {
                "status": "ready",
                "engine_commit": ENGINE_COMMIT,
                "input_hashes": {},
                "output_hashes": {},
                "notes": [],
            }},
        }
        with self.assertRaisesRegex(ProjectStoreError, "must record the registered source_rom"):
            transition_stage(
                state,
                stage_id="locate_text",
                next_status="running",
                engine_commit=ENGINE_COMMIT,
                input_hashes={},
                occurred_at="2026-12-24T01:00:00Z",
            )

    def test_terminal_non_success_statuses_do_not_become_done_implicitly(self):
        for terminal in ("waiting", "skipped", "blocked", "not_implemented"):
            with self.subTest(terminal=terminal):
                state = {
                    "schema_version": 1,
                    "game_id": GAME_ID,
                    "source_rom_sha256": ROM_SHA,
                    "stages": {"translate": {
                        "status": terminal,
                        "engine_commit": ENGINE_COMMIT,
                        "input_hashes": {},
                        "output_hashes": {},
                        "notes": [],
                    }},
                }
                with self.assertRaisesRegex(ProjectStoreError, "illegal transition"):
                    transition_stage(
                        state,
                        stage_id="translate",
                        next_status="done",
                        engine_commit=ENGINE_COMMIT,
                        occurred_at="2026-12-24T01:00:00Z",
                    )


if __name__ == "__main__":
    unittest.main()
