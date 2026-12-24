# Translation gateway contract

## Purpose

The gateway wraps sfcloc's provider-agnostic translation batches in a versioned envelope. It does not call an AI model, send content to a provider, or store translations in this public repository. A batch can be handled by a selected external agent or by a human, then returned with its identity metadata intact.

## Job envelope

Each job contains:

- schema_version: currently 1.
- job_id: deterministic identity derived from project ID, batch ID, source ROM SHA-256 prefix and canonical batch content hash.
- batch_sha256: SHA-256 over the normalized, canonical JSON batch content.
- engine_batch_file_sha256: original engine batch-file SHA-256 when packaged from the adapter export.
- project: project ID, exact source ROM SHA-256, source language and target language.
- engine: engine name, version, repository and exact commit pin.
- batch: sfcloc batch ID, instructions, glossary and source-text items.

The envelope excludes ROM bytes, local paths, emulator artifacts and private workspace paths. Source text needed for translation remains inside the job item list; treat exported jobs as project data and share them only with the intended translator.

## Result envelope

A result must identify the exact job_id, project, batch and source ROM SHA-256. Each returned item contains only its stable ID and translated string. The result also carries the exact batch content hash, so an answer cannot be silently attached to a different task. See schemas/translation-result.schema.json and schemas/translation-validation-report.schema.json.

## Validation gates

The platform gateway validates:

- schema version and job/project/source-ROM identity;
- each expected ID exactly once, with no missing or unknown IDs;
- non-empty translation strings;
- control-code token sequence, using the pinned engine's validate_translation_results as the authoritative check;
- available per-line max_cells limits;
- terms explicitly included in the job glossary.

The gateway returns no accepted translations if any problem is found. Its deterministic report is validated against schemas/translation-validation-report.schema.json; problem codes are deduplicated and sorted.

The following checks remain authoritative in later engine stages rather than being guessed from UTF-8 text:

- encoded byte capacity is checked using the selected target table during the engine build gate;
- the complete project glossary and Taiwan Traditional Chinese usage policy are checked by the engine terminology gate;
- final ROM write ranges, pointers, read-back and patch reproduction are checked by build/QA/patch stages.

## Example API

~~~python
from sfc_platform.translation import (
    build_translation_job,
    package_engine_export,
    build_translation_result,
    validate_translation_result,
)

exported = adapter.export_translation_jobs(project)
packaged = package_engine_export(project, engine_identity, exported)
job = packaged["jobs"][0]
response = build_translation_result(job, [{"id": "message:001", "zh": "繁體中文<END>"}])

# engine_check comes from adapter.validate_translation_results(...)
report = validate_translation_result(job, response, engine_check)
# report is deterministic and carries accepted/problems/deferred_checks fields.
~~~

No provider call occurs in these functions. The local commands for packaging exported batches and validating results are documented in [Translation CLI](CLI.md). A provider integration requires separate provider selection, explicit secret configuration and its own auditable call record.

## Compatibility

The envelope is versioned independently of the engine's batch format. Future changes must add a new schema version or a documented backward-compatible extension. The current implementation supports version 1 and rejects unknown versions rather than silently reinterpreting them. The CLI performs JSON Schema validation before import. Cross-version migrations remain unimplemented and require explicit migration code plus fixtures.
