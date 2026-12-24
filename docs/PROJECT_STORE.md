# Private project registry and state store

## Storage boundary

Use a private local directory outside the public Git checkout. The registry writes only:

~~~text
<private-root>/<game-id>/
  project.json
  state.json
  stage-catalog.json
~~~

It does not read, copy, modify or distribute ROM bytes. A manifest records ROM metadata and its expected SHA-256. The pinned sfcloc adapter later checks the actual ROM file against that hash before inspection/stage execution. Keep the game workspace and ROM in a separately protected private location.

## Register a project

First prepare a project manifest that passes schemas/project.schema.json. It contains the project ID, languages, ROM file name/size/CRC32/SHA-256/mapper, pinned engine repository/commit, workspace location and optional glossary reference.

Run:

~~~bash
python -m sfc_platform register-project \
  --manifest ./private/project-manifest.json \
  --private-root "$HOME/sfc-localization-private/projects"
~~~

Registration is idempotent when the same manifest is submitted again. Reusing a game_id with different metadata is rejected; create a new game_id or implement an explicit migration rather than silently replacing ROM identity.

The registry creates an empty state.json tied to the manifest's source ROM SHA-256. It does not decide whether a ROM is valid; that remains the engine adapter's identity/inspection responsibility.

## Register the pinned engine stage catalog

Before recording stage transitions, save the output of adapter.list_stages() using the project-pinned engine:

~~~bash
python -m sfc_platform register-stage-catalog \
  --private-root "$HOME/sfc-localization-private/projects" \
  --game-id synthetic-fixture \
  --engine-stage-list ./private/engine-stage-list.json
~~~

The catalog is validated against the project's engine repository/name/commit. Stage IDs must be unique and valid; every prerequisite must exist; self-dependencies and dependency cycles are rejected. The normalized catalog is stored with its own SHA-256. A different catalog cannot silently replace the one already registered for the same engine pin.

## Record a stage lifecycle

A stage follows explicit transitions:

~~~text
pending → ready → running → done
                       ↘ failed | blocked | waiting | skipped | not_implemented
~~~

A failed stage may return to ready for an explicit retry. Waiting/blocked/skipped/not_implemented may return to ready when the missing condition is resolved. A done stage is immutable in this first version. Re-running completed stages requires a future explicit invalidation/attempt-history operation.

Move a stage to ready:

~~~bash
python -m sfc_platform transition-stage \
  --private-root "$HOME/sfc-localization-private/projects" \
  --game-id synthetic-fixture \
  --stage-id analyze \
  --status ready \
  --engine-commit 5c212c2f27583024f18d13d679ee508bfc158010
~~~

Before marking a stage running, write its exact inputs to a JSON object. Every running/done stage must record the original source ROM hash under the key source_rom:

~~~json
{
  "source_rom": "<64-character lowercase SHA-256>"
}
~~~

Then run transition-stage with status running and the input-hashes file. When the stage completes, provide the same source input hash and the output-file hashes with the output-hashes file, and set status done.

Use repeated note and evidence-id arguments to preserve explanations and evidence references. The engine-commit value must exactly match the project-pinned engine commit.

## State safety rules

- All manifests and state documents are checked against their JSON Schemas on read/write.
- Project IDs and stage IDs are validated before they become directory names or state keys.
- Engine commit and SHA-256 values are checked before a transition is accepted.
- A running/done record must include the manifest's exact source ROM SHA-256.
- An output hash is provenance, not proof that a game scene was tested.
- Only done is a successful dependency state. The non-success values remain explicit and cannot become done implicitly. A stage may enter ready, running or done only when every prerequisite in the registered engine catalog is done.
- The registry never checks the ROM contents. Use the engine adapter for actual file hashing, ROM-header inspection and execution safeguards. The stored stage catalog pins dependency semantics to the same engine commit as the project.
- There is no concurrent-worker lock or remote database in this initial local-first implementation; coordinate writes from one process at a time.


## Add and review evidence

Evidence records are stored under the project's private evidence directory. The store validates each record against schemas/evidence-record.schema.json and requires the exact project game_id and registered source ROM SHA-256.

New evidence must begin as candidate or hypothesis. Use the evidence CLI to review it as confirmed or rejected; both decisions require reviewer identity and timestamp. A confirmed claim is not inferred from a candidate scan. The store does not copy full ROMs, screenshots, save states or emulator dumps; keep large artifacts in a separately protected private artifact directory and record their SHA-256 values in artifact_hashes.

A record tied to a different ROM hash is rejected. To analyze a different ROM revision, register a distinct project identity rather than mixing evidence from multiple source images.

## Execute one pinned stage

After registering the project and stage catalog, use execute-stage to run one stage through the exact project-pinned engine. Provide the private game configuration directory, original ROM path and private engine workspace explicitly. The command verifies manifest filename/size/CRC32/SHA-256/mapper, compares the live engine stage catalog to the registered catalog, checks prerequisites, executes one stage, and records its true outcome and output hashes.

The original ROM remains the source input. Engine output and working copies belong in the private workspace. The adapter hashes the source before and after execution; a changed source hash is treated as failure. Execute stages one at a time so each completed result is recorded before a dependent stage is attempted.
