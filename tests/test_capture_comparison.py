"""Synthetic-only tests for baseline/candidate emulator capture comparison."""
from __future__ import annotations

import hashlib
import json
import tempfile
from io import BytesIO
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker
from PIL import Image

from sfc_platform.cli import main
from sfc_platform.compare import CaptureComparisonError, compare_capture_packages


SOURCE_SHA = "a" * 64
BASELINE_TEST_SHA = "b" * 64
CANDIDATE_TEST_SHA = "c" * 64


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def synthetic_png(*, pixel: tuple[int, int, int] | None = None) -> bytes:
    image = Image.new("RGB", (4, 4), (0, 0, 0))
    if pixel is not None:
        image.putpixel((1, 2), pixel)
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def capture_manifest(capture_id, tested_sha, artifacts, *, route_id="power-on-title"):
    return {
        "schema_version": 1,
        "capture_id": capture_id,
        "game_id": "capture-compare-fixture",
        "source_rom_sha256": SOURCE_SHA,
        "tested_rom_sha256": tested_sha,
        "captured_at": "2026-12-24T08:00:00Z",
        "scene_id": "title-screen",
        "emulator": {
            "name": "Mesen2",
            "version": "2.1.1",
            "settings_sha256": "f" * 64,
        },
        "input_route": {
            "route_id": route_id,
            "initial_state": "power_on",
            "events": [
                {"frame": 0, "buttons": ["start"], "duration_frames": 1},
            ],
        },
        "artifacts": artifacts,
    }


class CaptureComparisonTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.baseline_root = self.root / "baseline"
        self.candidate_root = self.root / "candidate"
        self.baseline_root.mkdir()
        self.candidate_root.mkdir()

        base_vram = bytearray(65536)
        candidate_vram = bytearray(65536)
        candidate_vram[10] = 0x11
        candidate_vram[11] = 0x22
        candidate_vram[100] = 0x33

        self.base_files = {
            "screenshot.png": synthetic_png(),
            "vram.bin": bytes(base_vram),
            "ipc-info.json": b'{"pipe":"baseline"}',
            "ppu-state.json": b'{"frame":100}',
        }
        self.candidate_files = {
            "screenshot.png": synthetic_png(pixel=(255, 0, 0)),
            "vram.bin": bytes(candidate_vram),
            "ipc-info.json": b'{"pipe":"candidate"}',
            "ppu-state.json": b'{"frame":100}',
        }
        for name, payload in self.base_files.items():
            (self.baseline_root / name).write_bytes(payload)
        for name, payload in self.candidate_files.items():
            (self.candidate_root / name).write_bytes(payload)

        self.baseline_path = self.root / "baseline.capture.json"
        self.candidate_path = self.root / "candidate.capture.json"
        self.baseline = capture_manifest(
            "baseline-scene",
            BASELINE_TEST_SHA,
            [
                {"kind": "screenshot", "path": "screenshot.png", "sha256": sha(self.base_files["screenshot.png"])},
                {"kind": "vram_dump", "path": "vram.bin", "sha256": sha(self.base_files["vram.bin"])},
                {"kind": "other", "path": "ipc-info.json", "sha256": sha(self.base_files["ipc-info.json"])},
                {"kind": "other", "path": "ppu-state.json", "sha256": sha(self.base_files["ppu-state.json"])},
            ],
        )
        self.candidate = capture_manifest(
            "candidate-scene",
            CANDIDATE_TEST_SHA,
            [
                {"kind": "screenshot", "path": "screenshot.png", "sha256": sha(self.candidate_files["screenshot.png"])},
                {"kind": "vram_dump", "path": "vram.bin", "sha256": sha(self.candidate_files["vram.bin"])},
                {"kind": "other", "path": "ipc-info.json", "sha256": sha(self.candidate_files["ipc-info.json"])},
                {"kind": "other", "path": "ppu-state.json", "sha256": sha(self.candidate_files["ppu-state.json"])},
            ],
        )
        self.write_manifests()

    def tearDown(self):
        self.temp.cleanup()

    def write_manifests(self):
        self.baseline_path.write_text(
            json.dumps(self.baseline, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        self.candidate_path.write_text(
            json.dumps(self.candidate, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def compare(self):
        return compare_capture_packages(
            baseline_manifest_path=self.baseline_path,
            baseline_artifact_root=self.baseline_root,
            candidate_manifest_path=self.candidate_path,
            candidate_artifact_root=self.candidate_root,
        )

    def test_matching_capture_conditions_compare_screenshot_hash_and_vram_ranges(self):
        report = self.compare()
        self.assertEqual(report["status"], "done")
        self.assertTrue(report["compatibility"]["source_rom_sha256"])
        self.assertTrue(report["compatibility"]["input_route"])
        self.assertTrue(report["compatibility"]["tested_roms_differ"])
        self.assertEqual(report["compatibility"]["settings_fingerprint"], "matched")
        self.assertFalse(report["screenshot"]["file_bytes_equal"])
        self.assertEqual(report["screenshot"]["comparison_scope"], "pixel_and_file_sha256")
        self.assertFalse(report["screenshot"]["pixel_comparison"]["pixel_equal"])
        self.assertEqual(report["screenshot"]["pixel_comparison"]["total_pixels"], 16)
        self.assertEqual(report["screenshot"]["pixel_comparison"]["differing_pixels"], 1)
        self.assertEqual(report["vram"]["status"], "compared")
        self.assertEqual(report["vram"]["size_bytes"], 65536)
        self.assertEqual(report["vram"]["differing_bytes"], 3)
        self.assertEqual(
            report["vram"]["differing_ranges"],
            [
                {"start_offset": 10, "end_offset_exclusive": 12},
                {"start_offset": 100, "end_offset_exclusive": 101},
            ],
        )
        schema_path = Path(__file__).resolve().parents[1] / "schemas" / "capture-comparison-report.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        validator = Draft202012Validator(schema, format_checker=FormatChecker())
        self.assertEqual(list(validator.iter_errors(report)), [])

    def test_route_or_emulator_mismatch_blocks_comparison(self):
        self.candidate["input_route"]["route_id"] = "different-route"
        self.write_manifests()
        with self.assertRaisesRegex(CaptureComparisonError, "input_route"):
            self.compare()

        self.candidate["input_route"] = self.baseline["input_route"]
        self.candidate["emulator"]["version"] = "different-version"
        self.write_manifests()
        with self.assertRaisesRegex(CaptureComparisonError, "emulator_identity"):
            self.compare()

    def test_different_settings_fingerprint_blocks_comparison(self):
        self.candidate["emulator"]["settings_sha256"] = "e" * 64
        self.write_manifests()
        with self.assertRaisesRegex(CaptureComparisonError, "settings_fingerprint"):
            self.compare()

    def test_missing_settings_fingerprint_returns_partial(self):
        self.baseline["emulator"].pop("settings_sha256")
        self.candidate["emulator"].pop("settings_sha256")
        self.write_manifests()
        report = self.compare()
        self.assertEqual(report["status"], "partial")
        self.assertEqual(report["compatibility"]["settings_fingerprint"], "not_recorded")
        self.assertEqual(report["vram"]["status"], "compared")

    def test_different_snes9x_core_binary_hash_blocks_comparison(self):
        identity = {
            "name": "Snes9x",
            "version": "unknown",
            "core_name": "snes9x",
            "core_version": "unknown",
            "core_sha256": "d" * 64,
            "settings_sha256": "f" * 64,
        }
        self.baseline["emulator"] = dict(identity)
        self.candidate["emulator"] = dict(identity)
        self.write_manifests()
        report = self.compare()
        self.assertEqual(report["status"], "partial")
        self.assertEqual(report["compatibility"]["settings_fingerprint"], "not_recorded")
        self.assertEqual(report["vram"]["status"], "compared")

        self.candidate["emulator"]["core_sha256"] = "e" * 64
        self.write_manifests()
        with self.assertRaisesRegex(CaptureComparisonError, "emulator_identity"):
            self.compare()

    def test_different_source_project_or_scene_blocks_comparison(self):
        self.candidate["source_rom_sha256"] = "d" * 64
        self.write_manifests()
        with self.assertRaisesRegex(CaptureComparisonError, "source_rom_sha256"):
            self.compare()

        self.candidate["source_rom_sha256"] = SOURCE_SHA
        self.candidate["scene_id"] = "different-scene"
        self.write_manifests()
        with self.assertRaisesRegex(CaptureComparisonError, "scene_id"):
            self.compare()

    def test_vram_artifact_hash_mismatch_is_rejected(self):
        path = self.candidate_root / "vram.bin"
        path.write_bytes(b"modified after manifest")
        with self.assertRaisesRegex(CaptureComparisonError, "SHA-256 mismatch"):
            self.compare()

    def test_missing_vram_produces_partial_report_not_false_success(self):
        self.candidate["artifacts"] = [self.candidate["artifacts"][0]]
        self.write_manifests()
        report = self.compare()
        self.assertEqual(report["status"], "partial")
        self.assertEqual(report["vram"]["status"], "not_comparable")

        self.baseline["artifacts"] = [self.baseline["artifacts"][0]]
        self.write_manifests()
        report = self.compare()
        self.assertEqual(report["status"], "partial")
        self.assertEqual(report["vram"]["status"], "unavailable")

    def test_cli_writes_schema_valid_comparison_report(self):
        output = self.root / "comparison-report.json"
        stdout = StringIO()
        with redirect_stdout(stdout):
            code = main([
                "compare-captures",
                "--baseline-manifest", str(self.baseline_path),
                "--baseline-artifact-root", str(self.baseline_root),
                "--candidate-manifest", str(self.candidate_path),
                "--candidate-artifact-root", str(self.candidate_root),
                "--report", str(output),
            ])
        self.assertEqual(code, 0, stdout.getvalue())
        report = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "done")
        self.assertIn('"vram_differing_bytes": 3', stdout.getvalue())
        diff_path = output.with_suffix(".diff.png")
        self.assertTrue(diff_path.is_file())
        self.assertEqual(
            Image.open(diff_path).convert("RGB").getpixel((1, 2)),
            (255, 0, 0),
        )
        self.assertEqual(
            report["screenshot"]["pixel_comparison"]["diff_image"]["sha256"],
            sha(diff_path.read_bytes()),
        )

    def test_cli_returns_partial_when_vram_is_missing_from_one_capture(self):
        self.candidate["artifacts"] = [self.candidate["artifacts"][0]]
        self.write_manifests()
        output = self.root / "partial-report.json"
        stdout = StringIO()
        with redirect_stdout(stdout):
            code = main([
                "compare-captures",
                "--baseline-manifest", str(self.baseline_path),
                "--baseline-artifact-root", str(self.baseline_root),
                "--candidate-manifest", str(self.candidate_path),
                "--candidate-artifact-root", str(self.candidate_root),
                "--report", str(output),
            ])
        self.assertEqual(code, 3, stdout.getvalue())
        self.assertEqual(json.loads(output.read_text(encoding="utf-8"))["status"], "partial")


if __name__ == "__main__":
    unittest.main()
