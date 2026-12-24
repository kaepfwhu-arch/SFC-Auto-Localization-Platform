"""Private project registry and stage transition tests use metadata only."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from sfc_platform.state import ProjectStore, ProjectStoreError, transition_stage
from sfc_platform.evidence import EvidenceStore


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

STAGE_RESPONSE = {
    "status": "done",
    "engine": {
        "name": "sfcloc",
        "version": "0.1.0",
        "repository": "sierbttoto/sfc-localization-harness-ci",
        "commit": ENGINE_COMMIT,
    },
    "stages": [
        {"id": "analyze", "requires": [], "description": "Synthetic analysis stage"},
        {"id": "extract", "requires": [], "description": "Synthetic extraction stage"},
        {"id": "identify", "requires": [], "description": "Synthetic identification stage"},
        {"id": "locate_text", "requires": ["analyze"], "description": "Synthetic text location"},
        {"id": "translate", "requires": ["extract"], "description": "Synthetic translation stage"},
    ],
}


def register_project_with_catalog(store: ProjectStore) -> None:
    store.register(MANIFEST)
    store.register_stage_catalog(GAME_ID, STAGE_RESPONSE)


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
            register_project_with_catalog(store)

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

            evidence_store = EvidenceStore(store.root, GAME_ID)
            evidence_store.add({
                "schema_version": 1,
                "evidence_id": "synthetic-header-check",
                "game_id": GAME_ID,
                "source_rom_sha256": ROM_SHA,
                "status": "candidate",
                "claim": "Synthetic ROM header metadata was checked.",
                "method": "synthetic project-store test fixture",
                "tool": {"name": "synthetic-checker", "version": "1.0"},
                "created_at": "2026-12-24T01:01:30Z",
            })
            evidence_store.review(
                "synthetic-header-check",
                status="confirmed",
                reviewed_by="synthetic-test-reviewer",
                reviewed_at="2026-12-24T01:01:45Z",
            )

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
            register_project_with_catalog(store)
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
            self.assertEqual(len(failed["stages"]["extract"]["attempts"]), 1)
            self.assertEqual(failed["stages"]["extract"]["attempts"][0]["status"], "failed")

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
            store.transition(
                GAME_ID, stage_id="extract", next_status="running",
                engine_commit=ENGINE_COMMIT, input_hashes={"source_rom": ROM_SHA},
                occurred_at="2026-12-24T01:05:00Z",
            )
            done_again = store.transition(
                GAME_ID, stage_id="extract", next_status="done",
                engine_commit=ENGINE_COMMIT, input_hashes={"source_rom": ROM_SHA},
                occurred_at="2026-12-24T01:06:00Z",
            )
            self.assertEqual(
                [attempt["status"] for attempt in done_again["stages"]["extract"]["attempts"]],
                ["failed", "done"],
            )

    def test_explicit_invalidation_cascades_and_preserves_attempt_history(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ProjectStore(Path(temp) / "projects")
            store.register(MANIFEST)
            store.register_stage_catalog(GAME_ID, {
                "status": "done",
                "engine": {
                    "name": "sfcloc",
                    "version": "0.1.0",
                    "repository": "sierbttoto/sfc-localization-harness-ci",
                    "commit": ENGINE_COMMIT,
                },
                "stages": [
                    {"id": "analyze", "requires": [], "description": "Upstream analysis"},
                    {"id": "extract", "requires": ["analyze"], "description": "Dependent extraction"},
                    {"id": "translate", "requires": ["extract"], "description": "Downstream translation"},
                ],
            })

            def complete(stage_id: str, stamp: str) -> None:
                store.transition(
                    GAME_ID, stage_id=stage_id, next_status="ready",
                    engine_commit=ENGINE_COMMIT, occurred_at=stamp,
                )
                store.transition(
                    GAME_ID, stage_id=stage_id, next_status="running",
                    engine_commit=ENGINE_COMMIT,
                    input_hashes={"source_rom": ROM_SHA}, occurred_at=stamp,
                )
                store.transition(
                    GAME_ID, stage_id=stage_id, next_status="done",
                    engine_commit=ENGINE_COMMIT,
                    input_hashes={"source_rom": ROM_SHA}, occurred_at=stamp,
                )

            complete("analyze", "2026-12-24T02:00:00Z")
            complete("extract", "2026-12-24T02:01:00Z")
            complete("translate", "2026-12-24T02:02:00Z")

            with self.assertRaisesRegex(ProjectStoreError, "explicit confirmation"):
                store.invalidate_stage(
                    GAME_ID, stage_id="analyze",
                    reason="upstream parser changed", confirmed=False,
                )

            result = store.invalidate_stage(
                GAME_ID,
                stage_id="analyze",
                reason="upstream parser changed",
                confirmed=True,
                occurred_at="2026-12-24T02:03:00Z",
            )
            self.assertEqual(
                result["invalidated_stage_ids"],
                ["analyze", "extract", "translate"],
            )
            state = store.get_state(GAME_ID)
            for stage_id in result["invalidated_stage_ids"]:
                record = state["stages"][stage_id]
                self.assertEqual(record["status"], "invalidated")
                self.assertEqual(record["invalidation_reason"], "upstream parser changed")
                self.assertEqual(record["attempts"][-1]["status"], "done")
                self.assertEqual(len(record["invalidation_events"]), 1)

            with self.assertRaisesRegex(ProjectStoreError, "requires done prerequisites: analyze"):
                store.transition(
                    GAME_ID, stage_id="extract", next_status="ready",
                    engine_commit=ENGINE_COMMIT,
                )

            resumed = store.transition(
                GAME_ID, stage_id="analyze", next_status="ready",
                engine_commit=ENGINE_COMMIT,
                occurred_at="2026-12-24T02:04:00Z",
            )
            self.assertNotIn("invalidated_at", resumed["stages"]["analyze"])
            self.assertEqual(len(resumed["stages"]["analyze"]["invalidation_events"]), 1)
            store.transition(
                GAME_ID, stage_id="analyze", next_status="running",
                engine_commit=ENGINE_COMMIT,
                input_hashes={"source_rom": ROM_SHA},
                occurred_at="2026-12-24T02:05:00Z",
            )
            rerun = store.transition(
                GAME_ID, stage_id="analyze", next_status="done",
                engine_commit=ENGINE_COMMIT,
                input_hashes={"source_rom": ROM_SHA},
                occurred_at="2026-12-24T02:06:00Z",
            )
            self.assertEqual(
                [attempt["status"] for attempt in rerun["stages"]["analyze"]["attempts"]],
                ["done", "done"],
            )
            ready_extract = store.transition(
                GAME_ID, stage_id="extract", next_status="ready",
                engine_commit=ENGINE_COMMIT,
                occurred_at="2026-12-24T02:07:00Z",
            )
            self.assertEqual(ready_extract["stages"]["extract"]["status"], "ready")

    def test_transition_rejects_wrong_engine_or_source_rom_hash(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ProjectStore(Path(temp) / "projects")
            register_project_with_catalog(store)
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

    def test_stage_dependencies_block_until_every_prerequisite_is_done(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ProjectStore(Path(temp) / "projects")
            register_project_with_catalog(store)

            with self.assertRaisesRegex(ProjectStoreError, "requires done prerequisites: analyze"):
                store.transition(
                    GAME_ID,
                    stage_id="locate_text",
                    next_status="ready",
                    engine_commit=ENGINE_COMMIT,
                    occurred_at="2026-12-24T01:00:00Z",
                )

            store.transition(
                GAME_ID,
                stage_id="analyze",
                next_status="ready",
                engine_commit=ENGINE_COMMIT,
                occurred_at="2026-12-24T01:01:00Z",
            )
            store.transition(
                GAME_ID,
                stage_id="analyze",
                next_status="running",
                engine_commit=ENGINE_COMMIT,
                input_hashes={"source_rom": ROM_SHA},
                occurred_at="2026-12-24T01:02:00Z",
            )
            store.transition(
                GAME_ID,
                stage_id="analyze",
                next_status="done",
                engine_commit=ENGINE_COMMIT,
                input_hashes={"source_rom": ROM_SHA},
                occurred_at="2026-12-24T01:03:00Z",
            )
            ready = store.transition(
                GAME_ID,
                stage_id="locate_text",
                next_status="ready",
                engine_commit=ENGINE_COMMIT,
                occurred_at="2026-12-24T01:04:00Z",
            )
            self.assertEqual(ready["stages"]["locate_text"]["status"], "ready")

    def test_stage_not_in_registered_catalog_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ProjectStore(Path(temp) / "projects")
            register_project_with_catalog(store)
            with self.assertRaisesRegex(ProjectStoreError, "unknown stage ID for pinned engine"):
                store.transition(
                    GAME_ID,
                    stage_id="invented_stage",
                    next_status="ready",
                    engine_commit=ENGINE_COMMIT,
                    occurred_at="2026-12-24T01:00:00Z",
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
