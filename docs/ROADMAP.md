# Implementation roadmap

This roadmap separates verified capability from planned work. A phase is complete only when its acceptance criteria are met and recorded.

## Phase 0 — Repository and security baseline

- [x] Create a dedicated platform repository.
- [x] Define repository boundaries between public platform, public engine CI, and private game research.
- [x] Define read-only source ROM and private workspace rules.
- [x] Add an initial GitHub Actions workflow for schema contract tests (workflow YAML linting and documentation checks remain future work).
- [ ] Add repository security policy and contribution guidance.

Acceptance: public repository contains generic code/docs only; no ROMs, extracted scripts, complete translations, screenshots, dumps or secrets.

## Phase 1 — Project manifest and state model

- [x] Define the initial versioned project manifest schema (game ID, ROM identity, mapper, language, engine pin, workspace path; table/font profiles will be added as configuration schemas evolve).
- [x] Define stage-state and evidence-record schemas.
- [x] Preserve numbered stage attempt snapshots across retries.
- [x] Add explicit, reasoned invalidation that cascades to recorded downstream dependents.
- [x] Add a synthetic project manifest fixture in the schema and project-store tests.
- [x] Add synthetic schema contract tests for required fields, malformed hashes, unknown properties, status vocabulary and evidence address domains. (Unknown stage IDs and illegal transitions still need runtime validator tests.)

Acceptance: synthetic metadata can be registered in a private directory; stage transitions are constrained by the dependency catalog returned by the exact project-pinned engine commit; numbered attempts survive retries; explicit invalidation cascades to recorded dependents; one stage can execute through the pinned adapter while the source ROM remains byte-identical.

## Phase 2 — Engine adapter

- [x] Pin the reviewed reusable sfcloc engine to commit 5c212c2f27583024f18d13d679ee508bfc158010 in sierbttoto/sfc-localization-harness-ci.
- [x] Implement adapter checkout, repository, commit, package-version and clean-tree checks.
- [x] Map engine statuses into platform responses without losing waiting, skipped, blocked or not_implemented.
- [x] Add CI contract tests using a generated synthetic LoROM; verify identify/analyze, state retrieval and source ROM hash immutability.
- [x] Test missing Asar, Flips and Mesen Agent discovery; assert emulator acceptance remains `skipped` when the emulator is unavailable.
- [x] Test translation batch export, control-code validation, and BPS source/patch/target hash verification through the pinned engine.
- [x] Add isolated failure-path tests for missing optional font libraries and a missing Python interpreter.

Acceptance: the platform can inspect and run a synthetic project through the pinned adapter, preserve truthful stage statuses and output hashes, and prove that the source ROM bytes remain unchanged. The pinned adapter's optional-font and missing-interpreter failure paths have synthetic CI coverage.

## Phase 3 — Translation gateway

- [x] Add versioned translation-job and translation-result JSON Schemas.
- [x] Add deterministic job/result envelopes tied to project ID, engine commit, source ROM SHA-256 and canonical batch-content SHA-256; retain the original engine batch-file hash when available.
- [x] Validate expected, missing, duplicate and unknown IDs; reject empty results and stale job metadata.
- [x] Reuse the pinned engine's control-code validation and add gateway checks for per-line max_cells and job glossary terms.
- [x] Add a stable, deterministic validation report with its own JSON Schema and sorted problem codes.
- [x] Test strict schema-version typing, acceptance of version 1, and rejection of unknown job/result versions.
- [x] Add CLI commands to package engine exports and validate returned translation envelopes with deterministic reports.
- [x] Add CLI commands for private project registration and explicit stage-state transitions.
- [ ] Implement explicit data migrations only when a version 2 schema is designed.
- [ ] Complete project-wide Taiwan usage, terminology and target-table byte-budget acceptance through the existing terminology/build gates.
- [ ] Add optional provider integrations only after explicit provider selection and secret configuration.

Acceptance: a synthetic job round-trips through export, translation fixture and validation; no model invocation is claimed unless an actual provider call occurred.

## Phase 4 — Evidence-aware reverse engineering

- [x] Standardize evidence records for ROM offsets, CPU addresses, WRAM and VRAM.
- [x] Preserve raw-byte excerpts, ROM hash, tool version, method, command, scene, reviewer and artifact hashes in evidence records.
- [x] Add candidate/hypothesis review and explicit promotion to confirmed or rejected.
- [x] Link only confirmed, same-project, same-source-ROM evidence IDs to stage provenance.
- [x] Require confirmed artifact-hash evidence before marking the emulator stage done.
- [x] Add a versioned emulator capture manifest for emulator/core versions, tested-ROM hash, scene, input route and typed artifacts.
- [x] Add private capture intake with tested-ROM/artifact SHA-256 checks and path/symlink containment.
- [x] Add local Mesen2-Diz IPC capture for screenshot, full VRAM, CPU/PPU/BG/DMA and timing state, with opt-in controller route replay.
- [x] Add a Stable-Retro/Snes9x local runner for fresh-core framebuffer capture, route replay and core provenance.
- [x] Read the 64 KiB `RETRO_MEMORY_VIDEO_RAM` block from the active Snes9x core when the standard libretro exports are available; report unavailable otherwise.
- [x] Compare baseline/candidate capture provenance, screenshot file hashes and full 64 KiB VRAM byte ranges; return partial when VRAM is missing.
- [ ] Keep automatic text location and compression detection marked incomplete until validated.

Acceptance: candidate findings cannot silently become confirmed; stage evidence references must resolve to reviewed records bound to the exact source ROM hash; capture intake verifies the exact tested-ROM hash and every private artifact hash; emulator completion requires reviewed capture evidence. Raw screenshot and dump files remain private.

## Phase 5 — Font, build and QA gates

- [ ] Add glyph demand and code allocation reports.
- [ ] Integrate only font modes that pass isolated synthetic tests and game-specific review.
- [ ] Enforce write-range allowlists and immutable source ROM checks.
- [ ] Verify pointer targets, byte read-back, checksum and glyph coverage.
- [ ] Require BPS reapplication to reproduce the expected target hash.

Acceptance: a synthetic target passes all static gates and produces a reproducible BPS; original input hash remains unchanged.

## Phase 6 — Emulator acceptance and reporting

- [x] Define a versioned reproducible input-route and capture-manifest schema.
- [x] Ingest local screenshots/runtime artifacts and record emulator/core version plus tested-ROM hash.
- [x] Implement local Mesen2-Diz and Stable-Retro/Snes9x capture runners with opt-in route replay.
- [x] Add a Stable-Retro Snes9x live VRAM memory bridge with exact-size checking and an explicit unavailable fallback.
- [x] Add a dedicated GitHub Actions smoke job that boots a synthetic SNES ROM on the real Stable-Retro 1.0.2/Snes9x core and verifies the framebuffer plus the 64 KiB libretro VRAM export.
- [ ] Add Snes9x PPU-register capture and automated raw framebuffer/VRAM comparisons.
- [x] Compare baseline and candidate only when project/source-ROM provenance, scene, emulator/core identity and exact input route match.
- [x] Add pixel-level screenshot difference metrics and private diff-PNG output.
- [x] Add optional operator-supplied settings-file SHA-256 fingerprints and require a matching fingerprint for complete baseline/candidate comparisons.
- [ ] Capture and verify effective runtime emulator settings, rather than only hashing an operator-selected settings snapshot.
- [ ] Separate automated pixel/VRAM checks from human legibility review.
- [x] Generate a private human-review acceptance report bound to the exact comparison-report SHA-256; acceptance requires screenshot, VRAM and Traditional Chinese text-legibility checks all passed.
- [ ] Generate a release manifest after acceptance and BPS verification.

Acceptance: runtime verification is tied to the exact candidate hash; missing emulator or scene evidence remains skipped/unverified.

## Phase 7 — Agent coordination and user interface

- [ ] Add executor/reviewer task contracts and bounded work cards.
- [ ] Add resumable task queue with explicit user-visible state and cancellation.
- [ ] Add human approval gates for game identity, terminology, expansion, hook changes and release.
- [ ] Add UI only after the CLI/data contracts stabilize.

Acceptance: every task is auditable, resumable, cancellable and cannot approve owner-only decisions.

## Immediate next task

Add Snes9x PPU-register/runtime-state capture and emulator-settings fingerprints, then add pixel-level screenshot diff images and full automated acceptance reports. Validate the local runners against a real game only in its private workspace, with human review of every capture. Keep provider integration behind explicit user-selected configuration. The platform remains an orchestration layer; it must not claim direct AI model execution without an explicitly configured provider.
