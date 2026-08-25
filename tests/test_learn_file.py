from __future__ import annotations

from collections import OrderedDict
from pathlib import Path

import pytest

from burst_learning.learn_file import (
    DuplicateMarkerError,
    LearnFileFormatError,
    MalformedMarkerError,
    ManagedContentError,
    MismatchedMarkerError,
    MissingMarkerError,
    NestedMarkerError,
    REQUIRED_MANAGED_REGIONS,
    StaleLearnFileError,
    StaleLearnerBlocksError,
    UnexpectedMarkerError,
    compare_learn_file,
    parse_learn_file,
    render_learn_file,
    sha256_bytes,
    snapshot_learn_file,
    sync_learner_edits,
)


ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = (ROOT / "templates" / "LEARN.md").read_bytes()
GOLDEN = ROOT / "tests" / "fixtures" / "golden" / "learn"


def _bodies(case: str) -> dict[str, str]:
    common = {
        "TITLE": "# Causal inference for product decisions",
        "SCOPE": """## Confirmed scope and capstone

- Goal: Judge when product metrics support a causal decision.
- Baseline: Comfortable with descriptive analytics; new to causal graphs.
- Depth boundary: Practical identification, not estimator derivations.
- Project type: Writing
- Deliverable: A decision memo for one product experiment.
- Acceptance criteria: Names assumptions, evidence, limitations, and action.
- Out of scope: Implementing a statistics package.""",
        "ROADMAP": """## Roadmap

- Phase 1: Draw and interrogate a causal graph.
- Phase 2: Assess experiment and observational evidence.
- Capstone: Write a causal decision memo.""",
        "QUESTIONS_HEADING": "### Questions / confusion",
        "REVIEWED_PHASES": """## Reviewed phases

<details>
<summary>No reviewed phases yet</summary>

Reviews will appear here after they are committed.

</details>""",
        "CAPSTONE": """## Capstone

Not active yet.""",
        "CLOSEOUT": """## Closeout

Not active yet.""",
    }
    cases = {
        "intake": {
            "STATUS": """## Status

- Current stage: Intake confirmation
- Exact next action: Confirm or correct the interpreted scope below.
- Stop/return point: Return after the scope and capstone choice are accurate.""",
            "CURRENT_PHASE": """## Current phase

### Why this matters

A precise agreement prevents a polished course from solving the wrong problem.

### What you should understand

- What this epoch will and will not teach.

### Read

- No reading yet — intake must be confirmed first.

### Do

- Produce: Corrections or a clear confirmation.
- Why: Bind the plan to your actual goal.
- Shape: One short note naming any incorrect field.
- Example: `Depth boundary: include sensitivity analysis.`
- Do not: Start the concept work yet.
- Stop when: Every scope and capstone field is accurate.
- Review standard: Your confirmation is explicit and unambiguous.

### Your work""",
            "HERMES_REVIEW": """### Hermes review

No review yet — intake is awaiting confirmation.""",
        },
        "current-phase": {
            "STATUS": """## Status

- Current stage: Concept phase — causal graphs
- Exact next action: Complete the graph audit under Your work.
- Stop/return point: Stop after the three requested bullets.""",
            "CURRENT_PHASE": """## Current phase

### Why this matters

The graph makes hidden identification assumptions visible before analysis.

### What you should understand

- Distinguish confounders, mediators, and colliders in a decision graph.

### Read

- [Causal diagrams](https://example.invalid/graphs) — sections 2–3; stable mechanism.

### Do

- Produce: A graph audit for the checkout example.
- Why: Test whether the proposed adjustment set identifies the effect.
- Shape: Three bullets: path, node role, adjustment decision.
- Example: `Demand → treatment and demand → conversion: confounding; adjust.`
- Do not: Estimate an effect size.
- Stop when: All three candidate paths have a decision and reason.
- Review standard: Node roles and adjustment choices are causally consistent.

### Your work""",
            "HERMES_REVIEW": """### Hermes review

Submit your work when ready; no verdict has been recorded.""",
        },
        "review": {
            "STATUS": """## Status

- Current stage: Phase review
- Exact next action: Read the review and answer the open collider question.
- Stop/return point: Return after recording one corrected explanation.""",
            "CURRENT_PHASE": """## Current phase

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

### Your work""",
            "HERMES_REVIEW": """### Hermes review

- Verdict: Revise
- Demonstrated: Correctly identified the demand confounder and signup mediator.
- Correction: Support tickets are a collider, not a confounder.
- Open question: What association is introduced when tickets are conditioned on?""",
        },
        "resume": {
            "STATUS": """## Status

- Current stage: Concept phase — evidence quality
- Exact next action: Finish the two-row evidence comparison.
- Stop/return point: Stop after the observational row; no reconstruction needed.""",
            "CURRENT_PHASE": """## Current phase

### Why this matters

Decision confidence depends on what each design can actually establish.

### What you should understand

- Separate randomized identification from observational adjustment claims.

### Read

- [Evidence designs](https://example.invalid/evidence) — comparison table; as of 2026-08-20.

### Do

- Produce: A two-row evidence comparison.
- Why: Resume the exact unfinished task without repeating completed work.
- Shape: Columns for design, identifying assumption, threat, and decision use.
- Example: `Randomized | exchangeability | attrition | primary estimate`.
- Do not: Reopen the passed graph phase.
- Stop when: The observational row is complete.
- Review standard: Claims do not exceed each design's support.

### Your work""",
            "HERMES_REVIEW": """### Hermes review

Resume receipt: the randomized row was complete; the observational row remains open.""",
        },
    }
    return common | cases[case]


def _phase_template(phase_id: str) -> bytes:
    return TEMPLATE.replace(b"phase=p1", f"phase={phase_id}".encode("ascii"))


def _replace_user_bodies(
    source: bytes,
    *,
    work: bytes | None = None,
    questions: bytes | None = None,
) -> bytes:
    parsed = parse_learn_file(source)
    updates = {"WORK": work, "QUESTIONS": questions}
    result = source
    for name, body in updates.items():
        if body is None:
            continue
        region = parsed.user_regions[name]
        result = result[: region.content_start] + body + result[region.content_end :]
        parsed = parse_learn_file(result)
    return result


def _golden_source(case: str) -> bytes:
    phase_ids = {
        "intake": "intake",
        "current-phase": "causal-graphs",
        "review": "causal-graphs",
        "resume": "evidence-quality",
    }
    source = _phase_template(phase_ids[case])
    if case == "current-phase":
        return _replace_user_bodies(
            source,
            work=b"My graph audit:\n\n- Demand is a confounder.\n",
            questions=b"Is signup intent measured before assignment?\n",
        )
    if case == "review":
        return _replace_user_bodies(
            source,
            work=(
                "My graph audit:\n\n"
                "- Demand is a confounder; adjust.\n"
                "- Signup is a mediator; do not adjust for the total effect.\n"
                "- Tickets looked like a confounder to me.\n"
            ).encode(),
            questions="Why is conditioning on tickets harmful?\n".encode(),
        )
    if case == "resume":
        return _replace_user_bodies(
            source,
            work=(
                "| Design | Identifying assumption | Threat | Decision use |\n"
                "|---|---|---|---|\n"
                "| Randomized | Exchangeability | Attrition | Primary estimate |\n"
                "| Observational |  |  |  |\n"
            ).encode(),
            questions=b"\n",
        )
    return source


def test_template_parses_to_complete_closed_layout_and_hashes_exact_bytes() -> None:
    parsed = parse_learn_file(TEMPLATE)

    assert parsed.phase_id == "p1"
    assert tuple(parsed.managed_regions) == REQUIRED_MANAGED_REGIONS
    assert tuple(parsed.user_regions) == ("WORK", "QUESTIONS")
    assert set(parsed.learner_blocks) == {"work-p1", "questions-p1"}
    assert parsed.learn_file_hash == sha256_bytes(TEMPLATE)
    assert parsed.learner_block_hashes == {
        key: sha256_bytes(value) for key, value in parsed.learner_blocks.items()
    }
    with pytest.raises(TypeError):
        parsed.learner_blocks["work-p1"] = b"changed"  # type: ignore[index]


def test_parser_discovers_dynamic_phase_id_without_assuming_p1() -> None:
    parsed = parse_learn_file(
        _phase_template("identification-deep-dive"),
        expected_phase_id="identification-deep-dive",
    )

    assert parsed.phase_id == "identification-deep-dive"
    assert set(parsed.learner_block_hashes) == {
        "work-identification-deep-dive",
        "questions-identification-deep-dive",
    }
    with pytest.raises(LearnFileFormatError, match="expected 'another-phase'"):
        parse_learn_file(
            _phase_template("identification-deep-dive"),
            expected_phase_id="another-phase",
        )


def test_render_preserves_latest_user_bytes_including_crlf_and_non_ascii() -> None:
    work = "\r\nRésumé → naïve assumption\r\n- café ☕\r\n\r\n".encode()
    questions = "¿Por qué?\r\nΔ evidence\r\n".encode()
    source = _replace_user_bodies(
        _phase_template("graph-audit"), work=work, questions=questions
    )
    before = snapshot_learn_file(source)
    before_parse = parse_learn_file(source)

    result = render_learn_file(
        source,
        _bodies("current-phase"),
        expected_learn_hash=before.learn_file_hash,
        expected_learner_block_hashes=before.learner_block_hashes,
        expected_phase_id="graph-audit",
    )
    after = parse_learn_file(result.rendered_learn)

    assert after.user_regions["WORK"].content == work
    assert after.user_regions["QUESTIONS"].content == questions
    for name in ("WORK", "QUESTIONS"):
        old_region = before_parse.user_regions[name]
        new_region = after.user_regions[name]
        assert source[
            old_region.start_marker_start : old_region.end_marker_end
        ] == result.rendered_learn[
            new_region.start_marker_start : new_region.end_marker_end
        ]
    assert result.learner_blocks == before.learner_blocks
    assert result.learner_block_hashes == before.learner_block_hashes
    assert result.source_learn_hash == before.learn_file_hash
    assert result.learn_file_hash == sha256_bytes(result.rendered_learn)
    assert b"caf\xc3\xa9 \xe2\x98\x95\r\n" in result.rendered_learn


def test_render_is_deterministic_independent_of_mapping_order_and_idempotent() -> None:
    bodies = _bodies("current-phase")
    reversed_bodies = OrderedDict(reversed(tuple(bodies.items())))

    first = render_learn_file(_phase_template("p22"), bodies)
    reordered = render_learn_file(_phase_template("p22"), reversed_bodies)
    second = render_learn_file(first.rendered_learn, bodies)

    assert first.rendered_learn == reordered.rendered_learn
    assert first.rendered_learn == second.rendered_learn
    assert first.learn_file_hash == second.learn_file_hash
    assert set(first.managed_block_hashes) == set(REQUIRED_MANAGED_REGIONS)


@pytest.mark.parametrize("edge", [b"START", b"END"])
def test_missing_one_marker_edge_fails_closed(edge: bytes) -> None:
    marker = b"<!-- BL:MANAGED:STATUS:" + edge + b" -->\n"
    with pytest.raises(LearnFileFormatError):
        parse_learn_file(TEMPLATE.replace(marker, b"", 1))


def test_missing_complete_required_region_fails_closed() -> None:
    parsed = parse_learn_file(TEMPLATE)
    region = parsed.managed_regions["STATUS"]
    without_region = (
        TEMPLATE[: region.start_marker_start]
        + TEMPLATE[region.end_marker_end + 1 :]
    )

    with pytest.raises(MissingMarkerError, match="STATUS"):
        parse_learn_file(without_region)


def test_duplicate_region_fails_closed() -> None:
    parsed = parse_learn_file(TEMPLATE)
    region = parsed.managed_regions["STATUS"]
    duplicate = TEMPLATE[region.start_marker_start : region.end_marker_end] + b"\n"

    with pytest.raises(DuplicateMarkerError):
        parse_learn_file(TEMPLATE + duplicate)


def test_nested_region_fails_closed() -> None:
    nested = TEMPLATE.replace(
        b"<!-- BL:MANAGED:STATUS:START -->",
        b"<!-- BL:MANAGED:STATUS:START -->\n"
        b"<!-- BL:MANAGED:SCOPE:START -->",
        1,
    )

    with pytest.raises(NestedMarkerError):
        parse_learn_file(nested)


def test_mismatched_region_and_phase_edges_fail_closed() -> None:
    wrong_name = TEMPLATE.replace(
        b"<!-- BL:MANAGED:STATUS:END -->",
        b"<!-- BL:MANAGED:SCOPE:END -->",
        1,
    )
    wrong_phase = TEMPLATE.replace(
        b"<!-- BL:USER:WORK:END phase=p1 -->",
        b"<!-- BL:USER:WORK:END phase=p2 -->",
        1,
    )

    with pytest.raises(MismatchedMarkerError):
        parse_learn_file(wrong_name)
    with pytest.raises(MismatchedMarkerError):
        parse_learn_file(wrong_phase)


@pytest.mark.parametrize(
    "old,new",
    [
        (b"<!-- BL:MANAGED:STATUS:START -->", b" <!-- BL:MANAGED:STATUS:START -->"),
        (b"<!-- BL:MANAGED:STATUS:START -->", b"<!-- BL:MANAGED:STATUS:START-->"),
        (b"<!-- BL:MANAGED:STATUS:START -->", b"<!--BL:MANAGED:STATUS:START -->"),
        (b"<!-- BL:MANAGED:STATUS:START -->", b"<!-- BL :MANAGED:STATUS:START -->"),
        (b"<!-- BL:USER:WORK:START phase=p1 -->", b"<!-- BL:USER:WORK:START -->"),
        (b"<!-- BL:MANAGED:STATUS:START -->", b"<!-- BL:MANAGED:STATUS:START phase=p1 -->"),
        (b"<!-- BL:USER:WORK:START phase=p1 -->", b"x <!-- BL:USER:WORK:START phase=p1 -->"),
    ],
)
def test_malformed_marker_fails_closed(old: bytes, new: bytes) -> None:
    with pytest.raises(MalformedMarkerError):
        parse_learn_file(TEMPLATE.replace(old, new, 1))


def test_different_user_phase_ids_and_unexpected_regions_fail_closed() -> None:
    different_phase = TEMPLATE.replace(
        b"phase=p1", b"phase=p2", 2
    )  # Only the WORK pair changes.
    extra = TEMPLATE + (
        b"\n<!-- BL:MANAGED:EXTRA:START -->\nextra\n"
        b"<!-- BL:MANAGED:EXTRA:END -->\n"
    )

    with pytest.raises(MismatchedMarkerError, match="same phase"):
        parse_learn_file(different_phase)
    with pytest.raises(UnexpectedMarkerError, match="EXTRA"):
        parse_learn_file(extra)


def test_reserved_marker_text_inside_learner_block_is_rejected_as_malformed() -> None:
    region = parse_learn_file(TEMPLATE).user_regions["WORK"]
    source = (
        TEMPLATE[: region.content_start]
        + b"Example: <!-- BL:USER:WORK:START phase=p1 --> is reserved.\n"
        + TEMPLATE[region.content_end :]
    )

    with pytest.raises(MalformedMarkerError):
        parse_learn_file(source)


def test_managed_mapping_must_be_complete_exact_utf8_and_marker_free() -> None:
    bodies = _bodies("intake")
    missing = dict(bodies)
    missing.pop("STATUS")
    extra = dict(bodies, EXTRA="not allowed")
    marker = dict(bodies, STATUS="<!-- BL:MANAGED:STATUS:END -->")
    invalid = dict(bodies, STATUS=b"\xff")

    for bad in (missing, extra, marker, invalid):
        with pytest.raises(ManagedContentError):
            render_learn_file(TEMPLATE, bad)


def test_compare_reports_complete_file_and_each_block_without_mutation() -> None:
    initial = snapshot_learn_file(TEMPLATE)
    edited = _replace_user_bodies(TEMPLATE, work=b"New learner work.\n")

    comparison = compare_learn_file(
        edited,
        expected_learn_hash=initial.learn_file_hash,
        expected_learner_block_hashes=initial.learner_block_hashes,
    )

    assert comparison.file_hash_matches is False
    assert comparison.learner_blocks_match is False
    assert comparison.changed_block_ids == ("work-p1",)
    assert comparison.unchanged_block_ids == ("questions-p1",)
    assert not comparison.missing_block_ids
    assert not comparison.unexpected_block_ids
    assert comparison.matches is False


def test_compare_reports_missing_and_unexpected_dynamic_phase_keys() -> None:
    old = snapshot_learn_file(TEMPLATE)
    comparison = compare_learn_file(
        _phase_template("p2"),
        expected_learner_block_hashes=old.learner_block_hashes,
    )

    assert comparison.missing_block_ids == ("questions-p1", "work-p1")
    assert comparison.unexpected_block_ids == ("questions-p2", "work-p2")
    assert comparison.learner_blocks_match is False


def test_sync_requires_hash_of_exact_read_and_returns_changed_blocks() -> None:
    initial = snapshot_learn_file(TEMPLATE)
    edited = _replace_user_bodies(TEMPLATE, questions="¿What now?\r\n".encode())
    edited_hash = sha256_bytes(edited)

    with pytest.raises(StaleLearnFileError) as raised:
        sync_learner_edits(
            edited,
            expected_learn_hash=initial.learn_file_hash,
            previous_learner_block_hashes=initial.learner_block_hashes,
        )
    assert raised.value.observed_hash == edited_hash

    sync = sync_learner_edits(
        edited,
        expected_learn_hash=edited_hash,
        previous_learner_block_hashes=initial.learner_block_hashes,
    )
    assert sync.changed_block_ids == ("questions-p1",)
    assert sync.unchanged_block_ids == ("work-p1",)
    assert sync.removed_block_ids == ()
    assert sync.learner_blocks["questions-p1"] == "¿What now?\r\n".encode()


def test_stale_and_concurrent_learner_bytes_are_never_silently_rendered() -> None:
    source = _phase_template("causal-graphs")
    initial = snapshot_learn_file(source)
    concurrent = _replace_user_bodies(
        source, work="Concurrent résumé edit.\r\n".encode()
    )
    concurrent_hash = sha256_bytes(concurrent)

    with pytest.raises(StaleLearnFileError):
        render_learn_file(
            concurrent,
            _bodies("current-phase"),
            expected_learn_hash=initial.learn_file_hash,
            expected_learner_block_hashes=initial.learner_block_hashes,
        )

    with pytest.raises(StaleLearnerBlocksError) as raised:
        render_learn_file(
            concurrent,
            _bodies("current-phase"),
            expected_learn_hash=concurrent_hash,
            expected_learner_block_hashes=initial.learner_block_hashes,
        )
    assert raised.value.comparison.changed_block_ids == ("work-causal-graphs",)

    synchronized = sync_learner_edits(
        concurrent,
        expected_learn_hash=concurrent_hash,
        previous_learner_block_hashes=initial.learner_block_hashes,
    )
    result = render_learn_file(
        concurrent,
        _bodies("current-phase"),
        expected_learn_hash=synchronized.learn_file_hash,
        expected_learner_block_hashes=synchronized.learner_block_hashes,
    )
    assert result.learner_blocks["work-causal-graphs"] == (
        "Concurrent résumé edit.\r\n".encode()
    )


@pytest.mark.parametrize("case", ["intake", "current-phase", "review", "resume"])
def test_golden_render(case: str) -> None:
    source = _golden_source(case)
    snapshot = snapshot_learn_file(source)

    result = render_learn_file(
        source,
        _bodies(case),
        expected_learn_hash=snapshot.learn_file_hash,
        expected_learner_block_hashes=snapshot.learner_block_hashes,
        expected_phase_id=snapshot.phase_id,
    )

    assert result.rendered_learn == (GOLDEN / f"{case}.md").read_bytes()
