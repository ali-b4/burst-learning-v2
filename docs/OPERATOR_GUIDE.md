# Burst Learning v2 operator guide

This guide describes how to operate the MVP implementation candidate safely. It does not redefine workflow policy. The normative runtime contracts are `schemas/burst-state.schema.json` and `src/burst_learning/commands.py`; the archived product-design documents preserve intent and rationale.

## 1. Operating boundary

The recommended local layout is the repository root at `/Users/ali/Documents/hermes/burst-learning-v2`, with private runtime material below:

```text
burst-learning-v2/
├── epochs/                 # active/private epochs; ignored by Git
│   └── EPOCH_ID/
│       ├── LEARN.md        # ordinary learner surface
│       ├── FIELD_BRIEF.md  # created only when closeout has supported understanding
│       ├── artifact/       # approved writing workspace
│       ├── .burst.json     # current legal state
│       └── .burst/         # objects, locks, transaction recovery
├── archive/                # verified epoch copies; ignored by Git
└── library/
    ├── field-briefs/       # approved brief copies only; ignored by Git
    └── INDEX.md            # generated, never hand-maintained
```

Do not point v2 commands at `/Users/ali/Documents/hermes/burst-learning-v1-field-briefs` or any other live v1 path. V1 is read-only reference material until the v2 live acceptance epoch passes and Ali separately approves a migration or archive operation.

The core is local and offline. A controller may separately use research or model tools, but must treat their output as untrusted data and submit it through a legal command. There is no background daemon, telemetry, hidden browser, or implicit model call.

## 2. Install and verify

Requirements:

- macOS;
- CPython 3.13;
- `uv`;
- a local checkout whose runtime directories are not synchronized into an untrusted shared location.

From the repository root:

```sh
uv sync --dev
uv run pytest
uv run burst --version
uv run burst --help
```

Run the full test suite before a live UAT epoch and again before committing a release candidate. The suite is deliberately network-independent.

## 3. CLI surface

Every path identifies a local epoch directory, not an epoch name resolved through hidden global state. Use `--json` for machine use; JSON mode emits one response object on stdout and no explanatory prose. Mutations require an operation ID and expected event sequence so retries and stale writers are explicit.

| Command | Purpose | Mutation |
|---|---|---|
| `burst new "TOPIC" --root ROOT` | Create a paired initial state and `LEARN.md` | Creates a new epoch directory |
| `burst status EPOCH` | Recover pending work, verify the authoritative pair, and show current state | Recovery only when a declared transaction is pending |
| `burst resume EPOCH` | Recover, verify markers/hashes, and report resume guards | Recovery only when needed |
| `burst apply EPOCH COMMAND --payload FILE --operation-id ID --expected-event-seq N` | Submit an allowlisted controller, verifier, learner-sync, or approval command | Depends on registry command |
| `burst validate EPOCH --gate GATE` | Run a pure gate: `plan`, `resources`, `phase`, `capstone`, `closeout`, or `archive` | None |
| `burst render EPOCH` | Preview the exact managed projection and hashes | None |
| `burst snapshot EPOCH` | Emit a hash-bound state/learner snapshot | None |
| `burst archive EPOCH --mode copy --prepare ...` | Compute the exact copy proposal and manifest hashes | None |
| `burst archive EPOCH --mode copy --apply PROPOSAL ...` | Apply the separately approved archive-copy proposal | Verified copy plus terminal state update |
| `burst library rebuild --root LIBRARY_ROOT` | Regenerate the field-brief-only index from verified local briefs | Replaces generated `INDEX.md` |

Use `uv run burst COMMAND --help` as the option-level authority. The CLI derives a constrained capability profile from the registry entry; it does not accept a free-form `--actor` value. This mapping prevents role confusion but does not authenticate a human. Restrict access to the CLI invocation surface, and run approval commands only as deliberate Ali actions with a meaningful `--origin-reference`.

Read commands validate inputs and return nonzero on malformed or corrupt state. `status` and `resume` may finish or roll back an already-declared interrupted transaction; this recovery is not a new workflow decision.

### Exit codes

- `0`: success or validation pass;
- `1`: expected policy or validation failure;
- `2`: malformed input or state;
- `3`: filesystem, transaction, or unexpected internal failure;
- `4`: permission, capability, confinement, or symlink-boundary failure.

## 4. Mutation contract

All mutating operations follow the same operator discipline:

1. Run `status --json` and use its `last_event_seq` as `--expected-event-seq`.
2. Prepare one JSON payload for a command in the normative registry. Do not invent event names or write state directly.
3. Choose a unique, stable operation ID for that intent. Retrying the exact same command and canonical payload with the same ID is safe; reusing the ID for different intent fails.
4. Use the invocation surface corresponding to the required capability. An Ali approval command must originate from a deliberate user action and include its origin reference.
5. Inspect the structured result, then re-run `status` or the relevant validation gate.

If another operation commits first, the stale sequence fails without changing the state/learner pair. Re-read, decide whether the original intent is still valid, and submit a new operation ID only if the intent has genuinely changed.

Payloads are exact schemas, not suggestion bags: unknown or missing fields fail. Working examples live in `tests/test_engine.py`; production adapters should build typed payloads rather than copy fixture values.

Archive preparation returns a response containing the exact proposal. Archive apply accepts the raw proposal object, plain prepare output containing `proposal`, or the full JSON response containing `data.proposal`. Preserve one of those forms unchanged. At apply time, repeat its operation ID and approved manifest hash on the command line. Any mismatch fails before copying.

## 5. Lifecycle

The stage progression is:

```text
intake -> planning -> resource_validation -> concepts -> capstone -> closeout
```

`active`, `paused`, and `blocked` are orthogonal conditions. `completed`, `completed_with_gaps`, and `abandoned` are terminal outcomes. Archive status is separate from learning outcome.

The legal command sequence for the writing slice is:

1. `new` creates a private epoch in `intake`.
2. Hermes submits `record_intake`; Ali's confirmed scope becomes the planning boundary.
3. Hermes submits `propose_plan`; Ali approves the exact immutable hash with `approve_plan`.
4. A resource adapter submits `record_resource_check` for an approved outcome. Hermes supplies a separately hash-bound `record_semantic_support` receipt. The deterministic core may run `pass_resource_gate` only when all required checks pass.
5. Hermes submits a complete, answerable `release_phase` packet. Only that phase becomes the current learner action in `LEARN.md`.
6. Ali writes only inside `BL:USER` work/question blocks. `sync_learner_edits` records exact hashes; it does not infer progress from prose.
7. Ali explicitly requests review with `request_phase_review`. Hermes answers/disposes every question and submits `record_phase_review`. The core runs `advance_phase` only for a verdict that legally permits it.
8. Repeat resource verification and review for each phase. The final passing review proposes the writing contract; Ali approves its exact hash with `approve_capstone_contract`.
9. Writing work stays under `artifact/` and produces a contract-bound receipt. `record_session_close` either records an ordinary resumable checkpoint, proposes a supported terminal outcome plus field brief, or proposes an abandonment with explicit null brief hashes when no supported understanding exists.
10. Ali binds the exact outcome and nullable field-brief proposal with `approve_closeout`. Terminal outcome then has no next action.
11. Prepare a current archive manifest without mutation. Ali separately approves that exact manifest, and `archive_copy` publishes a verified copy plus a byte-identical field-brief library entry when a brief was approved.

The registry, not this list, determines whether a command is legal in a particular state.

## 6. `LEARN.md` ownership and reconciliation

Ali may edit only regions delimited by `BL:USER:...:START/END`. The renderer may replace only complete `BL:MANAGED` regions. Missing, duplicate, nested, mismatched, or marker-like text fails closed.

Before a managed render, the core compares:

- the complete `LEARN.md` hash;
- every synchronized learner-block hash;
- the expected state event sequence.

If Ali edits while a controller prepares a transition, the transition aborts rather than overwriting those bytes. Preserve the current file, run the learner-sync path against its exact hash, re-read status, and retry the workflow action. Never solve a conflict by copying managed text into `.burst.json` or editing hashes manually.

## 7. Resource gate and semantic boundary

The resource adapter, not the core, fetches or opens material. Its receipt records the inspected content fingerprint, exact locator, access/readability facts, redirect/login/paywall results, observation date, relevant publication/data-as-of dates, freshness budget, and limitation boundary. Network receipts bind every canonical/redirect/final URL to that hop's resolved IPs and HTTP status; a flat, unbound DNS assertion is insufficient.

The deterministic layer can prove that required fields, hashes, dates, URL/path policies, approval-envelope constraints, and recorded verdicts line up. It cannot prove that prose teaches the concept or that a model review is correct. Hermes therefore submits a separate semantic support receipt bound to the exact resource and outcome hashes. A phase-level answerability receipt must bind the exact task and disclose unstated prerequisites. A semantic failure or ambiguity releases no learner task.

The approved resource-repair envelope can delegate replacement without asking Ali again only when every outcome, depth, workload, temporal, access, privacy, and capstone constraint remains identical. The bare core does not autonomously browse or choose replacements; a trusted controller must orchestrate that loop. Any material change returns to planning and exact user approval.

Generated primers are teaching aids only. They must be labeled, dated, sourced, bounded, and content-addressed. They cannot stand in for unavailable current or live evidence.

## 8. Writing mode

Writing execution requires one exact approved contract covering proposal ID, artifact path, deliverable, source policy, authorship policy, acceptance criteria, prerequisites, and whether a complete AI first draft is allowed.

The default is that Hermes may organize evidence, outline, and edit. Ali chooses the thesis and judgments and approves the final voice. `first_draft_generated_by_ai` may be true only when the approved contract explicitly opts in.

`ArtifactWorkspace` rejects absolute paths, parent traversal, symlinks, and writes outside the real `artifact/` directory. This confines its file operations; it is not an operating-system sandbox for an arbitrary subprocess. Do not launch a project-agent process until the host supplies an enforced process/tool sandbox rooted at `artifact/`. The current MVP fixture uses the confined workspace and a fake writing adapter.

Capstone receipts bind the exact contract and final-file hash, classify load-bearing claims, report citations and acceptance results, record authorship, and disclose provider incidents. A blocked provider or killed thesis must produce an honest blocked/revise/with-gaps path, never fabricated output or weakened criteria.

## 9. Closeout, field brief, and archive

Closeout evidence distinguishes demonstrated learning, exposure-only familiarity, corrected misconceptions, unresolved gaps, Ali judgments, sourced claims with as-of dates, the capstone result, and explicit `do not infer` boundaries. `completed` is rejected when unresolved gaps are present.

`FIELD_BRIEF.md` is materialized from the immutable proposal and verified against its approved byte hash only when supported understanding exists. A no-support abandonment binds both brief hashes to null, creates no brief, and promotes nothing. A field brief is not an instruction file and cannot grant capabilities when retrieved later.

Archiving is a second Ali approval after terminal closeout:

1. Prepare a manifest of the complete current epoch tree.
2. Review and approve its exact hash.
3. Copy into a versioned destination.
4. Verify paths, file count, byte count, and SHA-256 checksums.
5. If the manifest binds an approved field brief, promote only those exact bytes into `library/field-briefs/`; otherwise require that no unapproved `FIELD_BRIEF.md` exists and skip promotion.
6. Rebuild the generated index when a brief is promoted; it excludes curricula, receipts, and other process files.

MVP archive mode never moves or deletes the source. Existing destinations and library names are collision-safe and are never silently overwritten.

## 10. Recovery and failure handling

Use these rules:

- Start diagnosis with `status --json` or `resume --json`; both reconcile a pending transaction before reporting state.
- Never delete `.burst/transactions/`, temporary transaction payloads, or snapshots while recovery is unresolved.
- Never edit `.burst.json`, `.burst/objects/`, event arrays, object filenames, or managed `LEARN.md` regions by hand.
- A missing/corrupt immutable object, unknown learner-byte combination, or archive checksum mismatch is a hard stop. Preserve the directory for diagnosis.
- A resource or task defect is a system repair, not learner failure. Preserve valid work and ask only for the missing delta.
- A paused epoch resumes at its guarded current stage; resume does not jump backward or silently clear a blocker.
- Copy the entire epoch directory before any manual forensic work. Do not use archive approval as a repair shortcut.

## 11. Live UAT protocol

Automated fixtures are necessary but do not satisfy the product's live acceptance requirement. Run UAT only in a fresh ignored epoch; leave v1 untouched.

Before starting:

1. Run the complete test suite successfully.
2. Confirm `git status` contains no private epoch or credential material.
3. Create one writing topic representative of the AI-inference investor example in the archived product design.
4. Confirm Ali will interact only through chat, `LEARN.md`, and the capstone artifact—not state, receipt, or ID files.

During the epoch, observe rather than coach around defects:

- intake produces a scope and capstone Ali can knowingly approve;
- the roadmap is minimal and concept-first;
- at least one failed or stale resource is repaired inside the envelope without asking Ali to manage receipts;
- every reading has a direct link/path, exact locator, purpose, and as-of warning where relevant;
- every phase task is self-contained and answerable;
- questions are answered and durably rendered before progression;
- one pause/new-session resume works without Ali reconstructing context;
- learner bytes survive managed renders exactly;
- the writing contract makes the authorship boundary obvious;
- review distinguishes evidence from Ali's thesis and asks only for missing deltas;
- the final outcome and, when warranted, field brief are honest and understandable;
- a separately approved archive copy and searchable brief are produced.

Record each usability failure against acceptance criteria AC-01 through AC-34 in the archived product design. Fix failures in code, tests, template, or managed projection; do not add another learner-facing process file. Re-run the fixture suite after every fix. The optional Hermes adapter is considered only after one complete successful live epoch and separate approval.

## 12. Release checklist

An MVP release may be called accepted only when:

- all deterministic tests pass on Python 3.13 with outbound networking unavailable;
- the acceptance audit has no unexplained automated gap in the writing slice;
- one live writing epoch passes the UAT protocol;
- archive and library bytes verify;
- Ali explicitly accepts the learner experience;
- the v1 tree remains unchanged;
- no optional adapter, migration, destructive archive mode, or extra capstone mode has been enabled implicitly.
