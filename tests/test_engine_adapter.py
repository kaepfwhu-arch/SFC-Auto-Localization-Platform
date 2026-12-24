"""Contract tests for the platform-to-sfcloc boundary."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from sfc_platform.engine import SfclocEngineAdapter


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
                '[game]\\nid = "synthetic-fixture"\\n'
                f'\\n[rom]\\nsha256 = "{digest}"\\n'
                '\\n[emulator]\\nlua = ["scripts/acceptance.lua"]\\n',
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
