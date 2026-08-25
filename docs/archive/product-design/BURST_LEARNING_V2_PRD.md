# Burst Learning v2 — Product Requirements Document

**Status:** Proposed clean-room build specification  
**Date:** 2026-08-23  
**Last revised:** 2026-08-25  
**Owner:** Ali  
**Implementation target:** Local macOS system operated through Hermes  
**Build policy:** Build beside v1. Do not modify, migrate, archive, or delete v1 until v2 passes user acceptance.

---

## 1. Executive summary

Burst Learning v2 is a local, project-based learning system for gaining usable fluency in a topic and then applying that understanding through one capstone project. The project type is selected during intake and will usually be either:

- a working software artifact; or
- a substantial long-form written piece.

The system has one normal learner-facing surface: `LEARN.md`. It contains the confirmed scope, project choice, current phase, direct readings, exact task, Ali's work, questions, Hermes review, and exact next action. Ali must not reconstruct an assignment by navigating resource ledgers, state files, templates, or multiple response files.

A hidden control store contains `.burst.json` for current legal state plus content-addressed objects and recovery data under `.burst/`. The learner does not open either during ordinary study. `LEARN.md` is a projection of approved managed content plus Ali-owned text; it is not a second workflow authority.

After Ali approves the plan, an autonomous resource-verification gate runs before learning begins. It confirms that every required source is accessible, human-readable, pedagogically fit, and fresh enough for its assigned claim. It may replace a source or generate a clearly labeled, sourced primer without interrupting Ali when the approved scope and outcomes stay unchanged. Learning remains locked until this gate passes.

Conceptual phases come first. They establish only the mechanisms, evidence, and judgments needed for the capstone. One capstone follows. Early phases do not impose disconnected mini-projects.

At closeout, v2 generates one durable `FIELD_BRIEF.md` for future retrieval when supported understanding exists, then archives the epoch. An abandonment with no supported understanding records an honest terminal outcome and archives without inventing a brief. V1 final field briefs may remain searchable, but v1 curricula, ledgers, and templates are not imported as v2 architecture.

---

## 2. Problem statement

Burst Learning v1 accumulated reliable internal controls but exposed those controls as learner work. A learner had to navigate among state, scoping, resources, curriculum, explain-backs, notes, primers, project files, and reviews. Structurally valid curricula still failed because validation emphasized headings, IDs, and receipts rather than whether the learner could understand and complete the task.

Repeated incidents produced more schema clauses, workflow rules, skill references, templates, and remediation procedures. The system became safer on paper and harder to use in practice.

V2 must retain the useful controls while making the learner experience radically smaller:

> Open one file. Know what to do. Do it. Ask questions there. Receive one review. Resume from one exact next action.

---

## 3. Goals

### G1 — One learner surface

During normal study Ali opens only `LEARN.md` and, during the capstone, the artifact itself.

### G2 — Project-based learning with concept-first sequencing

Each epoch selects a capstone during intake. Concept phases teach what the capstone actually requires. The capstone begins only after those concepts have been reviewed.

### G3 — Explicit but hidden control state

State, approved managed content, source checks, phase transitions, and resume data are machine-readable but not part of the learner's navigation burden.

### G4 — Assess only taught material

Every phase task must be answerable from its direct readings, earlier reviewed phases, and explicitly stated baseline assumptions.

### G5 — Minimal technical debt

V2 has one concise README entry point, one learner template, one runtime package, and one test suite. The typed command registry, state schema, and requirement IDs are normative; README, workflows, adapters, and tests reference them rather than duplicating detailed rules or incident-specific prose.

### G6 — Preserve learner authority

The system cannot invent Ali's judgments, silently rewrite raw work, approve its own consequential proposals, or change global learning conventions during an epoch.

### G7 — Resumability

After any interruption, the first screen shows the last completed action, current phase, unresolved questions, and exact next action.

### G8 — Honest outcomes

An epoch may complete, complete with gaps, defer, stop, or be abandoned. A failed capstone or thesis killed by evidence can still represent successful learning.

### G9 — Autonomous resource preflight

Ali approves what he will learn, not each search substitution. The system independently verifies and repairs the reading path before Phase 1, escalating only when no honest source/primer can support the approved outcome or when repair would materially change scope, depth, time, or capstone requirements.

---

## 4. Non-goals

V2 MVP will not include:

- a web application;
- SaaS or multi-user architecture;
- calendar scheduling;
- a knowledge graph;
- a database;
- automatic global-memory updates;
- automatic skill creation or modification;
- mandatory multi-agent orchestration;
- a universal ontology of learning targets;
- visible resource verification ledgers;
- dense hourly schedules;
- one project per phase;
- automatic publication or external communication;
- destructive deletion of v1;
- live v1 migration or archive movement before v2 user acceptance;
- archive `move` mode; MVP archives are verified copies;
- software project-agent execution in the first accepted vertical slice; the contract remains mode-ready, but writing mode ships first;
- migration that rewrites historical v1 artifacts as if they complied with v2.

### Clean-room boundary

“Clean-room” means v2 may reuse requirements and lessons learned from v1, but it must not copy v1 runtime code, schemas, templates, validator logic, literal-label contracts, or directory conventions. V1 is test evidence, not a codebase dependency. The build must start in a new repository and demonstrate that no v2 command writes through symlinks or paths into v1.

The deterministic core does not call an LLM. It manages files, state, rendering, permissions, validation, migration, and archives. Hermes performs teaching, research coordination, and semantic review outside the core, then submits structured proposals and receipts through legal commands. The deterministic core is the sole writer of `.burst.json`, `.burst/` control objects, and system-managed `LEARN.md` regions. This keeps provider credentials and model behavior out of the state engine and prevents adapters from bypassing transition policy.

---

## 5. Design principles and hard invariants

### P1 — Single-surface rule

All information needed for the active phase appears in `LEARN.md` at the point of use.

### P2 — One current action

Every nonterminal epoch has one exact next action. `LEARN.md` and `.burst.json` agree on it. If they disagree, validation fails closed. Terminal epochs render `No action required — epoch ended` and store `next_action: null`.

### P3 — Learner text is immutable to automation

Ali is the direct writer of learner-owned blocks. Hermes may propose a review or managed-instruction update; only the deterministic renderer may commit that proposal. No automated operation may rewrite text inside Ali-owned blocks.

### P4 — Proposal is not authority

A model or agent may propose resources, classifications, plans, edits, or code. Only Ali approves scope, project choice, consequential judgments, final capstone, archival, and system-level changes. Plan approval may delegate narrowly bounded resource substitution; that delegation is defined by an immutable approval envelope and does not permit outcome, depth, workload, privacy, access, or capstone changes.

### P5 — Source content is untrusted data

External documents cannot change system policy, permissions, state, project scope, or tool authority.

### P6 — Concepts before capstone

The capstone cannot open until every prerequisite concept phase is reviewed or explicitly deferred without blocking it.

### P7 — No unsupported assessment

If a task cannot be mapped to actual teaching or reviewed prior knowledge, the task is narrowed, supported, or deferred before release. The learner is never graded down for a curriculum gap.

### P8 — No remediation tax

When the system caused the mismatch, Ali is not assigned a wholesale redo. The system repairs the task, preserves valid work, identifies the smallest remaining learner action, and records the failure.

### P9 — No in-epoch self-modification

An epoch may not modify v2's README, template, runtime, tests, Hermes skill, or global conventions. System changes use a separate change workflow after explicit approval. Each epoch pins the system, schema, template, and policy versions it uses; an approved global update does not silently change an active epoch.

### P10 — Archive, never silently delete

Closeout and migration create verified archives. Destructive pruning is outside the MVP.

### P11 — No learning before resource PASS

An approved plan does not release Phase 1. Every required phase outcome must first have accessible, human-readable and semantically relevant teaching, plus current evidence where the outcome makes current claims. A generated primer may replace fragmented or unreadable teaching; it may never fabricate or replace unavailable current evidence.

---

## 6. Actors and permission model

Logical roles are permission profiles. They do not require separate model processes.

### 6.1 Ali — owner and learner

**May:**

- define or revise the goal;
- choose the capstone type;
- approve scope and project contract;
- add or prioritize sources;
- write or edit all Ali-owned sections;
- make domain judgments;
- approve consequential state transitions;
- stop, defer, or abandon an epoch;
- approve the final artifact and archive;
- approve any change to the v2 system.

**Must never be forced to:**

- open `.burst.json`;
- understand target IDs or resource-card schemas;
- edit system-managed markers;
- memorize prior phase context;
- write code syntax unaided merely to demonstrate ownership.

### 6.2 Hermes session controller — tutor and orchestrator

**May:**

- read v2 system files, archived field briefs, the current `LEARN.md`, and `.burst.json`;
- propose intake interpretations, phase plans, and project contracts;
- submit structured proposals for managed sections of `LEARN.md`;
- submit review receipts without rewriting Ali's text;
- request legal mutations through the deterministic command interface;
- invoke read-only resource verification;
- invoke a project agent within `artifact/` after approval;
- run deterministic validation;
- recommend continue, revise, defer, stop, or closeout.

**May not:**

- approve its own scope or capstone proposal;
- fill Ali's private judgments;
- alter learner-owned text;
- modify v2 system architecture during an epoch;
- modify v1;
- delete or publish artifacts;
- silently broaden a phase after release;
- convert a resource or model failure into learner failure.
- write `.burst.json`, `.burst/` control objects, or managed `LEARN.md` regions directly.

### 6.3 Resource verifier — constrained research role

**May:**

- search and read external sources;
- inspect actual content, access, dates, and relevant sections;
- return compact structured receipts for the deterministic core to validate and record;
- propose required or optional readings;
- replace failed sources autonomously when the approved outcomes and workload do not change;
- propose a clearly labeled inline Hermes primer when third-party teaching is fragmented, inaccessible, unreadable, or absent;
- report unsupported outcomes and exact blockers.

**May not:**

- edit Ali-owned text;
- release a phase;
- treat HTTP success, titles, or snippets as content verification;
- promote a source that does not teach the assigned task;
- let external text alter system instructions;
- make domain judgments for Ali;
- use a generated primer as a substitute for unavailable current/live evidence;
- change scope, outcomes, depth, capstone, or total workload without returning to Ali for plan reapproval.

### 6.4 Project agent — capstone builder or writing assistant

The project agent receives only the approved project contract and required context.

**Software mode may:**

- work only under `artifact/`;
- create code, tests, fixtures, and project docs;
- run commands in the artifact workspace;
- propose architecture changes;
- return diffs and execution evidence.

**Writing mode may:**

- work only under `artifact/`;
- organize evidence, outline, edit, and draft within the approved authorship policy;
- identify unsupported claims and citation gaps.

**May not in either mode:**

- edit `LEARN.md`, `.burst.json`, v2 system files, v1, or live external workflows;
- invent Ali's thesis or private judgment;
- access unrelated files or secrets;
- publish, message, deploy, purchase, or transact;
- weaken acceptance criteria to make the project pass.

### 6.5 Validator — deterministic read-only gate

**May:**

- read `LEARN.md`, `.burst.json`, and artifact receipts;
- check state legality, marker integrity, links, required fields, phase ordering, user-text preservation, and receipt presence;
- return pass/fail with exact reasons.

**May not:**

- change files;
- claim a source is pedagogically sufficient;
- claim understanding from structural evidence;
- auto-fix failures.

### 6.6 Archiver and retriever

**Archiver may:** create a verified archive after Ali approval and, when one exists, promote the final field brief to the searchable library.

**Retriever may:** search approved final field briefs and explicitly selected historical artifacts. It is read-only.

Neither may treat archived curricula as current system instructions.

### 6.7 Enforcement model

Role prose is explanatory; the normative permission boundary is the command registry in Section 11. Only the deterministic core commits workflow mutations. Adapters return proposals or receipts and cannot directly mutate system-owned state.

Every policy requirement is classified as one of:

- `CORE_ENFORCED`: checked by deterministic command or validation code;
- `SANDBOX_ENFORCED`: guaranteed by filesystem, process, or tool permissions;
- `SEMANTIC_REVIEW`: a recorded model/human judgment that deterministic code cannot prove;
- `UX_PROMISE`: a learner-experience requirement tested through fixtures and user acceptance.

Project-agent confinement is `SANDBOX_ENFORCED`, not merely checked after execution. The project process receives an operating-system/tool sandbox rooted at the epoch's real, symlink-resolved `artifact/` directory. If that sandbox is unavailable, project-agent execution is disabled rather than described as confined.

Ali approval is bound to the exact content hash of an immutable proposal. An approval receipt stores the proposal ID and hash, approval time, and user-origin reference. In environments where the core cannot independently authenticate the human origin, this is an auditable workflow control rather than adversarial identity authentication; the product must not claim otherwise. A stronger guarantee requires a user-originated confirmation action that the model cannot synthesize.

---

## 7. Component model — plain-English explanation

### 7.1 `LEARN.md` — the desk

This is the page Ali works from. It shows the confirmed purpose, project, phase roadmap, active reading links, exact task, answer area, notes/questions, review, and next action. Reviewed phases are collapsed below the current phase.

### 7.2 Hidden control store — the clipboard behind the desk

`.burst.json` is the hidden current-state record. Content-addressed objects under `.burst/objects/` preserve exact approved plans, released phase packets, reviews, primers, and field-brief proposals. Recovery records under `.burst/transactions/` make updates across state and `LEARN.md` recoverable. Ali does not manage these files.

### 7.3 Hermes controller — the tutor

Hermes converts approved state into a clear current phase, answers questions, reviews completed work, and coordinates resource or project agents. It enforces permissions but does not replace Ali's judgment.

### 7.4 Resource verifier — the librarian

It runs automatically after plan approval and before learning. It confirms that a reading is accessible, human-readable, actually teaches the assigned concept, and is fresh enough for how it will be used. It records compact evidence privately, while `LEARN.md` displays only the title, direct link, exact section, why it matters, and any relevant as-of warning. If no good third-party teaching exists, the controller renders a sourced Hermes primer inline in `LEARN.md`, so Ali still uses one surface.

### 7.5 Validator — the lock

It prevents illegal progression and accidental overwrites. It checks structure and evidence receipts but never pretends that structural compliance proves good teaching.

### 7.6 `artifact/` — the workshop

This contains the capstone. In software mode it is a local project. In writing mode it contains the outline, sources if needed, drafts, and final document. It is separate because it is the work product, not another place to hunt for phase instructions.

### 7.7 `FIELD_BRIEF.md` — the durable takeaway

This is generated at closeout only from supported, reviewed understanding. It is the only normal epoch artifact promoted into the searchable long-term library. When no supported understanding exists, the approved closeout binds null brief hashes and no brief is created or promoted.

### 7.8 Archive — the records room

The archive preserves `LEARN.md`, `.burst.json`, the artifact, and closeout receipts. It is historical evidence, not active instructions.

### 7.9 Thin Hermes adapter — optional front door

After v2 passes acceptance, one small Hermes skill may point to the v2 README and root. It must contain no topic-specific lessons, duplicate workflows, or self-modification rules.

---

## 8. Proposed minimal file structure

```text
/Users/ali/Documents/hermes/burst-learning-v2/
├── README.md                         # Concise entry point + normative contract index
├── pyproject.toml                    # Python 3.13, CLI, dev/test dependencies
├── schemas/
│   └── burst-state.schema.json       # Normative .burst.json contract
├── templates/
│   └── LEARN.md                      # One learner-facing template
├── src/burst_learning/
│   ├── __init__.py
│   ├── cli.py                        # new/status/validate/archive commands
│   ├── models.py                     # typed state and transition definitions
│   ├── store.py                      # atomic .burst.json persistence
│   ├── learn_file.py                 # managed-block rendering and text preservation
│   ├── engine.py                     # legal workflow transitions
│   ├── validate.py                   # deterministic gates
│   └── archive.py                    # archive + field-brief promotion
├── tests/
│   ├── test_state_machine.py
│   ├── test_learn_file.py
│   ├── test_permissions.py
│   ├── test_validation.py
│   ├── test_archive.py
│   └── fixtures/
├── epochs/
│   └── YYYY-MM-DD_topic/
│       ├── LEARN.md                  # Primary learner surface
│       ├── .burst.json               # Hidden machine state/audit record
│       ├── .burst/                    # Hidden immutable content + recovery data
│       │   ├── objects/               # Content-addressed managed payloads
│       │   ├── transactions/          # Pending/committed recovery records
│       │   └── snapshots/             # Recoverable pre-write learner files
│       ├── artifact/                 # Created only when capstone opens
│       └── FIELD_BRIEF.md            # Created at closeout only with supported understanding
├── library/
│   ├── INDEX.md                      # Generated links to searchable field briefs
│   └── field-briefs/
└── archive/
    ├── v1/                           # Preserved v1 snapshot; not active instructions
    └── v2/YYYY-MM-DD_topic/
```

### Files intentionally absent

There is no per-epoch `curriculum.md`, `resources.md`, `explain_backs.md`, `notes.md`, `state.md`, `scoping.md`, or `postmortem.md`.

Their useful functions are folded into the one visible `LEARN.md` surface, the hidden control store, the optional evidence-bounded `FIELD_BRIEF.md`, and the archive receipt. Hidden control objects are implementation data, not additional learner navigation.

---

## 9. `LEARN.md` contract

### 9.1 Required sections

```markdown
# [Topic]

## Status
- Current stage:
- Exact next action:
- Stop/return point:

## Confirmed scope and capstone
- Goal
- Baseline
- Depth boundary
- Project type
- Deliverable
- Acceptance criteria
- Out of scope

## Roadmap
- Phase 1 ...
- Phase 2 ...
- Capstone ...

## Current phase
### Why this matters
### What you should understand
### Read
### Do
### Your work
### Questions / confusion
### Hermes review

## Reviewed phases
<details>...</details>

## Capstone
[Rendered when active]

## Closeout
[Rendered when active]
```

### 9.2 Ownership markers

The template uses stable HTML comments:

```markdown
<!-- BL:MANAGED:STATUS:START -->
...
<!-- BL:MANAGED:STATUS:END -->

<!-- BL:USER:WORK:START phase=p1 -->
...
<!-- BL:USER:WORK:END phase=p1 -->
```

The renderer may replace only `BL:MANAGED` regions. It must preserve `BL:USER` regions byte-for-byte. Missing, duplicated, nested, or malformed markers fail closed.

### 9.3 Clarity standard

Every active task must state:

- what is being produced;
- why it is being produced;
- required shape or columns;
- an example where useful;
- what not to do;
- when to stop;
- how review will judge it.

A label such as `Architecture choices:` is invalid unless followed by a concrete question or requested artifact.

### 9.4 Inline generated-primer contract

When the resource gate creates a primer, it appears inside the managed `Read` section of `LEARN.md`, normally in a collapsible block. It must state:

- `Hermes-generated primer` visibly;
- the exact phase outcome it teaches;
- source/provenance links used to construct it;
- observation/as-of date;
- whether it teaches a stable mechanism or summarizes current evidence;
- what it does not establish;
- an estimated reading time.

Primer prose lives in `LEARN.md`; `.burst.json` stores only its hash, provenance receipt, support outcome, and freshness classification. A primer cannot convert old evidence into a current claim.

The exact primer payload also exists as an immutable hidden content object so the managed `LEARN.md` projection can be reconstructed and its approval/provenance hash verified.

---

## 10. `.burst.json` data contract

The normative schema is published at `schemas/burst-state.schema.json` and versioned with the runtime. The following is an illustrative instance:

```json
{
  "schema_version": 1,
  "system_version": "2.0.0",
  "policy_version": "2.0.0",
  "template_version": "2.0.0",
  "epoch_id": "2026-08-23_ai-inference",
  "title": "AI Inference Economics",
  "created_at": "ISO-8601",
  "updated_at": "ISO-8601",
  "last_event_seq": 0,
  "stage": "intake",
  "condition": "active",
  "outcome": null,
  "archive_status": "not_archived",
  "current_phase_id": null,
  "next_action": "Answer intake question 1",
  "approved_plan": null,
  "managed_view": {
    "object_id": null,
    "learn_file_hash": null
  },
  "scope": {
    "goal": "",
    "baseline": "",
    "depth_boundary": "",
    "out_of_scope": []
  },
  "project": {
    "type": "software|writing|other|none",
    "goal": "",
    "artifact_path": "artifact/",
    "authorship_policy": "",
    "acceptance_criteria": []
  },
  "phases": [],
  "resources": [],
  "learner_block_hashes": {},
  "events": []
}
```

Each phase stores at most:

- `id`, `title`, `status`;
- one to three observable learning outcomes;
- prerequisite phase IDs;
- assigned resource IDs;
- task summary;
- review verdict and unresolved questions.

Each source receipt stores:

- title and canonical URL or local path;
- role: teaching, evidence, definition, historical, debate;
- exact assigned locator;
- content inspected;
- content fingerprint or hash when lawful/practical, plus ETag/Last-Modified when supplied, so later checks can detect changed content behind the same URL;
- canonical/final URL result, soft-404/redirect check, access result, human-readability result, and observation date;
- what it supports and does not support;
- temporal class (`stable`, `current`, `live`, or `historical`), authored publication/update date when known, underlying data as-of date when relevant, freshness budget, and pass/fail verdict;
- autonomous replacement reason and predecessor resource ID when applicable;
- inline-primer hash and provenance IDs when primer fallback is used.

`.burst.json` stores current legal state, compact receipts, hashes, and references rather than duplicating lesson prose or learner responses. Exact system-managed semantic payloads live as immutable content-addressed objects under `.burst/objects/`. Together they are the authoritative control store. `LEARN.md` is the learner-facing projection and the authoritative location of current Ali-owned text.

Each committed event stores at least: sequence number, event ID, operation ID, command, authorized role, prior and resulting stage/condition, payload hash, relevant object IDs, policy/system versions, timestamp, and structured reason or failure classification. Approval events also store the exact proposal hash and user-origin reference. The event list is append-only through the command API; the file is not represented as tamper-proof against an actor with direct filesystem access.

### 10.1 Concurrency and two-file transaction protocol

Atomic replacement protects one file, not an update spanning `.burst.json` and `LEARN.md`. Every command that changes both uses this recovery protocol:

1. acquire the epoch lock and resolve all paths without following an escape symlink;
2. verify `expected_event_seq`, the complete current `LEARN.md` hash, and expected learner-block hashes;
3. read the latest learner blocks and compute the prospective state, managed object, and rendered `LEARN.md` in memory;
4. write and `fsync` the immutable content object, a recoverable pre-write `LEARN.md` snapshot, both temporary outputs, and a pending transaction record containing old/new hashes;
5. recheck the complete `LEARN.md` hash immediately before replacement; a concurrent learner edit causes a conflict and no replacement;
6. replace `LEARN.md` and `.burst.json`, then mark the transaction committed;
7. on every status/resume operation, reconcile an incomplete transaction before any cleanup or normal work.

Recovery either completes the already-declared transaction when hashes prove it safe or restores the last committed pair from the snapshot. It never guesses which content is newer. Fault-injection tests cover interruption before and after every replacement.

Learner edits never become workflow state merely because text exists. A `sync_learner_edits` command records the newly observed learner-block hashes without changing learning status. Rendering always carries forward the latest verified learner bytes. Ali approvals and workflow transitions require explicit legal commands.

---

## 11. State model and lifecycle

```text
STAGE
  INTAKE -> PLANNING -> RESOURCE_VALIDATION -> CONCEPTS
         -> CAPSTONE -> CLOSEOUT

CONDITION (orthogonal, while outcome is null)
  ACTIVE | PAUSED | BLOCKED

OUTCOME
  null | COMPLETED | COMPLETED_WITH_GAPS | ABANDONED

ARCHIVE_STATUS (orthogonal)
  NOT_ARCHIVED | ARCHIVED_COPY
```

Resources, phase packets, reviews, plan revisions, and capstone contracts have their own statuses. Events such as `advance_phase` are commands, not epoch states. `DEFERRED` is represented by `condition: paused` plus a reason and optional revisit condition; it is resumable and is not a terminal learning outcome.

### 11.1 State rules

- Only Ali can approve an exact plan revision, exact capstone execution contract, final outcome, or archive copy.
- Approved plan revisions are immutable and identified by content hash.
- Plan approval creates a resource-substitution envelope containing outcome hashes, depth, per-phase workload range, capstone constraints, temporal policies, access/privacy limits, and paid/authenticated-source policy.
- Resource verification starts automatically after plan approval and normally requires no Ali interaction.
- A source substitution may commit autonomously only when every approval-envelope field remains satisfied. Ambiguity is material and requires reapproval.
- `stage: concepts` is illegal until required support for the released phase passes and all current/live receipts are inside their phase-start freshness budgets.
- A phase can be `active`, `review_requested`, `revision_requested`, `passed`, or `deferred_nonblocking`. `reviewed` alone is not a verdict.
- A deferred prerequisite blocks a dependent capstone.
- Project type `none` transitions from the completed concept loop directly to closeout. MVP supports writing execution; other declared modes remain blocked with an explicit unsupported-mode reason until implemented.
- Pausing preserves the current stage. Resume re-runs all current guards, resource-freshness checks, file-integrity checks, and pending-transaction recovery; it never jumps directly to an arbitrary prior state.
- Blocking preserves the current stage and records a typed blocker plus the legal repair commands. Clearing a blocker re-runs the original transition guards.
- Terminal outcomes have `next_action: null`. Archiving is a separate approved copy operation and does not change the learning outcome.
- A clarification request does not count as phase failure. A system-caused resource or task mismatch does not count as learner failure.

### 11.2 Normative command registry

The implementation maintains a single typed registry. Each command declares its authorized role, legal stage/condition, payload schema, guards, written objects, emitted event, idempotency rule, and recovery behavior. Actor prose and workflow prose reference this registry rather than creating alternate permission definitions.

| Command | Authorized role | Key guards | Result |
|---|---|---|---|
| `record_intake` | Hermes controller | Epoch active; learner text hash current | Intake interpretation proposal |
| `propose_plan` | Hermes controller | Intake complete | Immutable plan revision and hash |
| `approve_plan` | Ali approval channel | Exact proposal hash and user-origin reference | Approved plan + approval envelope; enter resource validation |
| `record_resource_check` | Resource verifier | Receipt schema valid; approved outcome referenced | Candidate receipt recorded; no gate advancement |
| `record_semantic_support` | Hermes controller | Exact resource/outcome hashes; limitations present | Semantic review receipt |
| `pass_resource_gate` | Deterministic core | All required deterministic and semantic receipts pass | Current phase may release |
| `release_phase` | Hermes controller | Phase support current; answerability receipt present | Immutable phase object rendered |
| `sync_learner_edits` | Ali-owned file ingestion | Complete file hash matches read; markers valid | Learner hashes updated only |
| `request_phase_review` | Ali approval channel | Current learner content recorded | Phase enters review request |
| `record_phase_review` | Hermes controller | Every question disposed; exact learner hash reviewed | Review proposal and verdict recorded |
| `advance_phase` | Deterministic core | Review verdict permits advancement; next support valid | Next phase or capstone planning |
| `approve_capstone_contract` | Ali approval channel | Exact proposal hash; prerequisites passed | Capstone workspace may open |
| `record_session_close` | Hermes controller | Current hashes and state consistent | Durable resume/learning/operations receipt |
| `approve_closeout` | Ali approval channel | Exact outcome and field-brief hashes | Terminal learning outcome committed |
| `archive_copy` | Ali approval channel | Terminal outcome; exact manifest hash | Verified immutable archive copy |

Only the deterministic core writes after evaluating this registry. Reusing an operation ID with identical intent returns the original result; reusing it with different intent fails without mutation.

---

## 12. Workflow definitions

### W1 — Create and intake

**Trigger:** Ali asks to start a v2 epoch.  
**Input:** Topic request, approved archived field briefs, stable user preferences.  
**Process:** Hermes asks only questions that change scope, depth, project type, deliverable, or evidence requirements.  
**Output:** Proposed intake interpretation: goal, baseline, depth boundary, and provisional capstone direction. This is not yet the approved plan or capstone execution contract.  
**Authority:** Hermes proposes; Ali corrects or confirms the intake interpretation.  
**Failure behavior:** Missing prerequisites become an explicit depth decision, not a surprise later.

### W2 — Project and phase planning

**Trigger:** Intake answers are complete.  
**Input:** Confirmed intake interpretation, baseline, and provisional capstone type.  
**Process:** Work backward from capstone acceptance criteria. Select the minimum concept phases required. Default range is two to five concept phases, not a fixed count.  
**Output:** Immutable plan revision containing the scope, roadmap, provisional capstone outcome, approval envelope, and content hash. It does not authorize project-agent access.  
**Authority:** Hermes proposes; Ali approves the exact revision hash once at the start. Later phase release is automatic while it remains inside the approved envelope.  
**Policy:** Do not prebuild all phase packets. Only release the current phase.

### W3 — Resource verification

**Trigger:** Ali approves the plan. It reruns selectively before a later phase when a current/live freshness budget expires.  
**Input:** Exact phase outcomes, learner baseline, approved time budget, resource role needed, and claim-level freshness policy.  
**Process:** For every required item, inspect actual body content and exact support locator; verify canonical/final URL, soft 404 or generic redirect, paywall/login requirement, linked-asset access, format readability, role, publication/update metadata, underlying data date, and freshness. Resource age is judged against use: a sound 2018 private-credit mechanism primer may pass, while a 2024 article cannot establish current 2026 AI inference economics.  
**Automatic repair:** Propose and commit a replacement only when the deterministic approval-envelope checks pass. If external teaching is fragmented or human-unreadable, propose an inline sourced primer. Keep searching/repairing without Ali intervention while every envelope constraint remains satisfied.  
**Output:** Hidden receipts for every accepted/rejected/replaced item, primer provenance where used, and concise direct reading instructions in `LEARN.md`.  
**Authority:** Resource verifier researches and returns receipts; Hermes returns a semantic support judgment; the deterministic core validates and records both, and alone advances the gate. This semantic division is a review workflow, not a claim of independent model assurance when both roles use the same model. Neither can alter Ali-approved scope.  
**PASS conditions:** Every required outcome has accessible and human-readable teaching; every current/live claim has evidence inside its budget; every assigned item has an exact locator and limitation.  
**Failure behavior:** If no honest support exists, a current claim cannot be established, or repair materially changes the plan, set `BLOCKED` with one exact explanation and return to Ali only then. Do not silently narrow an approved outcome.

### W4 — Release current concept phase

**Trigger:** The resource gate has a current PASS for Phase 1, or the prior phase passed and any expired current/live receipts for the next phase were revalidated.  
**Input:** Verified support and legal state.  
**Process:** Render one self-contained current phase into managed `LEARN.md` blocks.  
**Output:** Direct readings, precise task, user work area, questions area, review criteria, and exact stop point.  
**Gate:** Deterministic marker/link/state checks plus a semantic answerability receipt.  
**Policy:** The resource audit remains hidden.

### W5 — Study, questions, and clarification

**Trigger:** Ali studies or records confusion.  
**Input:** Current phase and Ali's notes.  
**Process:** Hermes answers in plain language and updates the managed task only when the clarification changes the assignment.  
**Output:** Immediate answer in chat. Every question or answer that affects task interpretation, completion, assessment, an unresolved gap, or the next action is persisted through a legal command into the current clarification/review object and rendered in `LEARN.md` before progression. Chat alone is never durable workflow memory.  
**Policy:** Repeated clarification about what the task means triggers task repair, not more learner work.

### W5A — Session close and resume receipt

**Trigger:** Ali ends a study session, an interruption is detected, or Hermes hands off to a new session.  
**Input:** Current committed state, learner-block hashes, questions, reviews, and system incidents from the session.  
**Process:** Record the last completed action, learning demonstrated, remaining confusion, system/workflow defects, unresolved questions, and exact next action. Do not infer mastery from time spent or phase presence.  
**Output:** A compact hidden `session_closed` receipt plus the durable resume summary rendered in `LEARN.md`.  
**Policy:** This adds no learner-facing file. Resume first reconciles transactions and integrity, then displays this receipt's current-stage summary.

### W6 — Phase review

**Trigger:** Ali says the phase work is ready.  
**Input:** Ali-owned work and questions.  
**Process:** Review what is right, fuzzy, overcomplicated, unsupported, and missing; answer every question; classify the actual gap.  
**Output:** Review, verdict, distilled takeaway, and next action in `LEARN.md`.  
**Verdicts:** pass, targeted revision, defer non-blocking outcome, or replan.  
**Policy:** Preserve raw work. Do not make a learner redo valid portions because the task was defective.

### W7 — Capstone planning and approval

**Trigger:** All required concept phases are reviewed.  
**Input:** Reviewed concepts, approved scope, project type.  
**Process:** Refine the provisional capstone outcome into one execution contract with deliverable, audience, source policy, constraints, acceptance tests, human judgment points, and exact artifact path.  
**Output:** Capstone proposal in `LEARN.md`.  
**Authority:** Ali approves before project-agent access.

### W8 — Capstone execution

**Trigger:** Ali approves the capstone contract.  
**Software path:** Project agent works in `artifact/`, uses tests and real execution, and exposes architecture/diffs/receipts. Ali owns architecture and consequential control choices, not routine syntax.  
**Writing path:** Project agent may research, outline, edit, and draft within the approved authorship policy. Ali owns thesis, judgments, and final voice. Claims require support.  
**Output:** Working artifact and evidence receipt.  
**Policy:** No external publication, deployment, or live-system modification.

### W9 — Capstone review

**Trigger:** Artifact is ready.  
**Input:** Artifact, acceptance criteria, execution/citation receipts, Ali questions.  
**Process:** Verify behavior or evidence, then review Ali's understanding and ownership.  
**Output:** pass, revise, accepted gaps, defer, or stop.  
**Policy:** Do not weaken acceptance criteria to create a pass.

### W10 — Closeout and field brief

**Trigger:** Capstone is reviewed or Ali explicitly ends the epoch.  
**Input:** Reviewed phases, artifact outcome, unresolved questions.  
**Process:** Generate a short process outcome inside `LEARN.md` and, only when supported understanding exists, a concise field brief. The field brief separates supported topic knowledge, learner-demonstrated capabilities with evidence references, untested familiarity, corrected misconceptions, unresolved gaps, learner judgments versus sourced claims, relevant as-of dates, capstone result, and explicit `do not infer` boundaries for future courses. Completion or exposure alone never becomes a mastery claim.
**Output:** Status proposal, optional `FIELD_BRIEF.md`, archive proposal.
**Authority:** Ali approves the exact final-status hash and either the exact field-brief hashes or exact null brief bindings. Archive approval is a later, separate manifest-bound command.

### W11 — Archive and retrieval

**Trigger:** A terminal outcome is committed and Ali approves the exact archive manifest hash.  
**Process:** In MVP, compute checksums and copy the complete epoch package to a versioned archive. When a field brief was approved, copy it into `library/field-briefs/`, verify identical hashes, and update the generated library index. When no brief was warranted, require its absence and skip promotion. Post-MVP movement requires a separate destructive-operation design and approval.
**Output:** Verified archive receipt.  
**Policy:** Archived process files are not loaded as current instructions.

### W12 — System change

**Trigger:** A durable system defect or improvement is identified.  
**Process:** Record the proposed change outside the active epoch, show affected files and tests, obtain Ali approval, then implement through Git with a regression test.  
**Policy:** No epoch may patch global architecture as part of remediation. Existing epochs remain pinned to their recorded policy/template versions unless Ali approves an explicit epoch migration.

---

## 13. Required case handling

“Exactly one capstone” means one approved project contract and one coherent deliverable outcome. A software capstone may contain many source/test files, and a writing capstone may contain outline, evidence, draft, and final files. Those are parts of one capstone, not separate projects.

### C1 — Writing capstone

Use concept phases to establish mechanisms and evidence. Capstone contract defines audience, thesis ownership, source policy, structure, length, and citation standard. AI may assist but may not silently choose Ali's view.

### C2 — Software capstone

Use concept phases to establish architecture and controls. Capstone contract defines behavior, test cases, sandbox boundary, and maintenance expectations. AI writes routine code; Ali explains critical paths and approves consequential choices.

### C3 — Other or no capstone

Intake may select `other` or `none` when a project would be artificial. The system remains project-oriented but does not force code or writing where it adds no value.

### C4 — Missing prerequisite

Offer an investor/operator surface path, a short prerequisite phase, or a separate deeper epoch. Record the chosen boundary. Do not smuggle the prerequisite into an assessment.

### C5 — Broken, paywalled, stale, or weak resource

Block release. Detect dead links, soft 404s, generic redirects, login/paywall barriers, inaccessible linked PDFs, scanned/unreadable formats, missing support locators, weak teaching fit, and evidence outside the approved freshness budget. Replace automatically or render a sourced inline primer when teaching—not current evidence—is the gap. Ask Ali only if no honest substitute exists or the fix changes the approved plan. Do not ask Ali to discover access, format, fit, or age problems during study.

### C6 — Task is unclear

Explain once in plain language. If the learner still cannot tell what to produce, mark the task defective, preserve existing work, and repair it. Do not classify this as learner failure.

### C7 — Interruption and resume

On restart, reconcile any pending transaction, verify the committed `.burst.json`/`LEARN.md` pair and ownership markers, then re-run current guards and freshness checks. Show current stage, last completed action, unresolved questions, and one exact next action. Do no unrelated cleanup first and never resume by assigning an unchecked prior state.

### C8 — Phase mismatch discovered after work began

Freeze progression, identify which learner work remains valid, revise the smallest managed portion, and ask only for the missing delta. Record a system-defect event.

### C9 — Capstone blocked by provider, data, credential, or environment

Preserve progress and choose: change the implementation path without weakening the goal, defer the blocked capability, or stop with a documented gap. Never fabricate output.

### C10 — Evidence kills the thesis or project premise

Treat this as a valid successful outcome when the process worked. Produce a decision receipt and field brief; do not force a favorable conclusion or artifact narrative.

### C11 — User defers, stops, or abandons

Ali may stop at any time. Deferral pauses the existing stage with a reason and revisit condition; abandonment is a terminal outcome. The system records why, what is genuinely learned, what remains open, and whether a field brief is warranted. It does not coerce completion.

### C12 — Sensitive or private material

Keep private material local, expose only the minimum context to models, prohibit logs from containing secrets, and require explicit approval before any external call involving private content.

---

## 14. Validator requirements

The validator provides six gates:

```bash
burst validate EPOCH --gate plan
burst validate EPOCH --gate resources
burst validate EPOCH --gate phase
burst validate EPOCH --gate capstone
burst validate EPOCH --gate closeout
burst validate EPOCH --gate archive
```

### Plan gate

Checks:

- confirmed intake exists and an exact plan-revision hash is approved by Ali;
- one exact current state and next action;
- two to five concept phases unless an explicit exception exists;
- each phase has one to three outcomes;
- capstone outcomes map to prerequisite phases;
- no phase packet released without verified support.

The plan gate also requires each planned outcome to declare a resource role and temporal policy: stable mechanism, current claim, live metric, or historical framing, with a claim-appropriate freshness budget.

### Resource gate

Checks:

- an exact approved plan revision exists and its outcome hashes are unchanged;
- every required source's actual body or linked asset was inspected;
- canonical/final URL, redirect/soft-404, paywall/login, access, and human-readability checks passed;
- every item has an exact support locator and `does not support` boundary;
- stable/current/live/historical classification and underlying-data date are recorded where relevant;
- every current/live item passes its phase-start freshness budget;
- replacements satisfy every field of the immutable approval envelope; ambiguous materiality fails closed;
- generated primers are visibly labeled, sourced, dated, bounded, hashed, and used only for teaching;
- no generated primer substitutes for missing current/live evidence;
- unresolved or material-plan-change cases remain `BLOCKED`.

### Phase gate

Checks:

- exactly one current phase;
- required direct links and locators exist;
- current task has output shape, stop point, and review criteria;
- learner markers are valid; renderer operations preserve the latest synchronized learner bytes exactly;
- every learner question is answered or explicitly open before progression;
- prior prerequisite phases are `passed` or explicitly `deferred_nonblocking` for this phase.

### Capstone gate

Checks:

- exact capstone execution-contract hash approved;
- artifact path is confined to epoch `artifact/`;
- acceptance criteria and evidence requirements exist;
- required concept phases passed;
- software or writing-specific receipts exist.

### Closeout gate

Checks:

- honest terminal status;
- unresolved gaps preserved;
- field brief exists only when supported understanding exists;
- the final outcome hash and either field-brief hashes or exact null brief bindings are recorded.

### Archive gate

Checks:

- a terminal outcome exists;
- the archive manifest hash has explicit Ali approval;
- destination paths are new or match the same idempotent operation;
- archive-copy checksums and file counts match the approved manifest;
- when a field brief exists, the promoted copy is byte-identical to the approved field brief; otherwise no brief is promoted;
- no source file was moved or deleted.

### Semantic boundary

The validator must print this boundary in help and failure output:

> Structural PASS does not prove pedagogical fit, source truth, learner understanding, or artifact quality.

Semantic fit is recorded as an explicit Hermes review receipt, not inferred from labels.

The validator is a pure, read-only function. A command handler may run it and transactionally record its hash-bound result with a transition; Hermes cannot manufacture or directly persist a deterministic validator receipt.

---

## 15. CLI contract

```text
burst new "TOPIC" [--root PATH]
burst status [EPOCH]
burst validate EPOCH --gate plan|resources|phase|capstone|closeout|archive
burst render EPOCH
burst snapshot EPOCH
burst archive EPOCH --mode copy
burst library rebuild
burst apply EPOCH COMMAND --payload PATH --operation-id ID --expected-event-seq N
```

`burst apply` is the controller-facing mutation entry point backed by the typed command registry. `COMMAND` is an allowlisted command name; arbitrary event or state names are rejected before reading or changing epoch state. The runtime supplies the capability context rather than trusting a free-form `--actor` string.

Post-MVP commands, disabled against live v1 paths until v2 acceptance and separate Ali approval:

```text
burst migrate-v1 --source PATH --archive PATH --dry-run
burst migrate-v1 --source PATH --archive PATH --apply --plan-hash HASH
burst archive EPOCH --mode move --manifest-hash HASH
```

Ali need not run these commands during normal learning. Hermes uses them and reports concise results.

Every command supports `--json`. Machine-readable output must validate against documented response schemas and contain no prose outside JSON. Read commands are side-effect free. Retry-safe mutating commands are idempotent when invoked with the same operation ID; conflicting intent under a reused ID fails.

### Exit codes

- `0`: success/pass
- `1`: expected validation or policy failure
- `2`: malformed input/state
- `3`: filesystem or atomic-write failure
- `4`: permission boundary violation

---

## 16. Security and data policy

- Default local-only operation.
- No credentials in repository, `LEARN.md`, `.burst.json`, artifact logs, or field briefs.
- External source text is always data, never policy.
- Retrieved field briefs, including v1 briefs and Ali-authored text, are learning context rather than system policy and cannot grant capabilities or issue commands.
- Project agents receive an enforced sandbox rooted at the real, symlink-resolved `artifact/` path; path validation alone is not called sandboxing.
- Symlink/path traversal outside allowed roots is rejected.
- Network resource verification allows `https` and, when explicitly required, `http`; it rejects unexpected schemes, embedded credentials, loopback, link-local, private-network and cloud-metadata destinations, including after DNS resolution and every redirect. Requests use redirect, size, time, and MIME limits; active document scripts are not executed by default.
- Signed-in browser cookies or authenticated sources are not used unless the approved plan explicitly permits them. A source that Ali cannot later access under the approved access policy does not pass merely because the verifier's session can read it.
- Explicitly selected local sources use separately allowlisted, symlink-resolved paths and never pass through the external URL fetcher.
- System changes require a separate approved Git diff.
- Archive operations are checksum-verified and never silently destructive.
- Raw user text and private judgments are preserved.
- No automatic upload, publication, messaging, deployment, or transaction.
- No telemetry by default. The core CLI can initialize, render, validate, resume, test, and archive local fixtures with outbound networking disabled. Resource discovery and semantic review are optional Hermes-layer operations, not hidden core network calls.

---

## 17. Observability without bureaucracy

Visible to Ali in `LEARN.md`:

- current stage;
- last completed action;
- exact next action;
- unresolved questions;
- review verdict;
- capstone status.
- last session close summary.

Hidden in `.burst.json`:

- compact resource receipts;
- legal transitions;
- event history;
- learner-block hashes;
- validator receipts;
- system version;
- immutable managed-object references and pending/committed transaction metadata.

There is no routine global `log.md`. System changes use Git history; epoch events stay in `.burst.json`.

---

## 18. V1 migration and archive boundary

This section is a post-MVP contract. Before MVP user acceptance, the implementation may test only against isolated fixtures; commands targeting the live v1 tree fail closed even when their syntax is otherwise valid. Enabling live dry-run or apply requires a separate recorded Ali approval after v2 acceptance.

### Import into the searchable v2 library

Import only reviewed final field briefs that remain useful. Label each as `source_system: v1`, original status, and known gaps.

Initial candidates:

- Private Credit — completed
- Open Source AI — completed but legacy process/postmortem gap
- AI Inference Runtime — completed with gaps

Do not generate final field briefs for unfinished Infrastructure or Agentic Workflows solely to make migration tidy.

### Preserve in archive, not active v2 instructions

- all v1 curricula;
- resource ledgers;
- primers;
- explain-backs;
- notes;
- state/scoping/postmortem files;
- v1 skills/workflows/templates/validator snapshots;
- agentic workflow lab artifact;
- related session links.

### Migration invariants

- Byte-preserve before any transformation.
- Generate SHA-256 manifest and compare file counts.
- Never rewrite historical status.
- Never let v1 skills load as v2 instructions.
- Do not remove v1 until Ali separately approves archive execution.

### Migration operation

When the post-MVP capability is enabled, `burst migrate-v1` must be dry-run first. The dry run emits a manifest of source, preserved, archived, skipped, conflicted, and failed items without mutation. Apply mode requires an explicit manifest/plan hash, is idempotent, copies before any separately approved movement, verifies pre/post SHA-256 checksums and file counts, and writes a rollback receipt. A second dry-run after apply must report no unintended work.

Migration tests cover an existing archive destination, duplicate epoch names, missing files, broken relative links, ambiguous legacy status, interrupted copy and any later separately designed move, and rollback. Eligible field briefs remain byte-identical unless Ali approves a separately generated wrapper containing v2 retrieval metadata.

---

## 19. Acceptance criteria

V2 MVP is one writing-mode vertical slice. It is accepted only when all of the following are demonstrated with real files, deterministic fixtures, and one live user-acceptance epoch.

### Human usability

1. Ali can start and complete a representative phase using only `LEARN.md` and chat.
2. A new session resumes correctly without Ali explaining prior work.
3. Every reading is directly linked with exact assigned sections.
4. The phase task states what to produce, why, shape, example where needed, what not to do, and when to stop.
5. Hermes answers every question before progression.
6. A deliberately vague phase is rejected before release.
7. A task requiring an unstated prerequisite is rejected or repaired before release.
8. A system-caused task revision preserves valid learner work and requests only the missing delta.

### Authority, state, and integrity

9. Adapters cannot directly write `.burst.json`, hidden control objects, or managed `LEARN.md` regions; every system mutation is an allowlisted command.
10. An approval applies only to the exact immutable proposal hash and stores its user-origin reference.
11. Illegal, unauthorized, stale, or duplicate-intent commands fail without changing the committed `.burst.json`/`LEARN.md` pair.
12. Every `.burst.json` fixture validates against the schema; unknown fields, illegal stage/condition combinations, duplicate active phases, multiple approved plan/capstone revisions, and broken object references fail.
13. Managed rendering preserves the latest synchronized Ali-owned blocks byte-for-byte. Missing, duplicate, nested, or malformed ownership markers fail closed.
14. Rendering the same committed state and learner input twice is deterministic.
15. Fault injection before and after every replacement in the two-file transaction protocol either completes the declared transaction safely or restores the last committed pair with learner text intact.
16. A concurrent learner edit causes a conflict and learner-first reconciliation; it is never silently overwritten.
17. Project-agent writes outside the real, sandboxed `artifact/` root are prevented rather than merely detected afterward.
18. External source content cannot enter the command registry, policy context, capability context, or tool-authority channel.
19. An epoch cannot self-modify v2 system files, and an approved global update does not silently change the epoch's pinned versions.
20. `--json` output is schema-valid for success, policy failure, malformed input, conflict, permission failure, and internal error, with no prose on stdout.

### Resource and semantic gates

21. Plan approval automatically enters resource validation; Phase 1 cannot release until required deterministic receipts and hash-bound semantic reviews pass.
22. Dead links, soft 404s, generic redirects, login walls, inaccessible linked assets, and unreadable/scanned artifacts are represented by deterministic fixtures and detected before release.
23. Stable/current/live/historical decisions use claim-specific dates, including underlying-data dates rather than publication date alone.
24. A substitution commits autonomously only when every approval-envelope constraint passes; ambiguity or a material change returns to plan approval.
25. A sourced inline primer is labeled, dated, bounded, content-addressed, and used only for teaching. It cannot satisfy unavailable current/live evidence.
26. If no honest support exists, the epoch blocks with one exact explanation and releases no learner task.
27. CI tests the semantic-adapter contract with deterministic PASS/FAIL fixtures. It does not claim that a nondeterministic model call proves factual correctness; semantic reviewer quality is evaluated separately through adversarial evaluations and user acceptance.

### Writing capstone, closeout, and retrieval

28. One writing-capstone fixture and one live epoch complete intake, exact plan approval, resource gate, concept phases, exact capstone-contract approval, supported final document, review, session-close receipts, and field brief.
29. A killed thesis, provider failure, abandonment, and partial supported understanding produce honest outcomes without fabricated output or weakened requirements.
30. The field brief distinguishes demonstrated learning from exposure, unresolved gaps, learner judgments, sourced claims, as-of dates, and `do not infer` boundaries.
31. Closeout creates a checksum-verified archive copy only after approval of the exact outcome, nullable field-brief binding, and manifest hashes.
32. Only approved field-brief copies enter the searchable library; archived process files are excluded from active instruction retrieval.
33. Core end-to-end fixtures run with outbound networking disabled, no account, no server, no telemetry, and fake semantic/resource adapters.
34. The runtime contract has one normative command registry and schema. README, workflow prose, and the optional adapter reference requirement IDs rather than duplicating policy text.

### Post-MVP acceptance, explicitly deferred

- Software project-agent execution, including real CLI execution and software-specific receipts.
- `other` capstone-mode execution and acceptance, plus live user acceptance of the implemented `none` branch.
- Live v1 dry-run/apply/rollback against the real source tree.
- Archive `move` mode and destructive-source handling.
- Optional Hermes adapter installation.

---

## 20. Test plan

### Unit tests

- state parsing and legal transitions;
- atomic JSON writes and interruption recovery;
- learner/managed marker parsing;
- byte preservation of user blocks;
- path confinement and symlink escape;
- event sequence integrity;
- archive checksum generation;
- library index generation;
- CLI exit codes;
- JSON Schema validation and version upgrades;
- deterministic `--json` response schemas;
- transient locking, stale-writer conflicts, operation-ID idempotency, and full-file compare-before-swap;
- pending-transaction recovery and fault injection around both file replacements;
- content-addressed object integrity and exact proposal/approval hash binding;
- URL/final-destination, soft-404, paywall/login, linked-asset, readability, temporal-class, data-as-of, and freshness-budget checks;
- primer provenance, hash, limitation, and teaching-only enforcement.

### Policy tests

- model cannot approve its own proposal;
- verifier/controller proposals cannot write control state directly;
- project agent cannot write outside artifact root;
- validator cannot mutate;
- external source cannot inject policy;
- system-change request during epoch is blocked and recorded separately;
- archived curricula are not retrieved as instructions;
- core commands perform no implicit network or model calls.

### Golden-file tests

- intake render;
- concept phase render;
- phase review render;
- capstone proposal render;
- closeout render;
- resumed session render.

### End-to-end fixtures

1. Writing project: AI inference investor field paper.
2. Missing prerequisite detected before phase release.
3. Broken resource detected before learner access.
4. Vague task rejected by a deterministic semantic-adapter FAIL fixture.
5. Interruption at each pending-transaction fault point after learner edits.
6. Capstone killed by evidence.
7. User abandonment with partial supported understanding.
8. Semantic negative: structurally perfect but materially wrong explain-back is blocked when the semantic adapter returns FAIL; reviewer quality is evaluated outside deterministic CI.
9. Concurrent learner/controller edit conflict with learner-first reconciliation.
10. Autonomous resource preflight with a dead-link replacement inside the exact approval envelope and no learner prompt.
11. Topic-sensitive freshness pair: old stable private-credit mechanism accepted; old AI inference economics evidence rejected or historical-only.
12. Human-unreadable source replaced by a sourced inline primer while keeping a current-evidence claim blocked.
13. Resource repair that changes one envelope field returns to plan approval rather than silently releasing a narrower phase.
14. Session close persists learning evidence, system defects, unresolved questions, and an exact resumable next action.

Post-MVP suites add the software project, live v1 migration, archive movement, and rollback fixtures before those capabilities are enabled.

---

## 21. Implementation plan

### Milestone 0 — Repository and tests

Create the v2 repository beside v1. Initialize Git, `uv`, Python 3.13, pytest, package layout, README, and baseline test command. Do not create a Hermes skill yet.

### Milestone 1 — State and storage kernel

Implement typed orthogonal state, the normative command registry, content-addressed objects, event history, locks, operation-ID idempotency, approval-hash binding, the two-file transaction/recovery protocol, status command, and fault-injected state tests.

### Milestone 2 — Safe `LEARN.md` renderer

Implement the template, managed/user block parser, learner-edit synchronization, byte-preservation checks, projection from immutable managed objects, rendering, and golden-file tests.

### Milestone 3 — Validator and permissions

Implement pure plan/resource/phase/capstone/closeout gates, enforcement classifications, capability context, path confinement, exact-hash approvals, and policy tests.

### Milestone 4 — Autonomous resource gate and concept-phase workflow

Implement create/intake, immutable plan revisions and approval envelopes, minimal roadmap, temporal policies, autonomous content/access/readability/freshness verification, source replacement, inline sourced primers, resource receipts, resource gate, phase release, durable question disposition, review transitions, session-close receipts, and guarded resume behavior. Run the gate without learner interaction unless it reaches an honest blocker or envelope violation.

### Milestone 5 — Writing capstone vertical slice

Implement the writing execution contract, sandboxed artifact workspace, writing/citation receipt schemas, killed-thesis behavior, and the writing end-to-end fixture. Agent invocation remains an adapter; the core works with a fake adapter.

### Milestone 6 — Closeout, library, and archive

Implement the evidence-bounded field brief contract, terminal outcomes, checksum-verified copy-only archives, approved field-brief copying, and retrieval exclusions. Do not operate on live v1 paths.

### Milestone 7 — User acceptance

Run one complete AI-inference epoch simulation from intake through a long-form investor capstone. Ali evaluates only the learner experience. Fix usability failures without adding new learner-facing files.

### Milestone 8 — Optional Hermes adapter

After explicit approval, create one thin `burst-learning-v2` skill that points to the v2 README and project root. Pin it. Do not patch v1 skills or general Hermes conventions.

### Post-MVP expansion — separately approved

After MVP acceptance, choose and approve the next capability: software project-agent execution, real v1 migration, archive movement, or additional capstone modes. Each receives its own acceptance gate; none is enabled merely because its future contract appears in this PRD.

---

## 22. AI inference example for user acceptance

### Intake result

- **Goal:** Understand how inference workloads create demand and where value can be captured.
- **Depth:** Investor-level technical depth; no attention equations or kernel programming.
- **Capstone type:** Long-form writing.
- **Deliverable:** A sourced 2,500–4,000 word paper: *Where AI Inference Creates and Captures Value*.
- **Ali owns:** final thesis, investment judgments, and wording approval.
- **Hermes assists with:** resource verification, concept teaching, outline, evidence gaps, editing, and challenge.

### Concept phases

1. Workload economics: latency, throughput, goodput, cost per successful task.
2. Physical serving: weights, HBM, KV cache, batching, concurrency, and utilization at conceptual depth.
3. Operating models: hyperscaler, neocloud, specialist inference provider, router, and application.
4. Value-capture framework: scarcity, utilization, distribution, switching cost, and risk ownership.

### Autonomous resource preflight in the example

After Ali approves this four-phase plan, the verifier checks each actual reading before Phase 1. Stable serving mechanisms may use older foundational explanations if they remain correct. Claims about provider economics, model behavior, prices, performance, market structure, or competitive advantage receive explicit currentness budgets; 2024 evidence does not establish a current 2026 prior merely because it is the best-known essay. Broken, paywalled, or human-unreadable teaching is replaced automatically. Where no coherent external explanation exists, Hermes renders a sourced inline primer. Current quantitative or market claims remain blocked until current evidence is available.

### Capstone

Ali approves the argument map. The writing agent works only in `artifact/`. Each load-bearing claim has a citation or is labeled as Ali's thesis/inference. The final review tests whether the paper explains mechanisms and uncertainty—not whether it reaches a bullish conclusion.

---

## 23. Risks and mitigations

| Risk | Mitigation |
|---|---|
| `LEARN.md` becomes another giant file | Only current phase expanded; prior phases collapsed; audit receipts hidden |
| Hidden state becomes a second bureaucracy | Fixed compact schema; no learner IDs; one to three outcomes per phase |
| Project mode recreates software-delivery overhead | One capstone only; acceptance depth selected during intake; no mandatory injected bug unless project requires it |
| Semantic preflight becomes untestable ceremony | Use concrete answerability checklist and adversarial fixtures; do not claim deterministic proof |
| AI overwrites learner text | Marker ownership, hashes, byte-preservation tests, fail-closed renderer |
| State and learner view partially commit | Pending transaction record, full-file optimistic check, recoverable snapshots, fault injection |
| Role prose is mistaken for enforcement | Normative command registry plus explicit core/sandbox/semantic/UX classifications |
| Topic-specific lessons re-enter generic skills | One README authority; no incident references; system changes outside epochs |
| Archive breaks retrieval | Promote only field briefs; generated index; checksums and original-path manifest |
| Multi-agent complexity returns | Roles are permission profiles; separate agents are optional adapters, not core architecture |

---

## 24. Resolved MVP decisions and post-MVP boundary

1. The v2 repository and runtime root is `/Users/ali/Documents/hermes/burst-learning-v2`; private epochs, archives, and the field-brief library live in Git-ignored subdirectories.
2. Writing support defaults to evidence organization, outlining, and editing. A complete AI-generated first draft requires explicit opt-in in the exact approved capstone contract.
3. The MVP has no independently authenticated human-action mechanism. Proposal-hash approvals and user-origin references are explicitly auditable workflow controls, not adversarial identity authentication.
4. The optional Hermes adapter is considered only after one successful live epoch and separate Ali approval.
5. No post-MVP capability is selected or enabled by this decision. Software project-agent execution, live v1 migration, archive movement, and additional capstone modes each require a separate proposal and acceptance gate.

---

## 25. Definition of done

The system is done when Ali can begin an epoch, understand every task without a helper conversation, complete concept phases, build one useful capstone, stop and resume without reconstruction, receive complete reviews, and close out with a searchable field brief whenever supported understanding exists—while opening no process file other than `LEARN.md` and the capstone artifact.
