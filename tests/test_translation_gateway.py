"""Versioned translation gateway contract tests; all data is synthetic."""
from __future__ import annotations

import json
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker

from sfc_platform.translation import (
    TranslationGatewayError,
    build_translation_job,
    build_translation_result,
    package_engine_export,
    require_supported_schema_version,
    validate_translation_result,
)


ROOT = Path(__file__).resolve().parents[1]
ENGINE = {
    "name": "sfcloc",
    "version": "0.1.0",
    "repository": "sierbttoto/sfc-localization-harness-ci",
    "commit": "5c212c2f27583024f18d13d679ee508bfc158010",
}
PROJECT = {
    "project_id": "synthetic-fixture",
    "source_rom_sha256": "a" * 64,
    "source_language": "ja-JP",
    "target_language": "zh-Hant-TW",
}
BATCH = {
    "batch_id": "0000",
    "instructions": "Synthetic translation test. Preserve all control codes.",
    "glossary": {"あい": "愛"},
    "items": [{
        "id": "msg:001",
        "ja": "あい<END>",
        "max_cells": 4,
        "max_bytes": 12,
    }],
}


def make_job():
    return build_translation_job(PROJECT, ENGINE, BATCH)


def engine_ok(translations):
    return {"status": "done", "accepted": translations, "problems": []}


def load_validator(name):
    schema = json.loads((ROOT / "schemas" / name).read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=FormatChecker())


class TranslationGatewayTests(unittest.TestCase):
    def test_job_and_result_envelopes_validate_against_schemas(self):
        job = make_job()
        result = build_translation_result(
            job, [{"id": "msg:001", "zh": "愛<END>"}],
        )
        self.assertEqual(list(load_validator("translation-job.schema.json").iter_errors(job)), [])
        self.assertEqual(list(load_validator("translation-result.schema.json").iter_errors(result)), [])
        self.assertEqual(job["project"]["source_rom_sha256"], PROJECT["source_rom_sha256"])
        self.assertEqual(job["engine"]["commit"], ENGINE["commit"])
        self.assertEqual(
            job["job_id"],
            "synthetic-fixture:0000:" + "a" * 12 + ":" + job["batch_sha256"][:12],
        )

    def test_engine_export_is_packaged_with_file_and_content_provenance(self):
        packaged = package_engine_export(PROJECT, ENGINE, {
            "status": "done",
            "jobs": [{
                "file_name": "batch_0000.json",
                "sha256": "b" * 64,
                "content": BATCH,
            }],
        })
        self.assertEqual(packaged["status"], "done")
        self.assertEqual(len(packaged["jobs"]), 1)
        job = packaged["jobs"][0]
        self.assertEqual(job["engine_batch_file_name"], "batch_0000.json")
        self.assertEqual(job["engine_batch_file_sha256"], "b" * 64)
        self.assertEqual(job["batch_sha256"], make_job()["batch_sha256"])

        waiting = package_engine_export(PROJECT, ENGINE, {
            "status": "waiting", "jobs": [], "notes": ["No batch exists yet."],
        })
        self.assertEqual(waiting["status"], "waiting")
        self.assertEqual(waiting["jobs"], [])

    def test_builder_rejects_duplicate_source_ids_and_bad_engine_pins(self):
        duplicate_batch = dict(BATCH)
        duplicate_batch["items"] = [dict(BATCH["items"][0]), dict(BATCH["items"][0])]
        with self.assertRaisesRegex(TranslationGatewayError, "duplicate source item ID"):
            build_translation_job(PROJECT, ENGINE, duplicate_batch)

        bad_engine = dict(ENGINE, commit="main")
        with self.assertRaisesRegex(TranslationGatewayError, "full 40-character SHA"):
            build_translation_job(PROJECT, bad_engine, BATCH)

    def test_valid_result_is_accepted_and_records_downstream_checks(self):
        job = make_job()
        response = build_translation_result(job, [{"id": "msg:001", "zh": "愛<END>"}])
        report = validate_translation_result(
            job, response, engine_ok({"msg:001": "愛<END>"}),
        )
        self.assertEqual(report["status"], "done")
        self.assertEqual(report["accepted"], {"msg:001": "愛<END>"})
        self.assertEqual(report["problems"], [])
        report_schema = load_validator("translation-validation-report.schema.json")
        self.assertEqual(list(report_schema.iter_errors(report)), [])
        repeated = validate_translation_result(
            job, response, engine_ok({"msg:001": "愛<END>"}),
        )
        self.assertEqual(report, repeated)
        self.assertIn(
            "encoded byte budgets are checked by the sfcloc build gate",
            report["deferred_checks"],
        )
        self.assertIn(
            "complete glossary and Taiwan-usage checks remain in the sfcloc terminology gate",
            report["deferred_checks"],
        )

    def test_duplicate_missing_unknown_and_wrong_job_results_are_rejected(self):
        job = make_job()
        response = build_translation_result(job, [
            {"id": "msg:001", "zh": "愛<END>"},
            {"id": "msg:001", "zh": "愛<END>"},
            {"id": "not-in-job", "zh": "多餘<END>"},
        ])
        response["source_rom_sha256"] = "b" * 64
        response["batch_sha256"] = "c" * 64
        report = validate_translation_result(
            job, response, engine_ok({"msg:001": "愛<END>"}),
        )
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["accepted"], {})
        self.assertIn("duplicate-id:msg:001", report["problems"])
        self.assertIn("unknown-id:not-in-job", report["problems"])
        self.assertIn("metadata-mismatch:source_rom_sha256", report["problems"])
        self.assertIn("metadata-mismatch:batch_sha256", report["problems"])
        report_schema = load_validator("translation-validation-report.schema.json")
        self.assertEqual(list(report_schema.iter_errors(report)), [])
        self.assertEqual(report["problems"], sorted(report["problems"]))

        missing = build_translation_result(job, [])
        missing_report = validate_translation_result(job, missing, engine_ok({}))
        self.assertIn("missing-id:msg:001", missing_report["problems"])

    def test_engine_and_gateway_must_agree_on_accepted_translation_map(self):
        job = make_job()
        response = build_translation_result(job, [{"id": "msg:001", "zh": "愛<END>"}])
        mismatch = validate_translation_result(
            job, response, engine_ok({"msg:001": "不同文字<END>"}),
        )
        self.assertEqual(mismatch["status"], "failed")
        self.assertIn("engine-accepted-result-mismatch", mismatch["problems"])

    def test_unknown_job_schema_version_is_rejected_by_result_builder(self):
        job = make_job()
        job["schema_version"] = 2
        with self.assertRaisesRegex(TranslationGatewayError, "unsupported job schema_version 2"):
            build_translation_result(job, [{"id": "msg:001", "zh": "愛<END>"}])

    def test_unknown_result_schema_version_is_reported_not_interpreted(self):
        job = make_job()
        response = build_translation_result(job, [{"id": "msg:001", "zh": "愛<END>"}])
        response["schema_version"] = 2
        report = validate_translation_result(
            job, response, engine_ok({"msg:001": "愛<END>"}),
        )
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["accepted"], {})
        self.assertTrue(any("unsupported result schema_version 2" in item
                            for item in report["problems"]))

    def test_malformed_unhashable_schema_version_fails_closed(self):
        job = make_job()
        response = build_translation_result(job, [{"id": "msg:001", "zh": "愛<END>"}])
        job["schema_version"] = ["1"]
        report = validate_translation_result(
            job, response, engine_ok({"msg:001": "愛<END>"}),
        )
        self.assertEqual(report["status"], "failed")
        self.assertTrue(any("schema_version must be an integer" in item
                            for item in report["problems"]))

    def test_schema_version_type_is_strict_and_boolean_is_not_integer(self):
        with self.assertRaisesRegex(TranslationGatewayError, "must be an integer"):
            require_supported_schema_version(True, document="job")
        with self.assertRaisesRegex(TranslationGatewayError, "unsupported job schema_version 99"):
            require_supported_schema_version(99, document="job")

    def test_control_code_glossary_and_line_width_failures_are_rejected(self):
        job = make_job()
        response = build_translation_result(
            job, [{"id": "msg:001", "zh": "長長長長長<LF>"}],
        )
        engine_result = {
            "status": "failed",
            "accepted": {},
            "problems": ["control-code-mismatch: msg:001"],
        }
        report = validate_translation_result(job, response, engine_result)
        self.assertEqual(report["status"], "failed")
        self.assertIn("control-code-order-mismatch:msg:001", report["problems"])
        self.assertIn("glossary-mismatch:msg:001:あい", report["problems"])
        self.assertTrue(any(x.startswith("line-overflow:msg:001") for x in report["problems"]))
        self.assertIn("control-code-mismatch: msg:001", report["problems"])


if __name__ == "__main__":
    unittest.main()
