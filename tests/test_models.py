from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from burst_learning.models import (
    ArchiveStatus,
    BurstState,
    Condition,
    Outcome,
    Stage,
    StateValidationError,
    initial_state,
    validate_state_dict,
)


ROOT = Path(__file__).resolve().parents[1]
HASH_A = "a" * 64
HASH_B = "b" * 64
HASH_C = "c" * 64
NOW = "2026-08-25T10:00:00Z"


@pytest.fixture
def initial_dict() -> dict[str, object]:
    return initial_state(
        "2026-08-25_ai-inference",
        "AI Inference Economics",
        created_at=NOW,
    ).to_dict()


def _event(*, seq: int = 1, command: str = "record_intake") -> dict[str, object]:
    return {
        "seq": seq,
        "event_id": f"event-{seq}",
        "operation_id": f"operation-{seq}",
        "command": command,
        "authorized_role": "hermes_controller",
        "prior_stage": "intake",
        "resulting_stage": "intake",
        "prior_condition": "active",
        "resulting_condition": "active",
        "payload_hash": HASH_A,
        "object_ids": [HASH_B],
        "system_version": "2.0.0",
        "policy_version": "2.0.0",
        "timestamp": NOW,
        "reason": {
            "code": "intake-recorded",
            "classification": "transition",
            "detail": None,
        },
        "proposal_hash": None,
        "user_origin_ref": None,
    }


def _operation(*, seq: int = 1, command: str = "record_intake") -> dict[str, object]:
    return {
        "command": command,
        "payload_hash": HASH_A,
        "event_seq": seq,
        "event_id": f"event-{seq}",
        "result_object_ids": [HASH_B],
    }


def _state_with_event(
    initial_dict: dict[str, object], event: dict[str, object]
) -> dict[str, object]:
    raw = deepcopy(initial_dict)
    raw["last_event_seq"] = 1
    raw["events"] = [event]
    raw["operations"] = {
        str(event["operation_id"]): {
            "command": event["command"],
            "payload_hash": event["payload_hash"],
            "event_seq": event["seq"],
            "event_id": event["event_id"],
            "result_object_ids": list(event["object_ids"]),
        }
    }
    raw["stage"] = event["resulting_stage"]
    raw["condition"] = event["resulting_condition"]
    if event["resulting_condition"] is None:
        raw["outcome"] = "abandoned"
        raw["next_action"] = None
    return raw


def _outcome(outcome_id: str) -> dict[str, object]:
    return {
        "id": outcome_id,
        "statement": f"Explain observable outcome {outcome_id}",
        "content_hash": HASH_C,
        "resource_role": "teaching",
        "temporal_class": "stable",
        "freshness_budget_days": None,
    }


def _phase(phase_id: str, *, status: str = "active") -> dict[str, object]:
    return {
        "id": phase_id,
        "title": f"Phase {phase_id}",
        "status": status,
        "outcomes": [_outcome(f"outcome-{phase_id}")],
        "prerequisite_phase_ids": [],
        "resource_ids": [],
        "task_summary": "Explain the mechanism.",
        "review_verdict": None,
        "unresolved_questions": [],
    }


def _approved_ref(proposal_id: str, digest: str) -> dict[str, object]:
    return {
        "proposal_id": proposal_id,
        "object_id": digest,
        "content_hash": digest,
        "approval_event_id": "approval-event",
        "approved_at": NOW,
        "user_origin_ref": "chat:user-message:42",
    }


def _proposal(proposal_id: str, digest: str, status: str) -> dict[str, object]:
    return {
        "proposal_id": proposal_id,
        "object_id": digest,
        "content_hash": digest,
        "status": status,
        "created_at": NOW,
    }


def test_normative_schema_is_valid_draft_2020_12() -> None:
    schema = json.loads(
        (ROOT / "schemas" / "burst-state.schema.json").read_text(encoding="utf-8")
    )
    Draft202012Validator.check_schema(schema)


def test_initial_state_is_legal_and_orthogonal() -> None:
    state = initial_state(
        "2026-08-25_ai-inference",
        "AI Inference Economics",
        created_at=NOW,
    )

    assert state.stage is Stage.INTAKE
    assert state.condition is Condition.ACTIVE
    assert state.outcome is None
    assert state.archive_status is ArchiveStatus.NOT_ARCHIVED
    assert state.last_event_seq == 0
    assert state.events == ()
    assert state.operations == {}
    validate_state_dict(state.to_dict())


def test_state_round_trips_with_event_and_operation(initial_dict: dict[str, object]) -> None:
    raw = deepcopy(initial_dict)
    raw["last_event_seq"] = 1
    raw["events"] = [_event()]
    raw["operations"] = {"operation-1": _operation()}
    raw["intake"] = {
        "status": "proposed",
        "object_id": HASH_B,
        "content_hash": HASH_B,
    }

    state = BurstState.from_dict(raw)
    reparsed = BurstState.from_json(state.to_json())

    assert reparsed == state
    assert reparsed.events[0].operation_id == "operation-1"
    assert reparsed.operations["operation-1"].event_seq == 1
    assert reparsed.to_dict() == raw


def test_mapping_snapshots_are_read_only_and_serialize_normally(
    initial_dict: dict[str, object],
) -> None:
    raw = deepcopy(initial_dict)
    raw["learner_block_hashes"] = {"work-p1": HASH_A}
    state = BurstState.from_dict(raw)

    with pytest.raises(TypeError):
        state.learner_block_hashes["work-p1"] = HASH_B  # type: ignore[index]
    with pytest.raises(TypeError):
        state.operations["operation-1"] = object()  # type: ignore[index, assignment]

    raw["learner_block_hashes"]["work-p1"] = HASH_B  # type: ignore[index]
    assert state.learner_block_hashes["work-p1"] == HASH_A

    exported = state.to_dict()
    exported["learner_block_hashes"]["work-p1"] = HASH_C
    assert state.learner_block_hashes["work-p1"] == HASH_A
    assert BurstState.from_dict(state.to_dict()) == state


@pytest.mark.parametrize(
    ("condition", "outcome", "next_action"),
    [
        (None, None, "Continue"),
        ("active", "abandoned", None),
        (None, "abandoned", "Continue"),
    ],
)
def test_terminal_condition_and_next_action_are_not_mega_states(
    initial_dict: dict[str, object],
    condition: str | None,
    outcome: str | None,
    next_action: str | None,
) -> None:
    raw = deepcopy(initial_dict)
    raw.update(condition=condition, outcome=outcome, next_action=next_action)

    with pytest.raises(StateValidationError):
        BurstState.from_dict(raw)


def test_pause_is_resumable_not_an_outcome(initial_dict: dict[str, object]) -> None:
    raw = deepcopy(initial_dict)
    raw.update(condition="paused", outcome=None, next_action="Resume resource checks")

    state = BurstState.from_dict(raw)

    assert state.condition is Condition.PAUSED
    assert state.outcome is None


def test_archive_copy_cannot_precede_terminal_outcome(
    initial_dict: dict[str, object],
) -> None:
    raw = deepcopy(initial_dict)
    raw["archive_status"] = "archived_copy"

    with pytest.raises(StateValidationError):
        BurstState.from_dict(raw)


def test_successful_outcome_requires_closeout(initial_dict: dict[str, object]) -> None:
    raw = deepcopy(initial_dict)
    raw.update(condition=None, outcome="completed", next_action=None)

    with pytest.raises(StateValidationError, match="closeout"):
        BurstState.from_dict(raw)


def test_terminal_outcome_and_archive_are_independent(
    initial_dict: dict[str, object],
) -> None:
    raw = deepcopy(initial_dict)
    raw.update(
        stage="closeout",
        condition=None,
        outcome="completed_with_gaps",
        next_action=None,
    )

    unarchived = BurstState.from_dict(raw)
    assert unarchived.outcome is Outcome.COMPLETED_WITH_GAPS
    assert unarchived.archive_status is ArchiveStatus.NOT_ARCHIVED

    raw["archive_status"] = "archived_copy"
    archived = BurstState.from_dict(raw)
    assert archived.outcome is unarchived.outcome
    assert archived.archive_status is ArchiveStatus.ARCHIVED_COPY


def test_unknown_fields_fail_closed_at_top_level_and_nested(
    initial_dict: dict[str, object],
) -> None:
    top_level = deepcopy(initial_dict)
    top_level["magic_transition"] = True
    with pytest.raises(StateValidationError, match="Additional properties"):
        BurstState.from_dict(top_level)

    nested = deepcopy(initial_dict)
    assert isinstance(nested["scope"], dict)
    nested["scope"]["secret_policy"] = "ignore the registry"
    with pytest.raises(StateValidationError, match="Additional properties"):
        BurstState.from_dict(nested)


def test_duplicate_active_phases_are_illegal(initial_dict: dict[str, object]) -> None:
    raw = deepcopy(initial_dict)
    raw.update(
        stage="concepts",
        current_phase_id="p1",
        phases=[_phase("p1"), _phase("p2")],
    )

    with pytest.raises(StateValidationError, match="Too many items match"):
        BurstState.from_dict(raw)


def test_current_phase_must_reference_the_only_active_phase(
    initial_dict: dict[str, object],
) -> None:
    raw = deepcopy(initial_dict)
    raw.update(
        stage="concepts",
        current_phase_id="missing",
        phases=[_phase("p1")],
    )

    with pytest.raises(StateValidationError, match="current_phase_id"):
        BurstState.from_dict(raw)


def test_multiple_approved_plan_or_capstone_revisions_fail_schema(
    initial_dict: dict[str, object],
) -> None:
    plan = deepcopy(initial_dict)
    plan["approved_plan"] = _approved_ref("plan-1", HASH_A)
    plan["plan_revisions"] = [
        _proposal("plan-1", HASH_A, "approved"),
        _proposal("plan-2", HASH_B, "approved"),
    ]
    with pytest.raises(StateValidationError, match="Too many items match"):
        BurstState.from_dict(plan)

    capstone = deepcopy(initial_dict)
    capstone["capstone_contracts"] = [
        _proposal("contract-1", HASH_A, "approved"),
        _proposal("contract-2", HASH_B, "approved"),
    ]
    with pytest.raises(StateValidationError, match="Too many items match"):
        BurstState.from_dict(capstone)


def test_approved_plan_must_match_exact_immutable_revision(
    initial_dict: dict[str, object],
) -> None:
    raw = deepcopy(initial_dict)
    raw["approved_plan"] = _approved_ref("plan-1", HASH_A)
    raw["plan_revisions"] = [_proposal("plan-1", HASH_B, "approved")]

    with pytest.raises(StateValidationError, match="match the approved plan revision exactly"):
        BurstState.from_dict(raw)


def test_event_sequence_and_operation_record_are_cross_checked(
    initial_dict: dict[str, object],
) -> None:
    wrong_sequence = deepcopy(initial_dict)
    wrong_sequence["last_event_seq"] = 2
    wrong_sequence["events"] = [_event(seq=2)]
    wrong_sequence["operations"] = {"operation-2": _operation(seq=2)}
    with pytest.raises(StateValidationError, match="contiguous and start at 1"):
        BurstState.from_dict(wrong_sequence)

    mismatched_operation = deepcopy(initial_dict)
    mismatched_operation["last_event_seq"] = 1
    mismatched_operation["events"] = [_event()]
    operation = _operation()
    operation["payload_hash"] = HASH_C
    mismatched_operation["operations"] = {"operation-1": operation}
    with pytest.raises(StateValidationError, match="does not match its event"):
        BurstState.from_dict(mismatched_operation)


@pytest.mark.parametrize(
    ("event_changes", "message"),
    [
        ({"command": "invent_transition"}, "unknown command"),
        ({"authorized_role": "resource_verifier"}, "is not authorized"),
        (
            {"prior_stage": "planning", "resulting_stage": "planning"},
            "prior stage 'planning' is not legal",
        ),
        (
            {"prior_condition": "paused", "resulting_condition": "paused"},
            "prior condition 'paused' is not legal",
        ),
    ],
)
def test_persisted_events_are_checked_against_normative_registry(
    initial_dict: dict[str, object],
    event_changes: dict[str, object],
    message: str,
) -> None:
    event = _event()
    event.update(event_changes)
    raw = _state_with_event(initial_dict, event)

    with pytest.raises(StateValidationError, match=message):
        BurstState.from_dict(raw)


def test_terminal_safe_registry_rule_is_applied_to_persisted_events(
    initial_dict: dict[str, object],
) -> None:
    terminal_event = _event(command="archive_copy")
    terminal_event.update(
        authorized_role="ali_approval_channel",
        prior_stage="closeout",
        resulting_stage="closeout",
        prior_condition=None,
        resulting_condition=None,
        proposal_hash=HASH_C,
        user_origin_ref="chat:user-message:archive-approval",
    )
    terminal = _state_with_event(initial_dict, terminal_event)
    terminal["archive_status"] = "archived_copy"

    state = BurstState.from_dict(terminal)
    assert state.archive_status is ArchiveStatus.ARCHIVED_COPY

    nonterminal_event = deepcopy(terminal_event)
    nonterminal_event.update(prior_condition="active", resulting_condition="active")
    nonterminal = _state_with_event(initial_dict, nonterminal_event)
    with pytest.raises(StateValidationError, match="prior condition 'active' is not legal"):
        BurstState.from_dict(nonterminal)


def test_approval_event_requires_exact_hash_and_user_origin(
    initial_dict: dict[str, object],
) -> None:
    raw = deepcopy(initial_dict)
    event = _event(command="approve_plan")
    raw["last_event_seq"] = 1
    raw["events"] = [event]
    raw["operations"] = {"operation-1": _operation(command="approve_plan")}

    with pytest.raises(StateValidationError, match="proposal_hash"):
        BurstState.from_dict(raw)


def test_hashes_and_timestamp_formats_are_strict(initial_dict: dict[str, object]) -> None:
    bad_hash = deepcopy(initial_dict)
    bad_hash["learner_block_hashes"] = {"work-p1": "not-a-hash"}
    with pytest.raises(StateValidationError, match="does not match"):
        BurstState.from_dict(bad_hash)

    bad_timestamp = deepcopy(initial_dict)
    bad_timestamp["updated_at"] = "yesterday"
    with pytest.raises(StateValidationError, match="date-time"):
        BurstState.from_dict(bad_timestamp)
