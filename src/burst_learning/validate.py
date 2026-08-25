"""Pure, deterministic workflow gates for Burst Learning v2.

The persisted :class:`~burst_learning.models.BurstState` deliberately contains
compact references rather than lesson prose, phase packets, or archive
manifests.  Gates therefore receive those immutable objects as
``BoundArtifact`` values.  A bound artifact is accepted only when the hash of
its canonical JSON payload equals its declared content hash; gates then bind
that hash to the appropriate state approval or receipt where one exists.

This module performs no filesystem, network, clock, or model operations.  In
particular, current/live freshness is checked only against an explicit
``as_of`` supplied by the caller.  Semantic adapters return explicit receipts;
the deterministic validator checks their binding and verdict but never tries
to infer semantics from prose.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import PurePosixPath
import re
from types import MappingProxyType
from typing import Any, Final

from .models import (
    ArchiveStatus,
    BurstState,
    IntakeStatus,
    Outcome,
    Phase,
    PhaseStatus,
    ProjectType,
    ResourceReceipt,
    ResourceRole,
    ResourceVerdict,
    RevisionStatus,
    StateValidationError,
    TemporalClass,
)
from .store import SerializationError, canonical_json_hash


SEMANTIC_BOUNDARY: Final[str] = (
    "Structural PASS does not prove pedagogical fit, source truth, learner "
    "understanding, or artifact quality."
)

_HASH_RE: Final = re.compile(r"^[a-f0-9]{64}$")
_EMPTY_MAPPING: Final[Mapping[str, "BoundArtifact"]] = MappingProxyType({})
_ACTIVE_PHASE_STATUSES: Final = frozenset(
    {
        PhaseStatus.ACTIVE,
        PhaseStatus.REVIEW_REQUESTED,
        PhaseStatus.REVISION_REQUESTED,
    }
)


class Gate(StrEnum):
    """The six public PRD gates plus the shared state-integrity gate."""

    STATE = "state"
    PLAN = "plan"
    RESOURCES = "resources"
    PHASE = "phase"
    CAPSTONE = "capstone"
    CLOSEOUT = "closeout"
    ARCHIVE = "archive"


class EnforcementClass(StrEnum):
    """Normative enforcement classifications from PRD section 6.7."""

    CORE_ENFORCED = "CORE_ENFORCED"
    SANDBOX_ENFORCED = "SANDBOX_ENFORCED"
    SEMANTIC_REVIEW = "SEMANTIC_REVIEW"
    UX_PROMISE = "UX_PROMISE"


@dataclass(frozen=True, slots=True)
class BoundArtifact:
    """An immutable-object payload accompanied by its expected SHA-256 hash.

    The class itself does not claim the mapping came from trusted storage.
    Every gate recomputes the canonical hash, and authority is established
    separately by matching the hash to state or another already-bound packet.
    """

    content_hash: str
    payload: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class ValidationIssue:
    """One stable, machine-readable reason a gate did not pass."""

    code: str
    message: str
    classification: EnforcementClass
    path: str = "$"
    blocking: bool = True

    def to_dict(self) -> dict[str, object]:
        return {
            "code": self.code,
            "message": self.message,
            "classification": self.classification.value,
            "path": self.path,
            "blocking": self.blocking,
        }


@dataclass(frozen=True, slots=True)
class ValidationResult:
    """Structured result returned by every validation entry point."""

    gate: Gate
    issues: tuple[ValidationIssue, ...] = ()
    semantic_boundary: str = SEMANTIC_BOUNDARY

    @property
    def passed(self) -> bool:
        return not any(issue.blocking for issue in self.issues)

    def to_dict(self) -> dict[str, object]:
        return {
            "gate": self.gate.value,
            "passed": self.passed,
            "semantic_boundary": self.semantic_boundary,
            "issues": [issue.to_dict() for issue in self.issues],
        }


@dataclass(frozen=True, slots=True)
class ValidationInputs:
    """Hash-bound, in-memory inputs that do not belong in compact state.

    ``resource_checks`` and ``primer_packets`` are keyed by resource ID.  All
    receipt sequences may be in any order; their payload IDs establish their
    subjects.  ``as_of`` is mandatory when a resource gate covers a
    current/live outcome.
    """

    plan: BoundArtifact | None = None
    resource_checks: Mapping[str, BoundArtifact] = _EMPTY_MAPPING
    resource_semantic_reviews: tuple[BoundArtifact, ...] = ()
    primer_packets: Mapping[str, BoundArtifact] = _EMPTY_MAPPING
    phase_packet: BoundArtifact | None = None
    phase_answerability: BoundArtifact | None = None
    capstone_contract: BoundArtifact | None = None
    capstone_receipts: tuple[BoundArtifact, ...] = ()
    closeout_packet: BoundArtifact | None = None
    closeout_review: BoundArtifact | None = None
    field_brief: BoundArtifact | None = None
    archive_manifest: BoundArtifact | None = None
    archive_copy_receipt: BoundArtifact | None = None
    as_of: str | datetime | None = None


@dataclass(slots=True)
class _Collector:
    gate: Gate
    issues: list[ValidationIssue] = field(default_factory=list)

    def add(
        self,
        code: str,
        message: str,
        *,
        path: str = "$",
        classification: EnforcementClass = EnforcementClass.CORE_ENFORCED,
        blocking: bool = True,
    ) -> None:
        self.issues.append(
            ValidationIssue(
                code=code,
                message=message,
                classification=classification,
                path=path,
                blocking=blocking,
            )
        )

    def result(self) -> ValidationResult:
        return ValidationResult(self.gate, tuple(self.issues))


@dataclass(frozen=True, slots=True)
class _PlanFacts:
    payload: Mapping[str, Any]
    phases: Mapping[str, Mapping[str, Any]]
    outcomes: Mapping[str, Mapping[str, Any]]
    capstone_prerequisites: frozenset[str]
    envelope_hash: str | None


def _is_sequence(value: object) -> bool:
    return isinstance(value, Sequence) and not isinstance(
        value, (str, bytes, bytearray, memoryview)
    )


def _is_nonempty_string(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _valid_hash(value: object) -> bool:
    return isinstance(value, str) and _HASH_RE.fullmatch(value) is not None


def _strings(value: object) -> tuple[str, ...] | None:
    if not _is_sequence(value) or any(not _is_nonempty_string(item) for item in value):
        return None
    return tuple(value)  # type: ignore[arg-type]


def _mapping(value: object) -> Mapping[str, Any] | None:
    if not isinstance(value, Mapping) or any(not isinstance(key, str) for key in value):
        return None
    return value


def _artifact_payload(
    collector: _Collector,
    artifact: BoundArtifact | None,
    *,
    code_prefix: str,
    path: str,
    expected_hash: str | None = None,
) -> Mapping[str, Any] | None:
    if artifact is None:
        collector.add(
            f"{code_prefix}.missing",
            f"A hash-bound {code_prefix.replace('_', ' ')} is required.",
            path=path,
        )
        return None
    if not isinstance(artifact, BoundArtifact):
        collector.add(
            f"{code_prefix}.type",
            "The external object must be supplied as BoundArtifact.",
            path=path,
        )
        return None
    if not _valid_hash(artifact.content_hash):
        collector.add(
            f"{code_prefix}.hash_format",
            "The bound object hash must be a lowercase SHA-256 digest.",
            path=f"{path}.content_hash",
        )
        return None
    payload = _mapping(artifact.payload)
    if payload is None:
        collector.add(
            f"{code_prefix}.payload_type",
            "The bound object payload must be a string-keyed mapping.",
            path=f"{path}.payload",
        )
        return None
    try:
        actual_hash = canonical_json_hash(payload)
    except SerializationError as exc:
        collector.add(
            f"{code_prefix}.not_canonical_json",
            f"The bound payload is not canonical-JSON compatible: {exc}",
            path=f"{path}.payload",
        )
        return None
    if actual_hash != artifact.content_hash:
        collector.add(
            f"{code_prefix}.hash_mismatch",
            "The canonical payload hash does not match the bound content hash.",
            path=path,
        )
    if expected_hash is not None and artifact.content_hash != expected_hash:
        collector.add(
            f"{code_prefix}.approval_hash_mismatch",
            "The object hash does not match the exact hash recorded by state.",
            path=f"{path}.content_hash",
        )
    return payload


def _recorded_object(state: BurstState, command: str, digest: str) -> bool:
    return any(
        event.command == command and digest in event.object_ids for event in state.events
    )


def _parse_timestamp(value: object) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(UTC)


def _add_state_integrity(collector: _Collector, state: BurstState) -> None:
    if not isinstance(state, BurstState):
        collector.add(
            "state.type",
            "Validation requires an already-parsed BurstState.",
            path="$",
        )
        return
    # BurstState construction already applies the normative JSON Schema.  Run
    # its in-memory cross-record checks again without reopening the schema so
    # this validation layer remains a function of supplied values only.
    try:
        state._validate_invariants()
    except StateValidationError as exc:
        for index, message in enumerate(exc.errors):
            collector.add(
                "state.schema_or_invariant",
                message,
                path=f"$.state_errors[{index}]",
            )
        return

    phase_by_id = {phase.id: phase for phase in state.phases}
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(phase_id: str) -> bool:
        if phase_id in visiting:
            return True
        if phase_id in visited:
            return False
        visiting.add(phase_id)
        phase = phase_by_id[phase_id]
        cyclic = any(visit(prerequisite) for prerequisite in phase.prerequisite_phase_ids)
        visiting.remove(phase_id)
        visited.add(phase_id)
        return cyclic

    if any(visit(phase_id) for phase_id in phase_by_id if phase_id not in visited):
        collector.add(
            "state.phase_prerequisite_cycle",
            "Phase prerequisites must form an acyclic graph.",
            path="$.phases",
        )

    event_times = [_parse_timestamp(event.timestamp) for event in state.events]
    if all(value is not None for value in event_times):
        concrete = [value for value in event_times if value is not None]
        if concrete != sorted(concrete):
            collector.add(
                "state.event_time_regression",
                "Committed event timestamps must be nondecreasing.",
                path="$.events",
            )
        updated = _parse_timestamp(state.updated_at)
        if concrete and updated is not None and updated < concrete[-1]:
            collector.add(
                "state.updated_before_event",
                "updated_at cannot precede the final committed event.",
                path="$.updated_at",
            )

    resource_ids = {resource.id for resource in state.resources}
    for index, resource in enumerate(state.resources):
        if (
            resource.predecessor_resource_id is not None
            and resource.predecessor_resource_id not in resource_ids
        ):
            collector.add(
                "state.unknown_resource_predecessor",
                f"Resource {resource.id!r} references an unknown predecessor.",
                path=f"$.resources[{index}].predecessor_resource_id",
            )

    if state.archive_status is ArchiveStatus.ARCHIVED_COPY and not any(
        event.command == "archive_copy" for event in state.events
    ):
        collector.add(
            "state.archive_event_missing",
            "archived_copy requires a committed archive_copy event.",
            path="$.archive_status",
        )


def validate_state_integrity(state: BurstState) -> ValidationResult:
    """Validate in-memory schema/model facts shared by every gate."""

    collector = _Collector(Gate.STATE)
    _add_state_integrity(collector, state)
    return collector.result()


def _base_collector(gate: Gate, state: BurstState) -> _Collector:
    collector = _Collector(gate)
    _add_state_integrity(collector, state)
    return collector


def _plan_facts(
    collector: _Collector,
    state: BurstState,
    plan: BoundArtifact | None,
    *,
    enforce_full_policy: bool,
) -> _PlanFacts | None:
    if state.approved_plan is None:
        collector.add(
            "plan.approval_missing",
            "An exact approved plan reference is required.",
            path="$.approved_plan",
        )
        expected_hash = None
    else:
        expected_hash = state.approved_plan.content_hash

    payload = _artifact_payload(
        collector,
        plan,
        code_prefix="plan_object",
        path="$.inputs.plan",
        expected_hash=expected_hash,
    )
    if payload is None:
        return None

    if state.approved_plan is not None:
        if payload.get("proposal_id") != state.approved_plan.proposal_id:
            collector.add(
                "plan.proposal_id_mismatch",
                "The plan object does not identify the approved proposal.",
                path="$.inputs.plan.payload.proposal_id",
            )
        approved_revision = next(
            (
                revision
                for revision in state.plan_revisions
                if revision.status is RevisionStatus.APPROVED
            ),
            None,
        )
        if approved_revision is None:
            collector.add(
                "plan.approved_revision_missing",
                "State must contain exactly one approved immutable plan revision.",
                path="$.plan_revisions",
            )

    raw_phases = payload.get("phases")
    if not _is_sequence(raw_phases):
        collector.add(
            "plan.phases_type",
            "The approved plan must contain an ordered phases array.",
            path="$.inputs.plan.payload.phases",
        )
        return _PlanFacts(payload, {}, {}, frozenset(), None)

    phases: dict[str, Mapping[str, Any]] = {}
    outcomes: dict[str, Mapping[str, Any]] = {}
    for phase_index, raw_phase in enumerate(raw_phases):
        phase_path = f"$.inputs.plan.payload.phases[{phase_index}]"
        phase = _mapping(raw_phase)
        if phase is None:
            collector.add(
                "plan.phase_type",
                "Every planned phase must be a mapping.",
                path=phase_path,
            )
            continue
        phase_id = phase.get("id")
        if not _is_nonempty_string(phase_id):
            collector.add(
                "plan.phase_id_missing",
                "Every planned phase requires an ID.",
                path=f"{phase_path}.id",
            )
            continue
        assert isinstance(phase_id, str)
        if phase_id in phases:
            collector.add(
                "plan.duplicate_phase_id",
                f"Planned phase ID {phase_id!r} is duplicated.",
                path=f"{phase_path}.id",
            )
            continue
        phases[phase_id] = phase

        raw_outcomes = phase.get("outcomes")
        if not _is_sequence(raw_outcomes):
            collector.add(
                "plan.outcomes_type",
                f"Phase {phase_id!r} must contain an outcomes array.",
                path=f"{phase_path}.outcomes",
            )
            continue
        if enforce_full_policy and not 1 <= len(raw_outcomes) <= 3:
            collector.add(
                "plan.outcome_count",
                f"Phase {phase_id!r} must contain one to three outcomes.",
                path=f"{phase_path}.outcomes",
            )
        for outcome_index, raw_outcome in enumerate(raw_outcomes):
            outcome_path = f"{phase_path}.outcomes[{outcome_index}]"
            outcome = _mapping(raw_outcome)
            if outcome is None:
                collector.add(
                    "plan.outcome_type",
                    "Every planned outcome must be a mapping.",
                    path=outcome_path,
                )
                continue
            outcome_id = outcome.get("id")
            if not _is_nonempty_string(outcome_id):
                collector.add(
                    "plan.outcome_id_missing",
                    "Every planned outcome requires an ID.",
                    path=f"{outcome_path}.id",
                )
                continue
            assert isinstance(outcome_id, str)
            if outcome_id in outcomes:
                collector.add(
                    "plan.duplicate_outcome_id",
                    f"Planned outcome ID {outcome_id!r} is duplicated.",
                    path=f"{outcome_path}.id",
                )
                continue
            outcomes[outcome_id] = outcome
            if not _valid_hash(outcome.get("content_hash")):
                collector.add(
                    "plan.outcome_hash_missing",
                    f"Outcome {outcome_id!r} requires an exact content hash.",
                    path=f"{outcome_path}.content_hash",
                )
            if outcome.get("resource_role") not in {item.value for item in ResourceRole}:
                collector.add(
                    "plan.resource_role_missing",
                    f"Outcome {outcome_id!r} requires a valid resource role.",
                    path=f"{outcome_path}.resource_role",
                )
            temporal = outcome.get("temporal_class")
            if temporal not in {item.value for item in TemporalClass}:
                collector.add(
                    "plan.temporal_policy_missing",
                    f"Outcome {outcome_id!r} requires a valid temporal class.",
                    path=f"{outcome_path}.temporal_class",
                )
            budget = outcome.get("freshness_budget_days")
            if temporal in {TemporalClass.CURRENT.value, TemporalClass.LIVE.value} and (
                not isinstance(budget, int) or isinstance(budget, bool) or budget < 0
            ):
                collector.add(
                    "plan.freshness_budget_missing",
                    f"Current/live outcome {outcome_id!r} requires a nonnegative freshness budget.",
                    path=f"{outcome_path}.freshness_budget_days",
                )
            elif budget is not None and (
                not isinstance(budget, int) or isinstance(budget, bool) or budget < 0
            ):
                collector.add(
                    "plan.freshness_budget_invalid",
                    f"Outcome {outcome_id!r} has an invalid freshness budget.",
                    path=f"{outcome_path}.freshness_budget_days",
                )

    if enforce_full_policy and not 2 <= len(phases) <= 5:
        exception = _mapping(payload.get("phase_count_exception"))
        exception_valid = (
            exception is not None
            and exception.get("phase_count") == len(phases)
            and _is_nonempty_string(exception.get("reason"))
        )
        if not exception_valid:
            collector.add(
                "plan.phase_count",
                "A plan requires two to five concept phases or an explicit, hash-bound exception.",
                path="$.inputs.plan.payload.phases",
            )

    phase_ids = set(phases)
    for phase_id, phase in phases.items():
        prerequisites = _strings(phase.get("prerequisite_phase_ids"))
        if prerequisites is None:
            collector.add(
                "plan.prerequisites_type",
                f"Phase {phase_id!r} requires a prerequisite_phase_ids array.",
                path=f"$.inputs.plan.payload.phases[{phase_id!r}].prerequisite_phase_ids",
            )
            continue
        unknown = set(prerequisites) - phase_ids
        if phase_id in prerequisites or unknown:
            collector.add(
                "plan.prerequisite_mapping",
                f"Phase {phase_id!r} has self or unknown prerequisite IDs: {sorted(unknown | ({phase_id} & set(prerequisites)))!r}.",
                path=f"$.inputs.plan.payload.phases[{phase_id!r}].prerequisite_phase_ids",
            )

    visiting: set[str] = set()
    visited: set[str] = set()

    def plan_cycle(phase_id: str) -> bool:
        if phase_id in visiting:
            return True
        if phase_id in visited:
            return False
        visiting.add(phase_id)
        prerequisites = _strings(phases[phase_id].get("prerequisite_phase_ids")) or ()
        cyclic = any(
            prerequisite in phases and plan_cycle(prerequisite)
            for prerequisite in prerequisites
        )
        visiting.remove(phase_id)
        visited.add(phase_id)
        return cyclic

    if any(plan_cycle(phase_id) for phase_id in phases if phase_id not in visited):
        collector.add(
            "plan.prerequisite_cycle",
            "Planned phase prerequisites must be acyclic.",
            path="$.inputs.plan.payload.phases",
        )

    capstone_prerequisites: set[str] = set()
    raw_capstone = payload.get("capstone_outcomes")
    if not _is_sequence(raw_capstone):
        # The production plan object uses one provisional capstone mapping;
        # the alternate plural form remains useful for future multi-outcome
        # plans and deterministic fixtures.
        singular_capstone = _mapping(payload.get("capstone"))
        if singular_capstone is not None:
            raw_capstone = (
                {
                    "id": "capstone",
                    "prerequisite_phase_ids": singular_capstone.get(
                        "prerequisite_phase_ids"
                    ),
                },
            )
    if state.project.type is not ProjectType.NONE:
        if not _is_sequence(raw_capstone) or not raw_capstone:
            collector.add(
                "plan.capstone_outcome_missing",
                "A project plan requires at least one capstone outcome mapping.",
                path="$.inputs.plan.payload.capstone_outcomes",
            )
        else:
            seen_capstone_ids: set[str] = set()
            for index, raw_mapping in enumerate(raw_capstone):
                mapping = _mapping(raw_mapping)
                path = f"$.inputs.plan.payload.capstone_outcomes[{index}]"
                if mapping is None or not _is_nonempty_string(mapping.get("id")):
                    collector.add(
                        "plan.capstone_outcome_invalid",
                        "Each capstone outcome requires an ID and prerequisite mapping.",
                        path=path,
                    )
                    continue
                capstone_id = mapping["id"]
                assert isinstance(capstone_id, str)
                prerequisites = _strings(mapping.get("prerequisite_phase_ids"))
                if capstone_id in seen_capstone_ids:
                    collector.add(
                        "plan.duplicate_capstone_outcome",
                        f"Capstone outcome ID {capstone_id!r} is duplicated.",
                        path=f"{path}.id",
                    )
                seen_capstone_ids.add(capstone_id)
                if not prerequisites:
                    collector.add(
                        "plan.capstone_prerequisite_missing",
                        f"Capstone outcome {capstone_id!r} must map to prerequisite phases.",
                        path=f"{path}.prerequisite_phase_ids",
                    )
                    continue
                unknown = set(prerequisites) - phase_ids
                if unknown:
                    collector.add(
                        "plan.capstone_prerequisite_unknown",
                        f"Capstone outcome {capstone_id!r} maps to unknown phases: {sorted(unknown)!r}.",
                        path=f"{path}.prerequisite_phase_ids",
                    )
                capstone_prerequisites.update(prerequisites)

    envelope = _mapping(payload.get("approval_envelope"))
    envelope_hash = canonical_json_hash(envelope) if envelope is not None else None
    if enforce_full_policy and envelope is None:
        collector.add(
            "plan.approval_envelope_missing",
            "The approved plan must contain its immutable resource-substitution envelope.",
            path="$.inputs.plan.payload.approval_envelope",
        )
    elif enforce_full_policy and envelope is not None:
        declared_outcome_hashes = _mapping(envelope.get("outcome_hashes"))
        expected_outcome_hashes = {
            outcome_id: outcome.get("content_hash")
            for outcome_id, outcome in outcomes.items()
        }
        if (
            declared_outcome_hashes is None
            or dict(declared_outcome_hashes) != expected_outcome_hashes
        ):
            collector.add(
                "plan.approval_envelope_outcomes_mismatch",
                "The approval envelope must bind every planned outcome hash exactly.",
                path="$.inputs.plan.payload.approval_envelope.outcome_hashes",
            )
        workload = envelope.get("phase_workload_minutes")
        if _is_sequence(workload):
            workload_valid = (
                len(workload) == 2
                and all(
                    isinstance(value, int)
                    and not isinstance(value, bool)
                    and value >= 0
                    for value in workload
                )
                and workload[0] <= workload[1]
            )
        else:
            workload_mapping = _mapping(envelope.get("workload_minutes"))
            workload_valid = (
                workload_mapping is not None
                and all(
                    isinstance(workload_mapping.get(key), int)
                    and not isinstance(workload_mapping.get(key), bool)
                    and workload_mapping[key] >= 0
                    for key in ("min_per_phase", "max_per_phase", "total_max")
                )
                and workload_mapping["min_per_phase"]
                <= workload_mapping["max_per_phase"]
            )
        access_policy = envelope.get("access_policy")
        privacy_policy = envelope.get("privacy_policy")
        access_mapping = _mapping(access_policy)
        privacy_mapping = _mapping(privacy_policy)
        paid_and_authenticated_explicit = isinstance(
            envelope.get("paid_authenticated_sources"), bool
        ) or (
            access_mapping is not None
            and isinstance(access_mapping.get("allow_paid"), bool)
            and isinstance(access_mapping.get("allow_authenticated"), bool)
        )
        constraints = envelope.get("capstone_constraints")
        required_envelope_facts = {
            "depth": _is_nonempty_string(
                envelope.get("depth", envelope.get("depth_boundary"))
            ),
            "phase_workload_minutes": workload_valid,
            "capstone_constraints": bool(_strings(constraints))
            or bool(_mapping(constraints)),
            "temporal_policies": _mapping(envelope.get("temporal_policies")) is not None,
            "access_policy": _is_nonempty_string(access_policy)
            or access_mapping is not None,
            "privacy_policy": _is_nonempty_string(privacy_policy)
            or privacy_mapping is not None,
            "paid_authenticated_sources": paid_and_authenticated_explicit,
        }
        for key, valid in required_envelope_facts.items():
            if not valid:
                collector.add(
                    "plan.approval_envelope_incomplete",
                    f"The immutable approval envelope requires a valid {key.replace('_', ' ')} fact.",
                    path=f"$.inputs.plan.payload.approval_envelope.{key}",
                )

    return _PlanFacts(
        payload=payload,
        phases=MappingProxyType(phases),
        outcomes=MappingProxyType(outcomes),
        capstone_prerequisites=frozenset(capstone_prerequisites),
        envelope_hash=envelope_hash,
    )


def _compare_state_to_plan(
    collector: _Collector,
    state: BurstState,
    facts: _PlanFacts,
    *,
    require_all_outcomes: bool,
) -> None:
    state_outcomes = {
        outcome.id: outcome for phase in state.phases for outcome in phase.outcomes
    }
    for phase_index, phase in enumerate(state.phases):
        planned_phase = facts.phases.get(phase.id)
        if planned_phase is None:
            collector.add(
                "plan.unapproved_phase",
                f"State phase {phase.id!r} is not present in the approved plan.",
                path=f"$.phases[{phase_index}]",
            )
            continue
        raw_outcomes = planned_phase.get("outcomes")
        planned_outcomes: dict[object, Mapping[str, Any]] = {}
        if _is_sequence(raw_outcomes):
            for raw_outcome in raw_outcomes:
                planned_outcome = _mapping(raw_outcome)
                if planned_outcome is not None:
                    planned_outcomes[planned_outcome.get("id")] = planned_outcome
        state_ids = {outcome.id for outcome in phase.outcomes}
        if state_ids != {key for key in planned_outcomes if isinstance(key, str)}:
            collector.add(
                "plan.phase_outcomes_changed",
                f"State phase {phase.id!r} does not contain the exact approved outcomes.",
                path=f"$.phases[{phase_index}].outcomes",
            )

    for outcome_id, outcome in state_outcomes.items():
        planned = facts.outcomes.get(outcome_id)
        if planned is None:
            continue
        actual = (
            outcome.content_hash,
            outcome.resource_role.value,
            outcome.temporal_class.value,
            outcome.freshness_budget_days,
        )
        expected = (
            planned.get("content_hash"),
            planned.get("resource_role"),
            planned.get("temporal_class"),
            planned.get("freshness_budget_days"),
        )
        if actual != expected:
            collector.add(
                "plan.outcome_policy_changed",
                f"Outcome {outcome_id!r} no longer matches its approved hash and temporal policy.",
                path=f"$.outcomes[{outcome_id!r}]",
            )

    if require_all_outcomes:
        missing = set(facts.outcomes) - set(state_outcomes)
        if missing:
            collector.add(
                "plan.outcomes_not_materialized",
                f"State is missing approved outcomes required by this gate: {sorted(missing)!r}.",
                path="$.phases",
            )


def validate_plan(
    state: BurstState, *, plan: BoundArtifact | None = None
) -> ValidationResult:
    """Validate confirmed intake, exact plan approval, and roadmap policy."""

    collector = _base_collector(Gate.PLAN, state)
    if state.intake is None or state.intake.status is not IntakeStatus.CONFIRMED:
        collector.add(
            "plan.intake_unconfirmed",
            "Plan progression requires a confirmed intake interpretation.",
            path="$.intake",
        )
    if state.outcome is None and not _is_nonempty_string(state.next_action):
        collector.add(
            "plan.next_action_missing",
            "A nonterminal plan requires one exact next action.",
            path="$.next_action",
        )

    facts = _plan_facts(collector, state, plan, enforce_full_policy=True)
    if facts is not None:
        _compare_state_to_plan(collector, state, facts, require_all_outcomes=False)

    last_resource_pass = 0
    last_release = 0
    for event in state.events:
        if event.command == "pass_resource_gate":
            last_resource_pass = event.seq
        elif event.command == "release_phase":
            if last_resource_pass <= last_release:
                collector.add(
                    "plan.phase_released_without_resource_pass",
                    "Every phase release must follow a newer deterministic resource-gate pass.",
                    path=f"$.events[{event.seq - 1}]",
                )
            last_release = event.seq
    return collector.result()


def _resource_check_payload(
    collector: _Collector,
    state: BurstState,
    resource: ResourceReceipt,
    check: BoundArtifact | None,
    envelope_hash: str | None,
    *,
    path: str,
) -> Mapping[str, Any] | None:
    payload = _artifact_payload(
        collector,
        check,
        code_prefix="resource_check",
        path=path,
    )
    if payload is None or check is None:
        return payload
    if not _recorded_object(state, "record_resource_check", check.content_hash):
        collector.add(
            "resource.check_not_recorded",
            f"Resource check for {resource.id!r} is not bound to a committed resource-check event.",
            path=path,
        )
    expected_values = {
        "kind": "resource_check",
        "resource_id": resource.id,
        "observed_at": resource.observed_at,
        "final_url": resource.final_url,
        "content_fingerprint": resource.content_fingerprint,
    }
    for key, expected in expected_values.items():
        if payload.get(key) != expected:
            collector.add(
                "resource.check_state_mismatch",
                f"Resource check field {key!r} does not match compact state for {resource.id!r}.",
                path=f"{path}.payload.{key}",
            )
    required_true = (
        "exact_locator_verified",
        "access_policy_passed",
    )
    for key in required_true:
        if payload.get(key) is not True:
            collector.add(
                f"resource.{key}",
                f"Resource {resource.id!r} requires {key.replace('_', ' ')}.",
                path=f"{path}.payload.{key}",
            )
    if payload.get("paywall_or_login_required") is not False:
        collector.add(
            "resource.paywall_or_login",
            f"Resource {resource.id!r} cannot require an unapproved paywall or login.",
            path=f"{path}.payload.paywall_or_login_required",
        )
    if payload.get("generic_redirect") is not False:
        collector.add(
            "resource.generic_redirect",
            f"Resource {resource.id!r} did not pass the generic-redirect check.",
            path=f"{path}.payload.generic_redirect",
        )
    linked_required = payload.get("linked_asset_required")
    if not isinstance(linked_required, bool):
        collector.add(
            "resource.linked_asset_fact_missing",
            f"Resource {resource.id!r} must explicitly classify linked-asset access.",
            path=f"{path}.payload.linked_asset_required",
        )
    elif linked_required and payload.get("linked_asset_access_passed") is not True:
        collector.add(
            "resource.linked_asset_inaccessible",
            f"The assigned linked asset for resource {resource.id!r} was not accessible.",
            path=f"{path}.payload.linked_asset_access_passed",
        )

    if envelope_hash is None or payload.get("approval_envelope_hash") != envelope_hash:
        collector.add(
            "resource.approval_envelope_mismatch",
            f"Resource {resource.id!r} is not bound to the exact approved substitution envelope.",
            path=f"{path}.payload.approval_envelope_hash",
        )
    if resource.predecessor_resource_id is not None:
        if not _is_nonempty_string(resource.replacement_reason):
            collector.add(
                "resource.replacement_reason_missing",
                f"Replacement resource {resource.id!r} requires a reason.",
                path="$.resources",
            )
        if (
            payload.get("replacement_envelope_match") is not True
            or payload.get("material_change") is not False
            or payload.get("materiality_ambiguous") is not False
        ):
            collector.add(
                "resource.replacement_outside_envelope",
                f"Replacement resource {resource.id!r} is material, ambiguous, or outside the approved envelope.",
                path=path,
            )
    return payload


def _semantic_resource_reviews(
    collector: _Collector,
    state: BurstState,
    reviews: Sequence[BoundArtifact],
) -> Mapping[tuple[str, str], Mapping[str, Any]]:
    indexed: dict[tuple[str, str], Mapping[str, Any]] = {}
    for index, review in enumerate(reviews):
        path = f"$.inputs.resource_semantic_reviews[{index}]"
        payload = _artifact_payload(
            collector,
            review,
            code_prefix="resource_semantic_review",
            path=path,
        )
        if payload is None:
            continue
        if not _recorded_object(state, "record_semantic_support", review.content_hash):
            collector.add(
                "resource.semantic_review_not_recorded",
                "A semantic support receipt must be bound to record_semantic_support.",
                path=path,
            )
        resource_id = payload.get("resource_id")
        outcome_id = payload.get("outcome_id")
        if (
            payload.get("kind") != "resource_support"
            or not _is_nonempty_string(resource_id)
            or not _is_nonempty_string(outcome_id)
        ):
            collector.add(
                "resource.semantic_review_subject_missing",
                "A resource semantic receipt requires kind, resource_id, and outcome_id.",
                path=path,
                classification=EnforcementClass.SEMANTIC_REVIEW,
            )
            continue
        assert isinstance(resource_id, str) and isinstance(outcome_id, str)
        key = (resource_id, outcome_id)
        if key in indexed:
            collector.add(
                "resource.duplicate_semantic_review",
                f"Semantic support receipt for {key!r} is duplicated.",
                path=path,
            )
        indexed[key] = payload
    return MappingProxyType(indexed)


def _validate_primer(
    collector: _Collector,
    resource: ResourceReceipt,
    primer: BoundArtifact | None,
    *,
    path: str,
) -> None:
    payload = _artifact_payload(
        collector,
        primer,
        code_prefix="primer_packet",
        path=path,
        expected_hash=resource.primer_hash,
    )
    if payload is None:
        return
    if payload.get("kind") != "hermes_generated_primer":
        collector.add(
            "resource.primer_label_missing",
            "A generated primer must carry the structured Hermes-generated-primer label.",
            path=f"{path}.payload.kind",
        )
    if payload.get("resource_id") != resource.id:
        collector.add(
            "resource.primer_resource_mismatch",
            "The primer packet is bound to a different resource.",
            path=f"{path}.payload.resource_id",
        )
    if payload.get("teaching_only") is not True or resource.role is not ResourceRole.TEACHING:
        collector.add(
            "resource.primer_not_teaching_only",
            "A generated primer is permitted only as a teaching resource.",
            path=path,
        )
    if payload.get("bounded") is not True or not _strings(payload.get("limitations")):
        collector.add(
            "resource.primer_boundary_missing",
            "A generated primer requires explicit bounds and limitations.",
            path=path,
        )
    if _parse_timestamp(payload.get("as_of")) is None:
        collector.add(
            "resource.primer_date_missing",
            "A generated primer requires an explicit observation/as-of timestamp.",
            path=f"{path}.payload.as_of",
        )
    reading_minutes = payload.get("estimated_reading_minutes")
    if (
        not isinstance(reading_minutes, int)
        or isinstance(reading_minutes, bool)
        or reading_minutes <= 0
    ):
        collector.add(
            "resource.primer_reading_time_missing",
            "A generated primer requires a positive estimated reading time.",
            path=f"{path}.payload.estimated_reading_minutes",
        )
    packet_provenance = _strings(payload.get("provenance_ids"))
    if not packet_provenance or tuple(packet_provenance) != resource.provenance_ids:
        collector.add(
            "resource.primer_provenance_mismatch",
            "Primer provenance must be nonempty and match the compact receipt exactly.",
            path=f"{path}.payload.provenance_ids",
        )
    if not _strings(payload.get("source_links")):
        collector.add(
            "resource.primer_source_links_missing",
            "A generated primer requires explicit provenance links.",
            path=f"{path}.payload.source_links",
        )
    outcome_ids = _strings(payload.get("outcome_ids"))
    if outcome_ids is None or set(outcome_ids) != set(resource.supports_outcome_ids):
        collector.add(
            "resource.primer_outcome_mismatch",
            "The primer must identify exactly the outcomes in its compact receipt.",
            path=f"{path}.payload.outcome_ids",
        )
    if resource.temporal_class in {TemporalClass.CURRENT, TemporalClass.LIVE}:
        collector.add(
            "resource.primer_used_as_current_evidence",
            "A generated primer cannot satisfy a current or live evidence requirement.",
            path=path,
        )


def validate_resources(
    state: BurstState,
    *,
    plan: BoundArtifact | None = None,
    resource_checks: Mapping[str, BoundArtifact] = _EMPTY_MAPPING,
    semantic_reviews: Sequence[BoundArtifact] = (),
    primer_packets: Mapping[str, BoundArtifact] = _EMPTY_MAPPING,
    as_of: str | datetime | None = None,
) -> ValidationResult:
    """Validate deterministic source checks, freshness, and semantic receipts."""

    collector = _base_collector(Gate.RESOURCES, state)
    facts = _plan_facts(collector, state, plan, enforce_full_policy=False)
    if facts is None:
        return collector.result()
    # Resource validation is phase-local.  Future approved outcomes are not
    # materialized in compact state until their phase is ready to release, so
    # requiring every plan outcome here would make the documented deferred
    # phase lifecycle impossible.
    _compare_state_to_plan(collector, state, facts, require_all_outcomes=False)

    as_of_time = _parse_timestamp(as_of)
    reviews = _semantic_resource_reviews(collector, state, tuple(semantic_reviews))
    resource_by_id = {resource.id: resource for resource in state.resources}
    outcome_by_id = {
        outcome.id: outcome for phase in state.phases for outcome in phase.outcomes
    }
    required_resource_ids = {
        resource_id for phase in state.phases for resource_id in phase.resource_ids
    }
    supported: dict[str, list[ResourceReceipt]] = {
        outcome_id: [] for outcome_id in outcome_by_id
    }

    for resource_id in sorted(required_resource_ids):
        resource = resource_by_id.get(resource_id)
        if resource is None:
            collector.add(
                "resource.required_receipt_missing",
                f"Required resource {resource_id!r} has no compact receipt.",
                path="$.resources",
            )
            continue
        path = f"$.resources[{resource_id!r}]"
        if resource.verdict is not ResourceVerdict.PASS:
            collector.add(
                "resource.verdict_not_pass",
                f"Required resource {resource.id!r} has not passed deterministic checks.",
                path=f"{path}.verdict",
            )
        if not resource.content_inspected:
            collector.add(
                "resource.body_not_inspected",
                f"The actual body or linked asset for {resource.id!r} was not inspected.",
                path=f"{path}.content_inspected",
            )
        if not _is_nonempty_string(resource.locator):
            collector.add(
                "resource.locator_missing",
                f"Resource {resource.id!r} requires an exact support locator.",
                path=f"{path}.locator",
            )
        if not resource.does_not_support:
            collector.add(
                "resource.limitation_missing",
                f"Resource {resource.id!r} requires a does-not-support boundary.",
                path=f"{path}.does_not_support",
            )
        if resource.access_passed is not True or resource.human_readable is not True:
            collector.add(
                "resource.access_or_readability_failed",
                f"Resource {resource.id!r} is inaccessible or not human-readable.",
                path=path,
            )
        if resource.canonical_url is not None:
            if not _is_nonempty_string(resource.final_url):
                collector.add(
                    "resource.final_url_missing",
                    f"Network resource {resource.id!r} requires its final URL.",
                    path=f"{path}.final_url",
                )
            if resource.soft_404 is not False or not isinstance(resource.redirected, bool):
                collector.add(
                    "resource.url_checks_incomplete",
                    f"Resource {resource.id!r} requires explicit redirect and soft-404 results.",
                    path=path,
                )
        if resource.content_fingerprint is None and not any(
            (resource.etag, resource.last_modified)
        ):
            collector.add(
                "resource.change_detector_missing",
                f"Resource {resource.id!r} requires a fingerprint, ETag, or Last-Modified value.",
                path=path,
            )

        _resource_check_payload(
            collector,
            state,
            resource,
            resource_checks.get(resource.id),
            facts.envelope_hash,
            path=f"$.inputs.resource_checks[{resource.id!r}]",
        )

        if resource.primer_hash is not None:
            _validate_primer(
                collector,
                resource,
                primer_packets.get(resource.id),
                path=f"$.inputs.primer_packets[{resource.id!r}]",
            )

        observed = _parse_timestamp(resource.observed_at)
        if observed is None:
            collector.add(
                "resource.observed_at_invalid",
                f"Resource {resource.id!r} has an invalid observation timestamp.",
                path=f"{path}.observed_at",
            )
        elif as_of_time is not None and observed > as_of_time:
            collector.add(
                "resource.observed_in_future",
                f"Resource {resource.id!r} was observed after the validation timestamp.",
                path=f"{path}.observed_at",
            )

        if resource.temporal_class in {TemporalClass.CURRENT, TemporalClass.LIVE}:
            if as_of_time is None:
                collector.add(
                    "resource.as_of_missing",
                    "An explicit as_of timestamp is required for current/live freshness checks.",
                    path="$.inputs.as_of",
                )
            data_time = _parse_timestamp(resource.data_as_of)
            if data_time is None:
                collector.add(
                    "resource.underlying_data_date_missing",
                    f"Current/live resource {resource.id!r} requires its underlying data-as-of date.",
                    path=f"{path}.data_as_of",
                )
            budget = resource.freshness_budget_days
            if budget is None:
                collector.add(
                    "resource.freshness_budget_missing",
                    f"Current/live resource {resource.id!r} requires a freshness budget.",
                    path=f"{path}.freshness_budget_days",
                )
            if as_of_time is not None and data_time is not None and budget is not None:
                age_seconds = (as_of_time - data_time).total_seconds()
                if age_seconds < 0:
                    collector.add(
                        "resource.data_as_of_future",
                        f"Resource {resource.id!r} has a future underlying-data date.",
                        path=f"{path}.data_as_of",
                    )
                elif age_seconds > budget * 86_400:
                    collector.add(
                        "resource.stale",
                        f"Resource {resource.id!r} is outside its {budget}-day freshness budget.",
                        path=f"{path}.data_as_of",
                    )
        elif resource.temporal_class is TemporalClass.HISTORICAL and (
            resource.data_as_of is None and resource.published_at is None
        ):
            collector.add(
                "resource.historical_date_missing",
                f"Historical resource {resource.id!r} requires a publication or data-as-of date.",
                path=path,
            )

        for outcome_id in resource.supports_outcome_ids:
            outcome = outcome_by_id.get(outcome_id)
            if outcome is None:
                continue
            if (
                resource.role is not outcome.resource_role
                or resource.temporal_class is not outcome.temporal_class
                or resource.freshness_budget_days != outcome.freshness_budget_days
            ):
                collector.add(
                    "resource.outcome_policy_mismatch",
                    f"Resource {resource.id!r} does not match approved role/temporal policy for {outcome_id!r}.",
                    path=path,
                )
            review = reviews.get((resource.id, outcome_id))
            if review is None:
                collector.add(
                    "resource.semantic_review_missing",
                    f"Resource {resource.id!r} lacks semantic support review for outcome {outcome_id!r}.",
                    path=path,
                    classification=EnforcementClass.SEMANTIC_REVIEW,
                )
            else:
                expected_hash = facts.outcomes.get(outcome_id, {}).get("content_hash")
                if (
                    review.get("outcome_hash") != expected_hash
                    or review.get("resource_fingerprint") != resource.content_fingerprint
                ):
                    collector.add(
                        "resource.semantic_review_hash_mismatch",
                        f"Semantic receipt for {resource.id!r}/{outcome_id!r} is not bound to exact inputs.",
                        path=path,
                        classification=EnforcementClass.SEMANTIC_REVIEW,
                    )
                if not _strings(review.get("limitations")):
                    collector.add(
                        "resource.semantic_review_limitations_missing",
                        "Semantic support receipts require explicit limitations.",
                        path=path,
                        classification=EnforcementClass.SEMANTIC_REVIEW,
                    )
                if review.get("verdict") != "pass":
                    collector.add(
                        "resource.semantic_review_failed",
                        f"Semantic support adapter returned {review.get('verdict')!r} for {resource.id!r}/{outcome_id!r}.",
                        path=path,
                        classification=EnforcementClass.SEMANTIC_REVIEW,
                    )
            if resource.verdict is ResourceVerdict.PASS:
                supported.setdefault(outcome_id, []).append(resource)

    for outcome_id in outcome_by_id:
        if not supported.get(outcome_id):
            collector.add(
                "resource.outcome_unsupported",
                f"Approved outcome {outcome_id!r} has no required passing resource.",
                path="$.resources",
            )
    return collector.result()


def _current_phase(collector: _Collector, state: BurstState) -> Phase | None:
    active = [phase for phase in state.phases if phase.status in _ACTIVE_PHASE_STATUSES]
    if len(active) != 1:
        collector.add(
            "phase.current_count",
            "The phase gate requires exactly one current phase.",
            path="$.phases",
        )
        return None
    if state.current_phase_id != active[0].id:
        collector.add(
            "phase.current_id_mismatch",
            "current_phase_id must identify the sole current phase.",
            path="$.current_phase_id",
        )
    return active[0]


def _has_content(value: object) -> bool:
    if _is_nonempty_string(value):
        return True
    values = _strings(value)
    return bool(values)


def validate_phase(
    state: BurstState,
    *,
    packet: BoundArtifact | None = None,
    answerability: BoundArtifact | None = None,
) -> ValidationResult:
    """Validate a structured current-phase packet without inferring prose."""

    collector = _base_collector(Gate.PHASE, state)
    current = _current_phase(collector, state)
    payload = _artifact_payload(
        collector,
        packet,
        code_prefix="phase_packet",
        path="$.inputs.phase_packet",
    )
    semantic = _artifact_payload(
        collector,
        answerability,
        code_prefix="phase_answerability",
        path="$.inputs.phase_answerability",
    )
    if current is None or payload is None:
        return collector.result()

    if payload.get("phase_id") != current.id:
        collector.add(
            "phase.packet_subject_mismatch",
            "The phase packet does not identify the current phase.",
            path="$.inputs.phase_packet.payload.phase_id",
        )
    expected_outcomes = {outcome.id: outcome.content_hash for outcome in current.outcomes}
    packet_outcomes = _mapping(payload.get("outcome_hashes"))
    if packet_outcomes is None and _is_sequence(payload.get("outcomes")):
        packet_outcomes = {
            item["id"]: item["content_hash"]
            for raw_item in payload["outcomes"]
            if (item := _mapping(raw_item)) is not None
            and _is_nonempty_string(item.get("id"))
            and _valid_hash(item.get("content_hash"))
        }
    if packet_outcomes is None or dict(packet_outcomes) != expected_outcomes:
        collector.add(
            "phase.outcome_hash_mismatch",
            "The phase packet must bind the current phase's exact outcome hashes.",
            path="$.inputs.phase_packet.payload.outcome_hashes",
        )

    phase_by_id = {phase.id: phase for phase in state.phases}
    for prerequisite_id in current.prerequisite_phase_ids:
        prerequisite = phase_by_id.get(prerequisite_id)
        if prerequisite is None or prerequisite.status not in {
            PhaseStatus.PASSED,
            PhaseStatus.DEFERRED_NONBLOCKING,
        }:
            collector.add(
                "phase.prerequisite_incomplete",
                f"Prerequisite phase {prerequisite_id!r} has not passed or been explicitly deferred nonblocking.",
                path="$.phases",
            )

    resource_by_id = {resource.id: resource for resource in state.resources}
    raw_readings = payload.get("readings")
    if raw_readings is None and _strings(payload.get("resource_ids")) is not None:
        raw_readings = [
            {
                "resource_id": resource_id,
                "href": (
                    resource_by_id[resource_id].final_url
                    or resource_by_id[resource_id].canonical_url
                    or resource_by_id[resource_id].local_path
                )
                if resource_id in resource_by_id
                else None,
                "locator": (
                    resource_by_id[resource_id].locator
                    if resource_id in resource_by_id
                    else None
                ),
            }
            for resource_id in payload["resource_ids"]
        ]
    readings: dict[str, Mapping[str, Any]] = {}
    if not _is_sequence(raw_readings):
        collector.add(
            "phase.readings_missing",
            "The phase packet requires structured direct-reading assignments.",
            path="$.inputs.phase_packet.payload.readings",
        )
    else:
        for index, raw_reading in enumerate(raw_readings):
            reading = _mapping(raw_reading)
            path = f"$.inputs.phase_packet.payload.readings[{index}]"
            if reading is None or not _is_nonempty_string(reading.get("resource_id")):
                collector.add(
                    "phase.reading_invalid",
                    "Every reading requires a resource_id, direct href, and locator.",
                    path=path,
                )
                continue
            resource_id = reading["resource_id"]
            assert isinstance(resource_id, str)
            if resource_id in readings:
                collector.add(
                    "phase.reading_duplicate",
                    f"Reading {resource_id!r} is duplicated.",
                    path=path,
                )
            readings[resource_id] = reading

    if set(readings) != set(current.resource_ids):
        collector.add(
            "phase.reading_assignment_mismatch",
            "The packet readings must match the current phase's required resources exactly.",
            path="$.inputs.phase_packet.payload.readings",
        )
    for resource_id in current.resource_ids:
        resource = resource_by_id.get(resource_id)
        reading = readings.get(resource_id)
        if resource is None or reading is None:
            continue
        expected_href = resource.final_url or resource.canonical_url or resource.local_path
        if (
            reading.get("href") != expected_href
            or reading.get("locator") != resource.locator
            or resource.verdict is not ResourceVerdict.PASS
        ):
            collector.add(
                "phase.reading_not_direct_or_supported",
                f"Reading {resource_id!r} lacks the exact verified link/locator or is not passing.",
                path="$.inputs.phase_packet.payload.readings",
            )

    task = _mapping(payload.get("task"))
    if task is None:
        collector.add(
            "phase.task_missing",
            "The phase packet requires a structured task object.",
            path="$.inputs.phase_packet.payload.task",
        )
    else:
        task_values = {
            "produces": task.get("produces", task.get("produce")),
            "purpose": task.get("purpose", task.get("why")),
            "output_shape": task.get("output_shape", task.get("shape")),
            "exclusions": task.get("exclusions", task.get("do_not")),
            "stop_condition": task.get("stop_condition", task.get("stop_when")),
            "review_criteria": task.get(
                "review_criteria", task.get("review_standard")
            ),
        }
        required_content = {
            "produces": "what to produce",
            "purpose": "why to produce it",
            "output_shape": "the required output shape",
            "exclusions": "what not to do",
            "stop_condition": "when to stop",
            "review_criteria": "how review will judge it",
        }
        for key, label in required_content.items():
            if not _has_content(task_values[key]):
                collector.add(
                    f"phase.task_{key}_missing",
                    f"The structured task must state {label}.",
                    path=f"$.inputs.phase_packet.payload.task.{key}",
                )
        example_policy = task.get("example_policy")
        if example_policy is None and "example" in task:
            example_policy = "included" if task.get("example") is not None else "not_needed"
        if example_policy not in {"included", "not_needed"}:
            collector.add(
                "phase.task_example_policy_missing",
                "The task must explicitly say whether an example is useful.",
                path="$.inputs.phase_packet.payload.task.example_policy",
            )
        elif example_policy == "included" and not _has_content(task.get("example")):
            collector.add(
                "phase.task_example_missing",
                "A task whose example policy is included must supply the example.",
                path="$.inputs.phase_packet.payload.task.example",
            )

    integrity = _mapping(payload.get("learner_integrity"))
    if integrity is None:
        collector.add(
            "phase.learner_integrity_missing",
            "The packet requires explicit marker and byte-preservation facts.",
            path="$.inputs.phase_packet.payload.learner_integrity",
        )
    else:
        if integrity.get("markers_valid") is not True:
            collector.add(
                "phase.learner_markers_invalid",
                "Learner ownership markers have not passed deterministic validation.",
                path="$.inputs.phase_packet.payload.learner_integrity.markers_valid",
            )
        if integrity.get("bytes_preserved") is not True:
            collector.add(
                "phase.learner_bytes_not_preserved",
                "The renderer has not proved synchronized learner-byte preservation.",
                path="$.inputs.phase_packet.payload.learner_integrity.bytes_preserved",
            )
        hashes = _mapping(integrity.get("learner_block_hashes"))
        if hashes is None or dict(hashes) != dict(state.learner_block_hashes):
            collector.add(
                "phase.learner_hash_mismatch",
                "The packet's learner-block hashes do not match compact state.",
                path="$.inputs.phase_packet.payload.learner_integrity.learner_block_hashes",
            )

    raw_dispositions = payload.get("question_dispositions")
    dispositions: dict[str, Mapping[str, Any]] = {}
    if not _is_sequence(raw_dispositions):
        collector.add(
            "phase.question_dispositions_missing",
            "The packet requires a durable question-disposition array.",
            path="$.inputs.phase_packet.payload.question_dispositions",
        )
    else:
        for index, raw_disposition in enumerate(raw_dispositions):
            disposition = _mapping(raw_disposition)
            path = f"$.inputs.phase_packet.payload.question_dispositions[{index}]"
            if disposition is None or not _is_nonempty_string(disposition.get("question")):
                collector.add(
                    "phase.question_disposition_invalid",
                    "Every question disposition requires the exact question text.",
                    path=path,
                )
                continue
            question = disposition["question"]
            assert isinstance(question, str)
            if question in dispositions:
                collector.add(
                    "phase.question_disposition_duplicate",
                    f"Question {question!r} has more than one disposition.",
                    path=path,
                )
            dispositions[question] = disposition
            status = disposition.get("status")
            if status == "answered" and not _is_nonempty_string(
                disposition.get("answer_ref")
            ):
                collector.add(
                    "phase.question_answer_ref_missing",
                    f"Answered question {question!r} requires a durable answer reference.",
                    path=path,
                )
            elif status == "open" and not _is_nonempty_string(disposition.get("reason")):
                collector.add(
                    "phase.open_question_reason_missing",
                    f"Open question {question!r} requires an explicit reason.",
                    path=path,
                )
            elif status not in {"answered", "open"}:
                collector.add(
                    "phase.question_undisposed",
                    f"Question {question!r} is neither answered nor explicitly open.",
                    path=path,
                )
    missing_questions = set(current.unresolved_questions) - set(dispositions)
    if missing_questions:
        collector.add(
            "phase.question_disposition_incomplete",
            f"Current questions lack durable dispositions: {sorted(missing_questions)!r}.",
            path="$.inputs.phase_packet.payload.question_dispositions",
        )

    if semantic is not None and answerability is not None:
        declared_answerability_hash = payload.get(
            "answerability_receipt_hash", payload.get("answerability_object_id")
        )
        if declared_answerability_hash != answerability.content_hash:
            collector.add(
                "phase.answerability_hash_mismatch",
                "The phase packet is not bound to the supplied answerability receipt.",
                path="$.inputs.phase_packet.payload.answerability_receipt_hash",
                classification=EnforcementClass.SEMANTIC_REVIEW,
            )
        task_hash = canonical_json_hash(task) if task is not None else None
        if (
            semantic.get("kind") != "phase_answerability"
            or semantic.get("phase_id") != current.id
            or semantic.get("task_hash") != task_hash
            or semantic.get("outcome_hashes") != expected_outcomes
        ):
            collector.add(
                "phase.answerability_subject_mismatch",
                "The answerability receipt is not bound to the exact phase task and outcomes.",
                path="$.inputs.phase_answerability",
                classification=EnforcementClass.SEMANTIC_REVIEW,
            )
        unstated = _strings(semantic.get("unstated_prerequisites"))
        if unstated is None:
            collector.add(
                "phase.answerability_prerequisites_missing",
                "The semantic receipt must explicitly enumerate unstated prerequisites (possibly empty).",
                path="$.inputs.phase_answerability.payload.unstated_prerequisites",
                classification=EnforcementClass.SEMANTIC_REVIEW,
            )
        elif unstated:
            collector.add(
                "phase.unstated_prerequisite",
                f"The phase task requires unstated prerequisites: {list(unstated)!r}.",
                path="$.inputs.phase_answerability.payload.unstated_prerequisites",
                classification=EnforcementClass.SEMANTIC_REVIEW,
            )
        if semantic.get("verdict") != "pass":
            collector.add(
                "phase.semantic_answerability_failed",
                f"The semantic adapter returned {semantic.get('verdict')!r}; the phase cannot release.",
                path="$.inputs.phase_answerability.payload.verdict",
                classification=EnforcementClass.SEMANTIC_REVIEW,
            )
    return collector.result()


def _path_confined_to_artifact(value: object) -> bool:
    if not _is_nonempty_string(value) or "\\" in value:
        return False
    assert isinstance(value, str)
    path = PurePosixPath(value)
    return (
        not path.is_absolute()
        and bool(path.parts)
        and path.parts[0] == "artifact"
        and ".." not in path.parts
        and "." not in path.parts[1:]
    )


def validate_capstone(
    state: BurstState,
    *,
    contract: BoundArtifact | None = None,
    receipts: Sequence[BoundArtifact] = (),
    plan: BoundArtifact | None = None,
) -> ValidationResult:
    """Validate exact capstone approval, prerequisites, path, and mode receipts."""

    collector = _base_collector(Gate.CAPSTONE, state)
    approved = [
        item for item in state.capstone_contracts if item.status is RevisionStatus.APPROVED
    ]
    if len(approved) != 1:
        collector.add(
            "capstone.approval_missing",
            "Exactly one capstone execution contract must be approved.",
            path="$.capstone_contracts",
        )
        expected_hash = None
        approved_ref = None
    else:
        approved_ref = approved[0]
        expected_hash = approved_ref.content_hash
    payload = _artifact_payload(
        collector,
        contract,
        code_prefix="capstone_contract",
        path="$.inputs.capstone_contract",
        expected_hash=expected_hash,
    )
    if payload is None or contract is None:
        return collector.result()
    wrapped_contract = _mapping(payload.get("contract"))
    contract_body = wrapped_contract or payload
    if approved_ref is not None and contract_body.get("proposal_id") != approved_ref.proposal_id:
        collector.add(
            "capstone.proposal_id_mismatch",
            "The contract object does not identify the approved capstone proposal.",
            path="$.inputs.capstone_contract.payload.proposal_id",
        )
    if not any(
        event.command == "approve_capstone_contract"
        and event.proposal_hash == contract.content_hash
        and _is_nonempty_string(event.user_origin_ref)
        for event in state.events
    ):
        collector.add(
            "capstone.approval_event_missing",
            "The exact contract hash requires a committed Ali-origin approval event.",
            path="$.events",
        )

    terms = _mapping(contract_body.get("terms")) or contract_body
    if terms is None:
        collector.add(
            "capstone.terms_missing",
            "The execution contract requires structured terms.",
            path="$.inputs.capstone_contract.payload.terms",
        )
        return collector.result()
    declared_project_type = terms.get("project_type")
    if declared_project_type is None and terms.get("kind") == "writing":
        declared_project_type = ProjectType.WRITING.value
    if declared_project_type != state.project.type.value:
        collector.add(
            "capstone.project_type_mismatch",
            "The contract project type does not match approved state.",
            path="$.inputs.capstone_contract.payload.terms.project_type",
        )
    if not _is_nonempty_string(terms.get("deliverable")) or not _is_nonempty_string(
        terms.get("audience")
    ):
        collector.add(
            "capstone.deliverable_or_audience_missing",
            "The contract requires a deliverable and audience.",
            path="$.inputs.capstone_contract.payload.terms",
        )
    acceptance = _strings(terms.get("acceptance_criteria"))
    if not acceptance or acceptance != state.project.acceptance_criteria:
        collector.add(
            "capstone.acceptance_criteria_mismatch",
            "Contract acceptance criteria must be nonempty and exactly match approved state.",
            path="$.inputs.capstone_contract.payload.terms.acceptance_criteria",
        )
    evidence_requirements = _strings(terms.get("evidence_requirements"))
    if evidence_requirements is None and state.project.type is ProjectType.WRITING:
        evidence_requirements = tuple(
            value
            for key in ("source_policy", "citation_standard")
            if _is_nonempty_string(value := terms.get(key))
        )
    if not evidence_requirements:
        collector.add(
            "capstone.evidence_requirements_missing",
            "The capstone contract requires explicit evidence requirements.",
            path="$.inputs.capstone_contract.payload.terms.evidence_requirements",
        )
    artifact_path = terms.get("artifact_path")
    if (
        not _path_confined_to_artifact(state.project.artifact_path)
        or not _path_confined_to_artifact(artifact_path)
    ):
        collector.add(
            "capstone.artifact_path_escape",
            "The capstone artifact path must remain lexically beneath artifact/.",
            path="$.inputs.capstone_contract.payload.terms.artifact_path",
            classification=EnforcementClass.SANDBOX_ENFORCED,
        )

    required_phase_ids = _strings(terms.get("required_phase_ids"))
    plan_facts = (
        _plan_facts(collector, state, plan, enforce_full_policy=False)
        if plan is not None
        else None
    )
    if required_phase_ids is None and plan_facts is not None:
        required_phase_ids = tuple(sorted(plan_facts.capstone_prerequisites))
    if not required_phase_ids:
        collector.add(
            "capstone.prerequisites_missing",
            "The capstone contract requires explicit prerequisite phase IDs.",
            path="$.inputs.capstone_contract.payload.terms.required_phase_ids",
        )
        required_phase_ids = ()
    if plan_facts is not None:
        if set(required_phase_ids) != set(
            plan_facts.capstone_prerequisites
        ):
            collector.add(
                "capstone.prerequisites_changed",
                "Contract prerequisites differ from the approved capstone-outcome mapping.",
                path="$.inputs.capstone_contract.payload.terms.required_phase_ids",
            )
    phase_by_id = {phase.id: phase for phase in state.phases}
    for phase_id in required_phase_ids:
        phase = phase_by_id.get(phase_id)
        if phase is None or phase.status is not PhaseStatus.PASSED:
            collector.add(
                "capstone.prerequisite_not_passed",
                f"Required concept phase {phase_id!r} has not passed; deferred phases block capstone.",
                path="$.phases",
            )

    if state.project.type is ProjectType.NONE:
        collector.add(
            "capstone.not_applicable",
            "Project type none transitions directly to closeout and cannot open a capstone.",
            path="$.project.type",
        )
    elif state.project.type is ProjectType.OTHER:
        collector.add(
            "capstone.mode_unsupported",
            "The other capstone mode is not enabled for MVP execution.",
            path="$.project.type",
        )

    receipt_payloads: dict[str, Mapping[str, Any]] = {}
    for index, receipt in enumerate(receipts):
        receipt_payload = _artifact_payload(
            collector,
            receipt,
            code_prefix="capstone_receipt",
            path=f"$.inputs.capstone_receipts[{index}]",
        )
        if receipt_payload is None:
            continue
        kind = receipt_payload.get("kind")
        if kind is None and state.project.type is ProjectType.WRITING and {
            "contract_hash",
            "claims",
            "acceptance_results",
        }.issubset(receipt_payload):
            kind = "writing"
        if not _is_nonempty_string(kind):
            collector.add(
                "capstone.receipt_kind_missing",
                "Every capstone receipt requires a mode-specific kind.",
                path=f"$.inputs.capstone_receipts[{index}].payload.kind",
            )
            continue
        assert isinstance(kind, str)
        receipt_payloads[kind] = receipt_payload
        expected_receipt_contract_hash = (
            canonical_json_hash(contract_body)
            if wrapped_contract is not None
            else contract.content_hash
        )
        if receipt_payload.get("contract_hash") != expected_receipt_contract_hash:
            collector.add(
                "capstone.receipt_contract_mismatch",
                f"Capstone receipt {kind!r} is not bound to the exact approved contract.",
                path=f"$.inputs.capstone_receipts[{index}]",
            )
        if receipt_payload.get("verdict") != "pass":
            collector.add(
                "capstone.receipt_failed",
                f"Capstone receipt {kind!r} did not pass.",
                path=f"$.inputs.capstone_receipts[{index}]",
                classification=EnforcementClass.SEMANTIC_REVIEW,
            )
        evidence_refs = _strings(receipt_payload.get("evidence_refs"))
        if evidence_refs is None and kind == "writing":
            evidence_refs = tuple(
                value
                for value in (
                    receipt_payload.get("final_path"),
                    receipt_payload.get("final_hash"),
                )
                if _is_nonempty_string(value)
            )
        if not evidence_refs:
            collector.add(
                "capstone.receipt_evidence_missing",
                f"Capstone receipt {kind!r} requires evidence references.",
                path=f"$.inputs.capstone_receipts[{index}]",
            )
    required_kinds: set[str]
    if state.project.type is ProjectType.WRITING:
        required_kinds = (
            {"writing"}
            if wrapped_contract is not None
            else {"writing", "citation"}
        )
    elif state.project.type is ProjectType.SOFTWARE:
        required_kinds = {"software_execution", "software_tests"}
    else:
        required_kinds = set()
    missing_kinds = required_kinds - set(receipt_payloads)
    if missing_kinds:
        collector.add(
            "capstone.mode_receipts_missing",
            f"The {state.project.type.value} path lacks receipts: {sorted(missing_kinds)!r}.",
            path="$.inputs.capstone_receipts",
        )
    return collector.result()


def _entry_evidence_refs(entry: object) -> tuple[str, ...] | None:
    mapping = _mapping(entry)
    return _strings(mapping.get("evidence_refs")) if mapping is not None else None


def _entry_statement(entry: object) -> str | None:
    if isinstance(entry, str) and entry.strip():
        return entry
    mapping = _mapping(entry)
    if mapping is not None and _is_nonempty_string(mapping.get("statement")):
        return mapping["statement"]  # type: ignore[return-value]
    return None


def validate_closeout(
    state: BurstState,
    *,
    closeout: BoundArtifact | None = None,
    review: BoundArtifact | None = None,
    field_brief: BoundArtifact | None = None,
) -> ValidationResult:
    """Validate terminal honesty and field-brief evidence boundaries."""

    collector = _base_collector(Gate.CLOSEOUT, state)
    if state.outcome is None:
        collector.add(
            "closeout.outcome_missing",
            "Closeout requires an honest terminal outcome.",
            path="$.outcome",
        )
    closeout_payload = _artifact_payload(
        collector,
        closeout,
        code_prefix="closeout_packet",
        path="$.inputs.closeout_packet",
    )
    if closeout_payload is None or closeout is None:
        return collector.result()

    outcome_record = _mapping(closeout_payload.get("outcome_record"))
    outcome_hash = closeout_payload.get("outcome_hash")
    if outcome_record is None or not _valid_hash(outcome_hash):
        collector.add(
            "closeout.outcome_record_missing",
            "Closeout requires a structured outcome record and exact hash.",
            path="$.inputs.closeout_packet.payload",
        )
    else:
        if canonical_json_hash(outcome_record) != outcome_hash:
            collector.add(
                "closeout.outcome_hash_mismatch",
                "The outcome record does not match its approved hash.",
                path="$.inputs.closeout_packet.payload.outcome_hash",
            )
        expected_outcome = state.outcome.value if state.outcome is not None else None
        if outcome_record.get("status") != expected_outcome:
            collector.add(
                "closeout.outcome_status_mismatch",
                "The closeout outcome record does not match terminal state.",
                path="$.inputs.closeout_packet.payload.outcome_record.status",
            )

    brief_payload = _artifact_payload(
        collector,
        field_brief,
        code_prefix="field_brief",
        path="$.inputs.field_brief",
    ) if field_brief is not None else None
    declared_brief_hash = closeout_payload.get("field_brief_hash")
    if field_brief is not None and declared_brief_hash != field_brief.content_hash:
        collector.add(
            "closeout.field_brief_hash_mismatch",
            "The closeout packet is not bound to the supplied field brief.",
            path="$.inputs.closeout_packet.payload.field_brief_hash",
        )

    supported_entries: tuple[object, ...] = ()
    demonstrated_entries: tuple[object, ...] = ()
    unresolved_entries: tuple[object, ...] = ()
    if brief_payload is not None:
        raw_supported = brief_payload.get("supported_topic_knowledge")
        raw_demonstrated = brief_payload.get("demonstrated_learning")
        raw_unresolved = brief_payload.get("unresolved_gaps")
        supported_entries = tuple(raw_supported) if _is_sequence(raw_supported) else ()
        demonstrated_entries = (
            tuple(raw_demonstrated) if _is_sequence(raw_demonstrated) else ()
        )
        unresolved_entries = tuple(raw_unresolved) if _is_sequence(raw_unresolved) else ()
        for name, entries in (
            ("supported_topic_knowledge", supported_entries),
            ("demonstrated_learning", demonstrated_entries),
        ):
            for index, entry in enumerate(entries):
                if not _entry_evidence_refs(entry):
                    collector.add(
                        "closeout.evidence_reference_missing",
                        f"Every {name.replace('_', ' ')} entry requires evidence references.",
                        path=f"$.inputs.field_brief.payload.{name}[{index}]",
                    )
        required_arrays = (
            "exposure_only",
            "corrected_misconceptions",
            "unresolved_gaps",
            "learner_judgments",
            "sourced_claims",
            "do_not_infer",
        )
        for key in required_arrays:
            if not _is_sequence(brief_payload.get(key)):
                collector.add(
                    "closeout.field_brief_boundary_missing",
                    f"The field brief requires a separate {key.replace('_', ' ')} array.",
                    path=f"$.inputs.field_brief.payload.{key}",
                )
        for index, claim in enumerate(
            brief_payload.get("sourced_claims", ())
            if _is_sequence(brief_payload.get("sourced_claims"))
            else ()
        ):
            mapping = _mapping(claim)
            if (
                mapping is None
                or not _strings(mapping.get("source_refs"))
                or _parse_timestamp(mapping.get("as_of")) is None
            ):
                collector.add(
                    "closeout.sourced_claim_boundary_missing",
                    "Every sourced claim requires source references and an as-of timestamp.",
                    path=f"$.inputs.field_brief.payload.sourced_claims[{index}]",
                )
        if not _strings(brief_payload.get("do_not_infer")):
            collector.add(
                "closeout.do_not_infer_missing",
                "A field brief requires explicit do-not-infer boundaries.",
                path="$.inputs.field_brief.payload.do_not_infer",
            )

    packet_supported = closeout_payload.get("supported_understanding")
    if not isinstance(packet_supported, bool):
        collector.add(
            "closeout.supported_understanding_missing",
            "The closeout packet must explicitly classify whether supported understanding exists.",
            path="$.inputs.closeout_packet.payload.supported_understanding",
        )
    supported_understanding = (
        bool(supported_entries or demonstrated_entries)
        if brief_payload is not None
        else packet_supported is True
    )
    if brief_payload is not None and packet_supported is not supported_understanding:
        collector.add(
            "closeout.supported_understanding_mismatch",
            "The closeout packet's supported-understanding fact does not match the field brief.",
            path="$.inputs.closeout_packet.payload.supported_understanding",
        )
    if supported_understanding and field_brief is None:
        collector.add(
            "closeout.field_brief_missing",
            "Supported understanding requires an evidence-bounded field brief.",
            path="$.inputs.field_brief",
        )
    if not supported_understanding and (
        field_brief is not None or declared_brief_hash is not None
    ):
        collector.add(
            "closeout.unsupported_field_brief",
            "A field brief cannot exist when no supported understanding is recorded.",
            path="$.inputs.field_brief",
        )

    unresolved_statements = {
        statement
        for entry in unresolved_entries
        if (statement := _entry_statement(entry)) is not None
    }
    state_questions = {
        question for phase in state.phases for question in phase.unresolved_questions
    }
    if not state_questions.issubset(unresolved_statements):
        collector.add(
            "closeout.unresolved_questions_lost",
            "All unresolved learner questions must remain explicit closeout gaps.",
            path="$.inputs.field_brief.payload.unresolved_gaps",
        )

    if state.outcome is Outcome.COMPLETED:
        if unresolved_entries or any(
            phase.status is not PhaseStatus.PASSED for phase in state.phases
        ):
            collector.add(
                "closeout.completed_with_gaps",
                "A completed outcome cannot hide unresolved gaps or incomplete phases.",
                path="$.outcome",
            )
    elif state.outcome is Outcome.COMPLETED_WITH_GAPS and not unresolved_entries:
        collector.add(
            "closeout.gaps_not_preserved",
            "completed_with_gaps requires explicit unresolved gaps.",
            path="$.inputs.field_brief.payload.unresolved_gaps",
        )
    elif state.outcome is Outcome.ABANDONED and (
        outcome_record is None or not _is_nonempty_string(outcome_record.get("reason"))
    ):
        collector.add(
            "closeout.abandonment_reason_missing",
            "An abandoned outcome requires an explicit reason.",
            path="$.inputs.closeout_packet.payload.outcome_record.reason",
        )

    review_payload = _artifact_payload(
        collector,
        review,
        code_prefix="closeout_review",
        path="$.inputs.closeout_review",
    )
    if review_payload is not None and review is not None:
        if closeout_payload.get("honesty_review_hash") != review.content_hash:
            collector.add(
                "closeout.review_hash_mismatch",
                "The closeout packet is not bound to the honesty review receipt.",
                path="$.inputs.closeout_packet.payload.honesty_review_hash",
                classification=EnforcementClass.SEMANTIC_REVIEW,
            )
        if (
            review_payload.get("kind") != "closeout_honesty"
            or review_payload.get("outcome_hash") != outcome_hash
            or review_payload.get("field_brief_hash") != declared_brief_hash
        ):
            collector.add(
                "closeout.review_subject_mismatch",
                "The honesty review is not bound to the exact outcome and field brief.",
                path="$.inputs.closeout_review",
                classification=EnforcementClass.SEMANTIC_REVIEW,
            )
        if review_payload.get("verdict") != "pass":
            collector.add(
                "closeout.semantic_review_failed",
                f"The closeout honesty adapter returned {review_payload.get('verdict')!r}.",
                path="$.inputs.closeout_review.payload.verdict",
                classification=EnforcementClass.SEMANTIC_REVIEW,
            )
        if not _strings(review_payload.get("limitations")):
            collector.add(
                "closeout.review_limitations_missing",
                "The honesty review requires explicit semantic limitations.",
                path="$.inputs.closeout_review.payload.limitations",
                classification=EnforcementClass.SEMANTIC_REVIEW,
            )

    approval_events = [
        event
        for event in state.events
        if event.command == "approve_closeout"
        and event.proposal_hash == closeout.content_hash
        and _is_nonempty_string(event.user_origin_ref)
    ]
    if len(approval_events) != 1:
        collector.add(
            "closeout.approval_event_missing",
            "The exact closeout packet requires one Ali-origin approval event.",
            path="$.events",
        )
    else:
        approved_objects = set(approval_events[0].object_ids)
        required_hashes = {item for item in (outcome_hash, declared_brief_hash) if _valid_hash(item)}
        if not required_hashes.issubset(approved_objects):
            collector.add(
                "closeout.approval_hashes_missing",
                "The approval event must record the exact outcome and field-brief hashes.",
                path="$.events",
            )
    return collector.result()


def _safe_manifest_path(value: object) -> bool:
    if not _is_nonempty_string(value) or "\\" in value:
        return False
    assert isinstance(value, str)
    path = PurePosixPath(value)
    return not path.is_absolute() and ".." not in path.parts and bool(path.parts)


def validate_archive(
    state: BurstState,
    *,
    manifest: BoundArtifact | None = None,
    copy_receipt: BoundArtifact | None = None,
    field_brief: BoundArtifact | None = None,
) -> ValidationResult:
    """Validate an approved checksum-verified, copy-only archive result."""

    collector = _base_collector(Gate.ARCHIVE, state)
    if state.outcome is None:
        collector.add(
            "archive.terminal_outcome_missing",
            "Archive copy requires a terminal learning outcome.",
            path="$.outcome",
        )
    manifest_payload = _artifact_payload(
        collector,
        manifest,
        code_prefix="archive_manifest",
        path="$.inputs.archive_manifest",
    )
    receipt_payload = _artifact_payload(
        collector,
        copy_receipt,
        code_prefix="archive_copy_receipt",
        path="$.inputs.archive_copy_receipt",
    )
    if manifest_payload is None or manifest is None or receipt_payload is None or copy_receipt is None:
        return collector.result()

    if manifest_payload.get("mode") != "copy":
        collector.add(
            "archive.copy_only",
            "MVP archive validation permits copy mode only.",
            path="$.inputs.archive_manifest.payload.mode",
        )
    operation_id = manifest_payload.get("operation_id")
    if not _is_nonempty_string(operation_id):
        collector.add(
            "archive.operation_id_missing",
            "The archive manifest requires an idempotent operation ID.",
            path="$.inputs.archive_manifest.payload.operation_id",
        )

    raw_entries = manifest_payload.get("entries")
    expected_checksums: dict[str, str] = {}
    if not _is_sequence(raw_entries) or not raw_entries:
        collector.add(
            "archive.entries_missing",
            "The archive manifest requires at least one file entry.",
            path="$.inputs.archive_manifest.payload.entries",
        )
        entries: tuple[object, ...] = ()
    else:
        entries = tuple(raw_entries)
    source_paths: set[str] = set()
    for index, raw_entry in enumerate(entries):
        entry = _mapping(raw_entry)
        path = f"$.inputs.archive_manifest.payload.entries[{index}]"
        if entry is None:
            collector.add("archive.entry_invalid", "Manifest entry must be a mapping.", path=path)
            continue
        source = entry.get("source_path")
        destination = entry.get("destination_path")
        digest = entry.get("sha256")
        if not _safe_manifest_path(source) or not _safe_manifest_path(destination) or not _valid_hash(digest):
            collector.add(
                "archive.entry_invalid",
                "Manifest entries require confined source/destination paths and SHA-256.",
                path=path,
            )
            continue
        assert isinstance(source, str) and isinstance(destination, str) and isinstance(digest, str)
        if source in source_paths or destination in expected_checksums:
            collector.add(
                "archive.entry_duplicate",
                "Manifest source and destination paths must be unique.",
                path=path,
            )
        source_paths.add(source)
        expected_checksums[destination] = digest

    declared_count = manifest_payload.get("file_count")
    if declared_count != len(entries):
        collector.add(
            "archive.manifest_count_mismatch",
            "Manifest file_count does not equal its entry count.",
            path="$.inputs.archive_manifest.payload.file_count",
        )
    if (
        manifest_payload.get("source_files_moved") is not False
        or manifest_payload.get("source_files_deleted") is not False
    ):
        collector.add(
            "archive.source_mutation_declared",
            "Archive manifests must explicitly declare that no source was moved or deleted.",
            path="$.inputs.archive_manifest.payload",
        )

    if receipt_payload.get("manifest_hash") != manifest.content_hash:
        collector.add(
            "archive.receipt_manifest_mismatch",
            "The copy receipt is not bound to the approved manifest hash.",
            path="$.inputs.archive_copy_receipt.payload.manifest_hash",
        )
    if receipt_payload.get("operation_id") != operation_id:
        collector.add(
            "archive.receipt_operation_mismatch",
            "The archive receipt operation ID does not match the manifest.",
            path="$.inputs.archive_copy_receipt.payload.operation_id",
        )
    if receipt_payload.get("destination_status") not in {"new", "same_operation"}:
        collector.add(
            "archive.destination_conflict",
            "Every archive destination must be new or belong to the same idempotent operation.",
            path="$.inputs.archive_copy_receipt.payload.destination_status",
        )
    actual_checksums = _mapping(receipt_payload.get("checksums"))
    if actual_checksums is None or dict(actual_checksums) != expected_checksums:
        collector.add(
            "archive.checksum_mismatch",
            "Archive-copy checksums do not match the approved manifest exactly.",
            path="$.inputs.archive_copy_receipt.payload.checksums",
        )
    if receipt_payload.get("file_count") != declared_count:
        collector.add(
            "archive.copy_count_mismatch",
            "Archive-copy file count does not match the approved manifest.",
            path="$.inputs.archive_copy_receipt.payload.file_count",
        )
    if (
        receipt_payload.get("source_files_moved") is not False
        or receipt_payload.get("source_files_deleted") is not False
    ):
        collector.add(
            "archive.source_mutated",
            "The copy receipt must prove no source was moved or deleted.",
            path="$.inputs.archive_copy_receipt.payload",
        )

    approved_brief_hash = manifest_payload.get("field_brief_hash")
    if field_brief is not None:
        _artifact_payload(
            collector,
            field_brief,
            code_prefix="field_brief",
            path="$.inputs.field_brief",
            expected_hash=approved_brief_hash if isinstance(approved_brief_hash, str) else None,
        )
    elif approved_brief_hash is not None:
        collector.add(
            "archive.field_brief_missing",
            "The approved field brief object is required for byte-identity validation.",
            path="$.inputs.field_brief",
        )
    if receipt_payload.get("promoted_field_brief_hash") != approved_brief_hash:
        collector.add(
            "archive.promoted_field_brief_mismatch",
            "The promoted field brief is not byte-identical to the approved field brief.",
            path="$.inputs.archive_copy_receipt.payload.promoted_field_brief_hash",
        )

    approval_events = [
        event
        for event in state.events
        if event.command == "archive_copy"
        and event.proposal_hash == manifest.content_hash
        and event.operation_id == operation_id
        and _is_nonempty_string(event.user_origin_ref)
    ]
    if len(approval_events) != 1:
        collector.add(
            "archive.approval_event_missing",
            "The exact manifest hash requires one Ali-origin archive-copy approval event.",
            path="$.events",
        )
    elif not {manifest.content_hash, copy_receipt.content_hash}.issubset(
        set(approval_events[0].object_ids)
    ):
        collector.add(
            "archive.approval_objects_missing",
            "The archive event must record the manifest and verified copy-receipt hashes.",
            path="$.events",
        )
    if state.archive_status is not ArchiveStatus.ARCHIVED_COPY:
        collector.add(
            "archive.status_not_committed",
            "A verified archive result must commit archive_status archived_copy.",
            path="$.archive_status",
        )
    return collector.result()


def validate_gate(
    state: BurstState,
    gate: Gate | str,
    *,
    inputs: ValidationInputs | None = None,
) -> ValidationResult:
    """Dispatch one pure gate using a common structured input envelope."""

    try:
        selected = Gate(gate)
    except ValueError:
        collector = _Collector(Gate.STATE)
        collector.add(
            "gate.unknown",
            f"Unknown validation gate: {gate!r}.",
            path="$.gate",
        )
        return collector.result()
    supplied = inputs or ValidationInputs()
    if selected is Gate.STATE:
        return validate_state_integrity(state)
    if selected is Gate.PLAN:
        return validate_plan(state, plan=supplied.plan)
    if selected is Gate.RESOURCES:
        return validate_resources(
            state,
            plan=supplied.plan,
            resource_checks=supplied.resource_checks,
            semantic_reviews=supplied.resource_semantic_reviews,
            primer_packets=supplied.primer_packets,
            as_of=supplied.as_of,
        )
    if selected is Gate.PHASE:
        return validate_phase(
            state,
            packet=supplied.phase_packet,
            answerability=supplied.phase_answerability,
        )
    if selected is Gate.CAPSTONE:
        return validate_capstone(
            state,
            contract=supplied.capstone_contract,
            receipts=supplied.capstone_receipts,
            plan=supplied.plan,
        )
    if selected is Gate.CLOSEOUT:
        return validate_closeout(
            state,
            closeout=supplied.closeout_packet,
            review=supplied.closeout_review,
            field_brief=supplied.field_brief,
        )
    return validate_archive(
        state,
        manifest=supplied.archive_manifest,
        copy_receipt=supplied.archive_copy_receipt,
        field_brief=supplied.field_brief,
    )


__all__ = [
    "BoundArtifact",
    "EnforcementClass",
    "Gate",
    "SEMANTIC_BOUNDARY",
    "ValidationInputs",
    "ValidationIssue",
    "ValidationResult",
    "validate_archive",
    "validate_capstone",
    "validate_closeout",
    "validate_gate",
    "validate_phase",
    "validate_plan",
    "validate_resources",
    "validate_state_integrity",
]
