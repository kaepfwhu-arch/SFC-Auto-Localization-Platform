"""Evidence store tests use synthetic metadata and byte excerpts only."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker

from sfc_platform.evidence import EvidenceStore, EvidenceStoreError
from sfc_platform.state import ProjectStore


ENGINE_COMMIT = "5c212c2f27583024f18d13d679ee508bfc158010"
ROM_SHA = "a" * 64
MANIFEST = {
    "schema_version": 1,
    "game_id": "evidence-fixture",
    "title": "Synthetic Evidence Fixture",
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
    "workspace": "./private-workspace/evidence-fixture",
}


def evidence_record():
    return {
        "schema_version": 1,
        "evidence_id": "synthetic-text-read-001",
        "game_id": MANIFEST["game_id"],
        "source_rom_sha256": ROM_SHA,
        "status": "candidate",
        "claim": "Synthetic fixture dialogue candidate at file offset 0x0100.",
        "address": {
            "domain": "file_offset",
            "value": "0x0100",
            "mapper": "LoROM",
        },
        "raw_bytes_hex": "41424300",
        "method": "Synthetic fixture generator",
        "tool": {"name": "schema-test", "version": "1.0"},
        "command": "generate synthetic ROM fixture",
        "scene": "synthetic-only",
        "created_at": "2026-12-24T03:00:00Z",
        "artifact_hashes": {"fixture.json": "b" * 64},
    }


class EvidenceStoreTests(unittest.TestCase):
    def make_store(self, root: Path) -> EvidenceStore:
        private_root = root / "private-projects"
        ProjectStore(private_root).register(MANIFEST)
        return EvidenceStore(private_root, MANIFEST["game_id"])

    def test_add_get_list_store_candidate_bound_to_registered_rom(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store = self.make_store(root)
            added = store.add(evidence_record())
            self.assertEqual(added["status"], "candidate")
            self.assertEqual(store.get(added["evidence_id"]), added)
            self.assertEqual(store.list(), [added])
            evidence_dir = root / "private-projects" / MANIFEST["game_id"] / "evidence"
            self.assertEqual([path.name for path in evidence_dir.iterdir()],
                             ["synthetic-text-read-001.json"])
            self.assertFalse((evidence_dir / "synthetic-only.sfc").exists())

    def test_add_rejects_wrong_game_or_stale_rom_hash(self):
        with tempfile.TemporaryDirectory() as temp:
            store = self.make_store(Path(temp))
            wrong_game = evidence_record()
            wrong_game["game_id"] = "other-game"
            with self.assertRaisesRegex(EvidenceStoreError, "game_id"):
                store.add(wrong_game)

            stale = evidence_record()
            stale["source_rom_sha256"] = "c" * 64
            with self.assertRaisesRegex(EvidenceStoreError, "source ROM SHA-256"):
                store.add(stale)

    def test_new_evidence_cannot_skip_review_and_start_confirmed(self):
        with tempfile.TemporaryDirectory() as temp:
            store = self.make_store(Path(temp))
            record = evidence_record()
            record["status"] = "confirmed"
            record["reviewed_by"] = "reviewer"
            record["reviewed_at"] = "2026-12-24T03:01:00Z"
            with self.assertRaisesRegex(EvidenceStoreError, "must start as candidate"):
                store.add(record)

    def test_confirmed_evidence_requires_explicit_reviewer_and_time(self):
        with tempfile.TemporaryDirectory() as temp:
            store = self.make_store(Path(temp))
            store.add(evidence_record())
            with self.assertRaisesRegex(EvidenceStoreError, "reviewed_by is required"):
                store.review(
                    "synthetic-text-read-001",
                    status="confirmed",
                    reviewed_by=" ",
                )
            confirmed = store.review(
                "synthetic-text-read-001",
                status="confirmed",
                reviewed_by="independent-reviewer",
                reviewed_at="2026-12-24T03:05:00Z",
            )
            self.assertEqual(confirmed["status"], "confirmed")
            self.assertEqual(confirmed["reviewed_by"], "independent-reviewer")
            schema = json.loads(
                (Path(__file__).resolve().parents[1] / "schemas" / "evidence-record.schema.json")
                .read_text(encoding="utf-8")
            )
            validator = Draft202012Validator(schema, format_checker=FormatChecker())
            self.assertEqual(list(validator.iter_errors(confirmed)), [])

            with self.assertRaisesRegex(EvidenceStoreError, "cannot be reviewed from status"):
                store.review(
                    "synthetic-text-read-001",
                    status="rejected",
                    reviewed_by="another-reviewer",
                )

    def test_rejected_evidence_is_also_reviewed_and_not_a_success(self):
        with tempfile.TemporaryDirectory() as temp:
            store = self.make_store(Path(temp))
            store.add(evidence_record())
            rejected = store.review(
                "synthetic-text-read-001",
                status="rejected",
                reviewed_by="independent-reviewer",
                reviewed_at="2026-12-24T03:06:00Z",
            )
            self.assertEqual(rejected["status"], "rejected")
            self.assertIn("reviewed_at", rejected)

    def test_stage_references_require_reviewed_evidence_and_optional_artifact_hashes(self):
        with tempfile.TemporaryDirectory() as temp:
            store = self.make_store(Path(temp))
            record = evidence_record()
            record["artifact_hashes"] = {"capture.png": "c" * 64}
            record["capture"] = {
                "schema_version": 1,
                "tested_rom_sha256": "d" * 64,
                "captured_at": "2026-12-24T06:00:00Z",
                "scene_id": "synthetic-title",
                "emulator": {"name": "Mesen2", "version": "2.1.1"},
                "input_route": {
                    "route_id": "power-on",
                    "initial_state": "power_on",
                    "events": [],
                },
                "artifacts": [{
                    "kind": "screenshot",
                    "path": "capture.png",
                    "sha256": "c" * 64,
                }],
            }
            store.add(record)

            with self.assertRaisesRegex(EvidenceStoreError, "must be confirmed"):
                store.validate_references([record["evidence_id"]])

            confirmed = store.review(
                record["evidence_id"],
                status="confirmed",
                reviewed_by="independent-reviewer",
                reviewed_at="2026-12-24T06:00:00Z",
            )
            self.assertEqual(
                store.validate_references([record["evidence_id"]]),
                [confirmed],
            )
            self.assertEqual(
                store.validate_references(
                    [record["evidence_id"]], require_artifacts=True
                ),
                [confirmed],
            )

            no_artifact = evidence_record()
            no_artifact["evidence_id"] = "synthetic-text-read-no-artifact"
            no_artifact.pop("artifact_hashes", None)
            store.add(no_artifact)
            store.review(
                no_artifact["evidence_id"],
                status="confirmed",
                reviewed_by="independent-reviewer",
                reviewed_at="2026-12-24T06:01:00Z",
            )
            with self.assertRaisesRegex(EvidenceStoreError, "artifact_hashes"):
                store.validate_references(
                    [no_artifact["evidence_id"]], require_artifacts=True
                )

            broken = copy_record = dict(confirmed)
            broken["capture"] = dict(confirmed["capture"])
            broken["capture"]["artifacts"] = [{
                "kind": "screenshot", "path": "different.png", "sha256": "c" * 64
            }]
            broken["evidence_id"] = "synthetic-broken-capture"
            store.add(dict(broken, status="candidate"))
            store.review(
                broken["evidence_id"],
                status="confirmed",
                reviewed_by="independent-reviewer",
                reviewed_at="2026-12-24T06:02:00Z",
            )
            with self.assertRaisesRegex(EvidenceStoreError, "do not match artifact_hashes"):
                store.validate_references(
                    [broken["evidence_id"]], require_artifacts=True
                )

    def test_duplicate_ids_and_invalid_address_domains_are_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            store = self.make_store(Path(temp))
            record = evidence_record()
            record["address"]["domain"] = "unknown-domain"
            with self.assertRaisesRegex(EvidenceStoreError, "evidence record invalid"):
                store.add(record)

            store.add(evidence_record())
            with self.assertRaisesRegex(EvidenceStoreError, "already exists"):
                store.add(evidence_record())


if __name__ == "__main__":
    unittest.main()
