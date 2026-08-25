from __future__ import annotations

import pytest

from burst_learning.commands import (
    COMMAND_REGISTRY,
    CommandSpec,
    IdempotencyRule,
    RecoveryBehavior,
    Role,
    UnknownCommandError,
    command_spec,
)


EXPECTED_COMMANDS = {
    "record_intake",
    "propose_plan",
    "approve_plan",
    "record_resource_check",
    "record_semantic_support",
    "pass_resource_gate",
    "release_phase",
    "sync_learner_edits",
    "request_phase_review",
    "record_phase_review",
    "advance_phase",
    "approve_capstone_contract",
    "record_session_close",
    "approve_closeout",
    "archive_copy",
}


def test_registry_is_complete_and_immutable() -> None:
    assert set(COMMAND_REGISTRY) == EXPECTED_COMMANDS
    with pytest.raises(TypeError):
        COMMAND_REGISTRY["escape"] = CommandSpec(  # type: ignore[index]
            name="escape",
            authorized_roles=frozenset({Role.HERMES_CONTROLLER}),
            legal_stages=frozenset(),
            legal_conditions=frozenset(),
            event_type="escaped",
            writes=(),
            payload_schema_id="burst.command.escape.payload.v1",
            guards=("never_allowed",),
            idempotency_rule=IdempotencyRule.REPLAY_SAME_INTENT,
            recovery_behavior=RecoveryBehavior.ATOMIC_STATE_REPLACE,
        )


def test_every_command_declares_complete_execution_metadata() -> None:
    for name, spec in COMMAND_REGISTRY.items():
        assert spec.name == name
        assert spec.payload_schema_id == f"burst.command.{name}.payload.v1"
        assert spec.guards
        assert len(spec.guards) == len(set(spec.guards))
        assert all(guard and guard == guard.strip() for guard in spec.guards)
        assert spec.idempotency_rule is IdempotencyRule.REPLAY_SAME_INTENT
        assert isinstance(spec.recovery_behavior, RecoveryBehavior)
        assert spec.event_type
        assert spec.writes


def test_approval_command_rejects_controller_role() -> None:
    spec = command_spec("approve_plan")
    assert spec.permits(
        role=Role.ALI_APPROVAL_CHANNEL,
        stage="planning",
        condition="active",
    )
    assert not spec.permits(
        role=Role.HERMES_CONTROLLER,
        stage="planning",
        condition="active",
    )


def test_internal_transition_is_not_adapter_command() -> None:
    assert command_spec("pass_resource_gate").internal_only is True
    assert command_spec("advance_phase").internal_only is True


def test_only_terminal_safe_commands_accept_null_condition() -> None:
    assert command_spec("archive_copy").permits(
        role=Role.ALI_APPROVAL_CHANNEL,
        stage="closeout",
        condition=None,
    )
    assert command_spec("record_session_close").permits(
        role=Role.HERMES_CONTROLLER,
        stage="closeout",
        condition=None,
    )
    assert not command_spec("approve_closeout").permits(
        role=Role.ALI_APPROVAL_CHANNEL,
        stage="closeout",
        condition=None,
    )
    assert not command_spec("archive_copy").permits(
        role=Role.ALI_APPROVAL_CHANNEL,
        stage="closeout",
        condition="active",
    )


def test_unknown_command_has_stable_error() -> None:
    with pytest.raises(UnknownCommandError, match="unknown command: do_anything"):
        command_spec("do_anything")
