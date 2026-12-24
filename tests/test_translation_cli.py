"""End-to-end CLI tests using generated translation data only."""
from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

from sfc_platform.cli import main
from sfc_platform.translation import build_translation_job, build_translation_result


ENGINE = {
    "name": "sfcloc",
    "version": "0.1.0",
    "repository": "sierbttoto/sfc-localization-harness-ci",
    "commit": "5c212c2f27583024f18d13d679ee508bfc158010",
}
PROJECT = {
    "project_id": "cli-synthetic",
    "source_rom_sha256": "a" * 64,
    "source_language": "ja-JP",
    "target_language": "zh-Hant-TW",
}
BATCH = {
    "batch_id": "0001",
    "instructions": "Synthetic CLI translation. Preserve control codes.",
    "glossary": {"あい": "愛"},
    "items": [{"id": "msg:001", "ja": "あい<END>",
               "max_cells": 8, "max_bytes": 12}],
}


def write_json(path: Path, value) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


class TranslationCliTests(unittest.TestCase):
    def test_package_export_creates_job_and_digest_manifest(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            project_path = write_json(root / "project.json", PROJECT)
            engine_path = write_json(root / "engine.json", ENGINE)
            batch_bytes = json.dumps(BATCH, ensure_ascii=False).encode("utf-8")
            export_path = write_json(root / "export.json", {
                "status": "done",
                "jobs": [{
                    "file_name": "batch_0001.json",
                    "sha256": hashlib.sha256(batch_bytes).hexdigest(),
                    "content": BATCH,
                }],
            })
            out_dir = root / "out"

            stdout = StringIO()
            with redirect_stdout(stdout):
                code = main([
                    "package-export",
                    "--project-meta", str(project_path),
                    "--engine-identity", str(engine_path),
                    "--engine-export", str(export_path),
                    "--output-dir", str(out_dir),
                ])

            self.assertEqual(code, 0, stdout.getvalue())
            manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["status"], "done")
            self.assertEqual(len(manifest["jobs"]), 1)
            job_path = out_dir / manifest["jobs"][0]["file"]
            job = json.loads(job_path.read_text(encoding="utf-8"))
            self.assertEqual(job["project"]["project_id"], PROJECT["project_id"])
            self.assertNotIn("rom_path", job)
            self.assertNotIn("rom_bytes", job)
            self.assertEqual(
                hashlib.sha256(job_path.read_bytes()).hexdigest(),
                manifest["jobs"][0]["sha256"],
            )

    def test_validate_result_cli_writes_deterministic_report(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            job = build_translation_job(PROJECT, ENGINE, BATCH)
            rows = [{"id": "msg:001", "zh": "愛<END>"}]
            result = build_translation_result(job, rows)
            accepted = {"status": "done", "accepted": {"msg:001": "愛<END>"}, "problems": []}

            job_path = write_json(root / "job.json", job)
            result_path = write_json(root / "result.json", result)
            engine_path = write_json(root / "engine-validation.json", accepted)
            report_path = root / "reports" / "report.json"

            stdout = StringIO()
            with redirect_stdout(stdout):
                code = main([
                    "validate-result",
                    "--job", str(job_path),
                    "--result", str(result_path),
                    "--engine-validation", str(engine_path),
                    "--report", str(report_path),
                ])
            self.assertEqual(code, 0, stdout.getvalue())
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(report["status"], "done")
            self.assertEqual(report["accepted"], {"msg:001": "愛<END>"})
            self.assertEqual(report["problems"], [])

    def test_validate_result_cli_returns_nonzero_and_writes_failure_report(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            job = build_translation_job(PROJECT, ENGINE, BATCH)
            rows = [{"id": "msg:001", "zh": "愛"}]  # missing <END>
            result = build_translation_result(job, rows)
            failed_engine = {
                "status": "failed",
                "accepted": {},
                "problems": ["control-code-mismatch: msg:001"],
            }

            job_path = write_json(root / "job.json", job)
            result_path = write_json(root / "result.json", result)
            engine_path = write_json(root / "engine-validation.json", failed_engine)
            report_path = root / "report.json"

            stderr = StringIO()
            with redirect_stderr(stderr):
                code = main([
                    "validate-result",
                    "--job", str(job_path),
                    "--result", str(result_path),
                    "--engine-validation", str(engine_path),
                    "--report", str(report_path),
                ])
            self.assertEqual(code, 2)
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(report["status"], "failed")
            self.assertEqual(report["accepted"], {})
            self.assertTrue(report["problems"])

    def test_cli_rejects_unknown_schema_version_before_import(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            job = build_translation_job(PROJECT, ENGINE, BATCH)
            job["schema_version"] = 2
            job_path = write_json(root / "job-v2.json", job)
            result_path = write_json(root / "result.json", {})
            engine_path = write_json(root / "engine-validation.json", {})
            report_path = root / "report.json"

            stderr = StringIO()
            with redirect_stderr(stderr):
                code = main([
                    "validate-result",
                    "--job", str(job_path),
                    "--result", str(result_path),
                    "--engine-validation", str(engine_path),
                    "--report", str(report_path),
                ])
            self.assertEqual(code, 2)
            self.assertIn("translation-job.schema.json", stderr.getvalue())
            self.assertFalse(report_path.exists())

    def test_missing_input_file_returns_actionable_error(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            stderr = StringIO()
            with redirect_stderr(stderr):
                code = main([
                    "validate-result",
                    "--job", str(root / "missing-job.json"),
                    "--result", str(root / "missing-result.json"),
                    "--engine-validation", str(root / "missing-engine.json"),
                    "--report", str(root / "report.json"),
                ])
            self.assertEqual(code, 2)
            self.assertIn("cannot read", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
