"""Pinned stage catalog tests: synthetic dependency graph only."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator

from sfc_platform.stages import (
    StageCatalogError,
    dependencies_ready,
    normalize_stage_catalog,
    validate_catalog_schema,
)
from sfc_platform.state import ProjectStore, ProjectStoreError
from sfc_platform.evidence import EvidenceStore


ENGINE_COMMIT = "5c212c2f27583024f18d13d679ee508bfc158010"
PROJECT = {
    "game_id": "stage-fixture",
    "engine": {
        "engine_name": "sfcloc",
        "repository": "sierbttoto/sfc-localization-harness-ci",
        "commit": ENGINE_COMMIT,
    },
}
ENGINE = {
    "name": "sfcloc",
    "version": "0.1.0",
    "repository": "sierbttoto/sfc-localization-harness-ci",
    "commit": ENGINE_COMMIT,
}


def response(stages=None, *, status="done", engine=None):
    return {
        "status": status,
        "engine": engine or dict(ENGINE),
        "stages": stages if stages is not None else [
            {"id": "identify", "requires": [], "description": "Identify ROM"},
            {"id": "analyze", "requires": ["identify"], "description": "Analyze ROM"},
            {"id": "extract", "requires": ["analyze"], "description": "Extract text"},
        ],
    }


def write_schema_validator():
    schema_path = Path(__file__).resolve().parents[1] / "schemas" / "stage-catalog.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return schema


class StageCatalogTests(unittest.TestCase):
    def test_catalog_is_normalized_pinned_and_schema_valid(self):
        catalog = normalize_stage_catalog(PROJECT, response())
        self.assertEqual(catalog["engine"]["commit"], ENGINE_COMMIT)
        self.assertEqual([stage["id"] for stage in catalog["stages"]],
                         ["analyze", "extract", "identify"])
        schema = write_schema_validator()
        validate_catalog_schema(catalog, schema)
        self.assertEqual(len(catalog["catalog_sha256"]), 64)

    def test_catalog_hash_is_deterministic_and_dependency_order_is_canonical(self):
        original = response()
        reversed_response = response(list(reversed(original["stages"])))
        left = normalize_stage_catalog(PROJECT, original)
        right = normalize_stage_catalog(PROJECT, reversed_response)
        self.assertEqual(left, right)

    def test_catalog_requires_success_and_exact_engine_pin(self):
        with self.assertRaisesRegex(StageCatalogError, "not ready: waiting"):
            normalize_stage_catalog(PROJECT, response(status="waiting"))

        wrong_commit = dict(ENGINE, commit="d" * 40)
        with self.assertRaisesRegex(StageCatalogError, "differs from project pin"):
            normalize_stage_catalog(PROJECT, response(engine=wrong_commit))

        wrong_repo = dict(ENGINE, repository="someone/else")
        with self.assertRaisesRegex(StageCatalogError, "repository"):
            normalize_stage_catalog(PROJECT, response(engine=wrong_repo))

    def test_duplicate_unknown_self_and_cycle_dependencies_are_rejected(self):
        duplicate = [
            {"id": "identify", "requires": [], "description": ""},
            {"id": "identify", "requires": [], "description": ""},
        ]
        with self.assertRaisesRegex(StageCatalogError, "duplicate stage ID"):
            normalize_stage_catalog(PROJECT, response(duplicate))

        unknown = [
            {"id": "analyze", "requires": ["missing"], "description": ""},
        ]
        with self.assertRaisesRegex(StageCatalogError, "unknown stage missing"):
            normalize_stage_catalog(PROJECT, response(unknown))

        self_dep = [{"id": "analyze", "requires": ["analyze"], "description": ""}]
        with self.assertRaisesRegex(StageCatalogError, "cannot depend on itself"):
            normalize_stage_catalog(PROJECT, response(self_dep))

        cycle = [
            {"id": "analyze", "requires": ["extract"], "description": ""},
            {"id": "extract", "requires": ["analyze"], "description": ""},
        ]
        with self.assertRaisesRegex(StageCatalogError, "dependency cycle"):
            normalize_stage_catalog(PROJECT, response(cycle))

    def test_dependencies_ready_requires_every_upstream_stage_done(self):
        catalog = normalize_stage_catalog(PROJECT, response())
        state = {"stages": {}}
        ready, missing = dependencies_ready(catalog, state, "extract")
        self.assertFalse(ready)
        self.assertEqual(missing, ["analyze"])

        state["stages"]["analyze"] = {"status": "done"}
        ready, missing = dependencies_ready(catalog, state, "extract")
        self.assertTrue(ready)
        self.assertEqual(missing, [])

        state["stages"]["analyze"]["status"] = "skipped"
        ready, missing = dependencies_ready(catalog, state, "extract")
        self.assertFalse(ready)
        self.assertEqual(missing, ["analyze"])

    def test_emulator_stage_completion_requires_confirmed_hashed_artifact_evidence(self):
        manifest = {
            "schema_version": 1,
            "game_id": PROJECT["game_id"],
            "title": "Stage Fixture",
            "source_language": "ja-JP",
            "target_language": "zh-Hant-TW",
            "rom": {
                "file_name": "synthetic.sfc",
                "size_bytes": 65536,
                "crc32": "00000000",
                "sha256": "a" * 64,
                "mapper": "LoROM",
            },
            "engine": {
                "repository": ENGINE["repository"],
                "commit": ENGINE_COMMIT,
                "engine_name": "sfcloc",
            },
            "workspace": "./private-workspace/stage-fixture",
        }
        catalog_response = response([
            {"id": "emulator", "requires": [], "description": "Runtime acceptance"}
        ])
        with tempfile.TemporaryDirectory() as temp:
            private_root = Path(temp) / "private"
            store = ProjectStore(private_root)
            store.register(manifest)
            store.register_stage_catalog(PROJECT["game_id"], catalog_response)
            store.transition(
                PROJECT["game_id"], stage_id="emulator", next_status="ready",
                engine_commit=ENGINE_COMMIT,
            )
            store.transition(
                PROJECT["game_id"], stage_id="emulator", next_status="running",
                engine_commit=ENGINE_COMMIT,
                input_hashes={"source_rom": "a" * 64},
            )
            with self.assertRaisesRegex(ProjectStoreError, "at least one confirmed artifact"):
                store.transition(
                    PROJECT["game_id"], stage_id="emulator", next_status="done",
                    engine_commit=ENGINE_COMMIT,
                    input_hashes={"source_rom": "a" * 64},
                )

            evidence_store = EvidenceStore(private_root, PROJECT["game_id"])
            evidence_store.add({
                "schema_version": 1,
                "evidence_id": "synthetic-emulator-capture",
                "game_id": PROJECT["game_id"],
                "source_rom_sha256": "a" * 64,
                "status": "candidate",
                "claim": "Synthetic emulator capture metadata for contract testing.",
                "method": "synthetic test fixture",
                "tool": {"name": "synthetic-emulator", "version": "1.0"},
                "created_at": "2026-12-24T06:00:00Z",
                "artifact_hashes": {"synthetic-capture.png": "b" * 64},
                "capture": {
                    "schema_version": 1,
                    "tested_rom_sha256": "a" * 64,
                    "captured_at": "2026-12-24T06:00:00Z",
                    "scene_id": "synthetic-runtime-scene",
                    "emulator": {"name": "Mesen2", "version": "2.1.1"},
                    "input_route": {
                        "route_id": "synthetic-power-on",
                        "initial_state": "power_on",
                        "events": [],
                    },
                    "artifacts": [{
                        "kind": "screenshot",
                        "path": "synthetic-capture.png",
                        "sha256": "b" * 64,
                    }],
                },
            })
            with self.assertRaisesRegex(ProjectStoreError, "must be confirmed"):
                store.transition(
                    PROJECT["game_id"], stage_id="emulator", next_status="done",
                    engine_commit=ENGINE_COMMIT,
                    input_hashes={"source_rom": "a" * 64},
                    evidence_ids=["synthetic-emulator-capture"],
                )

            evidence_store.review(
                "synthetic-emulator-capture",
                status="confirmed",
                reviewed_by="synthetic-reviewer",
                reviewed_at="2026-12-24T06:01:00Z",
            )
            completed = store.transition(
                PROJECT["game_id"], stage_id="emulator", next_status="done",
                engine_commit=ENGINE_COMMIT,
                input_hashes={"source_rom": "a" * 64},
                evidence_ids=["synthetic-emulator-capture"],
            )
            self.assertEqual(
                completed["stages"]["emulator"]["evidence_ids"],
                ["synthetic-emulator-capture"],
            )

    def test_project_store_pins_catalog_and_detects_tampering(self):
        manifest = {
            "schema_version": 1,
            "game_id": PROJECT["game_id"],
            "title": "Stage Fixture",
            "source_language": "ja-JP",
            "target_language": "zh-Hant-TW",
            "rom": {
                "file_name": "synthetic.sfc",
                "size_bytes": 65536,
                "crc32": "00000000",
                "sha256": "a" * 64,
                "mapper": "LoROM",
            },
            "engine": {
                "repository": ENGINE["repository"],
                "commit": ENGINE_COMMIT,
                "engine_name": "sfcloc",
            },
            "workspace": "./private-workspace/stage-fixture",
        }
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "private"
            store = ProjectStore(root)
            store.register(manifest)
            catalog = store.register_stage_catalog(PROJECT["game_id"], response())
            self.assertEqual(store.get_stage_catalog(PROJECT["game_id"]), catalog)

            with self.assertRaisesRegex(ProjectStoreError, "different stage catalog"):
                store.register_stage_catalog(
                    PROJECT["game_id"],
                    response([{"id": "only", "requires": [], "description": "Changed catalog"}]),
                )

            catalog_path = root / PROJECT["game_id"] / "stage-catalog.json"
            changed = json.loads(catalog_path.read_text(encoding="utf-8"))
            changed["stages"][0]["description"] = "tampered"
            catalog_path.write_text(json.dumps(changed), encoding="utf-8")
            with self.assertRaisesRegex(ProjectStoreError, "SHA-256 mismatch"):
                store.get_stage_catalog(PROJECT["game_id"])


if __name__ == "__main__":
    unittest.main()
