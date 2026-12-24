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
## Local Mesen2-Diz and Snes9x capture runners

The platform provides two local capture adapters that emit the same versioned `schemas/emulator-capture.schema.json` manifest and feed the same private evidence intake. Run them on the computer that has the emulator/core and the private ROM files; GitHub Actions only tests the adapters with synthetic fixtures.

The manifest records the registered original `source_rom_sha256` separately from `tested_rom_sha256` (the exact ROM loaded by the emulator). It also records emulator/core version, scene ID, input route and typed artifact paths. Route events use frame numbers and held-button durations; events may not overlap.

### Mesen2-Diz IPC runner

Open Mesen2-Diz yourself and load the exact ROM file. The adapter connects to its IPC pipe, verifies the loaded ROM path against `--tested-rom`, then captures a screenshot, full 64 KiB VRAM, CPU/PPU state, BG/DMA state, timing, CGRAM, OAM and emulator/ROM identity metadata.

~~~bash
python -m sfc_platform capture-mesen2-diz \
  --private-root "$HOME/sfc-localization-private/projects" \
  --game-id my-game \
  --tested-rom ./private/roms/candidate.sfc \
  --source-rom-sha256 REGISTERED_ORIGINAL_ROM_SHA256 \
  --capture-id scene-001 \
  --scene-id title-screen \
  --emulator-version MESEN2_DIZ_VERSION \
  --artifact-root ./private/captures/scene-001 \
  --pipe-name MESEN2_DIZ_PIPE_NAME \\
  --settings-file ./private/configs/mesen2-settings.json
~~~

This default snapshot uses the currently loaded state and sends no controller input. To replay a route, prepare a private route JSON such as:

~~~json
{
  "route_id": "title-screen",
  "events": [
    {"frame": 0, "buttons": ["start"], "duration_frames": 1},
    {"frame": 60, "buttons": ["A"], "duration_frames": 2}
  ]
}
~~~

Add `--route-json ./private/routes/title-screen.json --allow-controller-input` to the command. Route replay is deliberately opt-in. It may advance the game or trigger in-game save logic, so use isolated save data and never use the only copy of a persistent save. The adapter restores the emulator's prior running/paused mode and releases controller input after replay.

### Stable-Retro / Snes9x runner

This runner starts a fresh Snes9x libretro session from the exact ROM path, replays an optional frame-indexed route and captures the final RGB framebuffer plus Stable-Retro/core version and core SHA-256 metadata. Install `stable-retro`, `numpy` and `Pillow` in the local Python environment first.

~~~bash
python -m sfc_platform capture-snes9x-stable-retro \
  --private-root "$HOME/sfc-localization-private/projects" \
  --game-id my-game \
  --tested-rom ./private/roms/candidate.sfc \
  --source-rom-sha256 <registered-original-rom-sha256> \
  --capture-id snes9x-scene-001 \
  --scene-id title-screen \
  --artifact-root ./private/captures/snes9x-scene-001 \\
  --settings-file ./private/configs/snes9x-settings.cfg
~~~

Use `--route-json` with the same route JSON shape and `--allow-controller-input` to replay a route. The runner reads the standard libretro `RETRO_MEMORY_VIDEO_RAM` region (memory ID 3) from the active Snes9x core through `retro_get_memory_data` and `retro_get_memory_size`. It accepts only an exact 65,536-byte result and writes it as `vram.bin`; if the core does not export the functions or reports a different size, the runtime report marks VRAM as unavailable and no VRAM artifact is created. PPU registers/state are not yet captured by this adapter.

### Compare baseline and candidate captures

After both captures have been reviewed or staged privately, compare them with the same recorded scene and route:

~~~bash
python -m sfc_platform compare-captures \
  --baseline-manifest ./private/captures/baseline/capture.json \
  --baseline-artifact-root ./private/captures/baseline \
  --candidate-manifest ./private/captures/candidate/capture.json \
  --candidate-artifact-root ./private/captures/candidate \
  --report ./private/reports/title-screen-comparison.json
~~~

The comparator rejects captures with different project IDs, registered source-ROM hashes, scene IDs, emulator/core identity or input routes. Different `tested_rom_sha256` values are expected when comparing an original baseline with a candidate build. To mark a comparison complete, both captures must include the same `settings_sha256`; it is the SHA-256 of the operator-selected settings file. If either side omits it, the report is `partial`; if both provide different hashes, comparison is rejected. Screenshot comparison decodes both PNGs, requires matching dimensions, reports differing-pixel count/ratio and mean/maximum channel difference, and writes a private difference image beside the JSON report by default (`--diff-image` overrides the path). It also retains file SHA-256 comparison. When both captures contain exactly 64 KiB VRAM artifacts, the report includes differing-byte counts and contiguous offset ranges. Missing VRAM on either side also makes the report `partial` and exits with code 3; a complete comparison with matched settings and VRAM exits 0.

The optional `--settings-file` hashes a private settings snapshot and records only its SHA-256, never its path or content. That fingerprint proves the selected file bytes match, but it does not independently prove that every option in the file was active in the running emulator. A missing fingerprint keeps the report `partial`. Treat the report as a technical diff, not automatic game acceptance. Human screenshot and VRAM review remains required.

### Prepare and record human acceptance

A technically complete comparison is not an acceptance decision. Prepare a private report first:

~~~bash
python -m sfc_platform prepare-acceptance-report \
  --comparison-report ./private/reports/title-screen-comparison.json \
  --acceptance-id title-screen-candidate-001 \
  --output ./private/reports/title-screen-acceptance.json
~~~

A complete technical comparison produces `pending_review`; a partial comparison produces `blocked` and cannot be accepted. Open the private baseline/candidate screenshots and VRAM evidence, inspect changed pixels/VRAM regions, and check Traditional Chinese text legibility. Then record the human decision:

~~~bash
python -m sfc_platform review-acceptance-report \
  --acceptance-report ./private/reports/title-screen-acceptance.json \
  --comparison-report ./private/reports/title-screen-comparison.json \
  --reviewer "your-reviewer-id" \
  --decision accepted \
  --screenshot-review passed \
  --vram-review passed \
  --text-legibility-review passed \
  --note "Reviewed baseline and candidate captures."
~~~

Acceptance requires all three human checks to be `passed`. A rejection must identify at least one failed check. The acceptance record binds the exact comparison report SHA-256; changing that report after preparation invalidates the review attempt. Keep both reports, screenshots, diff PNG and VRAM files in the private project workspace. This CLI records the reviewer's attestation; it does not inspect images or make the legibility decision automatically.

### Shared intake and review

Both runner commands hash files in place, write artifacts only under the requested local directory, create a `capture.json` manifest, and register a private `candidate` evidence record. They do not upload or commit ROMs, screenshots, save states or dumps. Artifact directories must be new or empty.

If a capture was produced by another trusted local tool, the generic `ingest-capture` command remains available:

~~~bash
python -m sfc_platform ingest-capture \
  --private-root "$HOME/sfc-localization-private/projects" \
  --game-id my-game \
  --manifest ./private/captures/scene-001/capture.json \
  --artifact-root ./private/captures/scene-001 \
  --tested-rom ./private/roms/candidate.sfc
~~~

The intake checks the manifest schema, source/tested-ROM hashes, route ordering, artifact path containment, symbolic-link traversal and every artifact SHA-256. At least one screenshot is mandatory. A human reviewer must inspect the actual private files and explicitly confirm the candidate before it can be attached to a stage. Intake verifies file integrity and provenance fields; it cannot independently prove that a claimed scene was displayed or that a supplied manual route was genuinely replayed.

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
