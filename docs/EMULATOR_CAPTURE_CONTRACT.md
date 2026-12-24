# Emulator capture contract

This document defines the shared evidence boundary for local emulator runners. GitHub Actions validates the data contract with synthetic fixtures; it does not control the user's desktop emulator or perform real-game acceptance.

## Version 1 manifest

The normative input contract is `schemas/emulator-capture.schema.json`. A manifest identifies:

- The registered project and its original `source_rom_sha256`.
- The exact image loaded by the emulator as `tested_rom_sha256`. This may be the original ROM or a separately built candidate ROM.
- Emulator name/version and optional core name/version.
- A scene ID and capture timestamp.
- An input route with an explicitly declared starting-state type and frame-indexed button holds.
- One or more private artifact files with types such as screenshot, VRAM dump, PPU state, CPU state, input log or memory dump.

The `source_rom_sha256` is project provenance, not a claim that the tested build is byte-identical to the original. The `tested_rom_sha256` must match the exact file passed to the emulator. A save-state origin requires the save-state SHA-256. A `current_state` origin means the operator prepared the emulator state before capture; it is not proof of a cold boot.

Input-route events are interpreted as held button sets beginning at the stated frame for `duration_frames`. Events must be ordered and non-overlapping. Button names use the SNES controller vocabulary in the schema.

## Mesen2-Diz local runner

`capture-mesen2-diz` connects to an already-running Mesen2-Diz instance through its line-delimited JSON IPC pipe. The operator opens the emulator and loads the exact ROM first. The runner checks the loaded ROM path against `--tested-rom`, then requests:

- Screenshot through `takeScreenshot`.
- Full 64 KiB VRAM through `getVram`.
- CPU and PPU state, BG layer state, DMA state and timing.
- CGRAM, OAM, IPC and ROM/status metadata.

It does not load/reload a ROM, write emulated memory, change CPU registers, apply cheats, or send SRAM commands. It pauses only as needed to obtain a stable snapshot and restores the prior running/paused mode. Optional controller replay uses `setControllerInput`, PPU-frame stepping and `clearControllerInput`; it requires an explicit CLI flag. In-game inputs can trigger the game's own save logic, so route replay must use isolated save data.

The IPC command names and payload shapes follow the Mesen2-Diz IPC reference: [AI_IPC_PROMPT.md](https://github.com/danielburgess/Mesen2-Diz/blob/master/AI_IPC_PROMPT.md). The runner deliberately uses only the read-state, screenshot, pause/restore, controller-input and frame-step subset required for capture.

## Stable-Retro / Snes9x local runner

`capture-snes9x-stable-retro` creates a fresh Stable-Retro session and verifies that the selected libretro core identifies as Snes9x. It records Stable-Retro version, core version and core SHA-256, then replays an optional frame-indexed route and writes an RGB framebuffer screenshot.

The runner reads the standard libretro `RETRO_MEMORY_VIDEO_RAM` region (memory ID 3) from the active Snes9x core via `retro_get_memory_data` and `retro_get_memory_size`. It accepts only the expected 65,536-byte SNES VRAM region and writes it as `vram.bin`. If the selected core does not expose those exports or reports a different region size, the capture continues with an explicit `vram_capture.status = unavailable` and no VRAM artifact. This path captures VRAM only, not PPU registers/state. The Stable-Retro project documents its Python API and bundled-core interfaces at [Stable-Retro Python API](https://stable-retro.farama.org/main/python/) and [release notes](https://stable-retro.farama.org/main/release_notes/).

## Shared private intake and review

Both local runner commands:

1. Verify the exact tested ROM file and compute its SHA-256.
2. Write capture output into a new or empty local artifact directory.
3. Produce a version 1 capture manifest with relative artifact paths and hashes.
4. Pass that manifest through the same private `ingest_capture` verifier.
5. Create a candidate evidence record tied to the registered original source-ROM hash.

No ROM, screenshot, save-state, VRAM or PPU bytes are copied into the public platform repository or private evidence JSON. Evidence metadata retains paths, hashes, emulator/core metadata, scene metadata and input route.

A candidate must be reviewed explicitly before it can be attached to a stage:

~~~bash
python -m sfc_platform review-evidence \
  --private-root "$HOME/sfc-localization-private/projects" \
  --game-id my-game \
  --evidence-id scene-001 \
  --status confirmed \
  --reviewed-by "reviewer-id"
~~~

Only confirmed evidence bound to the same project and original source-ROM hash can be attached to a stage. Emulator-stage completion additionally requires capture metadata with a screenshot and artifact hashes that exactly match the evidence record's artifact-hash map.

The generic `ingest-capture` command remains available for trusted external runners. Intake verifies the manifest schema, project/source-ROM identity, tested-ROM SHA-256, route ordering, artifact path containment, symbolic-link restrictions and every artifact SHA-256. A screenshot is mandatory.

## Baseline/candidate comparison

The `compare-captures` CLI compares two private capture packages only after checking that game ID, registered source-ROM SHA-256, scene ID, full emulator/core identity and input-route manifest are identical. The loaded/tested ROM hashes are recorded separately and are expected to differ when comparing a candidate build against the original baseline. Both captures must also have the same optional `settings_sha256` fingerprint for the report to be complete; a missing fingerprint makes the report `partial`, while two different recorded fingerprints reject comparison.

The report retains screenshot artifact hashes and also decodes both PNGs to compute pixel equality, differing-pixel count/ratio, mean and maximum channel difference. The CLI writes a separate private difference PNG beside the JSON report by default. When both sides contain exactly 64 KiB VRAM artifacts, it counts changed VRAM bytes and lists contiguous offset ranges. If one or both captures lack VRAM, the report is `partial`; the command does not silently treat missing VRAM as a match. The report schema is `schemas/capture-comparison-report.schema.json`.

The optional `settings_sha256` is computed from an operator-selected private settings file; neither the path nor file content is stored in the manifest. Matching hashes prove the selected file bytes match, but do not independently prove that the emulator loaded or applied every option in that file. Full effective runtime-settings capture and Snes9x PPU-register capture remain future work. Pixel and VRAM differences do not infer whether the game renders or reads correctly; a reviewer still needs to inspect the actual private captures.

## Human acceptance record

A technical comparison report is not an acceptance decision. The platform provides `prepare-acceptance-report` to create a private `pending_review` record bound to the exact comparison-report SHA-256. If the technical comparison is partial (for example, missing VRAM or settings fingerprint), the report is `blocked`.

A human reviewer uses `review-acceptance-report` only after opening the private baseline/candidate screenshots, the diff image and VRAM dumps, and checking Traditional Chinese text legibility. An `accepted` decision requires screenshot review, VRAM review and text-legibility review all explicitly marked `passed`. A `rejected` decision requires at least one failed check. If the source comparison JSON changes after preparation, its SHA-256 no longer matches and the review is rejected.

The acceptance record stores the reviewer, timestamp, three review outcomes and notes. It does not contain screenshot or ROM bytes, and it does not automatically inspect visual evidence. A release manifest remains a separate future gate and must not be generated from a pending, blocked or rejected acceptance record.

## Verification boundary and known gaps

The Mesen2-Diz and Stable-Retro runners are local execution tools, not proof that a real game passed acceptance. Intake verifies files and provenance values; it cannot independently prove that a claimed scene was displayed or that a user-supplied route accurately describes the actions performed. The Mesen runner gets runtime state from the attached emulator; the Stable-Retro runner gets a framebuffer, core identity and a 64 KiB VRAM block when the core exposes the standard memory API.

CI uses fake Mesen2-Diz IPC transports and synthetic ROM fixtures. In addition, a dedicated GitHub Actions job installs Stable-Retro 1.0.2 from PyPI, boots a synthetic homebrew SNES ROM on its actual bundled Snes9x core, captures the 256×224 framebuffer, and verifies a 65,536-byte `RETRO_MEMORY_VIDEO_RAM` read through the core's exported libretro functions. This validates the Snes9x memory bridge against a real core binary, but does not prove compatibility with a user's locally installed core, any Mesen2-Diz version, or any commercial game. Real-game acceptance still requires running the local adapter against the exact target ROM, inspecting the resulting private screenshot/dumps and explicitly reviewing the evidence.
