"""Typed state model for Burst Learning v2.

``schemas/burst-state.schema.json`` is the normative wire contract.  This
module provides a small, immutable Python representation of that contract and
the invariants that JSON Schema cannot express without application knowledge
(for example, contiguous event sequences and cross-record references).

Semantic lesson content does not belong here.  It is stored as immutable,
content-addressed objects; state contains only compact references and receipts.
"""

from __future__ import annotations

from dataclasses import InitVar, dataclass, field, fields, is_dataclass
from datetime import UTC, datetime
from enum import Enum
from functools import lru_cache
import json
from pathlib import Path
import re
from types import MappingProxyType
from typing import Any, Mapping, Self

from jsonschema import Draft202012Validator, FormatChecker


SCHEMA_VERSION = 1
DEFAULT_SYSTEM_VERSION = "2.0.0"
DEFAULT_POLICY_VERSION = "2.0.0"
DEFAULT_TEMPLATE_VERSION = "2.0.0"

_RFC3339_RE = re.compile(
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T"
    r"[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?"
    r"(?:Z|[+-][0-9]{2}:[0-9]{2})$"
)
_FORMAT_CHECKER = FormatChecker()


@_FORMAT_CHECKER.checks("date-time")
def _is_rfc3339_datetime(value: object) -> bool:
    if not isinstance(value, str) or _RFC3339_RE.fullmatch(value) is None:
        return False
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return parsed.tzinfo is not None and parsed.utcoffset() is not None


class Stage(str, Enum):
    INTAKE = "intake"
    PLANNING = "planning"
    RESOURCE_VALIDATION = "resource_validation"
    CONCEPTS = "concepts"
    CAPSTONE = "capstone"
    CLOSEOUT = "closeout"


class Condition(str, Enum):
    ACTIVE = "active"
    PAUSED = "paused"
    BLOCKED = "blocked"


class Outcome(str, Enum):
    COMPLETED = "completed"
    COMPLETED_WITH_GAPS = "completed_with_gaps"
    ABANDONED = "abandoned"


class ArchiveStatus(str, Enum):
    NOT_ARCHIVED = "not_archived"
    ARCHIVED_COPY = "archived_copy"


class ProjectType(str, Enum):
    SOFTWARE = "software"
    WRITING = "writing"
    OTHER = "other"
    NONE = "none"


class PhaseStatus(str, Enum):
    ACTIVE = "active"
    REVIEW_REQUESTED = "review_requested"
    REVISION_REQUESTED = "revision_requested"
    PASSED = "passed"
    DEFERRED_NONBLOCKING = "deferred_nonblocking"


class ReviewVerdict(str, Enum):
    PASS = "pass"
    TARGETED_REVISION = "targeted_revision"
    DEFER_NONBLOCKING = "defer_nonblocking"
    REPLAN = "replan"


class ResourceRole(str, Enum):
    TEACHING = "teaching"
    EVIDENCE = "evidence"
    DEFINITION = "definition"
    HISTORICAL = "historical"
    DEBATE = "debate"


class TemporalClass(str, Enum):
    STABLE = "stable"
    CURRENT = "current"
    LIVE = "live"
    HISTORICAL = "historical"


class ResourceVerdict(str, Enum):
    PENDING = "pending"
    PASS = "pass"
    FAIL = "fail"


class IntakeStatus(str, Enum):
    PROPOSED = "proposed"
    CONFIRMED = "confirmed"


class RevisionStatus(str, Enum):
    PROPOSED = "proposed"
    APPROVED = "approved"
    SUPERSEDED = "superseded"
    REJECTED = "rejected"


class AuthorizedRole(str, Enum):
    ALI_APPROVAL_CHANNEL = "ali_approval_channel"
    ALI_OWNED_FILE_INGESTION = "ali_owned_file_ingestion"
    HERMES_CONTROLLER = "hermes_controller"
    RESOURCE_VERIFIER = "resource_verifier"
    PROJECT_AGENT = "project_agent"
    DETERMINISTIC_CORE = "deterministic_core"


class StateValidationError(ValueError):
    """Raised when state violates the normative schema or model invariants."""

    def __init__(self, errors: str | list[str]) -> None:
        self.errors = [errors] if isinstance(errors, str) else errors
        super().__init__("; ".join(self.errors))


@dataclass(frozen=True, slots=True)
class ManagedView:
    object_id: str | None = None
    learn_file_hash: str | None = None


@dataclass(frozen=True, slots=True)
class Scope:
    goal: str = ""
    baseline: str = ""
    depth_boundary: str = ""
    out_of_scope: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Project:
    type: ProjectType = ProjectType.NONE
    goal: str = ""
    artifact_path: str = "artifact/"
    authorship_policy: str = ""
    acceptance_criteria: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class LearningOutcome:
    id: str
    statement: str
    content_hash: str
    resource_role: ResourceRole
    temporal_class: TemporalClass
    freshness_budget_days: int | None = None


@dataclass(frozen=True, slots=True)
class Phase:
    id: str
    title: str
    status: PhaseStatus
    outcomes: tuple[LearningOutcome, ...]
    prerequisite_phase_ids: tuple[str, ...] = ()
    resource_ids: tuple[str, ...] = ()
    task_summary: str = ""
    review_verdict: ReviewVerdict | None = None
    unresolved_questions: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ResourceReceipt:
    id: str
    title: str
    role: ResourceRole
    locator: str
    content_inspected: bool
    observed_at: str
    supports_outcome_ids: tuple[str, ...]
    does_not_support: tuple[str, ...]
    temporal_class: TemporalClass
    verdict: ResourceVerdict
    canonical_url: str | None = None
    local_path: str | None = None
    final_url: str | None = None
    content_fingerprint: str | None = None
    etag: str | None = None
    last_modified: str | None = None
    soft_404: bool | None = None
    redirected: bool | None = None
    access_passed: bool | None = None
    human_readable: bool | None = None
    published_at: str | None = None
    data_as_of: str | None = None
    freshness_budget_days: int | None = None
    replacement_reason: str | None = None
    predecessor_resource_id: str | None = None
    primer_hash: str | None = None
    provenance_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class IntakeRef:
    status: IntakeStatus
    object_id: str
    content_hash: str


@dataclass(frozen=True, slots=True)
class ProposalRef:
    proposal_id: str
    object_id: str
    content_hash: str
    status: RevisionStatus
    created_at: str


@dataclass(frozen=True, slots=True)
class ApprovedRef:
    proposal_id: str
    object_id: str
    content_hash: str
    approval_event_id: str
    approved_at: str
    user_origin_ref: str


@dataclass(frozen=True, slots=True)
class EventReason:
    code: str
    classification: str
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class EventRecord:
    seq: int
    event_id: str
    operation_id: str
    command: str
    authorized_role: AuthorizedRole
    prior_stage: Stage
    resulting_stage: Stage
    prior_condition: Condition | None
    resulting_condition: Condition | None
    payload_hash: str
    object_ids: tuple[str, ...]
    system_version: str
    policy_version: str
    timestamp: str
    reason: EventReason
    proposal_hash: str | None = None
    user_origin_ref: str | None = None


@dataclass(frozen=True, slots=True)
class OperationRecord:
    command: str
    payload_hash: str
    event_seq: int
    event_id: str
    result_object_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class BurstState:
    schema_version: int
    system_version: str
    policy_version: str
    template_version: str
    epoch_id: str
    title: str
    created_at: str
    updated_at: str
    last_event_seq: int
    stage: Stage
    condition: Condition | None
    outcome: Outcome | None
    archive_status: ArchiveStatus
    current_phase_id: str | None
    next_action: str | None
    approved_plan: ApprovedRef | None
    managed_view: ManagedView
    scope: Scope
    project: Project
    phases: tuple[Phase, ...] = ()
    resources: tuple[ResourceReceipt, ...] = ()
    learner_block_hashes: Mapping[str, str] = field(default_factory=dict)
    events: tuple[EventRecord, ...] = ()
    intake: IntakeRef | None = None
    plan_revisions: tuple[ProposalRef, ...] = ()
    capstone_contracts: tuple[ProposalRef, ...] = ()
    operations: Mapping[str, OperationRecord] = field(default_factory=dict)
    # Command handlers sometimes need to assemble a prospective transition
    # before its event has been appended.  The value is constructor-only and
    # never appears in the wire/schema contract.  Only the engine's private
    # transition helper uses it; every persisted/final model validates fully.
    _defer_validation: InitVar[bool] = False

    def __post_init__(self, _defer_validation: bool) -> None:
        # Snapshot and expose mappings read-only.  Frozen dataclasses protect
        # attribute binding; MappingProxyType also prevents item assignment.
        object.__setattr__(
            self,
            "learner_block_hashes",
            MappingProxyType(dict(self.learner_block_hashes)),
        )
        object.__setattr__(
            self,
            "operations",
            MappingProxyType(dict(self.operations)),
        )
        if not _defer_validation:
            self._validate_invariants()

    @classmethod
    def initial(
        cls,
        *,
        epoch_id: str,
        title: str,
        created_at: str | datetime | None = None,
        system_version: str = DEFAULT_SYSTEM_VERSION,
        policy_version: str = DEFAULT_POLICY_VERSION,
        template_version: str = DEFAULT_TEMPLATE_VERSION,
        next_action: str = "Complete intake",
        scope: Scope | None = None,
        project: Project | None = None,
    ) -> Self:
        timestamp = _timestamp(created_at)
        state = cls(
            schema_version=SCHEMA_VERSION,
            system_version=system_version,
            policy_version=policy_version,
            template_version=template_version,
            epoch_id=epoch_id,
            title=title,
            created_at=timestamp,
            updated_at=timestamp,
            last_event_seq=0,
            stage=Stage.INTAKE,
            condition=Condition.ACTIVE,
            outcome=None,
            archive_status=ArchiveStatus.NOT_ARCHIVED,
            current_phase_id=None,
            next_action=next_action,
            approved_plan=None,
            managed_view=ManagedView(),
            scope=scope or Scope(),
            project=project or Project(),
        )
        state.validate()
        return state

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> Self:
        raw = dict(value)
        validate_state_dict(raw)

        def proposal(item: Mapping[str, Any]) -> ProposalRef:
            return ProposalRef(
                proposal_id=item["proposal_id"],
                object_id=item["object_id"],
                content_hash=item["content_hash"],
                status=RevisionStatus(item["status"]),
                created_at=item["created_at"],
            )

        phases = tuple(
            Phase(
                id=item["id"],
                title=item["title"],
                status=PhaseStatus(item["status"]),
                outcomes=tuple(
                    LearningOutcome(
                        id=outcome["id"],
                        statement=outcome["statement"],
                        content_hash=outcome["content_hash"],
                        resource_role=ResourceRole(outcome["resource_role"]),
                        temporal_class=TemporalClass(outcome["temporal_class"]),
                        freshness_budget_days=outcome["freshness_budget_days"],
                    )
                    for outcome in item["outcomes"]
                ),
                prerequisite_phase_ids=tuple(item["prerequisite_phase_ids"]),
                resource_ids=tuple(item["resource_ids"]),
                task_summary=item["task_summary"],
                review_verdict=(
                    ReviewVerdict(item["review_verdict"])
                    if item["review_verdict"] is not None
                    else None
                ),
                unresolved_questions=tuple(item["unresolved_questions"]),
            )
            for item in raw["phases"]
        )

        resources = tuple(
            ResourceReceipt(
                id=item["id"],
                title=item["title"],
                role=ResourceRole(item["role"]),
                locator=item["locator"],
                content_inspected=item["content_inspected"],
                observed_at=item["observed_at"],
                supports_outcome_ids=tuple(item["supports_outcome_ids"]),
                does_not_support=tuple(item["does_not_support"]),
                temporal_class=TemporalClass(item["temporal_class"]),
                verdict=ResourceVerdict(item["verdict"]),
                canonical_url=item["canonical_url"],
                local_path=item["local_path"],
                final_url=item["final_url"],
                content_fingerprint=item["content_fingerprint"],
                etag=item["etag"],
                last_modified=item["last_modified"],
                soft_404=item["soft_404"],
                redirected=item["redirected"],
                access_passed=item["access_passed"],
                human_readable=item["human_readable"],
                published_at=item["published_at"],
                data_as_of=item["data_as_of"],
                freshness_budget_days=item["freshness_budget_days"],
                replacement_reason=item["replacement_reason"],
                predecessor_resource_id=item["predecessor_resource_id"],
                primer_hash=item["primer_hash"],
                provenance_ids=tuple(item["provenance_ids"]),
            )
            for item in raw["resources"]
        )

        events = tuple(
            EventRecord(
                seq=item["seq"],
                event_id=item["event_id"],
                operation_id=item["operation_id"],
                command=item["command"],
                authorized_role=AuthorizedRole(item["authorized_role"]),
                prior_stage=Stage(item["prior_stage"]),
                resulting_stage=Stage(item["resulting_stage"]),
                prior_condition=(
                    Condition(item["prior_condition"])
                    if item["prior_condition"] is not None
                    else None
                ),
                resulting_condition=(
                    Condition(item["resulting_condition"])
                    if item["resulting_condition"] is not None
                    else None
                ),
                payload_hash=item["payload_hash"],
                object_ids=tuple(item["object_ids"]),
                system_version=item["system_version"],
                policy_version=item["policy_version"],
                timestamp=item["timestamp"],
                reason=EventReason(**item["reason"]),
                proposal_hash=item["proposal_hash"],
                user_origin_ref=item["user_origin_ref"],
            )
            for item in raw["events"]
        )

        intake_raw = raw["intake"]
        approved_raw = raw["approved_plan"]
        return cls(
            schema_version=raw["schema_version"],
            system_version=raw["system_version"],
            policy_version=raw["policy_version"],
            template_version=raw["template_version"],
            epoch_id=raw["epoch_id"],
            title=raw["title"],
            created_at=raw["created_at"],
            updated_at=raw["updated_at"],
            last_event_seq=raw["last_event_seq"],
            stage=Stage(raw["stage"]),
            condition=Condition(raw["condition"]) if raw["condition"] is not None else None,
            outcome=Outcome(raw["outcome"]) if raw["outcome"] is not None else None,
            archive_status=ArchiveStatus(raw["archive_status"]),
            current_phase_id=raw["current_phase_id"],
            next_action=raw["next_action"],
            approved_plan=(ApprovedRef(**approved_raw) if approved_raw is not None else None),
            managed_view=ManagedView(**raw["managed_view"]),
            scope=Scope(
                goal=raw["scope"]["goal"],
                baseline=raw["scope"]["baseline"],
                depth_boundary=raw["scope"]["depth_boundary"],
                out_of_scope=tuple(raw["scope"]["out_of_scope"]),
            ),
            project=Project(
                type=ProjectType(raw["project"]["type"]),
                goal=raw["project"]["goal"],
                artifact_path=raw["project"]["artifact_path"],
                authorship_policy=raw["project"]["authorship_policy"],
                acceptance_criteria=tuple(raw["project"]["acceptance_criteria"]),
            ),
            phases=phases,
            resources=resources,
            learner_block_hashes=dict(raw["learner_block_hashes"]),
            events=events,
            intake=(
                IntakeRef(
                    status=IntakeStatus(intake_raw["status"]),
                    object_id=intake_raw["object_id"],
                    content_hash=intake_raw["content_hash"],
                )
                if intake_raw is not None
                else None
            ),
            plan_revisions=tuple(proposal(item) for item in raw["plan_revisions"]),
            capstone_contracts=tuple(proposal(item) for item in raw["capstone_contracts"]),
            operations={
                operation_id: OperationRecord(
                    command=item["command"],
                    payload_hash=item["payload_hash"],
                    event_seq=item["event_seq"],
                    event_id=item["event_id"],
                    result_object_ids=tuple(item["result_object_ids"]),
                )
                for operation_id, item in raw["operations"].items()
            },
        )

    @classmethod
    def from_json(cls, value: str | bytes | bytearray) -> Self:
        try:
            parsed = json.loads(value)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise StateValidationError(f"invalid JSON: {exc}") from exc
        if not isinstance(parsed, dict):
            raise StateValidationError("state JSON must contain an object")
        return cls.from_dict(parsed)

    def to_dict(self) -> dict[str, Any]:
        return _json_value(self)

    def to_json(self, *, indent: int | None = 2) -> str:
        return json.dumps(
            self.to_dict(),
            ensure_ascii=False,
            indent=indent,
            sort_keys=True,
            separators=(",", ":") if indent is None else None,
        )

    def validate(self) -> None:
        validate_state_dict(self.to_dict())
        self._validate_invariants()

    def _validate_invariants(self) -> None:
        errors: list[str] = []

        if self.schema_version != SCHEMA_VERSION:
            errors.append(f"schema_version must be {SCHEMA_VERSION}")

        try:
            created_at = _parse_timestamp(self.created_at)
            updated_at = _parse_timestamp(self.updated_at)
        except ValueError as exc:
            errors.append(str(exc))
            created_at = updated_at = None
        if created_at is not None and updated_at is not None and updated_at < created_at:
            errors.append("updated_at cannot precede created_at")

        if self.outcome is None:
            if self.condition is None:
                errors.append("a non-terminal state must have a condition")
            if self.next_action is None:
                errors.append("a non-terminal state must have a next_action")
        else:
            if self.condition is not None:
                errors.append("a terminal state cannot have a condition")
            if self.next_action is not None:
                errors.append("a terminal state must have next_action null")

        if self.outcome in {Outcome.COMPLETED, Outcome.COMPLETED_WITH_GAPS}:
            if self.stage is not Stage.CLOSEOUT:
                errors.append("completed outcomes require stage closeout")

        if self.archive_status is ArchiveStatus.ARCHIVED_COPY and self.outcome is None:
            errors.append("an archive copy requires a terminal outcome")

        if (self.managed_view.object_id is None) != (
            self.managed_view.learn_file_hash is None
        ):
            errors.append("managed_view object_id and learn_file_hash must be set together")

        phase_ids = [phase.id for phase in self.phases]
        if len(phase_ids) != len(set(phase_ids)):
            errors.append("phase IDs must be unique")
        resource_ids = [resource.id for resource in self.resources]
        if len(resource_ids) != len(set(resource_ids)):
            errors.append("resource IDs must be unique")
        outcome_ids = [outcome.id for phase in self.phases for outcome in phase.outcomes]
        if len(outcome_ids) != len(set(outcome_ids)):
            errors.append("learning outcome IDs must be unique across phases")

        active_statuses = {
            PhaseStatus.ACTIVE,
            PhaseStatus.REVIEW_REQUESTED,
            PhaseStatus.REVISION_REQUESTED,
        }
        active_phases = [phase for phase in self.phases if phase.status in active_statuses]
        if len(active_phases) > 1:
            errors.append("at most one phase may be active or under review/revision")
        if self.current_phase_id is not None and self.current_phase_id not in phase_ids:
            errors.append("current_phase_id must reference an existing phase")
        if self.stage is Stage.CONCEPTS and self.outcome is None:
            if len(active_phases) != 1:
                errors.append("an active concepts stage requires exactly one current phase")
            elif self.current_phase_id != active_phases[0].id:
                errors.append("current_phase_id must identify the active phase")
        elif active_phases:
            errors.append("an active phase is only legal during the concepts stage")

        phase_id_set = set(phase_ids)
        resource_id_set = set(resource_ids)
        for phase in self.phases:
            if not 1 <= len(phase.outcomes) <= 3:
                errors.append(f"phase {phase.id!r} must contain one to three outcomes")
            phase_outcome_ids = [outcome.id for outcome in phase.outcomes]
            if len(phase_outcome_ids) != len(set(phase_outcome_ids)):
                errors.append(f"phase {phase.id!r} has duplicate outcome IDs")
            if len(phase.prerequisite_phase_ids) != len(set(phase.prerequisite_phase_ids)):
                errors.append(f"phase {phase.id!r} has duplicate prerequisite IDs")
            if len(phase.resource_ids) != len(set(phase.resource_ids)):
                errors.append(f"phase {phase.id!r} has duplicate resource IDs")
            if phase.id in phase.prerequisite_phase_ids:
                errors.append(f"phase {phase.id!r} cannot depend on itself")
            missing_prerequisites = set(phase.prerequisite_phase_ids) - phase_id_set
            if missing_prerequisites:
                errors.append(
                    f"phase {phase.id!r} has unknown prerequisites: "
                    f"{sorted(missing_prerequisites)!r}"
                )
            missing_resources = set(phase.resource_ids) - resource_id_set
            if missing_resources:
                errors.append(
                    f"phase {phase.id!r} has unknown resources: {sorted(missing_resources)!r}"
                )
            legal_verdicts: dict[PhaseStatus, set[ReviewVerdict | None]] = {
                PhaseStatus.ACTIVE: {None},
                PhaseStatus.REVIEW_REQUESTED: {None},
                PhaseStatus.REVISION_REQUESTED: {
                    ReviewVerdict.TARGETED_REVISION,
                    ReviewVerdict.REPLAN,
                },
                PhaseStatus.PASSED: {ReviewVerdict.PASS},
                PhaseStatus.DEFERRED_NONBLOCKING: {
                    ReviewVerdict.DEFER_NONBLOCKING
                },
            }
            if phase.review_verdict not in legal_verdicts[phase.status]:
                errors.append(
                    f"phase {phase.id!r} has a verdict incompatible with status "
                    f"{phase.status.value!r}"
                )

        outcome_id_set = set(outcome_ids)
        for resource in self.resources:
            unknown_outcomes = set(resource.supports_outcome_ids) - outcome_id_set
            if unknown_outcomes:
                errors.append(
                    f"resource {resource.id!r} supports unknown outcomes: "
                    f"{sorted(unknown_outcomes)!r}"
                )

        approved_revisions = [
            revision for revision in self.plan_revisions if revision.status is RevisionStatus.APPROVED
        ]
        if len(approved_revisions) > 1:
            errors.append("at most one plan revision may be approved")
        plan_revision_ids = [revision.proposal_id for revision in self.plan_revisions]
        if len(plan_revision_ids) != len(set(plan_revision_ids)):
            errors.append("plan revision IDs must be unique")
        if self.approved_plan is None:
            if approved_revisions:
                errors.append("an approved plan revision requires approved_plan")
        elif len(approved_revisions) != 1:
            errors.append("approved_plan requires exactly one approved plan revision")
        else:
            revision = approved_revisions[0]
            if (
                self.approved_plan.proposal_id,
                self.approved_plan.object_id,
                self.approved_plan.content_hash,
            ) != (revision.proposal_id, revision.object_id, revision.content_hash):
                errors.append("approved_plan must match the approved plan revision exactly")

        approved_contracts = [
            contract
            for contract in self.capstone_contracts
            if contract.status is RevisionStatus.APPROVED
        ]
        if len(approved_contracts) > 1:
            errors.append("at most one capstone contract may be approved")
        contract_ids = [contract.proposal_id for contract in self.capstone_contracts]
        if len(contract_ids) != len(set(contract_ids)):
            errors.append("capstone contract IDs must be unique")

        expected_sequences = list(range(1, len(self.events) + 1))
        actual_sequences = [event.seq for event in self.events]
        if actual_sequences != expected_sequences:
            errors.append("event sequence numbers must be contiguous and start at 1")
        if self.last_event_seq != len(self.events):
            errors.append("last_event_seq must equal the last committed event sequence")
        event_ids = [event.event_id for event in self.events]
        if len(event_ids) != len(set(event_ids)):
            errors.append("event IDs must be unique")
        operation_ids = [event.operation_id for event in self.events]
        if len(operation_ids) != len(set(operation_ids)):
            errors.append("committed event operation IDs must be unique")

        for index, event in enumerate(self.events):
            if event.system_version != self.system_version:
                errors.append(f"event {event.event_id!r} has the wrong system version")
            if event.policy_version != self.policy_version:
                errors.append(f"event {event.event_id!r} has the wrong policy version")
            if index:
                previous = self.events[index - 1]
                if (
                    event.prior_stage,
                    event.prior_condition,
                ) != (
                    previous.resulting_stage,
                    previous.resulting_condition,
                ):
                    errors.append(
                        f"event {event.event_id!r} does not continue the prior event state"
                    )
        if self.events:
            final_event = self.events[-1]
            if (final_event.resulting_stage, final_event.resulting_condition) != (
                self.stage,
                self.condition,
            ):
                errors.append("the final event does not match the current stage and condition")

        event_by_operation = {event.operation_id: event for event in self.events}
        if set(self.operations) != set(event_by_operation):
            errors.append("operations must contain exactly one record for every committed event")
        for operation_id, operation in self.operations.items():
            event = event_by_operation.get(operation_id)
            if event is None:
                continue
            if (
                operation.command,
                operation.payload_hash,
                operation.event_seq,
                operation.event_id,
                operation.result_object_ids,
            ) != (
                event.command,
                event.payload_hash,
                event.seq,
                event.event_id,
                event.object_ids,
            ):
                errors.append(f"operation {operation_id!r} does not match its event")

        approval_commands = {
            "approve_plan",
            "approve_capstone_contract",
            "approve_closeout",
            "archive_copy",
        }
        for event in self.events:
            approval_values_present = (
                event.proposal_hash is not None,
                event.user_origin_ref is not None,
            )
            if approval_values_present[0] != approval_values_present[1]:
                errors.append(
                    f"event {event.event_id!r} must pair proposal_hash and user_origin_ref"
                )
            if event.command in approval_commands and not all(approval_values_present):
                errors.append(
                    f"approval event {event.event_id!r} requires proposal_hash and user_origin_ref"
                )
            registry_error = _event_registry_error(event)
            if registry_error is not None:
                errors.append(registry_error)

        if self.approved_plan is not None:
            approval_event = next(
                (
                    event
                    for event in self.events
                    if event.event_id == self.approved_plan.approval_event_id
                ),
                None,
            )
            if approval_event is None:
                errors.append("approved_plan must reference its committed approval event")
            elif (
                approval_event.command != "approve_plan"
                or approval_event.proposal_hash != self.approved_plan.content_hash
                or approval_event.user_origin_ref != self.approved_plan.user_origin_ref
            ):
                errors.append("approved_plan does not match its approval event binding")

        if errors:
            raise StateValidationError(errors)


def initial_state(
    epoch_id: str,
    title: str,
    *,
    created_at: str | datetime | None = None,
    system_version: str = DEFAULT_SYSTEM_VERSION,
    policy_version: str = DEFAULT_POLICY_VERSION,
    template_version: str = DEFAULT_TEMPLATE_VERSION,
    next_action: str = "Complete intake",
) -> BurstState:
    """Create the only legal empty epoch state."""

    return BurstState.initial(
        epoch_id=epoch_id,
        title=title,
        created_at=created_at,
        system_version=system_version,
        policy_version=policy_version,
        template_version=template_version,
        next_action=next_action,
    )


def validate_state_dict(
    value: Mapping[str, Any], *, schema_path: str | Path | None = None
) -> None:
    """Validate a state mapping against the normative Draft 2020-12 schema."""

    schema = _load_schema(Path(schema_path).resolve() if schema_path else _default_schema_path())
    validator = Draft202012Validator(schema, format_checker=_FORMAT_CHECKER)
    validation_errors = sorted(
        validator.iter_errors(dict(value)),
        key=lambda error: tuple(str(part) for part in error.absolute_path),
    )
    if validation_errors:
        messages = []
        for error in validation_errors:
            location = "$"
            for part in error.absolute_path:
                location += f"[{part}]" if isinstance(part, int) else f".{part}"
            messages.append(f"{location}: {error.message}")
        raise StateValidationError(messages)


@lru_cache(maxsize=4)
def _load_schema(path: Path) -> dict[str, Any]:
    try:
        schema = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise StateValidationError(f"cannot load state schema at {path}: {exc}") from exc
    Draft202012Validator.check_schema(schema)
    return schema


def _default_schema_path() -> Path:
    source_tree = Path(__file__).resolve().parents[2] / "schemas" / "burst-state.schema.json"
    if source_tree.is_file():
        return source_tree
    # Hatch force-includes the same normative file here in installed wheels.
    return Path(__file__).resolve().parent / "schemas" / "burst-state.schema.json"


def _timestamp(value: str | datetime | None) -> str:
    if value is None:
        moment = datetime.now(UTC)
    elif isinstance(value, datetime):
        moment = value
    else:
        return value
    if moment.tzinfo is None:
        raise StateValidationError("created_at datetime must include a timezone")
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _parse_timestamp(value: str) -> datetime:
    if not _is_rfc3339_datetime(value):
        raise ValueError(f"invalid RFC 3339 timestamp: {value!r}")
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _json_value(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if is_dataclass(value) and not isinstance(value, type):
        return {
            item.name: _json_value(getattr(value, item.name))
            for item in fields(value)
        }
    if isinstance(value, Mapping):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    return value


def _event_registry_error(event: EventRecord) -> str | None:
    """Check persisted authority against the registry without an import cycle."""

    # commands imports the model enums, so importing it at module import time
    # would make two partially initialized policy modules.  Event validation is
    # runtime work and can safely resolve the registry lazily here.
    from .commands import UnknownCommandError, command_spec

    try:
        spec = command_spec(event.command)
    except UnknownCommandError:
        return f"event {event.event_id!r} references unknown command {event.command!r}"

    if event.authorized_role not in spec.authorized_roles:
        return (
            f"event {event.event_id!r} role {event.authorized_role.value!r} is not "
            f"authorized for command {event.command!r}"
        )
    if event.prior_stage not in spec.legal_stages:
        return (
            f"event {event.event_id!r} prior stage {event.prior_stage.value!r} is not "
            f"legal for command {event.command!r}"
        )
    if event.prior_condition is None:
        if not spec.terminal_allowed:
            return (
                f"event {event.event_id!r} command {event.command!r} is not legal "
                "from a terminal state"
            )
    elif event.prior_condition not in spec.legal_conditions:
        return (
            f"event {event.event_id!r} prior condition "
            f"{event.prior_condition.value!r} is not legal for command {event.command!r}"
        )
    return None


__all__ = [
    "ArchiveStatus",
    "ApprovedRef",
    "AuthorizedRole",
    "BurstState",
    "Condition",
    "EventReason",
    "EventRecord",
    "IntakeRef",
    "IntakeStatus",
    "LearningOutcome",
    "ManagedView",
    "OperationRecord",
    "Outcome",
    "Phase",
    "PhaseStatus",
    "Project",
    "ProjectType",
    "ProposalRef",
    "ResourceReceipt",
    "ResourceRole",
    "ResourceVerdict",
    "ReviewVerdict",
    "RevisionStatus",
    "Scope",
    "Stage",
    "StateValidationError",
    "TemporalClass",
    "initial_state",
    "validate_state_dict",
]
