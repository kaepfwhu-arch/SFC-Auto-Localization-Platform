# Platform architecture

## 1. Architectural role

The platform is a control plane. It owns project lifecycle, configuration, job scheduling, provenance, approval gates, and release manifests. A localization engine owns byte-level ROM analysis and transformation. Game-specific adapters own evidence-backed details that cannot safely be generalized.

Initial deployment target: a local-first Python application with a CLI and machine-readable project state. The current CLI supports private project registration, stage-state transitions, translation batch packaging and result validation. A web UI, hosted workers, and autonomous background agents are later options, not assumed capabilities.

## 2. Subsystems

| Subsystem | Responsibility | Must not do |
|---|---|---|
| Project Registry | Create game projects; store ROM identity, mapper, language and project metadata | Store ROM bytes or copyrighted extracted content in the public platform repo |
| Engine Adapter | Detect, pin and invoke a compatible `sfcloc` engine | Silently change engine versions or treat a missing tool as success |
| Evidence Store | Store candidate/hypothesis records under a private project, bind them to the exact source ROM hash and require an explicit reviewer to confirm/reject | Promote byte-pattern guesses to confirmed facts |
| Pipeline Orchestrator | Resolve dependencies from the exact pinned engine stage catalog, run one stage, persist status and output hashes | Mark a stage done merely because a command ran |
| Translation Gateway | Export batches and validate returned translations, control codes, IDs and limits | Assume an external model was called when it was not |
| Font/Charset Manager | Track glyph demand, source font, code allocation and font patch plan | Reuse protected tiles or assume every game uses the same tile format |
| QA Gate | Enforce write ranges, pointer correctness, checksums, read-back, terminology and glyph coverage | Substitute synthetic tests for game runtime acceptance |
| Emulator Adapter | Run game-specific scripts and capture runtime evidence for a specific ROM hash | Claim success when emulator/tool is missing |
| Patch Publisher | Create/reapply BPS, generate manifests and acceptance report | Publish original or translated ROM images |
| Agent Coordinator (future) | Assign bounded tasks to executor/reviewer roles and collect signed-off reports | Run hidden background work or approve owner-only decisions |

## 3. Engine contract

The first engine candidate is the NextGen `sfcloc` implementation in `sierbttoto/sfc-localization-harness-ci`. It must be pinned to a reviewed commit. The platform should depend on a narrow adapter contract rather than importing internal engine modules throughout the codebase.

Proposed adapter operations:

- `doctor(project)` — report runtime and optional-tool availability.
- `list_stages()` — return stage IDs, dependencies and descriptions.
- `inspect_project(project)` — validate configuration and ROM identity without modifying the source ROM.
- `run_stage(project, stage_id)` — execute one stage in the project's workspace and return status, notes and output hashes.
- `get_state(project)` — return persisted stage state and provenance.
- `export_translation_jobs(project)` — create ROM-free batches.
- `validate_translation_results(project, results)` — validate IDs, control codes, glossary and configured constraints.
- `verify_patch(project, patch)` — apply patch to the exact base and compare against the expected target hash.

Every response must identify engine name/version/commit, project ID, source ROM SHA-256, stage ID, status, output paths and hashes. If a capability is absent, return `not_implemented` or `skipped`; do not emulate success.

## 4. Project layout

A project workspace is local or private and is not committed to the public platform repository:

```text
games/<game-id>/
  game.toml                 # game-specific configuration; no ROM bytes
  AGENT_CARD.md             # current goal, owner decisions and next bounded task
  workspace/                # gitignored; working ROM and generated artifacts
    state.json
    rom/
    analysis/
    evidence/
    text/
    translation/
    font/
    build/
    reports/
    release/
  notes/
    EVIDENCE.md
    BLOCKERS.md
    stage-reports/
```

The public repository may contain `games/_template/` with placeholders and synthetic fixtures only. Real project workspace data stays outside the public repository.

## 5. Stage lifecycle and gates

Recommended lifecycle:

`pending → ready → running → done | failed | blocked | waiting | skipped | not_implemented`

Only `done` satisfies downstream dependencies. A stage record includes start/end time, engine commit, input hashes, configuration hash, command, status, notes, output hashes and evidence references.

Key gates:

- Identify: exact source ROM hash and supported mapping recorded.
- Analyze: address domains explicitly distinguished (file offset, CPU, WRAM, VRAM).
- Locate text: candidate ranges require runtime reads, disassembly, or equivalent independent evidence before confirmation.
- Extract: decode/encode round trip is byte-identical for the selected region.
- Translate: all IDs accounted for; control codes and protected tokens preserved; output within configured limits.
- Charset: all required glyphs mapped; no protected glyph/tile collisions.
- Build: original ROM unchanged; every changed byte lies in an approved write range; pointers resolve to intended strings.
- QA: read-back, checksums, pointer targets, glyph coverage and terminology pass.
- Emulator: exact candidate ROM hash launched; required scenes/input routes and evidence captured.
- Patch: BPS reapplication to the exact base reproduces the target hash.
- Release: manifest, tool versions, evidence index and known limitations included.

## 6. AI execution and review

Translation models are external providers behind a gateway. The first implementation can remain provider-neutral: export a job JSON, let a human or connected model produce results, then validate and import. Direct provider calls are a separate feature requiring explicit configuration and secret management.

Use separate executor and reviewer roles for high-risk reverse engineering and ROM writes. A reviewer must inspect evidence and independently rerun critical checks; self-review by the same model is not independent. Human owner decisions remain mandatory for ROM variant, terminology disputes, expansion strategy, hook design and publication.

## 7. Security and copyright boundaries

- Never commit ROMs, full scripts, full translations, save states, copyrighted screenshots, VRAM dumps, or credentials.
- Keep secrets in GitHub Actions secrets or a local secret store; never write them to config, logs, prompts or artifacts.
- Public CI uses synthetic ROM fixtures and synthetic text only.
- Original ROM is read-only; all mutation happens on a separately hashed working copy.
- Public engine integration must record upstream repository, commit SHA and license review.
- A patch release is a patch plus hashes and documentation, not a ROM distribution.

## 8. Current limitations

The platform now contains JSON Schema contracts, a pinned subprocess engine adapter, a versioned translation gateway/CLI, a local metadata-only project store with explicit stage transitions, and a private evidence store with reviewed promotion. The engine's normalized stage catalog is pinned by commit and SHA-256; downstream stages are blocked until their declared prerequisites are done. The project store does not verify ROM bytes; the engine adapter performs actual ROM hashing and inspection. The NextGen engine candidate still has explicit unimplemented areas, including automatic text location and compression detection. Translation batch generation is not the same as model execution. Emulator acceptance is game-specific and cannot be inferred from CI unit tests. This remains a local-first foundation, not end-to-end autonomous localization.
