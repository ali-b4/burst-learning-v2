# Burst Learning v2

Burst Learning v2 is a local, deterministic workflow core for focused learning epochs. During ordinary study, the learner works from one file: `LEARN.md`. The Python core owns workflow state, controlled rendering, validation, recovery, and copy-only archives; teaching and semantic review remain outside that core.

## Development

The MVP targets local macOS and requires Python 3.13 plus [uv](https://docs.astral.sh/uv/).

```sh
uv sync --dev
uv run pytest
```

The `burst` CLI is installed into the uv environment from `src/burst_learning`.

## Current build status

Milestone 0 and the first Milestone 1 storage/transaction kernel are implemented. The transition engine is still under development, and the CLI remains read-only until managed `LEARN.md` rendering is connected to the two-file transaction boundary; adapters cannot use it to bypass that boundary.

## Contract index

- [Product requirements](docs/BURST_LEARNING_V2_PRD.md)
- [Visual workflow](docs/BURST_LEARNING_V2_WORKFLOW.html)
- [Normative state schema](schemas/burst-state.schema.json)
- [Normative typed command registry](src/burst_learning/commands.py)
- [Learner-facing template](templates/LEARN.md)

The schema and typed command registry are the runtime authorities. The PRD supplies requirement intent; this README is only an entry point.

## Deliberate boundaries

Live epochs, archives, generated library indexes, and personal field briefs stay local and are ignored by Git. Writing support may organize evidence, outline, and edit by default; generating a complete first draft requires explicit permission in the exact capstone contract. Proposal-hash approvals and their user-origin references are auditable workflow controls, not adversarial identity authentication.
