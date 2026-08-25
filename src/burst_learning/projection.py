"""Deterministic managed-section projection for the learner's one desk."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from .models import BurstState, Phase


MANAGED_SECTION_NAMES = (
    "TITLE",
    "STATUS",
    "SCOPE",
    "ROADMAP",
    "CURRENT_PHASE",
    "QUESTIONS_HEADING",
    "HERMES_REVIEW",
    "REVIEWED_PHASES",
    "CAPSTONE",
    "CLOSEOUT",
)


class ProjectionError(ValueError):
    pass


def initial_sections(title: str) -> dict[str, str]:
    return {
        "TITLE": f"# {title}",
        "STATUS": (
            "## Status\n\n"
            "- Current stage: Intake\n"
            "- Exact next action: Complete the intake interpretation\n"
            "- Stop/return point: Your latest text in this file is preserved"
        ),
        "SCOPE": (
            "## Confirmed scope and capstone\n\n"
            "The scope is not confirmed yet. Intake will establish the goal, baseline, "
            "depth boundary, and capstone direction."
        ),
        "ROADMAP": "## Roadmap\n\nThe roadmap appears after exact plan approval.",
        "CURRENT_PHASE": (
            "## Current phase\n\nNo learning task is released before resource validation passes.\n\n"
            "### Your work"
        ),
        "QUESTIONS_HEADING": "### Questions / confusion",
        "HERMES_REVIEW": "### Hermes review\n\nNo review yet.",
        "REVIEWED_PHASES": (
            "## Reviewed phases\n\n<details>\n<summary>No reviewed phases yet</summary>\n\n"
            "No reviewed phases yet.\n\n</details>"
        ),
        "CAPSTONE": (
            "## Capstone\n\nThe capstone appears after concept phases. A complete AI-generated "
            "first draft requires an explicit opt-in in the exact approved contract."
        ),
        "CLOSEOUT": "## Closeout\n\nCloseout has not started.",
    }


def managed_object(sections: Mapping[str, str]) -> dict[str, Any]:
    normalised = validate_sections(sections)
    return {"kind": "managed_view", "version": 1, "sections": normalised}


def sections_from_object(value: Any) -> dict[str, str]:
    if not isinstance(value, Mapping):
        raise ProjectionError("managed view object must be an object")
    if set(value) != {"kind", "version", "sections"}:
        raise ProjectionError("managed view object has unexpected fields")
    if value["kind"] != "managed_view" or value["version"] != 1:
        raise ProjectionError("unsupported managed view object")
    return validate_sections(value["sections"])


def validate_sections(value: Any) -> dict[str, str]:
    if not isinstance(value, Mapping):
        raise ProjectionError("managed sections must be an object")
    if set(value) != set(MANAGED_SECTION_NAMES):
        missing = set(MANAGED_SECTION_NAMES) - set(value)
        extra = set(value) - set(MANAGED_SECTION_NAMES)
        raise ProjectionError(
            f"managed sections differ from contract; missing={sorted(missing)!r}, "
            f"extra={sorted(extra)!r}"
        )
    result: dict[str, str] = {}
    for name in MANAGED_SECTION_NAMES:
        item = value[name]
        if not isinstance(item, str):
            raise ProjectionError(f"managed section {name} must be text")
        if "<!-- BL:" in item:
            raise ProjectionError(f"managed section {name} may not contain ownership markers")
        result[name] = item.rstrip("\r\n")
    return result


def status_section(
    state: BurstState,
    *,
    next_action: str | None = None,
    last_completed: str | None = None,
) -> str:
    condition = state.condition.value if state.condition is not None else "terminal"
    action = next_action if next_action is not None else state.next_action
    lines = [
        "## Status",
        "",
        f"- Current stage: {state.stage.value.replace('_', ' ').title()}",
        f"- Condition: {condition}",
        f"- Exact next action: {action or 'No further learning action required'}",
        "- Stop/return point: All committed learner text and the exact next action are preserved here",
    ]
    if last_completed:
        lines.append(f"- Last completed action: {last_completed}")
    return "\n".join(lines)


def scope_section(intake: Mapping[str, Any]) -> str:
    project = _mapping(intake.get("project"), "intake.project")
    criteria = _texts(project.get("acceptance_criteria", []), "acceptance_criteria")
    exclusions = _texts(intake.get("out_of_scope", []), "out_of_scope", empty=True)
    return "\n".join(
        [
            "## Confirmed scope and capstone",
            "",
            f"- Goal: {_text(intake.get('goal'), 'goal')}",
            f"- Baseline: {_text(intake.get('baseline'), 'baseline')}",
            f"- Depth boundary: {_text(intake.get('depth_boundary'), 'depth_boundary')}",
            f"- Project type: {_text(project.get('type'), 'project.type')}",
            f"- Deliverable: {_text(project.get('deliverable'), 'project.deliverable')}",
            "- Acceptance criteria:",
            *[f"  - {item}" for item in criteria],
            "- Out of scope:",
            *([f"  - {item}" for item in exclusions] or ["  - Nothing additional recorded"]),
        ]
    )


def roadmap_section(plan: Mapping[str, Any]) -> str:
    phases = _array_of_mappings(plan.get("phases"), "plan.phases")
    capstone = _mapping(plan.get("capstone"), "plan.capstone")
    lines = ["## Roadmap", ""]
    for index, phase in enumerate(phases, start=1):
        lines.append(
            f"- Phase {index}: {_text(phase.get('title'), 'phase.title')} — "
            f"{_text(phase.get('summary'), 'phase.summary')}"
        )
    lines.append(f"- Capstone: {_text(capstone.get('outcome'), 'capstone.outcome')}")
    return "\n".join(lines)


def phase_section(
    packet: Mapping[str, Any],
    *,
    readings: Sequence[Mapping[str, Any]],
) -> str:
    task = _mapping(packet.get("task"), "phase packet task")
    outcomes = _array_of_mappings(packet.get("outcomes"), "phase packet outcomes")
    reading_lines = []
    for reading in readings:
        title = _text(reading.get("title"), "reading.title")
        url = reading.get("final_url") or reading.get("canonical_url")
        locator = _text(reading.get("locator"), "reading.locator")
        temporal = _text(reading.get("temporal_class"), "reading.temporal_class")
        as_of = reading.get("data_as_of") or reading.get("published_at") or reading.get("observed_at")
        if url:
            line = f"- [{title}]({_text(url, 'reading.url')}) — {locator}"
        else:
            line = f"- {title} — `{_text(reading.get('local_path'), 'reading.local_path')}`; {locator}"
        line += f" _(temporal use: {temporal}; as of {as_of or 'stable mechanism'})_"
        reading_lines.append(line)
        primer = reading.get("primer")
        if primer:
            primer_data = _mapping(primer, "reading.primer")
            reading_lines.extend(
                [
                    "",
                    "<details>",
                    "<summary>Hermes-generated primer</summary>",
                    "",
                    _text(primer_data.get("body"), "primer.body"),
                    "",
                    f"Does not establish: {'; '.join(_texts(primer_data.get('does_not_establish'), 'primer boundary'))}",
                    f"Estimated reading time: {primer_data.get('estimated_reading_minutes')} minutes",
                    "",
                    "</details>",
                ]
            )
    example = task.get("example")
    return "\n".join(
        [
            "## Current phase",
            "",
            f"### {_text(packet.get('title'), 'packet.title')}",
            "",
            "### Why this matters",
            "",
            _text(packet.get("why"), "packet.why"),
            "",
            "### What you should understand",
            "",
            *[f"- {_text(item.get('statement'), 'outcome.statement')}" for item in outcomes],
            "",
            "### Read",
            "",
            *(reading_lines or ["No reading released — this phase must remain blocked."]),
            "",
            "### Do",
            "",
            f"- Produce: {_text(task.get('produce'), 'task.produce')}",
            f"- Why: {_text(task.get('why'), 'task.why')}",
            f"- Shape: {_text(task.get('shape'), 'task.shape')}",
            f"- Example: {_text(example, 'task.example') if example else 'Not needed for this task'}",
            f"- Do not: {_text(task.get('do_not'), 'task.do_not')}",
            f"- Stop when: {_text(task.get('stop_when'), 'task.stop_when')}",
            f"- Review standard: {_text(task.get('review_standard'), 'task.review_standard')}",
            "",
            "### Your work",
        ]
    )


def review_section(review: Mapping[str, Any]) -> str:
    questions = _array_of_mappings(review.get("questions", []), "review.questions", empty=True)
    lines = [
        "### Hermes review",
        "",
        _text(review.get("review"), "review.review"),
        "",
        f"- Verdict proposed: {_text(review.get('verdict'), 'review.verdict')}",
        f"- Distilled takeaway: {_text(review.get('distilled_takeaway'), 'distilled_takeaway')}",
    ]
    if review.get("missing_delta"):
        lines.append(f"- Missing delta only: {_text(review['missing_delta'], 'missing_delta')}")
    if questions:
        lines.extend(["", "#### Question dispositions", ""])
        for item in questions:
            lines.append(
                f"- {_text(item.get('question'), 'question')} — "
                f"{_text(item.get('disposition'), 'disposition')}: "
                f"{_text(item.get('answer'), 'answer')}"
            )
    return "\n".join(lines)


def reviewed_phases_section(reviews: Sequence[Mapping[str, Any]]) -> str:
    lines = ["## Reviewed phases", ""]
    if not reviews:
        return "\n".join(lines + ["No reviewed phases yet."])
    for review in reviews:
        lines.extend(
            [
                "<details>",
                f"<summary>{_text(review.get('phase_title'), 'phase_title')} — {_text(review.get('verdict'), 'verdict')}</summary>",
                "",
                _text(review.get("distilled_takeaway"), "distilled_takeaway"),
                "",
                "</details>",
                "",
            ]
        )
    return "\n".join(lines).rstrip()


def capstone_section(contract: Mapping[str, Any], *, approved: bool) -> str:
    criteria = _texts(contract.get("acceptance_criteria"), "capstone.acceptance_criteria")
    mode = "Approved execution contract" if approved else "Proposal — exact approval required"
    return "\n".join(
        [
            "## Capstone",
            "",
            f"**{mode}**",
            "",
            f"- Deliverable: {_text(contract.get('deliverable'), 'deliverable')}",
            f"- Audience: {_text(contract.get('audience'), 'audience')}",
            f"- Thesis owner: {_text(contract.get('thesis_owner'), 'thesis_owner')}",
            f"- Source policy: {_text(contract.get('source_policy'), 'source_policy')}",
            f"- Structure: {_text(contract.get('structure'), 'structure')}",
            f"- Length: {_text(contract.get('length'), 'length')}",
            f"- Citation standard: {_text(contract.get('citation_standard'), 'citation_standard')}",
            f"- Authorship policy: {_text(contract.get('authorship_policy'), 'authorship_policy')}",
            f"- AI first draft explicitly allowed: {'yes' if contract.get('allow_ai_first_draft') is True else 'no'}",
            "- Acceptance criteria:",
            *[f"  - {item}" for item in criteria],
            "- Artifact path: `artifact/`",
        ]
    )


def closeout_section(
    *,
    outcome: str,
    field_brief_hash: str | None,
    unresolved_gaps: Sequence[str],
    approved: bool,
) -> str:
    heading = "Approved closeout" if approved else "Closeout proposal — exact approval required"
    lines = [
        "## Closeout",
        "",
        f"**{heading}**",
        "",
        f"- Honest outcome: `{outcome}`",
        (
            f"- Field brief SHA-256: `{field_brief_hash}`"
            if field_brief_hash is not None
            else "- Field brief: none (no supported understanding recorded)"
        ),
        "- Unresolved gaps:",
        *([f"  - {gap}" for gap in unresolved_gaps] or ["  - None recorded"]),
    ]
    return "\n".join(lines)


def _mapping(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ProjectionError(f"{label} must be an object")
    return dict(value)


def _array_of_mappings(
    value: Any, label: str, *, empty: bool = False
) -> tuple[dict[str, Any], ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise ProjectionError(f"{label} must be an array")
    result = tuple(_mapping(item, f"{label}[]") for item in value)
    if not result and not empty:
        raise ProjectionError(f"{label} must not be empty")
    return result


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ProjectionError(f"{label} must be non-empty text")
    return value.strip()


def _texts(value: Any, label: str, *, empty: bool = False) -> tuple[str, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise ProjectionError(f"{label} must be an array")
    result = tuple(_text(item, f"{label}[]") for item in value)
    if not result and not empty:
        raise ProjectionError(f"{label} must not be empty")
    return result
