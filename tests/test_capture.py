"""Synthetic-only tests for local emulator capture intake."""
from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

from sfc_platform.capture import CaptureIntakeError, ingest_capture
from sfc_platform.cli import main
from sfc_platform.evidence import EvidenceStore
from sfc_platform.state import ProjectStore


ENGINE_COMMIT = "5c212c2f27583024f18d13d679ee508bfc158010"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def manifest_for(source_hash: str, tested_hash: str) -> dict:
    return {
        "schema_version": 1,
        "capture_id": "synthetic-mesen-scene-001",
        "game_id": "capture-fixture",
        "source_rom_sha256": source_hash,
        "tested_rom_sha256": tested_hash,
        "captured_at": "2026-12-24T07:00:00Z",
        "scene_id": "opening-title",
        "scene_description": "Synthetic title screen fixture; not a real game capture.",
        "emulator": {
            "name": "Mesen2",
            "version": "2.1.1",
        },
        "input_route": {
            "route_id": "power-on-to-title",
            "initial_state": "power_on",
            "events": [
                {"frame": 0, "buttons": ["start"], "duration_frames": 1},
                {"frame": 60, "buttons": ["A"], "duration_frames": 2},
            ],
        },
        "artifacts": [
            {
                "kind": "screenshot",
                "path": "captures/title.png",
                "description": "Synthetic screenshot bytes for intake testing.",
            },
            {
                "kind": "vram_dump",
                "path": "captures/vram.bin",
            },
        ],
        "notes": ["Synthetic capture fixture only."],
    }


class EmulatorCaptureIntakeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.private_root = self.root / "private-projects"
        self.artifact_root = self.root / "private-captures"
        self.artifact_root.mkdir()
        self.source_rom = b"synthetic source ROM identity"
        self.tested_rom = b"synthetic candidate ROM identity"
        self.source_hash = sha(self.source_rom)
        self.tested_hash = sha(self.tested_rom)
        self.rom_path = self.root / "candidate-only.sfc"
        self.rom_path.write_bytes(self.tested_rom)

        self.project = {
            "schema_version": 1,
            "game_id": "capture-fixture",
            "title": "Synthetic Capture Fixture",
            "source_language": "ja-JP",
            "target_language": "zh-Hant-TW",
            "rom": {
                "file_name": "source-only.sfc",
                "size_bytes": len(self.source_rom),
                "crc32": "00000000",
                "sha256": self.source_hash,
                "mapper": "LoROM",
            },
            "engine": {
                "repository": "sierbttoto/sfc-localization-harness-ci",
                "commit": ENGINE_COMMIT,
            },
            "workspace": "./private-workspace/capture-fixture",
        }
        ProjectStore(self.private_root).register(self.project)
        (self.artifact_root / "captures").mkdir()
        (self.artifact_root / "captures" / "title.png").write_bytes(
            b"synthetic screenshot payload"
        )
        (self.artifact_root / "captures" / "vram.bin").write_bytes(
            b"synthetic VRAM dump payload"
        )
        self.manifest = manifest_for(self.source_hash, self.tested_hash)
        self.manifest_path = self.root / "capture-manifest.json"
        self.write_manifest()

    def tearDown(self):
        self.temp.cleanup()

    def write_manifest(self):
        self.manifest_path.write_text(
            json.dumps(self.manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def ingest(self):
        return ingest_capture(
            private_root=self.private_root,
            game_id=self.project["game_id"],
            manifest_path=self.manifest_path,
            artifact_root=self.artifact_root,
            tested_rom_path=self.rom_path,
        )

    def test_ingest_verifies_artifact_hashes_and_stores_candidate_metadata_only(self):
        record = self.ingest()
        self.assertEqual(record["status"], "candidate")
        self.assertEqual(record["evidence_id"], self.manifest["capture_id"])
        self.assertEqual(record["source_rom_sha256"], self.source_hash)
        self.assertEqual(record["capture"]["tested_rom_sha256"], self.tested_hash)
        self.assertEqual(record["capture"]["emulator"]["name"], "Mesen2")
        self.assertEqual(record["capture"]["input_route"]["route_id"], "power-on-to-title")
        self.assertEqual(
            set(record["artifact_hashes"]),
            {"captures/title.png", "captures/vram.bin"},
        )
        self.assertEqual(
            record["artifact_hashes"]["captures/title.png"],
            sha(b"synthetic screenshot payload"),
        )
        evidence_dir = self.private_root / self.project["game_id"] / "evidence"
        self.assertEqual([path.name for path in evidence_dir.iterdir()],
                         [self.manifest["capture_id"] + ".json"])
        self.assertEqual(self.rom_path.read_bytes(), self.tested_rom)
        self.assertTrue((self.artifact_root / "captures" / "title.png").exists())

        saved = EvidenceStore(self.private_root, self.project["game_id"]).get(
            self.manifest["capture_id"]
        )
        self.assertEqual(saved, record)

    def test_ingest_rejects_mismatched_project_source_rom_or_tested_rom(self):
        self.manifest["source_rom_sha256"] = "f" * 64
        self.write_manifest()
        with self.assertRaisesRegex(CaptureIntakeError, "registered source ROM"):
            self.ingest()

        self.manifest["source_rom_sha256"] = self.source_hash
        self.manifest["tested_rom_sha256"] = "e" * 64
        self.write_manifest()
        with self.assertRaisesRegex(CaptureIntakeError, "tested ROM SHA-256"):
            self.ingest()

    def test_ingest_rejects_artifact_hash_mismatch_and_path_escape(self):
        self.manifest["artifacts"][0]["sha256"] = "0" * 64
        self.write_manifest()
        with self.assertRaisesRegex(CaptureIntakeError, "artifact SHA-256 mismatch"):
            self.ingest()

        self.manifest["artifacts"][0].pop("sha256")
        self.manifest["artifacts"][0]["path"] = "../outside.png"
        self.write_manifest()
        with self.assertRaises(CaptureIntakeError):
            self.ingest()

    def test_ingest_rejects_symlinked_artifacts_and_missing_screenshot(self):
        source = self.artifact_root / "captures" / "vram.bin"
        link = self.artifact_root / "captures" / "linked-vram.bin"
        link.symlink_to(source)
        self.manifest["artifacts"][1]["path"] = "captures/linked-vram.bin"
        self.write_manifest()
        with self.assertRaisesRegex(CaptureIntakeError, "symbolic links"):
            self.ingest()

        link.unlink()
        self.manifest["artifacts"] = [
            {"kind": "vram_dump", "path": "captures/vram.bin"}
        ]
        self.write_manifest()
        with self.assertRaisesRegex(CaptureIntakeError, "at least one screenshot"):
            self.ingest()

    def test_input_route_must_be_ordered_and_non_overlapping(self):
        self.manifest["input_route"]["events"] = [
            {"frame": 0, "buttons": ["start"], "duration_frames": 10},
            {"frame": 5, "buttons": ["A"], "duration_frames": 1},
        ]
        self.write_manifest()
        with self.assertRaisesRegex(CaptureIntakeError, "overlap or are out of order"):
            self.ingest()

    def test_ingest_capture_cli_creates_private_candidate_evidence(self):
        stdout = StringIO()
        with redirect_stdout(stdout):
            code = main([
                "ingest-capture",
                "--private-root", str(self.private_root),
                "--game-id", self.project["game_id"],
                "--manifest", str(self.manifest_path),
                "--artifact-root", str(self.artifact_root),
                "--tested-rom", str(self.rom_path),
            ])
        self.assertEqual(code, 0, stdout.getvalue())
        output = json.loads(stdout.getvalue())
        self.assertEqual(output["status"], "candidate")
        self.assertEqual(output["tested_rom_sha256"], self.tested_hash)

    def test_tested_rom_symlink_is_rejected(self):
        link = self.root / "candidate-link.sfc"
        link.symlink_to(self.rom_path)
        with self.assertRaisesRegex(CaptureIntakeError, "tested ROM must not be a symbolic link"):
            ingest_capture(
                private_root=self.private_root,
                game_id=self.project["game_id"],
                manifest_path=self.manifest_path,
                artifact_root=self.artifact_root,
                tested_rom_path=link,
            )

    def test_save_state_route_requires_state_hash(self):
        self.manifest["input_route"]["initial_state"] = "save_state"
        self.write_manifest()
        with self.assertRaisesRegex(CaptureIntakeError, "schema.json validation failed"):
            self.ingest()


if __name__ == "__main__":
    unittest.main()
