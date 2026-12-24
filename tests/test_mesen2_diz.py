"""Synthetic IPC tests for the local Mesen2-Diz capture adapter."""
from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sfc_platform.capture import _load_capture_manifest, ingest_capture
from sfc_platform.evidence import EvidenceStore
from sfc_platform.mesen2_diz import (
    MesenCaptureError,
    capture_mesen2_diz,
)
from sfc_platform.state import ProjectStore


ENGINE_COMMIT = "5c212c2f27583024f18d13d679ee508bfc158010"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class FakeMesenTransport:
    def __init__(self, rom_path: Path, *, initially_paused: bool = True):
        self.rom_path = rom_path
        self.initially_paused = initially_paused
        self.paused = initially_paused
        self.connected = False
        self.closed = False
        self.commands = []

    def connect(self):
        self.connected = True

    def command(self, name, **arguments):
        self.commands.append((name, arguments))
        if name == "getIpcInfo":
            return {"success": True, "data": {"pipeName": "synthetic-test-pipe"}}
        if name == "getStatus":
            return {
                "success": True,
                "data": {
                    "romLoaded": True,
                    "romPath": str(self.rom_path),
                    "paused": self.paused,
                },
            }
        if name == "getRomInfo":
            return {"success": True, "data": {"romPath": str(self.rom_path)}}
        if name == "isPaused":
            return {"success": True, "data": {"paused": self.paused}}
        if name == "pause":
            self.paused = True
            return {"success": True, "data": {}}
        if name == "resume":
            self.paused = False
            return {"success": True, "data": {}}
        if name == "takeScreenshot":
            Path(arguments["path"]).write_bytes(b"synthetic PNG payload")
            return {"success": True, "data": {}}
        if name == "getVram":
            self.assert_full_vram_request(arguments)
            return {"success": True, "data": {"bytes": [0x5A] * 65536}}
        if name == "waitForEvent":
            return {"success": True, "data": {"triggered": True, "timedOut": False}}
        if name in {"step", "setControllerInput", "clearControllerInput"}:
            return {"success": True, "data": {}}
        return {"success": True, "data": {"command": name, "synthetic": True}}

    @staticmethod
    def assert_full_vram_request(arguments):
        if arguments.get("address") != 0 or arguments.get("length") != 32768:
            raise AssertionError("Mesen2-Diz runner did not request full VRAM")

    def close(self):
        self.closed = True


class Mesen2DizCaptureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.tested_rom = self.root / "candidate-only.sfc"
        self.tested_rom.write_bytes(b"synthetic candidate ROM bytes")
        self.original_rom = b"synthetic original ROM identity"
        self.source_sha = sha(self.original_rom)
        self.project_root = self.root / "private-projects"
        self.project = {
            "schema_version": 1,
            "game_id": "mesen-capture-fixture",
            "title": "Synthetic Mesen Capture Fixture",
            "source_language": "ja-JP",
            "target_language": "zh-Hant-TW",
            "rom": {
                "file_name": "source-only.sfc",
                "size_bytes": len(self.original_rom),
                "crc32": "00000000",
                "sha256": self.source_sha,
                "mapper": "LoROM",
            },
            "engine": {
                "repository": "sierbttoto/sfc-localization-harness-ci",
                "commit": ENGINE_COMMIT,
            },
            "workspace": "./private-workspace/mesen-capture-fixture",
        }
        ProjectStore(self.project_root).register(self.project)

    def tearDown(self):
        self.temp.cleanup()

    def run_capture(self, transport, *, route=None, allow=False, settings_file=None):
        output = self.root / "capture-output"
        return capture_mesen2_diz(
            tested_rom_path=self.tested_rom,
            source_rom_sha256=self.source_sha,
            game_id=self.project["game_id"],
            capture_id="synthetic-mesen-capture-001",
            scene_id="synthetic-title-screen",
            emulator_version="synthetic-2.0",
            artifact_root=output,
            pipe_name="synthetic-test-pipe",
            route=route,
            allow_controller_input=allow,
            settings_file=settings_file,
            transport=transport,
        )

    def test_snapshot_captures_screen_vram_and_debug_state_then_ingests_candidate(self):
        transport = FakeMesenTransport(self.tested_rom, initially_paused=False)
        captured = self.run_capture(transport)
        manifest = _load_capture_manifest(captured["manifest_path"])

        self.assertTrue(transport.connected)
        self.assertTrue(transport.closed)
        self.assertIn(("resume", {}), transport.commands)
        self.assertEqual(manifest["input_route"]["initial_state"], "current_state")
        self.assertEqual(manifest["input_route"]["events"], [])
        self.assertEqual(manifest["tested_rom_sha256"], sha(self.tested_rom.read_bytes()))
        self.assertEqual(len((self.root / "capture-output" / "vram.bin").read_bytes()), 65536)
        self.assertIn("vram.bin", {item["path"] for item in manifest["artifacts"]})
        self.assertIn("screenshot.png", {item["path"] for item in manifest["artifacts"]})

        evidence = ingest_capture(
            private_root=self.project_root,
            game_id=self.project["game_id"],
            manifest_path=captured["manifest_path"],
            artifact_root=captured["artifact_root"],
            tested_rom_path=self.tested_rom,
        )
        self.assertEqual(evidence["status"], "candidate")
        self.assertEqual(evidence["capture"]["emulator"]["name"], "Mesen2")
        self.assertIn("vram.bin", evidence["artifact_hashes"])
        stored = EvidenceStore(self.project_root, self.project["game_id"]).get(
            "synthetic-mesen-capture-001"
        )
        self.assertEqual(stored, evidence)

    def test_settings_file_is_fingerprinted_without_copying_its_path(self):
        settings = self.root / "mesen-settings.json"
        settings.write_text('{"videoFilter":"none","region":"NTSC"}', encoding="utf-8")
        transport = FakeMesenTransport(self.tested_rom)
        captured = self.run_capture(transport, settings_file=settings)
        manifest = _load_capture_manifest(captured["manifest_path"])
        self.assertEqual(
            manifest["emulator"]["settings_sha256"],
            sha(settings.read_bytes()),
        )
        self.assertNotIn(str(settings), json.dumps(manifest))

    def test_settings_file_symlink_is_rejected(self):
        settings = self.root / "settings.json"
        settings.write_text("{}", encoding="utf-8")
        link = self.root / "settings-link.json"
        link.symlink_to(settings)
        with self.assertRaisesRegex(MesenCaptureError, "settings file must not be a symbolic link"):
            self.run_capture(
                FakeMesenTransport(self.tested_rom),
                settings_file=link,
            )

    def test_controller_route_requires_explicit_opt_in_and_restores_input(self):
        transport = FakeMesenTransport(self.tested_rom)
        route = {
            "route_id": "synthetic-two-button-route",
            "events": [
                {"frame": 0, "buttons": ["A"], "duration_frames": 2},
                {"frame": 3, "buttons": ["start"], "duration_frames": 1},
            ],
        }
        with self.assertRaisesRegex(MesenCaptureError, "explicit allow_controller_input"):
            self.run_capture(transport, route=route, allow=False)
        self.assertFalse(transport.connected)

        captured = self.run_capture(transport, route=route, allow=True)
        self.assertEqual(captured["frames_stepped"], 4)
        commands = [name for name, _ in transport.commands]
        self.assertEqual(commands.count("setControllerInput"), 2)
        self.assertEqual(commands.count("clearControllerInput"), 3)
        self.assertEqual(commands.count("step"), 4)
        self.assertEqual(commands.count("waitForEvent"), 4)
        set_calls = [args for name, args in transport.commands if name == "setControllerInput"]
        self.assertTrue(set_calls[0]["buttons"]["a"])
        self.assertTrue(set_calls[1]["buttons"]["start"])

    def test_loaded_rom_path_mismatch_fails_closed(self):
        wrong_rom = self.root / "different.sfc"
        wrong_rom.write_bytes(self.tested_rom.read_bytes())
        transport = FakeMesenTransport(wrong_rom)
        with self.assertRaisesRegex(MesenCaptureError, "does not match tested ROM"):
            self.run_capture(transport)
        self.assertTrue(transport.closed)

    def test_controller_route_cleanup_releases_buttons_on_frame_failure(self):
        class FailingTransport(FakeMesenTransport):
            def command(self, name, **arguments):
                if name == "waitForEvent":
                    self.commands.append((name, arguments))
                    return {
                        "success": True,
                        "data": {"triggered": False, "timedOut": True},
                    }
                return super().command(name, **arguments)

        transport = FailingTransport(self.tested_rom)
        route = {
            "route_id": "synthetic-timeout-route",
            "events": [{"frame": 0, "buttons": ["B"], "duration_frames": 1}],
        }
        with self.assertRaisesRegex(MesenCaptureError, "timed out"):
            self.run_capture(transport, route=route, allow=True)
        self.assertTrue(transport.closed)
        self.assertIn(("clearControllerInput", {"port": 0}), transport.commands)


if __name__ == "__main__":
    unittest.main()
