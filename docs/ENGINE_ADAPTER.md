# sfcloc engine adapter

## Pinned engine candidate

The platform uses the reusable NextGen engine from:

- Repository: sierbttoto/sfc-localization-harness-ci
- Package root: nextgen/
- Engine package: sfcloc
- Reviewed pin: 5c212c2f27583024f18d13d679ee508bfc158010
- Engine version at this pin: 0.1.0

The adapter does not copy or vendor engine source. The engine checkout is supplied locally by the operator or by CI, and the adapter verifies all of the following before invoking it:

1. The checkout exists and contains nextgen/pyproject.toml and nextgen/sfcloc/.
2. git rev-parse HEAD exactly matches the 40-character manifest pin.
3. The Git origin identifies the manifest repository.
4. The checkout has no tracked or untracked modifications.
5. The package metadata identifies the package as sfcloc.

The engine runs in a subprocess with the pinned package root on PYTHONPATH. The platform process does not import engine internals directly. Python 3.11 or later is required.

## Local setup

Clone the engine repository and check out the pinned commit:

~~~bash
git clone https://github.com/sierbttoto/sfc-localization-harness-ci.git .engine/sfc-localization-harness-ci
git -C .engine/sfc-localization-harness-ci checkout 5c212c2f27583024f18d13d679ee508bfc158010
~~~

Construct a project context from the private project manifest and local paths:

~~~python
from sfc_platform.engine import SfclocEngineAdapter

adapter = SfclocEngineAdapter(
    engine_root=".engine/sfc-localization-harness-ci",
    repository="sierbttoto/sfc-localization-harness-ci",
    commit="5c212c2f27583024f18d13d679ee508bfc158010",
)

project = {
    "project_id": "synthetic-fixture",
    "source_rom_sha256": "<64-character SHA-256>",
    "game_dir": "/private/projects/synthetic-fixture",
    "rom_path": "/private/roms/synthetic-only.sfc",
    "workspace": "/private/workspaces/synthetic-fixture",
}

print(adapter.doctor(project))
print(adapter.list_stages())
print(adapter.inspect_project(project))
print(adapter.run_stage(project, "identify"))
print(adapter.get_state(project))
~~~

The game_dir, source ROM path and workspace are local/private paths. They are runtime inputs, not values to commit to this public repository.

## Adapter response contract

Every operation returns a structured response containing:

- Engine name, version, repository and exact commit.
- Project ID and source ROM SHA-256 when a project is supplied.
- Stage ID when an operation concerns a stage.
- Status, notes, and output hashes.
- Operation-specific details such as stage catalog, ROM header inspection, state, or translation jobs.

The adapter preserves engine statuses exactly: done, failed, blocked, waiting, skipped, and not_implemented are not collapsed into a generic success value. Unknown statuses fail closed.

Supported operations:

| Operation | Behavior |
|---|---|
| doctor(project) | Verify pinned checkout and report Python plus optional font/assembler/patcher/emulator-agent availability. |
| list_stages() | Return engine stage IDs, dependencies and descriptions. |
| inspect_project(project) | Verify source SHA-256 and inspect ROM metadata without writing to the source. |
| run_stage(project, stage_id) | Run one engine stage and check that the source ROM hash is unchanged. |
| get_state(project) | Read persisted engine stage state. |
| export_translation_jobs(project) | Return ROM-free JSON translation batches from the private workspace. |
| validate_translation_results(project, batch, results) | Use the engine's control-code and ID validation. |
| verify_patch(project, patch, target_sha256) | Confirm the base ROM SHA-256 matches the project, apply BPS in memory, and compare the target SHA-256. Return base, patch and target hashes. |

## Safety and limits

- Source ROM identity is checked before inspection and source ROM SHA-256 is checked before and after each stage.
- The engine's own identify stage creates a separate working copy. The adapter does not change that behavior.
- Patch verification is in-memory; it first confirms the selected base ROM matches the source hash in the project manifest, then checks the BPS CRCs and expected target SHA-256. It does not write a target ROM.
- A missing optional tool must remain unavailable in doctor; no placeholder executable or synthetic success is returned.
- not_implemented, waiting, and skipped remain non-success states for downstream gates.
- Translation batch export returns data to the caller but does not persist translation content in this platform repository.
- This adapter is not an AI model provider. sfcloc batch creation and validation do not themselves invoke an LLM.
- Emulator acceptance is still game-specific and requires the actual candidate ROM, a configured emulator and captured runtime evidence.

## CI contract test

The platform workflow checks out the exact engine commit into .engine/, then runs the adapter against a generated synthetic LoROM. The fixture includes no commercial game data. It exercises engine identity, stage discovery, ROM inspection, identify/analyze, truthful not_implemented and skipped propagation, state retrieval, translation-job export, control-code validation, BPS base/target hash verification and immutable source-hash checks.
