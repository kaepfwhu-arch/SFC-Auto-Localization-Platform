"""CLI tests for evidence intake and explicit human-review gates."""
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
    "game_id": "evidence-cli",
    "title": "Evidence CLI Fixture",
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
    "workspace": "./private-workspace/evidence-cli",
}
RECORD = {
    "schema_version": 1,
    "evidence_id": "synthetic-evidence-cli-001",
    "game_id": MANIFEST["game_id"],
    "source_rom_sha256": ROM_SHA,
    "status": "candidate",
    "claim": "Synthetic candidate evidence for CLI test.",
    "address": {"domain": "file_offset", "value": "0x0100", "mapper": "LoROM"},
    "raw_bytes_hex": "41424300",
    "method": "synthetic test fixture",
    "tool": {"name": "test", "version": "1"},
    "created_at": "2026-12-24T03:00:00Z",
}


def write_json(path: Path, value) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


class EvidenceCliTests(unittest.TestCase):
    def test_add_and_review_evidence_cli(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            private_root = root / "private-projects"
            ProjectStore(private_root).register(MANIFEST)
            record_path = write_json(root / "evidence.json", RECORD)

            stdout = StringIO()
            with redirect_stdout(stdout):
                code = main([
                    "add-evidence",
                    "--private-root", str(private_root),
                    "--game-id", MANIFEST["game_id"],
                    "--record", str(record_path),
                ])
            self.assertEqual(code, 0, stdout.getvalue())

            with redirect_stdout(StringIO()):
                review_code = main([
                    "review-evidence",
                    "--private-root", str(private_root),
                    "--game-id", MANIFEST["game_id"],
                    "--evidence-id", RECORD["evidence_id"],
                    "--status", "confirmed",
                    "--reviewed-by", "independent-reviewer",
                    "--reviewed-at", "2026-12-24T03:05:00Z",
                ])
            self.assertEqual(review_code, 0)
            evidence_path = (
                private_root / MANIFEST["game_id"] / "evidence" /
                f'{RECORD["evidence_id"]}.json'
            )
            saved = json.loads(evidence_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["status"], "confirmed")
            self.assertEqual(saved["reviewed_by"], "independent-reviewer")

    def test_add_evidence_cli_rejects_stale_rom_hash(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            private_root = root / "private-projects"
            ProjectStore(private_root).register(MANIFEST)
            stale = dict(RECORD, source_rom_sha256="c" * 64)
            record_path = write_json(root / "stale.json", stale)
            stderr = StringIO()
            with redirect_stderr(stderr):
                code = main([
                    "add-evidence",
                    "--private-root", str(private_root),
                    "--game-id", MANIFEST["game_id"],
                    "--record", str(record_path),
                ])
            self.assertEqual(code, 2)
            self.assertIn("registered source_rom", stderr.getvalue())
            self.assertFalse((private_root / MANIFEST["game_id"] / "evidence").exists())


if __name__ == "__main__":
    unittest.main()
