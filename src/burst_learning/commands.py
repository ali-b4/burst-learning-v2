"""Normative command registry for Burst Learning v2.

The registry is deliberately data, not a collection of scattered ``if``
statements.  Adapters can propose a command, but the engine resolves that
proposal through this table before it reads or mutates epoch state.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Final, Iterable, Mapping

from .models import AuthorizedRole, Condition, Stage

# The persisted enum is the single role vocabulary.  This alias keeps registry
# call sites concise without introducing another policy authority.
Role = AuthorizedRole


ALL_STAGES: Final[frozenset[Stage]] = frozenset(Stage)
ALL_CONDITIONS: Final[frozenset[Condition]] = frozenset(Condition)


class IdempotencyRule(StrEnum):
    """How a previously seen operation ID is handled."""

    REPLAY_SAME_INTENT = "replay_same_intent_or_reject_conflict"


class RecoveryBehavior(StrEnum):
    """Durability protocol a handler must use for the declared writes."""

    ATOMIC_STATE_REPLACE = "atomic_state_replace"
    CONTENT_OBJECT_THEN_STATE = "content_object_then_atomic_state_replace"
    TWO_FILE_TRANSACTION = "state_learn_two_file_transaction"
    CONTENT_OBJECT_THEN_TWO_FILE = "content_object_then_state_learn_transaction"
    VERIFIED_ARCHIVE_COPY = "verified_archive_copy_then_atomic_state_replace"


@dataclass(frozen=True, slots=True)
class CommandSpec:
    """Static policy for one legal workflow mutation."""

    name: str
    authorized_roles: frozenset[Role]
    legal_stages: frozenset[Stage]
    legal_conditions: frozenset[Condition]
    event_type: str
    writes: tuple[str, ...]
    payload_schema_id: str
    guards: tuple[str, ...]
    idempotency_rule: IdempotencyRule
    recovery_behavior: RecoveryBehavior
    idempotent: bool = True
    internal_only: bool = False
    terminal_allowed: bool = False

    def permits(self, *, role: Role, stage: str, condition: str | None) -> bool:
        """Return whether the static role/state boundary permits a command."""

        try:
            stage_name = Stage(stage)
        except ValueError:
            return False
        if condition is None:
            return (
                self.terminal_allowed
                and role in self.authorized_roles
                and stage_name in self.legal_stages
            )
        try:
            condition_name = Condition(condition)
        except ValueError:
            return False
        return (
            role in self.authorized_roles
            and stage_name in self.legal_stages
            and condition_name in self.legal_conditions
        )


def _spec(
    name: str,
    role: Role,
    stages: Iterable[Stage],
    event_type: str,
    *writes: str,
    guards: Iterable[str],
    recovery_behavior: RecoveryBehavior,
    conditions: Iterable[Condition] = (Condition.ACTIVE,),
    internal_only: bool = False,
    terminal_allowed: bool = False,
) -> CommandSpec:
    return CommandSpec(
        name=name,
        authorized_roles=frozenset({role}),
        legal_stages=frozenset(stages),
        legal_conditions=frozenset(conditions),
        event_type=event_type,
        writes=tuple(writes),
        payload_schema_id=f"burst.command.{name}.payload.v1",
        guards=tuple(guards),
        idempotency_rule=IdempotencyRule.REPLAY_SAME_INTENT,
        recovery_behavior=recovery_behavior,
        internal_only=internal_only,
        terminal_allowed=terminal_allowed,
    )


_COMMANDS = (
    _spec(
        "record_intake",
        Role.HERMES_CONTROLLER,
        [Stage.INTAKE],
        "intake_recorded",
        "object",
        "state",
        "learn",
        guards=("epoch_active", "learner_text_hash_current"),
        recovery_behavior=RecoveryBehavior.CONTENT_OBJECT_THEN_TWO_FILE,
    ),
    _spec(
        "propose_plan",
        Role.HERMES_CONTROLLER,
        [Stage.INTAKE, Stage.PLANNING],
        "plan_proposed",
        "object",
        "state",
        "learn",
        guards=("intake_complete",),
        recovery_behavior=RecoveryBehavior.CONTENT_OBJECT_THEN_TWO_FILE,
    ),
    _spec(
        "approve_plan",
        Role.ALI_APPROVAL_CHANNEL,
        [Stage.PLANNING],
        "plan_approved",
        "state",
        "learn",
        guards=("exact_proposal_hash", "user_origin_reference_present"),
        recovery_behavior=RecoveryBehavior.TWO_FILE_TRANSACTION,
    ),
    _spec(
        "record_resource_check",
        Role.RESOURCE_VERIFIER,
        [Stage.RESOURCE_VALIDATION],
        "resource_check_recorded",
        "object",
        "state",
        guards=("receipt_schema_valid", "approved_outcome_referenced"),
        recovery_behavior=RecoveryBehavior.CONTENT_OBJECT_THEN_STATE,
        conditions=ALL_CONDITIONS,
    ),
    _spec(
        "record_semantic_support",
        Role.HERMES_CONTROLLER,
        [Stage.RESOURCE_VALIDATION],
        "semantic_support_recorded",
        "object",
        "state",
        guards=("exact_resource_outcome_hashes", "limitations_present"),
        recovery_behavior=RecoveryBehavior.CONTENT_OBJECT_THEN_STATE,
        conditions=ALL_CONDITIONS,
    ),
    _spec(
        "pass_resource_gate",
        Role.DETERMINISTIC_CORE,
        [Stage.RESOURCE_VALIDATION],
        "resource_gate_passed",
        "state",
        guards=(
            "required_support_passed",
            "freshness_within_budget",
            "approval_envelope_unchanged",
        ),
        recovery_behavior=RecoveryBehavior.ATOMIC_STATE_REPLACE,
        conditions=ALL_CONDITIONS,
        internal_only=True,
    ),
    _spec(
        "release_phase",
        Role.HERMES_CONTROLLER,
        [Stage.RESOURCE_VALIDATION, Stage.CONCEPTS],
        "phase_released",
        "object",
        "state",
        "learn",
        guards=("phase_support_current", "answerability_receipt_present"),
        recovery_behavior=RecoveryBehavior.CONTENT_OBJECT_THEN_TWO_FILE,
    ),
    _spec(
        "sync_learner_edits",
        Role.ALI_OWNED_FILE_INGESTION,
        [Stage.INTAKE, Stage.PLANNING, Stage.CONCEPTS, Stage.CAPSTONE, Stage.CLOSEOUT],
        "learner_edits_synchronized",
        "state",
        guards=("complete_file_hash_matches", "ownership_markers_valid"),
        recovery_behavior=RecoveryBehavior.ATOMIC_STATE_REPLACE,
        conditions=ALL_CONDITIONS,
        internal_only=True,
    ),
    _spec(
        "request_phase_review",
        Role.ALI_APPROVAL_CHANNEL,
        [Stage.CONCEPTS],
        "phase_review_requested",
        "state",
        "learn",
        guards=("current_learner_content_recorded",),
        recovery_behavior=RecoveryBehavior.TWO_FILE_TRANSACTION,
    ),
    _spec(
        "record_phase_review",
        Role.HERMES_CONTROLLER,
        [Stage.CONCEPTS],
        "phase_review_recorded",
        "object",
        "state",
        "learn",
        guards=("all_questions_disposed", "exact_learner_hash_reviewed"),
        recovery_behavior=RecoveryBehavior.CONTENT_OBJECT_THEN_TWO_FILE,
    ),
    _spec(
        "advance_phase",
        Role.DETERMINISTIC_CORE,
        [Stage.CONCEPTS],
        "phase_advanced",
        "state",
        "learn",
        guards=("review_verdict_allows_advancement", "next_phase_support_current"),
        recovery_behavior=RecoveryBehavior.TWO_FILE_TRANSACTION,
        internal_only=True,
    ),
    _spec(
        "approve_capstone_contract",
        Role.ALI_APPROVAL_CHANNEL,
        [Stage.CONCEPTS, Stage.CAPSTONE],
        "capstone_contract_approved",
        "state",
        "learn",
        guards=(
            "exact_proposal_hash",
            "prerequisite_phases_passed",
            "user_origin_reference_present",
        ),
        recovery_behavior=RecoveryBehavior.TWO_FILE_TRANSACTION,
    ),
    _spec(
        "record_session_close",
        Role.HERMES_CONTROLLER,
        ALL_STAGES,
        "session_closed",
        "object",
        "state",
        "learn",
        guards=("current_hashes_consistent", "state_consistent"),
        recovery_behavior=RecoveryBehavior.CONTENT_OBJECT_THEN_TWO_FILE,
        conditions=ALL_CONDITIONS,
        terminal_allowed=True,
    ),
    _spec(
        "approve_closeout",
        Role.ALI_APPROVAL_CHANNEL,
        [Stage.CLOSEOUT],
        "closeout_approved",
        "state",
        "learn",
        guards=(
            "exact_outcome_hash",
            "exact_field_brief_hash",
            "user_origin_reference_present",
        ),
        recovery_behavior=RecoveryBehavior.TWO_FILE_TRANSACTION,
    ),
    _spec(
        "archive_copy",
        Role.ALI_APPROVAL_CHANNEL,
        [Stage.CLOSEOUT],
        "archive_copied",
        "state",
        guards=(
            "terminal_outcome_committed",
            "exact_manifest_hash",
            "user_origin_reference_present",
        ),
        recovery_behavior=RecoveryBehavior.VERIFIED_ARCHIVE_COPY,
        conditions=(),
        terminal_allowed=True,
    ),
)


def _build_registry(specs: Iterable[CommandSpec]) -> Mapping[str, CommandSpec]:
    registry: dict[str, CommandSpec] = {}
    for spec in specs:
        if spec.name in registry:
            raise RuntimeError(f"duplicate command registration: {spec.name}")
        registry[spec.name] = spec
    return MappingProxyType(registry)


COMMAND_REGISTRY: Final[Mapping[str, CommandSpec]] = _build_registry(_COMMANDS)


def command_spec(name: str) -> CommandSpec:
    """Resolve a command or raise a stable, non-mutating lookup error."""

    try:
        return COMMAND_REGISTRY[name]
    except KeyError as exc:
        raise UnknownCommandError(name) from exc


class UnknownCommandError(ValueError):
    def __init__(self, command: str) -> None:
        super().__init__(f"unknown command: {command}")
        self.command = command
