"""Synthetic tests for the Stable-Retro/Snes9x local capture adapter."""
from __future__ import annotations

import ctypes
import hashlib
import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from sfc_platform.capture import _load_capture_manifest, ingest_capture
from sfc_platform.snes9x_stable_retro import (
    LibretroVideoRamReader,
    Snes9xCaptureError,
    capture_snes9x_stable_retro,
)
from sfc_platform.state import ProjectStore


ENGINE_COMMIT = "5c212c2f27583024f18d13d679ee508bfc158010"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class FakeExport:
    def __init__(self, function):
        self.function = function
        self.argtypes = None
        self.restype = None

    def __call__(self, *args):
        return self.function(*args)


class FakeCoreLibrary:
    def __init__(self, payload):
        self.buffer = ctypes.create_string_buffer(payload)
        pointer = ctypes.addressof(self.buffer)
        self.retro_get_memory_data = FakeExport(
            lambda region: pointer if region == 3 else 0
        )
        self.retro_get_memory_size = FakeExport(
            lambda region: len(payload) if region == 3 else 0
        )


class FakeRgb:
    shape = (224, 256, 3)


class FakeNumpy:
    uint8 = "uint8"

    @staticmethod
    def zeros(length, dtype=None):
        return [0] * length

    @staticmethod
    def asarray(value, dtype=None):
        return value


class FakeImage:
    def __init__(self, rgb):
        self.rgb = rgb

    def save(self, path):
        Path(path).write_bytes(b"synthetic Snes9x framebuffer PNG")


class FakeImageModule:
    @staticmethod
    def fromarray(rgb, mode="RGB"):
        if mode != "RGB":
            raise AssertionError("unexpected image mode")
        return FakeImage(rgb)


class FakeSnes9xEmulator:
    def __init__(self, rom_path):
        self.rom_path = rom_path
        self.steps = 0
        self.masks = []

    def set_button_mask(self, mask, player):
        self.masks.append((list(mask), player))

    def step(self):
        self.steps += 1

    def get_screen(self):
        return FakeRgb()

    def get_resolution(self):
        return (256, 224)


class FakeMemoryBridge:
    def __init__(self, payload=b"V" * 65536):
        self.payload = payload

    def video_ram(self):
        return self.payload


class FakeStableRetro:
    __version__ = "1.0.2"

    def __init__(self, core_path):
        self.core_path = core_path
        self.emulator = None

    def get_romfile_system(self, rom_path):
        return "SNES"

    def get_system_info(self, system):
        return {
            "lib": "snes9x",
            "version": "1.62",
            "buttons": [
                "B", "Y", "SELECT", "START", "UP", "DOWN",
                "LEFT", "RIGHT", "A", "X", "L", "R",
            ],
        }

    def get_core_path(self, system):
        return str(self.core_path)

    def RetroEmulator(self, rom_path):
        self.emulator = FakeSnes9xEmulator(rom_path)
        return self.emulator


class LibretroVideoRamReaderTests(unittest.TestCase):
    def test_reads_exact_video_ram_region_through_libretro_exports(self):
        payload = bytes((index % 256 for index in range(65536)))
        fake_library = FakeCoreLibrary(payload)
        with patch(
            "sfc_platform.snes9x_stable_retro.ctypes.CDLL",
            return_value=fake_library,
        ) as load_library:
            with tempfile.TemporaryDirectory() as temp:
                core = Path(temp) / "snes9x_libretro.so"
                core.write_bytes(b"synthetic shared library marker")
                reader = LibretroVideoRamReader(core)
                actual = reader.video_ram()
        load_library.assert_called_once()
        self.assertEqual(actual, payload)
        self.assertEqual(len(actual), 65536)

    def test_rejects_wrong_video_ram_size(self):
        fake_library = FakeCoreLibrary(b"short-vram")
        with patch(
            "sfc_platform.snes9x_stable_retro.ctypes.CDLL",
            return_value=fake_library,
        ):
            with tempfile.TemporaryDirectory() as temp:
                core = Path(temp) / "snes9x_libretro.so"
                core.write_bytes(b"synthetic shared library marker")
                reader = LibretroVideoRamReader(core)
                with self.assertRaisesRegex(Snes9xCaptureError, "expected 65536"):
                    reader.video_ram()

    def test_missing_libretro_memory_exports_are_reported(self):
        class EmptyLibrary:
            pass

        with patch(
            "sfc_platform.snes9x_stable_retro.ctypes.CDLL",
            return_value=EmptyLibrary(),
        ):
            with tempfile.TemporaryDirectory() as temp:
                core = Path(temp) / "snes9x_libretro.so"
                core.write_bytes(b"synthetic shared library marker")
                with self.assertRaisesRegex(Snes9xCaptureError, "does not expose"):
                    LibretroVideoRamReader(core)


class StableRetroCaptureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.tested_rom = self.root / "candidate-only.sfc"
        self.tested_rom.write_bytes(b"synthetic Snes9x candidate ROM")
        self.original_rom = b"synthetic registered source ROM"
        self.source_sha = sha(self.original_rom)
        self.core_path = self.root / "snes9x_libretro.so"
        self.core_path.write_bytes(b"synthetic fake core binary")
        self.private_root = self.root / "private-projects"
        self.project = {
            "schema_version": 1,
            "game_id": "snes9x-capture-fixture",
            "title": "Synthetic Snes9x Capture Fixture",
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
            "workspace": "./private-workspace/snes9x-capture-fixture",
        }
        ProjectStore(self.private_root).register(self.project)
        self.stable = FakeStableRetro(self.core_path)

    def tearDown(self):
        self.temp.cleanup()

    def run_capture(self, route=None, allow=False, settings_file=None):
        return capture_snes9x_stable_retro(
            tested_rom_path=self.tested_rom,
            source_rom_sha256=self.source_sha,
            game_id=self.project["game_id"],
            capture_id="synthetic-snes9x-capture-001",
            scene_id="synthetic-title-screen",
            artifact_root=self.root / "capture-output",
            route=route,
            allow_controller_input=allow,
            settings_file=settings_file,
            stable_retro_module=self.stable,
            numpy_module=FakeNumpy(),
            image_module=FakeImageModule(),
            memory_bridge=FakeMemoryBridge(),
        )

    def test_fresh_snes9x_session_captures_frame_and_core_provenance(self):
        captured = self.run_capture()
        manifest = _load_capture_manifest(captured["manifest_path"])
        self.assertEqual(manifest["emulator"]["name"], "Snes9x")
        self.assertEqual(manifest["emulator"]["core_name"], "snes9x")
        self.assertEqual(
            manifest["emulator"]["core_sha256"],
            sha(self.core_path.read_bytes()),
        )
        self.assertEqual(manifest["input_route"]["initial_state"], "power_on")
        self.assertEqual(captured["frames_stepped"], 0)
        self.assertTrue((self.root / "capture-output" / "screenshot.png").is_file())
        runtime = (self.root / "capture-output" / "runtime-info.json").read_text(encoding="utf-8")
        self.assertIn('"core_sha256"', runtime)
        self.assertIn('"vram_capture"', runtime)
        self.assertIn('"status": "captured"', runtime)
        vram = self.root / "capture-output" / "vram.bin"
        self.assertEqual(vram.stat().st_size, 65536)
        self.assertIn("vram.bin", {item["path"] for item in manifest["artifacts"]})

        evidence = ingest_capture(
            private_root=self.private_root,
            game_id=self.project["game_id"],
            manifest_path=captured["manifest_path"],
            artifact_root=captured["artifact_root"],
            tested_rom_path=self.tested_rom,
        )
        self.assertEqual(evidence["status"], "candidate")
        self.assertEqual(evidence["capture"]["emulator"]["name"], "Snes9x")
        self.assertIn("vram.bin", evidence["artifact_hashes"])

    def test_settings_file_sha256_is_included_in_snes9x_emulator_identity(self):
        settings = self.root / "snes9x-settings.cfg"
        settings.write_text("video_filter = none\\nregion = auto\\n", encoding="utf-8")
        captured = self.run_capture(settings_file=settings)
        manifest = _load_capture_manifest(captured["manifest_path"])
        self.assertEqual(
            manifest["emulator"]["settings_sha256"],
            sha(settings.read_bytes()),
        )
        self.assertNotIn(str(settings), json.dumps(manifest))

    def test_settings_file_symlink_is_rejected(self):
        settings = self.root / "settings.cfg"
        settings.write_text("{}", encoding="utf-8")
        link = self.root / "settings-link.cfg"
        link.symlink_to(settings)
        with self.assertRaisesRegex(Snes9xCaptureError, "settings file must not be a symbolic link"):
            self.run_capture(settings_file=link)

    def test_route_replay_requires_opt_in_and_maps_core_buttons(self):
        route = {
            "route_id": "synthetic-start-route",
            "events": [
                {"frame": 2, "buttons": ["start"], "duration_frames": 1},
                {"frame": 3, "buttons": ["A"], "duration_frames": 2},
            ],
        }
        with self.assertRaisesRegex(Snes9xCaptureError, "explicit allow_controller_input"):
            self.run_capture(route=route, allow=False)
        captured = self.run_capture(route=route, allow=True)
        self.assertEqual(captured["frames_stepped"], 5)
        self.assertEqual(self.stable.emulator.steps, 5)
        self.assertEqual(self.stable.emulator.masks[2][0][3], 1)
        self.assertEqual(self.stable.emulator.masks[4][0][8], 1)
        self.assertEqual(self.stable.emulator.masks[4][0][3], 0)
        self.assertEqual(self.stable.emulator.masks[-1][0][3], 0)

    def test_unavailable_libretro_video_memory_is_reported_without_fabricating_vram(self):
        class EmptyMemory:
            def video_ram(self):
                return b"not-a-full-vram-dump"

        captured = capture_snes9x_stable_retro(
            tested_rom_path=self.tested_rom,
            source_rom_sha256=self.source_sha,
            game_id=self.project["game_id"],
            capture_id="synthetic-snes9x-no-vram",
            scene_id="synthetic-no-vram-scene",
            artifact_root=self.root / "no-vram-output",
            stable_retro_module=self.stable,
            numpy_module=FakeNumpy(),
            image_module=FakeImageModule(),
            memory_bridge=EmptyMemory(),
        )
        manifest = _load_capture_manifest(captured["manifest_path"])
        self.assertEqual(captured["vram_capture"]["status"], "unavailable")
        self.assertNotIn("vram.bin", {item["path"] for item in manifest["artifacts"]})
        runtime = json.loads(
            (self.root / "no-vram-output" / "runtime-info.json").read_text(encoding="utf-8")
        )
        self.assertEqual(runtime["vram_capture"]["status"], "unavailable")

    def test_unknown_core_and_unknown_button_fail_closed(self):
        class WrongCore(FakeStableRetro):
            def get_system_info(self, system):
                return {"lib": "other-core", "buttons": ["A"]}

        wrong = WrongCore(self.core_path)
        with self.assertRaisesRegex(Snes9xCaptureError, "not the Snes9x core"):
            capture_snes9x_stable_retro(
                tested_rom_path=self.tested_rom,
                source_rom_sha256=self.source_sha,
                game_id=self.project["game_id"],
                capture_id="wrong-core-test",
                scene_id="scene",
                artifact_root=self.root / "wrong-core-output",
                stable_retro_module=wrong,
                numpy_module=FakeNumpy(),
                image_module=FakeImageModule(),
            )

        route = {
            "route_id": "unsupported-button",
            "events": [{"frame": 0, "buttons": ["Z"], "duration_frames": 1}],
        }
        with self.assertRaisesRegex(Snes9xCaptureError, "not supported"):
            self.run_capture(route=route, allow=True)


if __name__ == "__main__":
    unittest.main()
