<!-- BL:MANAGED:TITLE:START -->
# Causal inference for product decisions
<!-- BL:MANAGED:TITLE:END -->

<!-- BL:MANAGED:STATUS:START -->
## Status

- Current stage: Phase review
- Exact next action: Read the review and answer the open collider question.
- Stop/return point: Return after recording one corrected explanation.
<!-- BL:MANAGED:STATUS:END -->

<!-- BL:MANAGED:SCOPE:START -->
## Confirmed scope and capstone

- Goal: Judge when product metrics support a causal decision.
- Baseline: Comfortable with descriptive analytics; new to causal graphs.
- Depth boundary: Practical identification, not estimator derivations.
- Project type: Writing
- Deliverable: A decision memo for one product experiment.
- Acceptance criteria: Names assumptions, evidence, limitations, and action.
- Out of scope: Implementing a statistics package.
<!-- BL:MANAGED:SCOPE:END -->

<!-- BL:MANAGED:ROADMAP:START -->
## Roadmap

- Phase 1: Draw and interrogate a causal graph.
- Phase 2: Assess experiment and observational evidence.
- Capstone: Write a causal decision memo.
<!-- BL:MANAGED:ROADMAP:END -->

<!-- BL:MANAGED:CURRENT_PHASE:START -->
## Current phase

### Why this matters

The graph makes hidden identification assumptions visible before analysis.

### What you should understand

- Distinguish confounders, mediators, and colliders in a decision graph.

### Read

- No additional reading is required for this correction.

### Do

- Produce: One corrected explanation of the support-ticket collider.
- Why: Close the only material gap in this phase.
- Shape: Name both incoming paths and the bias opened by conditioning.
- Example: `A → C ← B; conditioning on C associates A and B.`
- Do not: Rewrite the already-correct confounder analysis.
- Stop when: The collider consequence is explicit.
- Review standard: The explanation identifies the newly opened path.

### Your work
<!-- BL:MANAGED:CURRENT_PHASE:END -->

<!-- BL:USER:WORK:START phase=causal-graphs -->
My graph audit:

- Demand is a confounder; adjust.
- Signup is a mediator; do not adjust for the total effect.
- Tickets looked like a confounder to me.
<!-- BL:USER:WORK:END phase=causal-graphs -->

<!-- BL:MANAGED:QUESTIONS_HEADING:START -->
### Questions / confusion
<!-- BL:MANAGED:QUESTIONS_HEADING:END -->

<!-- BL:USER:QUESTIONS:START phase=causal-graphs -->
Why is conditioning on tickets harmful?
<!-- BL:USER:QUESTIONS:END phase=causal-graphs -->

<!-- BL:MANAGED:HERMES_REVIEW:START -->
### Hermes review

- Verdict: Revise
- Demonstrated: Correctly identified the demand confounder and signup mediator.
- Correction: Support tickets are a collider, not a confounder.
- Open question: What association is introduced when tickets are conditioned on?
<!-- BL:MANAGED:HERMES_REVIEW:END -->

<!-- BL:MANAGED:REVIEWED_PHASES:START -->
## Reviewed phases

<details>
<summary>No reviewed phases yet</summary>

Reviews will appear here after they are committed.

</details>
<!-- BL:MANAGED:REVIEWED_PHASES:END -->

<!-- BL:MANAGED:CAPSTONE:START -->
## Capstone

Not active yet.
<!-- BL:MANAGED:CAPSTONE:END -->

<!-- BL:MANAGED:CLOSEOUT:START -->
## Closeout

Not active yet.
<!-- BL:MANAGED:CLOSEOUT:END -->
