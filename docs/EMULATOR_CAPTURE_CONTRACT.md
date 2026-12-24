# Emulator capture contract

This document defines the generic boundary between a local emulator runner and the public platform. The platform accepts evidence; it does not assume that GitHub Actions can control a user's desktop emulator.

## Version 1 manifest

The normative input contract is `schemas/emulator-capture.schema.json`. A manifest identifies:

- The registered project and its original `source_rom_sha256`.
- The exact image loaded by the emulator as `tested_rom_sha256`. This may be the original ROM or a separately built candidate ROM.
- Emulator name/version and optional core name/version (for example, a Snes9x libretro core).
- A scene ID and capture timestamp.
- An input route with a reset/load-state origin and frame-indexed button holds.
- One or more artifact files with types such as screenshot, VRAM dump, PPU state, CPU state, input log or memory dump.

The `source_rom_sha256` is project provenance, not a claim that the tested build is byte-identical to the original. The `tested_rom_sha256` must match the exact file passed to the emulator. For a save-state origin, the route must also include the save-state SHA-256.

Input-route events are interpreted as held button sets beginning at the stated frame for `duration_frames`. Events must be ordered and non-overlapping. Button names are normalized to the SNES controller vocabulary in the schema.

## Private intake

Run the CLI from a platform checkout after the local emulator runner has written its output files:

~~~bash
python -m sfc_platform ingest-capture \
  --private-root "$HOME/sfc-localization-private/projects" \
  --game-id my-game \
  --manifest ./private/captures/scene-001.capture.json \
  --artifact-root ./private/captures/scene-001 \
  --tested-rom ./private/roms/candidate.sfc
~~~

The intake verifies the manifest schema, project identity, source-ROM relationship, exact tested-ROM SHA-256, route ordering, artifact path containment, symbolic-link restrictions, and artifact SHA-256 values. At least one screenshot is required. No artifact or ROM bytes are copied into the platform repository or evidence store; the evidence record retains relative paths, hashes, emulator metadata, scene metadata and the input route.

The new evidence always starts as `candidate`. A human reviewer must inspect the actual private files before confirming it:

~~~bash
python -m sfc_platform review-evidence \
  --private-root "$HOME/sfc-localization-private/projects" \
  --game-id my-game \
  --evidence-id scene-001 \
  --status confirmed \
  --reviewed-by "reviewer-id"
~~~

Only confirmed evidence bound to the same project and original source-ROM hash can be attached to a stage. Emulator-stage completion additionally requires a capture object with a screenshot and artifact hashes that exactly match the evidence record's artifact-hash map.

## Adapter boundary

A local Mesen 2 or Snes9x adapter is expected to:

1. Verify the ROM file it actually loads and compute its SHA-256.
2. Record emulator and core identity/version.
3. Execute a declared route or record a manually controlled route with explicit frame/timing data.
4. Write screenshots and relevant runtime artifacts into a private directory.
5. Emit the version 1 manifest with relative artifact paths and optional precomputed hashes.
6. Leave source ROMs and persistent save data untouched unless a separately approved test plan explicitly says otherwise.

The adapter is responsible for the accuracy of its scene and input-route assertions. Intake verifies the files and hashes; it cannot prove that an emulator displayed the claimed scene or that the input route was genuinely replayed. That still requires trusted capture automation and human review.

## Existing probes are not generic adapters

The pinned public engine commit currently includes Mesen2-Diz IPC probe tooling with an allowlist tied to specific approved ROM hashes, plus a Stable-Retro/Snes9x CI probe that generates and tests a synthetic homebrew ROM. These are useful implementation references and regression fixtures, but neither is a universal game-agnostic capture adapter. Do not run a game-specific probe against another ROM by bypassing its hash checks, and do not treat a synthetic-only Snes9x run as real-game acceptance.

## Current verified scope

- The capture manifest schema is versioned and schema-validated in CI.
- `ingest-capture` hashes local artifact files in place and stores only private metadata.
- Route ordering, tested-ROM identity, project/source-ROM identity and artifact path safety have synthetic tests.
- The emulator stage requires reviewed capture metadata and a screenshot whose hash matches the evidence attachment map.
- Automatic Mesen 2/Snes9x launching, route replay and capture-file production are **not yet implemented** by this platform.
