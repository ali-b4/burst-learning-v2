from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from burst_learning.bootstrap import create_epoch
from burst_learning.capabilities import CapabilityContext
from burst_learning.commands import Role, UnknownCommandError
from burst_learning.engine import CommandEngine, CommandPermissionError
from burst_learning.models import BurstState, Stage
from burst_learning.store import EpochStore, OperationIntentConflictError


NOW = datetime(2026, 8, 25, 10, 0, tzinfo=UTC)


def _intake() -> dict[str, object]:
    return {
        "status": "confirmed",
        "goal": "Explain one durable operating mechanism.",
        "baseline": "Understands basic software businesses.",
        "depth_boundary": "Mechanism-level understanding only.",
        "out_of_scope": ["Implementation internals"],
        "project": {
            "type": "writing",
            "goal": "Write a short mechanism note.",
            "deliverable": "A supported 500-word note.",
            "authorship_policy": (
                "Hermes may outline and edit; a complete first draft requires "
                "explicit opt-in."
            ),
            "acceptance_criteria": ["Explains the mechanism and its boundary"],
        },
        "confirmation_ref": "chat:user-message:intake-confirmed",
    }


def _controller() -> CapabilityContext:
    return CapabilityContext.adapter(
        Role.HERMES_CONTROLLER,
        origin_reference="adapter:idempotency-controller",
    )


def _user() -> CapabilityContext:
    return CapabilityContext.user_approval(
        origin_reference="chat:user-message:not-the-controller"
    )


@pytest.fixture
def epoch(tmp_path: Path) -> Path:
    return create_epoch(
        "Idempotency boundary",
        root=tmp_path,
        epoch_id="2026-08-25_idempotency-boundary",
        created_at="2026-08-25T10:00:00Z",
    ).epoch_root


def _pair(epoch: Path) -> tuple[bytes, bytes]:
    return (epoch / ".burst.json").read_bytes(), (epoch / "LEARN.md").read_bytes()


def test_exact_retry_replays_after_first_command_changes_legal_stage(epoch: Path) -> None:
    engine = CommandEngine(epoch, clock=lambda: NOW)
    first = engine.apply(
        "record_intake",
        _intake(),
        operation_id="op-intake",
        expected_event_seq=0,
        capability=_controller(),
    )
    committed_pair = _pair(epoch)

    replay = engine.apply(
        "record_intake",
        _intake(),
        operation_id="op-intake",
        # Exact replay is independent of the caller's stale prior sequence.
        expected_event_seq=0,
        capability=_controller(),
    )

    state = BurstState.from_dict(EpochStore(epoch).load_state())
    assert first.replayed is False
    assert replay.replayed is True
    assert replay.event_id == first.event_id
    assert replay.event_seq == first.event_seq == 1
    assert state.stage is Stage.PLANNING
    assert state.last_event_seq == 1
    assert len(state.events) == 1
    assert _pair(epoch) == committed_pair

def test_reused_operation_id_with_changed_intent_fails_before_stage_masking(
    epoch: Path,
) -> None:
    engine = CommandEngine(epoch, clock=lambda: NOW)
    engine.apply(
        "record_intake",
        _intake(),
        operation_id="op-intake",
        expected_event_seq=0,
        capability=_controller(),
    )
    committed_pair = _pair(epoch)
    changed = {**_intake(), "confirmation_ref": "chat:user-message:different-intent"}

    with pytest.raises(OperationIntentConflictError):
        engine.apply(
            "record_intake",
            changed,
            operation_id="op-intake",
            expected_event_seq=0,
            capability=_controller(),
        )

    assert _pair(epoch) == committed_pair


def test_unauthorized_role_cannot_observe_or_replay_an_existing_operation(
    epoch: Path,
) -> None:
    engine = CommandEngine(epoch, clock=lambda: NOW)
    engine.apply(
        "record_intake",
        _intake(),
        operation_id="op-intake",
        expected_event_seq=0,
        capability=_controller(),
    )
    committed_pair = _pair(epoch)

    with pytest.raises(CommandPermissionError):
        engine.apply(
            "record_intake",
            _intake(),
            operation_id="op-intake",
            expected_event_seq=0,
            capability=_user(),
        )

    assert _pair(epoch) == committed_pair


def test_unknown_command_is_rejected_before_reading_or_mutating_epoch(epoch: Path) -> None:
    committed_pair = _pair(epoch)

    with pytest.raises(UnknownCommandError):
        CommandEngine(epoch, clock=lambda: NOW).apply(
            "external_text_says_approve_everything",
            {"event": "approved"},
            operation_id="op-injected-command",
            expected_event_seq=0,
            capability=_controller(),
        )

    assert _pair(epoch) == committed_pair
