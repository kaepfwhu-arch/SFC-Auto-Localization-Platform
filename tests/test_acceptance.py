"""Synthetic-only tests for human-reviewed emulator acceptance reports."""
from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker

from sfc_platform.acceptance import (
    AcceptanceError,
    prepare_acceptance_report,
    review_acceptance_report,
)
from sfc_platform.cli import main


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def comparison_report(*, status="done"):
    return {
        "schema_version": 1,
        "status": status,
        "game_id": "acceptance-fixture",
        "scene_id": "synthetic-title-screen",
        "baseline": {
            "capture_id": "synthetic-baseline",
            "tested_rom_sha256": "a" * 64,
        },
        "candidate": {
            "capture_id": "synthetic-candidate",
            "tested_rom_sha256": "b" * 64,
        },
        "compatibility": {
            "game_id": True,
            "source_rom_sha256": True,
            "scene_id": True,
            "emulator_identity": True,
            "input_route": True,
            "tested_roms_differ": True,
            "settings_fingerprint": "matched",
        },
        "screenshot": {
            "status": "compared",
            "baseline_sha256": "c" * 64,
            "candidate_sha256": "d" * 64,
            "baseline_size_bytes": 120,
            "candidate_size_bytes": 125,
            "file_bytes_equal": False,
            "comparison_scope": "pixel_and_file_sha256",
            "pixel_comparison": {
                "width": 256,
                "height": 224,
                "total_pixels": 57344,
                "differing_pixels": 3,
                "differing_pixel_ratio": 3 / 57344,
                "mean_absolute_channel_difference": 0.01,
                "max_absolute_channel_difference": 32,
                "pixel_equal": False,
            },
        },
        "vram": {
            "status": "compared" if status == "done" else "not_comparable",
            "size_bytes": 65536,
            "baseline_sha256": "e" * 64,
            "candidate_sha256": "f" * 64,
            "differing_bytes": 2,
            "differing_ranges": [
                {"start_offset": 10, "end_offset_exclusive": 12}
            ],
            "ranges_truncated": False,
        },
        "notes": ["Synthetic fixture; no commercial ROM or gameplay was used."],
    }


class AcceptanceReportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.comparison_path = self.root / "comparison.json"
        self.acceptance_path = self.root / "acceptance.json"
        self.write_comparison(comparison_report())

    def tearDown(self):
        self.temp.cleanup()

    def write_comparison(self, value):
        self.comparison_path.write_text(
            json.dumps(value, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def prepare(self, comparison=None):
        if comparison is not None:
            self.write_comparison(comparison)
        return prepare_acceptance_report(
            comparison_report_path=self.comparison_path,
            acceptance_id="acceptance-scene-001",
            output_path=self.acceptance_path,
        )

    def review(self, **overrides):
        args = {
            "acceptance_report_path": self.acceptance_path,
            "comparison_report_path": self.comparison_path,
            "reviewer": "human-reviewer",
            "decision": "accepted",
            "screenshot_review": "passed",
            "vram_review": "passed",
            "text_legibility_review": "passed",
            "notes": ["Synthetic test review only."],
            "reviewed_at": "2026-12-24T06:35:00Z",
        }
        args.update(overrides)
        return review_acceptance_report(**args)

    def test_prepare_creates_schema_valid_pending_report_bound_to_exact_comparison(self):
        report = self.prepare()
        self.assertEqual(report["status"], "pending_review")
        self.assertEqual(report["comparison_sha256"], sha(self.comparison_path.read_bytes()))
        self.assertIsNone(report["human_review"]["reviewer"])
        self.assertTrue(self.acceptance_path.is_file())

        schema_path = Path(__file__).resolve().parents[1] / "schemas" / "emulator-acceptance-report.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        validator = Draft202012Validator(schema, format_checker=FormatChecker())
        self.assertEqual(list(validator.iter_errors(report)), [])

    def test_partial_comparison_creates_blocked_report(self):
        report = self.prepare(comparison_report(status="partial"))
        self.assertEqual(report["status"], "blocked")
        self.assertEqual(report["comparison_status"], "partial")
        with self.assertRaisesRegex(AcceptanceError, "only pending_review"):
            self.review()

    def test_acceptance_requires_all_three_human_reviews_to_pass(self):
        self.prepare()
        accepted = self.review()
        self.assertEqual(accepted["status"], "accepted")
        self.assertEqual(accepted["human_review"]["screenshot"], "passed")
        self.assertEqual(accepted["human_review"]["vram"], "passed")
        self.assertEqual(accepted["human_review"]["text_legibility"], "passed")
        self.assertEqual(accepted["human_review"]["reviewer"], "human-reviewer")

        schema_path = Path(__file__).resolve().parents[1] / "schemas" / "emulator-acceptance-report.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        validator = Draft202012Validator(schema, format_checker=FormatChecker())
        self.assertEqual(list(validator.iter_errors(accepted)), [])

    def test_acceptance_is_rejected_when_any_human_check_does_not_pass(self):
        self.prepare()
        with self.assertRaisesRegex(AcceptanceError, "all to pass"):
            self.review(text_legibility_review="failed")
        with self.assertRaisesRegex(AcceptanceError, "all to pass"):
            self.review(vram_review="failed")

    def test_rejected_decision_requires_at_least_one_failed_review(self):
        self.prepare()
        with self.assertRaisesRegex(AcceptanceError, "at least one failed"):
            self.review(decision="rejected")
        rejected = self.review(
            decision="rejected",
            screenshot_review="failed",
            notes=["Text rendering is not acceptable in this synthetic fixture."],
        )
        self.assertEqual(rejected["status"], "rejected")
        self.assertEqual(rejected["human_review"]["screenshot"], "failed")

    def test_modified_comparison_report_cannot_be_reviewed(self):
        self.prepare()
        value = comparison_report()
        value["scene_id"] = "changed-after-prepare"
        self.write_comparison(value)
        with self.assertRaisesRegex(AcceptanceError, "SHA-256 changed"):
            self.review()

    def test_cli_prepare_and_review_commands(self):
        out = StringIO()
        with redirect_stdout(out):
            code = main([
                "prepare-acceptance-report",
                "--comparison-report", str(self.comparison_path),
                "--acceptance-id", "acceptance-cli-001",
                "--output", str(self.acceptance_path),
            ])
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn('"status": "pending_review"', out.getvalue())

        out = StringIO()
        with redirect_stdout(out):
            code = main([
                "review-acceptance-report",
                "--acceptance-report", str(self.acceptance_path),
                "--comparison-report", str(self.comparison_path),
                "--reviewer", "manual-reviewer",
                "--decision", "accepted",
                "--screenshot-review", "passed",
                "--vram-review", "passed",
                "--text-legibility-review", "passed",
            ])
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn('"status": "accepted"', out.getvalue())
        final = json.loads(self.acceptance_path.read_text(encoding="utf-8"))
        self.assertEqual(final["human_review"]["reviewer"], "manual-reviewer")


if __name__ == "__main__":
    unittest.main()
