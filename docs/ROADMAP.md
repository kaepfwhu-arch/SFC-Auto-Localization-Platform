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
- [ ] Add a template game project with synthetic data only.
- [x] Add synthetic schema contract tests for required fields, malformed hashes, unknown properties, status vocabulary and evidence address domains. (Unknown stage IDs and illegal transitions still need runtime validator tests.)

Acceptance: initial manifest/state/evidence structures are schema-validated using synthetic metadata; runtime project registration and state-transition validation remain to be implemented.

## Phase 2 — Engine adapter

- [ ] Pin the reviewed `sfcloc` engine commit.
- [ ] Implement adapter capability discovery and version checks.
- [ ] Map engine stage results into platform state without losing `skipped`, `waiting`, or `not_implemented`.
- [ ] Add contract tests using a synthetic ROM fixture.
- [ ] Verify adapter failure behavior when Python, fonts, Asar, Flips or emulator are unavailable.

Acceptance: platform can run a synthetic project through the adapter and preserve truthful stage states and output hashes.

## Phase 3 — Translation gateway

- [ ] Export self-contained, ROM-free translation jobs.
- [ ] Validate IDs, missing/duplicate entries, control-code order, glossary, Traditional Chinese policy and length limits.
- [ ] Add import/export schema versioning and deterministic reports.
- [ ] Add optional provider integrations only after explicit provider selection and secret configuration.

Acceptance: a synthetic job round-trips through export, translation fixture and validation; no model invocation is claimed unless an actual provider call occurred.

## Phase 4 — Evidence-aware reverse engineering

- [ ] Standardize evidence records for ROM offsets, CPU addresses, WRAM and VRAM.
- [ ] Preserve raw bytes, ROM hash, tool version, command, capture scene and confidence.
- [ ] Add candidate review and explicit promotion to confirmed.
- [ ] Integrate Mesen/Snes9x adapters as optional tools.
- [ ] Keep automatic text location and compression detection marked incomplete until validated.

Acceptance: candidate findings cannot silently become confirmed; runtime evidence is linked to the exact ROM hash.

## Phase 5 — Font, build and QA gates

- [ ] Add glyph demand and code allocation reports.
- [ ] Integrate only font modes that pass isolated synthetic tests and game-specific review.
- [ ] Enforce write-range allowlists and immutable source ROM checks.
- [ ] Verify pointer targets, byte read-back, checksum and glyph coverage.
- [ ] Require BPS reapplication to reproduce the expected target hash.

Acceptance: a synthetic target passes all static gates and produces a reproducible BPS; original input hash remains unchanged.

## Phase 6 — Emulator acceptance and reporting

- [ ] Define reproducible game-specific input-route schema.
- [ ] Capture screenshots/runtime state and record emulator/core version.
- [ ] Compare baseline and candidate only when both use the same route and compatible settings.
- [ ] Separate automated pixel/VRAM checks from human legibility review.
- [ ] Generate acceptance report and release manifest.

Acceptance: runtime verification is tied to the exact candidate hash; missing emulator or scene evidence remains skipped/unverified.

## Phase 7 — Agent coordination and user interface

- [ ] Add executor/reviewer task contracts and bounded work cards.
- [ ] Add resumable task queue with explicit user-visible state and cancellation.
- [ ] Add human approval gates for game identity, terminology, expansion, hook changes and release.
- [ ] Add UI only after the CLI/data contracts stabilize.

Acceptance: every task is auditable, resumable, cancellable and cannot approve owner-only decisions.

## Immediate next task

Implement Phase 1 first: the project manifest schema and state/evidence schemas, with a minimal synthetic fixture and validation tests. Do not copy the entire engine into this repository. 
