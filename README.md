# Burst Learning v2

Burst Learning v2 is a local, deterministic workflow core for focused learning epochs. During ordinary study, the learner works from one file: `LEARN.md`. The core owns legal state transitions, immutable workflow objects, controlled rendering, validation, recovery, and copy-only archives. Teaching, web research, and semantic judgment stay outside the deterministic core and return structured, hash-bound proposals or receipts.

The repository contains an MVP writing-mode vertical slice and its offline fixture suite. It is an implementation candidate, not an accepted release: the acceptance contract still requires one complete live epoch with Ali before v2 is accepted or any v1 operation is enabled.

## Quick start

The project targets local macOS with Python 3.13 and [uv](https://docs.astral.sh/uv/).

```sh
uv sync --dev
uv run pytest
uv run burst --help
```

Runtime epochs and personal outputs belong in the ignored `epochs/`, `archive/`, and `library/` directories. To create and inspect an isolated epoch:

```sh
uv run burst new "TOPIC" --root epochs --json
uv run burst status epochs/EPOCH_ID --json
uv run burst resume epochs/EPOCH_ID --json
```

Use [the operator guide](docs/OPERATOR_GUIDE.md) for the mutation, validation, archive, recovery, and live-UAT workflow. Ali should not need these commands during an ordinary learning session; a trusted controller prepares structured inputs while Ali works in `LEARN.md` and explicitly approves consequential hashes.

## Architecture at a glance

- `LEARN.md` is the only ordinary learner surface. Stable ownership markers separate core-managed regions from Ali-owned work and questions.
- `.burst.json` is the current legal state. `.burst/objects/` holds immutable, content-addressed plans, packets, receipts, reviews, and projections. `.burst/transactions/` supports recovery of state-plus-`LEARN.md` commits.
- `CommandEngine` is the sole policy-aware mutation interface. The immutable command registry defines allowed roles, stages, guards, writes, idempotency, and recovery behavior.
- The validator is pure and read-only. Structural gates never claim to prove teaching quality, factual correctness, or learner understanding; those judgments require explicit semantic receipts.
- Resource discovery, content inspection, teaching, and writing assistance are adapters. The core performs no hidden network or model calls.
- `artifact/` is the only writing workspace. A host must supply a real process/tool sandbox before launching an external project agent; path checks alone are not described as sandboxing.
- `FIELD_BRIEF.md` is the evidence-bounded durable result when supported understanding exists. An unsupported abandonment closes and archives without inventing one. Archives are approved, checksum-verified copies; only approved field-brief bytes are promoted to the searchable library.

## Current completion boundary

Implemented and covered by deterministic fixtures:

- strict schema and typed state invariants;
- immutable objects, append-only workflow events, operation-ID idempotency, locking, and stale-writer rejection;
- recoverable two-file commits that preserve synchronized learner bytes;
- all MVP registry transitions from intake through writing closeout and archive;
- deterministic resource, phase, capstone, closeout, and archive gates with explicit semantic boundaries;
- constrained writing receipts, evidence-bounded field briefs, honest no-brief abandonment, copy-only archives, and generated field-brief indexes;
- a complete two-phase writing epoch fixture that closes, archives, promotes its brief, and resumes;
- a direct no-capstone `none` branch and an early-abandonment fixture that archives without emitting or promoting unsupported knowledge.

Still outside the accepted MVP boundary:

- the required live Ali user-acceptance epoch;
- installation of the optional Hermes adapter;
- live v1 migration, modification, or archival;
- archive move/delete mode;
- software project-agent execution and acceptance of `software` or `other` capstone modes, plus live user acceptance of the implemented `none` branch;
- any embedded browser, network fetcher, model call, publication, deployment, purchase, message, or telemetry service.

See [the acceptance audit](docs/ACCEPTANCE_STATUS.md) for the distinction between automated evidence and live acceptance.

## Security and authority summary

Capabilities come from a trusted invocation surface; the CLI does not accept an arbitrary actor as authority. Ali approvals bind an exact immutable proposal hash and record a user-origin reference. They are auditable workflow controls, not adversarial identity authentication. Anyone with direct filesystem access can still tamper with local files, so this is not a tamper-proof ledger.

External content is untrusted data and cannot add commands or capabilities. Paths are confined and symlink escapes fail closed. Learner-owned bytes are never rewritten by rendering; unsynchronized or concurrent edits cause a conflict. Private runtime material and credentials are excluded from Git, and the deterministic core has no implicit network path.

A complete first draft requires explicit permission in the exact approved writing contract. The default writing policy is evidence organization, outlining, and editing while Ali owns the thesis, judgment, and final voice.

## Contract index

- [Operator guide](docs/OPERATOR_GUIDE.md)
- [Acceptance status](docs/ACCEPTANCE_STATUS.md)
- [Normative state schema](schemas/burst-state.schema.json)
- [Normative typed command registry](src/burst_learning/commands.py)
- [Learner-facing template](templates/LEARN.md)
- [Archived product-design rationale](docs/archive/product-design/README.md)

The schema and typed command registry are the runtime authorities. Archived product-design documents preserve requirement intent; README and operator prose do not override the runtime contracts.
