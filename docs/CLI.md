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
## Attach confirmed evidence to stage provenance

Use `--evidence-id` to attach one or more existing evidence records to an executed stage. Every attached record must belong to the same project, match the registered source ROM SHA-256, and have been explicitly reviewed as `confirmed`. Candidate, hypothesis, rejected, missing, or stale-ROM evidence is rejected.

~~~bash
python -m sfc_platform execute-stage \
  --private-root "$HOME/sfc-localization-private/projects" \
  --game-id synthetic-fixture \
  --engine-root .engine/sfc-localization-harness-ci \
  --game-dir ./private/games/synthetic-fixture \
  --rom-path ./private/roms/synthetic-only.sfc \
  --workspace ./private/workspaces/synthetic-fixture \
  --stage-id analyze \
  --evidence-id capture-scene-001 \
  --evidence-id vram-dump-001
~~~

The exact IDs are persisted in that stage's `evidence_ids` field and included in the execution summary. `transition-stage --evidence-id ...` applies the same reference checks. The `emulator` stage has an additional completion gate: it cannot be marked `done` without at least one confirmed evidence record containing a non-empty `artifact_hashes` map.

Evidence artifact files (screenshots, VRAM/PPU dumps, input-route captures) remain in the private project area or another private artifact store. Store only their SHA-256 values and metadata in evidence records; this CLI does not capture emulator output, copy artifact binaries, or prove that a referenced file still exists. A reviewer must inspect the actual artifact before confirming the evidence.
## Ingest Mesen 2 / Snes9x capture artifacts

The platform accepts a versioned `schemas/emulator-capture.schema.json` manifest from a local capture workflow. It records the emulator/version (and optional libretro core), exact tested-ROM SHA-256, scene ID, deterministic input route, and typed artifact paths. Route events use frame numbers and held-button durations; events may not overlap.

First, keep the tested ROM and capture artifacts in private local storage. The manifest's `source_rom_sha256` must match the registered original project ROM, while `tested_rom_sha256` must match the exact ROM loaded by the emulator. This distinction lets a candidate build be tested without mislabeling it as the original source ROM.

Example command:

~~~bash
python -m sfc_platform ingest-capture \
  --private-root "$HOME/sfc-localization-private/projects" \
  --game-id synthetic-fixture \
  --manifest ./private/captures/scene-001.capture.json \
  --artifact-root ./private/captures/scene-001 \
  --tested-rom ./private/roms/candidate.sfc
~~~

The intake checks the manifest schema, project/source-ROM identity, tested-ROM hash, route ordering, artifact path containment, symbolic-link traversal, and every artifact's SHA-256. A screenshot artifact is required. It then creates a **candidate** evidence record containing emulator/core metadata, route events and artifact hashes. A reviewer must inspect the actual files and explicitly confirm the evidence before it can be attached to a stage.

Artifacts are hashed in place: the command does not launch Mesen 2 or Snes9x, copy files, or upload screenshots/VRAM/PPU dumps. The capture adapter that drives an emulator and writes these local files is still a separate, not-yet-implemented component. The manifest must be generated by that trusted local capture process; intake verifies file integrity and provenance fields, not whether the emulator truly displayed the claimed scene.

## Retry history and upstream invalidation

Each stage run that leaves `running` writes a numbered attempt snapshot with its result status, timestamps, engine commit, input/output hashes, evidence IDs and notes. A retry is explicit: move a failed/waiting/skipped stage back to `ready`, then execute it again. Prior attempts remain in the stage record.

A completed stage remains immutable. When an upstream result becomes invalid, use the dedicated command below rather than editing state JSON or resetting stages individually:

~~~bash
python -m sfc_platform invalidate-stage \
  --private-root "$HOME/sfc-localization-private/projects" \
  --game-id synthetic-fixture \
  --stage-id analyze \
  --reason "text pointer analysis method changed" \
  --confirm
~~~

The command requires an explicit `--confirm` and a non-empty reason. It marks the selected stage and every already-recorded downstream dependent as `invalidated`, preserves their previous attempts and appends an invalidation event. Unstarted `pending` stages remain pending. A dependent stage cannot return to `ready` until all of its prerequisites are `done` again. `invalidated` cannot be assigned through the ordinary `transition-stage` command.
