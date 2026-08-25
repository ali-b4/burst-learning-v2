# Burst Learning v2 acceptance status

**Status:** implementation candidate; automated writing fixture present; live Ali UAT not yet run.

This audit maps the numbered criteria in archived product-design Section 19 to repository evidence. “Covered” means deterministic evidence exists; it does not mean the product has passed live acceptance. The state schema and typed command registry are authoritative at runtime; the archived design records acceptance intent.

## Coverage summary

| Design criteria | Automated status | Primary evidence | Remaining acceptance work |
|---|---|---|---|
| AC-01–AC-08: learner usability | Partial | `test_learn_file.py`, `test_validation.py`, `test_engine.py` | Run the live epoch; directly observe one-surface use, session resume, question handling, prerequisite repair, and minimal-delta revision behavior. |
| AC-09–AC-20: authority, state, integrity | Covered for the local core; host boundary remains | `test_capabilities.py`, `test_commands.py`, `test_models.py`, `test_store.py`, `test_transactions.py`, CLI tests | Exercise the chosen host's real project-agent sandbox. The core does not claim filesystem tamper resistance or independently authenticated identity. |
| AC-21–AC-27: resource and semantic gates | Covered by deterministic fixtures; adapter quality unproven | `test_validation.py`, `test_engine.py`, `resource_policy.py` | Run real resource discovery/repair and adversarial semantic-review evaluation. The core records and gates receipts but does not browse or call a reviewer itself. |
| AC-28–AC-34: writing, closeout, retrieval | Covered by offline writing, direct-none, and no-support-abandonment fixtures, except live portion | `test_engine.py`, writing receipt coverage in the engine fixture, `test_archive.py`, `test_validation.py` | Complete the live writing epoch and observe killed-thesis/provider-failure/abandonment UX. Verify archive approval and library retrieval with real UAT bytes. |

## Evidence by requirement group

### Human usability: AC-01–AC-08

- Strict `LEARN.md` marker parsing, deterministic rendering, dynamic phase blocks, and byte preservation have automated coverage.
- The phase gate rejects vague tasks, structural ambiguity, semantic FAIL, unanswered questions, and unstated prerequisites.
- The complete writing fixture exercises two released/reviewed phases and resume.
- Remaining gap: these criteria are experience claims. Only Ali can establish that the task was understandable without opening process files or reconstructing context. The current fixture does not by itself prove that every system-caused revision asks only for the minimal missing delta.

### Authority, state, and integrity: AC-09–AC-20

- The typed command registry and capability contexts reject unknown, unauthorized, internal-only, and illegal-stage mutations.
- Exact approval hashes, origin references, event sequence, operation-ID replay/conflict, immutable-object references, and append-only event consistency are validated.
- Schema tests reject unknown fields, illegal orthogonal state, bad active phases, duplicate approvals, and broken object references.
- Renderer and transaction tests cover malformed markers, repeat determinism, concurrent learner edits, interrupted replacements, and safe reconciliation.
- Path/symlink tests cover state, control objects, learner files, artifact paths, archive roots, destinations, and library entries.
- CLI tests cover schema-valid JSON for success, policy/validation failure, malformed input, permission failure, and unexpected internal error without mixing prose into stdout.
- Remaining host boundary: `ArtifactWorkspace` confines its file operations but does not launch or sandbox an arbitrary process. Any real project-agent invocation needs an OS/tool sandbox supplied by the host. Approval origin is auditable metadata, not cryptographic proof of human identity.

### Resource and semantic gates: AC-21–AC-27

- Plan approval enters resource validation; release requires deterministic and semantic PASS evidence bound to approved outcomes.
- Fixtures cover stale current evidence, paywall/login, generic redirect, linked-asset policy, missing inspection fields, semantic FAIL, primer limitations, substitution envelope mismatch/ambiguity, and phase answerability.
- Current/live evidence uses underlying `data_as_of`; primers cannot replace missing current/live evidence.
- Remaining adapter boundary: semantic reviewer quality is intentionally outside deterministic CI. A controller must perform actual discovery, inspection, and within-envelope replacement; the core neither fetches URLs nor chooses sources.

### Writing, closeout, and retrieval: AC-28–AC-34

- The end-to-end fixture performs confirmed intake, exact plan approval, resource checks, semantic support, two concept phases, exact writing-contract approval, a confined artifact, citation/authorship receipt, closeout proposal, exact outcome/brief approval, archive copy, library promotion, and resume.
- Separate fixtures cover direct closeout for project type `none` and early abandonment with exact null brief bindings, no `FIELD_BRIEF.md`, no library promotion, and a valid copy archive.
- Field-brief validation separates demonstrated evidence, exposure, misconceptions, gaps, judgments, sourced claims/as-of dates, capstone result, and `do not infer` boundaries.
- Archive tests cover exact manifests, approval mismatch, source mutation, collision/idempotency behavior, interrupted publication recovery, tampering, checksums, copy-only behavior, byte-identical promotion, and process-file exclusion from retrieval.
- Remaining live boundary: AC-28 explicitly requires a live epoch in addition to a fixture. Honest negative paths need learner-facing evaluation even where pure validators already reject fabricated or unsupported success.

## Explicitly deferred, not gaps in the writing MVP

- software project-agent execution and software-specific receipts;
- execution and acceptance of `other` mode, plus live user acceptance of the implemented direct-closeout `none` branch;
- any live v1 dry-run, import, mutation, archival, or rollback;
- archive move/delete or other destructive source handling;
- optional Hermes adapter installation.

None of these capabilities should be enabled merely because the archived design documents a future contract.

## Acceptance decision

Do not mark the MVP accepted until the operator guide's live-UAT protocol completes and Ali explicitly accepts the learner experience. Until then, v1 remains untouched and the optional adapter remains uninstalled.
