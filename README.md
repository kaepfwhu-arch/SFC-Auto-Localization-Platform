# SFC Auto Localization Platform

SFC Auto Localization Platform is the orchestration and project-control layer for Japanese-to-Taiwanese-Traditional-Chinese localization of Super Famicom / SNES games.

It coordinates reusable localization engines, game-specific evidence, translation jobs, quality gates, emulator verification, and patch release. It is **not** a ROM upload service and does not replace the specialized reverse-engineering work required by each game.

## Design principles

- Keep original ROMs read-only. Work only on local or explicitly authorized working copies.
- Keep ROM images, extracted copyrighted scripts, complete translations, save states, screenshots, VRAM dumps, and private game research out of public repositories.
- Use public repositories for generic code, synthetic fixtures, schemas, documentation, and CI.
- Keep game-specific offsets, pointer semantics, hook code, glyph allocations, evidence, and translations in the appropriate private project workspace.
- Give findings provenance and a status: `candidate`, `hypothesis`, `confirmed`, or `rejected`.
- A stage is complete only when its gate passes. `skipped`, `waiting`, `not_implemented`, and synthetic-only checks never count as real-game acceptance.
- Never claim emulator verification unless the exact target ROM was actually run and relevant evidence was captured.

## Repository roles

| Repository | Role | Data policy |
|---|---|---|
| `kaepfwhu-arch/SFC-Auto-Localization-Platform` | Platform orchestration, project metadata, schemas, agent coordination, release gates | Public generic code and docs only |
| `sierbttoto/sfc-localization-harness-ci` | Public reusable engine and synthetic CI | Generic code and synthetic fixtures only |
| `sierbttoto/sfc-localization-harness` | Private game research and project-specific tooling | Keep game-specific research and protected working data private |

The public CI repository is the candidate source for the reusable NextGen `sfcloc` engine. Engine integration must be pinned to a reviewed commit and tested through an adapter; do not copy an unreviewed snapshot into this repository.

## Initial workflow

1. **Register project** — record game ID, exact ROM identity (filename, size, CRC32, SHA-256), mapper, region, and owner. Store no ROM bytes.
2. **Environment check** — report Python, optional font packages, assembler, patcher, and emulator availability.
3. **Analyze** — collect header, mapper, checksum, address mapping, and ROM fingerprints.
4. **Locate text** — generate candidates from configured tables and pointer grammars; require runtime evidence before promoting locations to confirmed.
5. **Extract** — extract only evidence-backed regions and require lossless decode/encode round trips.
6. **Translate** — export small, self-contained batches with glossary, limits, and protected control codes; validate external AI or human results before acceptance.
7. **Terminology and charset** — validate Taiwanese Traditional Chinese usage, glossary, control codes, line/cell/byte limits, and glyph coverage.
8. **Build** — write only to a working copy; enforce allow-listed write ranges and pointer correctness.
9. **QA** — verify byte read-back, pointer targets, checksums, glyph coverage, and patch re-application.
10. **Emulator acceptance** — run reproducible game-specific input routes and capture evidence for the exact target build.
11. **Release** — produce a BPS patch plus base/target/patch hashes and a report. Never publish the ROM itself.

## Current implementation boundary

The repository now contains a working CLI/control layer for private project registration, pinned engine stage catalogs, prerequisite-gated single-stage execution, reviewed evidence records, explicit retry/invalidation history, translation-job packaging and result validation, local Mesen2-Diz and Stable-Retro/Snes9x capture runners, private emulator-capture artifact intake, baseline/candidate pixel and VRAM comparison, and a human-reviewed emulator acceptance report gate.

It now includes two local emulator capture runners: Mesen2-Diz IPC snapshots (screenshot, full VRAM and CPU/PPU state, with opt-in controller route replay) and Stable-Retro/Snes9x captures (framebuffer, core provenance, opt-in route replay, and the 64 KiB libretro VRAM block when the core exposes the standard memory API). Snes9x PPU registers/state are not yet captured. These are local tools, not GitHub-hosted desktop control. CI includes a real Stable-Retro/Snes9x core smoke test against a synthetic homebrew ROM, but does not prove acceptance of any commercial game. Model-provider invocation and a background agent scheduler are still not implemented.

The reusable `sfcloc` engine can create and validate translation batches and perform several analysis, build, QA, and BPS tasks. It does not itself call an AI model. Text-location automation and compression detection remain incomplete; some font/code-hook modes require game-specific implementation and emulator evidence.

## Development

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for subsystem boundaries and [docs/ROADMAP.md](docs/ROADMAP.md) for the staged implementation plan.
## Implementation status

- Project, stage-state and evidence schemas: initial version implemented and CI-validated.
- sfcloc adapter: pinned to an exact public engine commit; synthetic LoROM integration tests exercise identity, stage execution, status preservation and source-ROM immutability.
- Translation gateway: versioned job/result envelopes, content hashes and deterministic import checks; no AI provider is invoked by the platform yet.

Use the [Project Store](docs/PROJECT_STORE.md) to register private project metadata, pin the engine stage catalog, enforce prerequisite completion, execute one stage at a time through the pinned adapter, record outcomes and maintain reviewed evidence records. Use the [Translation CLI](docs/CLI.md) to package engine exports, validate returned translations, run local Mesen2-Diz/Snes9x captures, ingest their artifacts, and compare baseline/candidate captures under matching provenance and input routes. The [Emulator Capture Contract](docs/EMULATOR_CAPTURE_CONTRACT.md) specifies the versioned manifest, privacy rules, verification boundary and remaining local-adapter work. See [Engine Adapter](docs/ENGINE_ADAPTER.md), [Translation Gateway](docs/TRANSLATION_GATEWAY.md), and [Implementation Roadmap](docs/ROADMAP.md) for verified scope and remaining work.
