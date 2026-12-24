import json
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker

ROOT = Path(__file__).resolve().parents[1]
SCHEMAS = ROOT / "schemas"


def load_schema(name):
    schema = json.loads((SCHEMAS / name).read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=FormatChecker())


class SchemaContractTests(unittest.TestCase):
    def test_all_schemas_are_valid_json_schema(self):
        for path in sorted(SCHEMAS.glob("*.schema.json")):
            with self.subTest(schema=path.name):
                Draft202012Validator.check_schema(
                    json.loads(path.read_text(encoding="utf-8"))
                )

    def test_valid_synthetic_project_manifest(self):
        manifest = {
            "schema_version": 1,
            "game_id": "synthetic-fixture",
            "title": "Synthetic Fixture Only",
            "source_language": "ja-JP",
            "target_language": "zh-Hant-TW",
            "rom": {
                "file_name": "synthetic-only.sfc",
                "size_bytes": 32768,
                "crc32": "00000000",
                "sha256": "0" * 64,
                "mapper": "LoROM"
            },
            "engine": {
                "repository": "sierbttoto/sfc-localization-harness-ci",
                "commit": "5c212c2f27583024f18d13d679ee508bfc158010",
                "engine_name": "sfcloc"
            },
            "workspace": "./private-workspace/synthetic-fixture"
        }
        self.assertEqual(list(load_schema("project.schema.json").iter_errors(manifest)), [])

    def test_project_rejects_bad_rom_hash_and_unknown_fields(self):
        manifest = {
            "schema_version": 1,
            "game_id": "synthetic-fixture",
            "title": "Synthetic Fixture Only",
            "source_language": "ja-JP",
            "target_language": "zh-Hant-TW",
            "rom": {
                "file_name": "synthetic-only.sfc",
                "size_bytes": 32768,
                "crc32": "not-a-crc",
                "sha256": "not-a-hash",
                "mapper": "LoROM"
            },
            "engine": {
                "repository": "owner/repo",
                "commit": "0" * 40
            },
            "workspace": "./workspace",
            "rom_bytes": "must-never-be-in-manifest"
        }
        errors = list(load_schema("project.schema.json").iter_errors(manifest))
        self.assertGreaterEqual(len(errors), 3)

    def test_stage_state_preserves_non_success_statuses(self):
        state = {
            "schema_version": 1,
            "game_id": "synthetic-fixture",
            "source_rom_sha256": "a" * 64,
            "stages": {
                "locate_text": {
                    "status": "not_implemented",
                    "engine_commit": "b" * 40,
                    "input_hashes": {},
                    "output_hashes": {},
                    "notes": ["Synthetic test: implementation intentionally absent."]
                },
                "emulator": {
                    "status": "skipped",
                    "engine_commit": "b" * 40,
                    "input_hashes": {},
                    "output_hashes": {},
                    "notes": ["No emulator configured."]
                }
            }
        }
        self.assertEqual(list(load_schema("stage-state.schema.json").iter_errors(state)), [])

    def test_evidence_requires_explicit_address_domain_and_provenance(self):
        record = {
            "schema_version": 1,
            "evidence_id": "synthetic-text-read-001",
            "game_id": "synthetic-fixture",
            "source_rom_sha256": "c" * 64,
            "status": "candidate",
            "claim": "Synthetic fixture text candidate.",
            "address": {"domain": "file_offset", "value": "0x0100", "mapper": "LoROM"},
            "raw_bytes_hex": "41424300",
            "method": "synthetic fixture generator",
            "tool": {"name": "schema-test", "version": "1.0"},
            "created_at": "2026-12-24T00:00:00Z"
        }
        self.assertEqual(list(load_schema("evidence-record.schema.json").iter_errors(record)), [])
        record["address"]["domain"] = "unspecified"
        self.assertTrue(list(load_schema("evidence-record.schema.json").iter_errors(record)))


if __name__ == "__main__":
    unittest.main()
