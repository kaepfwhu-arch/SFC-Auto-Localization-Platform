# Translation CLI

The platform CLI packages engine exports for an external translator and validates returned envelopes. It does not call an AI provider. Run it from a checkout of this repository with the development dependency installed:

~~~bash
python -m pip install -r requirements-dev.txt
python -m sfc_platform --help
~~~

## 1. Package an engine export

Prepare three local JSON files:

- project metadata: project_id, source_rom_sha256, source_language, target_language;
- engine identity: name, version, repository, commit;
- engine export: the structured response from SfclocEngineAdapter.export_translation_jobs(project).

Then run:

~~~bash
python -m sfc_platform package-export \
  --project-meta ./private/project-meta.json \
  --engine-identity ./private/engine-identity.json \
  --engine-export ./private/engine-export.json \
  --output-dir ./translation-out
~~~

The command writes one versioned .job.json file per batch and a manifest.json containing each job ID, filename and output-file SHA-256. If the engine reports waiting, skipped, blocked or not_implemented, the command writes no job and returns a non-success exit status.

The files contain source dialogue and glossary terms. Keep them in a private workspace and share only with the intended translator. Do not commit them to the public platform repository.

## 2. Validate a returned result

The translator must return the exact job ID, project ID, batch ID, batch content SHA-256, source ROM SHA-256 and result rows. After the pinned engine has checked the results with SfclocEngineAdapter.validate_translation_results(project, batch, results), save that engine response as JSON.

Run:

~~~bash
python -m sfc_platform validate-result \
  --job ./translation-out/<job-file>.job.json \
  --result ./private/translator-result.json \
  --engine-validation ./private/engine-validation.json \
  --report ./private/validation-report.json
~~~

Exit codes:

| Code | Meaning |
|---|---|
| 0 | The gateway and pinned engine both accepted the exact same translation map. |
| 2 | Invalid input, schema mismatch, or translation validation failure. |
| 3 | The engine has no exportable job yet or reports a non-ready state such as waiting/skipped/blocked/not_implemented. |

The report is deterministic: problem codes are deduplicated and sorted. A failed report contains no accepted translation map. Encoded byte budgets and full project terminology/Taiwan usage remain downstream sfcloc build and terminology gates.

## Schema compatibility

The CLI currently supports translation envelope schema version 1 only. It rejects unknown versions rather than attempting to parse them as version 1. No automatic migration between different envelope versions is implemented yet.


## 3. Add and review evidence

Prepare an evidence JSON record that matches schemas/evidence-record.schema.json and uses the registered project's game_id and exact source_rom_sha256.

Add it as a candidate or hypothesis:

~~~bash
python -m sfc_platform add-evidence \
  --private-root "$HOME/sfc-localization-private/projects" \
  --game-id synthetic-fixture \
  --record ./private/evidence-candidate.json
~~~

A candidate cannot be added directly as confirmed. Review it explicitly:

~~~bash
python -m sfc_platform review-evidence \
  --private-root "$HOME/sfc-localization-private/projects" \
  --game-id synthetic-fixture \
  --evidence-id synthetic-text-read-001 \
  --status confirmed \
  --reviewed-by "reviewer-id"
~~~

The review command records the reviewer and timestamp. The store rejects evidence whose game ID or source ROM SHA-256 does not match the registered project. Confirmed/rejected records cannot be silently reviewed again.

## Register the pinned engine stage catalog

After constructing the adapter with the project-pinned engine commit, save its stage-list response as private JSON:

~~~python
stage_catalog_response = adapter.list_stages()
~~~

Register it before making any stage transition:

~~~bash
python -m sfc_platform register-stage-catalog \
  --private-root "$HOME/sfc-localization-private/projects" \
  --game-id synthetic-fixture \
  --engine-stage-list ./private/engine-stage-list.json
~~~

The platform checks the catalog engine repository/name/commit against the project manifest, validates every stage ID and dependency, rejects missing/duplicate/self references and cycles, and stores a canonical catalog SHA-256 in the private project directory.

transition-stage now requires this catalog. A stage cannot enter ready/running/done until every declared prerequisite has status done. A missing or skipped prerequisite is not treated as success.

## Execute one stage

The execute-stage command reads the registered project manifest and stage catalog, rechecks the current engine checkout and ROM identity, enforces prerequisites, runs exactly one stage through the pinned adapter, and records the returned status/output hashes.

~~~bash
python -m sfc_platform execute-stage \
  --private-root "$HOME/sfc-localization-private/projects" \
  --game-id synthetic-fixture \
  --engine-root .engine/sfc-localization-harness-ci \
  --game-dir ./private/games/synthetic-fixture \
  --rom-path ./private/roms/synthetic-only.sfc \
  --workspace ./private/workspaces/synthetic-fixture \
  --stage-id identify
~~~

The ROM filename, size, CRC32, SHA-256 and mapper are checked against the manifest. The supplied workspace path must exactly match the registered manifest path. The original source ROM is never used as the build output; the adapter executes the engine stage in that private workspace and verifies that the source SHA-256 is unchanged.

Run one stage per command. Only stages whose declared prerequisites are all done can start. A stage returning waiting, skipped, blocked or not_implemented is recorded with that exact status and exits with code 3; a completed stage exits 0; invalid input or failed stage exits 2. A done stage cannot be silently rerun.
