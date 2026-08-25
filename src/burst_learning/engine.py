"""The sole policy-aware mutation interface for a Burst Learning epoch."""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
import json
from pathlib import Path, PurePosixPath
import re
from typing import Any, Callable, Mapping, Sequence

from .capabilities import CapabilityContext
from .archive import (
    archive_manifest_from_dict,
    build_archive_manifest,
    copy_epoch_archive,
    promote_field_brief,
    verify_existing_archive_copy,
)
from .commands import RecoveryBehavior, command_spec
from .field_brief import FieldBrief, build_field_brief, materialize_field_brief
from .learn_file import (
    compare_learn_file,
    parse_learn_file,
    render_learn_file,
    sync_learner_edits as inspect_learner_edits,
)
from .models import (
    ApprovedRef,
    BurstState,
    Condition,
    EventReason,
    EventRecord,
    IntakeRef,
    IntakeStatus,
    LearningOutcome,
    ManagedView,
    OperationRecord,
    Outcome,
    Phase,
    PhaseStatus,
    Project,
    ProjectType,
    ProposalRef,
    ResourceReceipt,
    ResourceRole,
    RevisionStatus,
    ReviewVerdict,
    Scope,
    Stage,
    TemporalClass,
)
from .projection import (
    capstone_section,
    closeout_section,
    managed_object,
    phase_section,
    review_section,
    reviewed_phases_section,
    roadmap_section,
    scope_section,
    sections_from_object,
    status_section,
)
from .resource_policy import (
    ResourcePolicyError,
    evaluate_resource_receipt,
    validate_semantic_support,
)
from .store import (
    EpochStore,
    StaleEventSequenceError,
    canonical_json_bytes,
    canonical_json_hash,
    lookup_operation_intent,
    sha256_bytes,
)
from .transactions import TransactionCoordinator
from .writing import ArtifactWorkspace, validate_writing_receipt
from .validate import (
    BoundArtifact,
    Gate,
    ValidationInputs,
    ValidationResult,
    validate_gate,
)


class CommandError(RuntimeError):
    """Base class for a rejected command.  Rejections do not commit state."""


class CommandPermissionError(CommandError):
    pass


class CommandPolicyError(CommandError):
    def __init__(self, issues: Sequence[str] | str) -> None:
        self.issues = (issues,) if isinstance(issues, str) else tuple(issues)
        super().__init__("; ".join(self.issues))


class CommandPayloadError(CommandError, ValueError):
    pass


class InternalCommandError(CommandPermissionError):
    pass


@dataclass(frozen=True, slots=True)
class CommandResult:
    command: str
    operation_id: str
    event_id: str
    event_seq: int
    replayed: bool
    object_ids: tuple[str, ...]
    stage: str
    condition: str | None
    outcome: str | None
    next_action: str | None
    data: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class ResumeResult:
    state: BurstState
    recovered_transactions: tuple[str, ...]
    learn_hash: str
    learner_block_hashes: Mapping[str, str]
    guard_issues: tuple[str, ...]


@dataclass(slots=True)
class _Prepared:
    state: BurstState
    object_ids: list[str]
    sections: dict[str, str] | None = None
    proposal_hash: str | None = None
    user_origin_ref: str | None = None
    reason_code: str = "workflow_transition"
    reason_classification: str = "CORE_ENFORCED"
    reason_detail: str | None = None
    data: dict[str, Any] | None = None


class CommandEngine:
    """Evaluate the normative registry, guards, event append, and commit."""

    def __init__(
        self,
        epoch_root: str | Path,
        *,
        clock: Callable[[], datetime] | None = None,
        lock_timeout: float | None = None,
    ) -> None:
        self.store = EpochStore(epoch_root)
        self.coordinator = TransactionCoordinator(self.store, lock_timeout=lock_timeout)
        self.clock = clock or (lambda: datetime.now(UTC))

    def apply(
        self,
        command: str,
        payload: Mapping[str, Any],
        *,
        operation_id: str,
        expected_event_seq: int,
        capability: CapabilityContext,
        expected_learn_hash: str | None = None,
    ) -> CommandResult:
        """Apply a controller/user/verifier command through the registry."""

        return self._apply(
            command,
            payload,
            operation_id=operation_id,
            expected_event_seq=expected_event_seq,
            capability=capability,
            expected_learn_hash=expected_learn_hash,
            allow_internal=False,
        )

    def apply_internal(
        self,
        command: str,
        payload: Mapping[str, Any],
        *,
        operation_id: str,
        expected_event_seq: int,
        origin_reference: str = "deterministic-core:auto-transition",
        expected_learn_hash: str | None = None,
    ) -> CommandResult:
        """Run one internal transition; this API supplies the core capability."""

        return self._apply(
            command,
            payload,
            operation_id=operation_id,
            expected_event_seq=expected_event_seq,
            capability=CapabilityContext.internal(origin_reference=origin_reference),
            expected_learn_hash=expected_learn_hash,
            allow_internal=True,
        )

    def resume(self) -> ResumeResult:
        """Recover first, verify the authoritative pair, and re-run local guards."""

        recovered = self.coordinator.reconcile()
        pair = self.coordinator.verify_current_pair()
        state = BurstState.from_dict(self.store.load_state())
        if state.outcome is not None:
            self._materialize_approved_field_brief(state)
        learn = self.store.root.joinpath("LEARN.md").read_bytes()
        parsed = parse_learn_file(learn)
        issues: list[str] = []
        if parsed.learn_file_hash != pair.learn_hash:
            issues.append("LEARN.md changed during resume verification")
        if dict(parsed.learner_block_hashes) != dict(state.learner_block_hashes):
            issues.append("learner edits are not synchronized")
        if state.stage is Stage.RESOURCE_VALIDATION and state.condition is Condition.BLOCKED:
            issues.append("resource validation remains blocked; repair receipts before release")
        return ResumeResult(
            state=state,
            recovered_transactions=tuple(item.transaction_id for item in recovered),
            learn_hash=pair.learn_hash,
            learner_block_hashes=parsed.learner_block_hashes,
            guard_issues=tuple(issues),
        )

    def validation_inputs(
        self,
        gate: Gate | str,
        *,
        as_of: str | datetime | None = None,
    ) -> ValidationInputs:
        """Reconstruct one gate's immutable inputs from committed event refs."""

        state = BurstState.from_dict(self.store.load_state())
        return self._validation_inputs_for_state(state, Gate(gate), as_of=as_of)

    def validate(
        self,
        gate: Gate | str,
        *,
        as_of: str | datetime | None = None,
    ) -> ValidationResult:
        """Run a pure read-only gate over the current committed epoch."""

        selected = Gate(gate)
        state = BurstState.from_dict(self.store.load_state())
        return validate_gate(
            state,
            selected,
            inputs=self._validation_inputs_for_state(state, selected, as_of=as_of),
        )

    def build_archive_proposal(
        self,
        *,
        operation_id: str,
        archive_root: str | Path,
        destination: str,
        library_root: str | Path,
        library_name: str,
    ) -> dict[str, Any]:
        """Build, but do not apply, the exact copy-only archive approval payload."""

        self.coordinator.verify_current_pair()
        state = BurstState.from_dict(self.store.load_state())
        if state.outcome is None:
            raise CommandPolicyError("archive proposal requires a terminal outcome")
        if state.archive_status.value != "not_archived":
            raise CommandPolicyError("epoch already has a committed archive copy")
        _identifier(operation_id, "operation_id")
        destination_text = _relative_path(destination, "destination")
        library_name_text = _relative_path(library_name, "library_name")
        inputs = self._validation_inputs_for_state(state, Gate.CLOSEOUT, as_of=None)
        if inputs.closeout_packet is None:
            raise CommandPolicyError("approved closeout packet is unavailable")
        closeout_payload = inputs.closeout_packet.payload
        field_object = inputs.field_brief
        field_path = self.store.root / "FIELD_BRIEF.md"
        if field_object is None:
            if (
                closeout_payload.get("supported_understanding") is not False
                or closeout_payload.get("field_brief_hash") is not None
                or closeout_payload.get("field_brief_content_hash") is not None
            ):
                raise CommandPolicyError(
                    "a terminal epoch without a field brief must explicitly record no supported understanding"
                )
            if field_path.exists() or field_path.is_symlink():
                raise CommandPolicyError(
                    "unapproved FIELD_BRIEF.md bytes cannot be included in an unsupported archive"
                )
            field_object_hash: str | None = None
            content_hash: str | None = None
        else:
            field_object_hash = field_object.content_hash
            content_hash = _hash(
                field_object.payload.get("content_hash"), "field_brief_content_hash"
            )
            if (
                closeout_payload.get("supported_understanding") is not True
                or closeout_payload.get("field_brief_hash") != field_object_hash
                or closeout_payload.get("field_brief_content_hash") != content_hash
            ):
                raise CommandPolicyError(
                    "approved closeout and field brief bindings are inconsistent"
                )
            if not field_path.is_file() or sha256_bytes(field_path.read_bytes()) != content_hash:
                raise CommandPolicyError("approved field brief bytes are absent or changed")

        source_manifest = build_archive_manifest(self.store.root)
        entries = [
            {
                "source_path": item.path,
                "destination_path": f"{destination_text}/{item.path}",
                "sha256": item.sha256,
                "size": item.size,
            }
            for item in source_manifest.files
        ]
        workflow_manifest = {
            "kind": "archive_manifest",
            "version": 1,
            "mode": "copy",
            "operation_id": operation_id,
            "archive_root": str(Path(archive_root).absolute()),
            "destination": destination_text,
            "library_root": str(Path(library_root).absolute()),
            "library_name": library_name_text,
            "source_manifest": source_manifest.to_dict(),
            "source_manifest_hash": source_manifest.manifest_hash,
            "entries": entries,
            "file_count": source_manifest.file_count,
            "source_files_moved": False,
            "source_files_deleted": False,
            "field_brief_hash": field_object_hash,
            "field_brief_content_hash": content_hash,
        }
        manifest_hash = canonical_json_hash(workflow_manifest)
        return {
            "operation_id": operation_id,
            "archive_root": workflow_manifest["archive_root"],
            "destination": destination_text,
            "manifest": workflow_manifest,
            "manifest_hash": manifest_hash,
            "source_manifest_hash": source_manifest.manifest_hash,
            "library_root": workflow_manifest["library_root"],
            "library_name": library_name_text,
            "field_brief_hash": field_object_hash,
            "field_brief_content_hash": content_hash,
        }

    def _apply(
        self,
        command: str,
        payload: Mapping[str, Any],
        *,
        operation_id: str,
        expected_event_seq: int,
        capability: CapabilityContext,
        expected_learn_hash: str | None,
        allow_internal: bool,
    ) -> CommandResult:
        spec = command_spec(command)
        if spec.internal_only and command != "sync_learner_edits" and not allow_internal:
            raise InternalCommandError(f"command {command!r} is internal-only")
        if not isinstance(payload, Mapping) or any(not isinstance(key, str) for key in payload):
            raise CommandPayloadError("command payload must be an object with string keys")
        payload_data = dict(payload)
        payload_hash = canonical_json_hash(payload_data)
        _identifier(operation_id, "operation_id")

        self.coordinator.reconcile()
        state = BurstState.from_dict(self.store.load_state())
        if capability.role not in spec.authorized_roles:
            raise CommandPermissionError(
                f"{capability.role.value} cannot invoke {command}; expected one of "
                f"{sorted(role.value for role in spec.authorized_roles)!r}"
            )

        # Idempotent replay is evaluated before present-stage legality.  The
        # first successful command usually changed that stage, so applying the
        # current-stage guard first would incorrectly reject exact retries.
        existing = lookup_operation_intent(
            state.to_dict(),
            operation_id,
            command=command,
            payload_hash=payload_hash,
        )
        if existing is not None:
            event = state.events[int(existing["event_seq"]) - 1]
            if command == "approve_closeout" and state.outcome is not None:
                self._materialize_approved_field_brief(state)
            return self._result(state, event, replayed=True, data={})
        if not spec.permits(
            role=capability.role,
            stage=state.stage.value,
            condition=state.condition.value if state.condition is not None else None,
        ):
            raise CommandPolicyError(
                f"{command} is illegal in stage={state.stage.value}, "
                f"condition={state.condition.value if state.condition else None}"
            )

        if expected_event_seq != state.last_event_seq:
            raise StaleEventSequenceError(expected_event_seq, state.last_event_seq)
        if command == "archive_copy" and payload_data.get("operation_id") != operation_id:
            raise CommandPayloadError(
                "archive payload operation_id must equal the workflow operation ID"
            )

        if command != "sync_learner_edits" and spec.recovery_behavior in {
            RecoveryBehavior.TWO_FILE_TRANSACTION,
            RecoveryBehavior.CONTENT_OBJECT_THEN_TWO_FILE,
        }:
            self.coordinator.verify_current_pair()

        timestamp = _timestamp(self.clock())
        handler = getattr(self, f"_handle_{command}", None)
        if handler is None:
            raise CommandPayloadError(f"no engine handler exists for {command!r}")
        prepared: _Prepared = handler(state, payload_data, capability, timestamp)

        if prepared.sections is not None:
            return self._commit_two_file(
                command,
                payload_hash,
                operation_id,
                expected_event_seq,
                expected_learn_hash,
                capability,
                timestamp,
                prepared,
            )
        return self._commit_state_only(
            command,
            payload_hash,
            operation_id,
            expected_event_seq,
            capability,
            timestamp,
            prepared,
        )

    def _commit_two_file(
        self,
        command: str,
        payload_hash: str,
        operation_id: str,
        expected_event_seq: int,
        expected_learn_hash: str | None,
        capability: CapabilityContext,
        timestamp: str,
        prepared: _Prepared,
    ) -> CommandResult:
        assert prepared.sections is not None
        current = self.store.root.joinpath("LEARN.md").read_bytes()
        state_before = BurstState.from_dict(self.store.load_state())
        expected_hash = expected_learn_hash or state_before.managed_view.learn_file_hash
        if expected_hash is None:
            raise CommandPolicyError("committed state has no LEARN.md hash")
        rendered = render_learn_file(
            current,
            prepared.sections,
            expected_learn_hash=expected_hash,
            expected_learner_block_hashes=state_before.learner_block_hashes,
        )
        view_object_id = self.store.put_object(managed_object(prepared.sections))
        prepared.object_ids.append(view_object_id)
        prospective = _transition(
            prepared.state,
            managed_view=ManagedView(
                object_id=view_object_id,
                learn_file_hash=rendered.learn_file_hash,
            ),
            learner_block_hashes=rendered.learner_block_hashes,
        )
        prospective, event = self._append_event(
            state_before,
            prospective,
            command=command,
            payload_hash=payload_hash,
            operation_id=operation_id,
            capability=capability,
            timestamp=timestamp,
            prepared=prepared,
        )
        self._enforce_transition_gates(command, prospective, prepared)
        self.coordinator.commit(
            prospective,
            rendered.rendered_learn,
            expected_event_seq=expected_event_seq,
            expected_learn_hash=expected_hash,
            transaction_id=f"txn-{sha256_bytes(operation_id.encode())[:32]}",
        )
        committed = BurstState.from_dict(self.store.load_state())
        if command == "approve_closeout":
            self._materialize_approved_field_brief(committed)
        return self._result(committed, event, replayed=False, data=prepared.data or {})

    def _commit_state_only(
        self,
        command: str,
        payload_hash: str,
        operation_id: str,
        expected_event_seq: int,
        capability: CapabilityContext,
        timestamp: str,
        prepared: _Prepared,
    ) -> CommandResult:
        state_before = BurstState.from_dict(self.store.load_state())
        prospective, event = self._append_event(
            state_before,
            prepared.state,
            command=command,
            payload_hash=payload_hash,
            operation_id=operation_id,
            capability=capability,
            timestamp=timestamp,
            prepared=prepared,
        )
        self._enforce_transition_gates(command, prospective, prepared)
        self.store.save_state(prospective, expected_event_seq=expected_event_seq)
        committed = BurstState.from_dict(self.store.load_state())
        return self._result(committed, event, replayed=False, data=prepared.data or {})

    def _enforce_transition_gates(
        self,
        command: str,
        state: BurstState,
        prepared: _Prepared,
    ) -> None:
        selected: tuple[Gate, ...]
        if command == "approve_plan":
            selected = (Gate.PLAN,)
        elif command == "release_phase":
            selected = (Gate.RESOURCES, Gate.PHASE)
        elif (
            command == "record_session_close"
            and prepared.data
            and prepared.data.get("closeout")
            and state.project.type is ProjectType.WRITING
            and prepared.data["closeout"].get("writing_receipt_hash") is not None
        ):
            selected = (Gate.CAPSTONE,)
        elif command == "approve_closeout":
            selected = (Gate.CLOSEOUT,)
        elif command == "archive_copy":
            selected = (Gate.ARCHIVE,)
        else:
            return
        as_of = (prepared.data or {}).get("as_of")
        for gate in selected:
            result = validate_gate(
                state,
                gate,
                inputs=self._validation_inputs_for_state(state, gate, as_of=as_of),
            )
            if not result.passed:
                raise CommandPolicyError(
                    [f"{issue.code}: {issue.message}" for issue in result.issues if issue.blocking]
                )

    def _validation_inputs_for_state(
        self,
        state: BurstState,
        gate: Gate,
        *,
        as_of: str | datetime | None,
    ) -> ValidationInputs:
        objects: list[tuple[str, Mapping[str, Any]]] = []
        seen: set[str] = set()
        for event in state.events:
            for object_id in event.object_ids:
                if object_id in seen:
                    continue
                seen.add(object_id)
                value = self.store.get_object(object_id)
                if isinstance(value, Mapping):
                    objects.append((object_id, value))

        def bound(object_id: str, value: Mapping[str, Any]) -> BoundArtifact:
            return BoundArtifact(object_id, value)

        plan: BoundArtifact | None = None
        if state.approved_plan is not None:
            value = self.store.get_object(state.approved_plan.object_id)
            if isinstance(value, Mapping):
                plan = bound(state.approved_plan.object_id, value)

        checks: dict[str, BoundArtifact] = {}
        semantic_by_subject: dict[tuple[str, str], BoundArtifact] = {}
        primers: dict[str, BoundArtifact] = {}
        phase_packets: dict[str, BoundArtifact] = {}
        answerability_by_id: dict[str, BoundArtifact] = {}
        closeout_packets: list[BoundArtifact] = []
        closeout_reviews: dict[str, BoundArtifact] = {}
        field_briefs: dict[str, BoundArtifact] = {}
        capstone_receipts: list[BoundArtifact] = []
        archive_manifests: list[BoundArtifact] = []
        archive_receipts: list[BoundArtifact] = []
        for object_id, value in objects:
            kind = value.get("kind")
            item = bound(object_id, value)
            if kind == "resource_check" and isinstance(value.get("resource_id"), str):
                checks[value["resource_id"]] = item
            elif kind == "resource_support":
                resource_id = value.get("resource_id")
                outcome_id = value.get("outcome_id")
                if isinstance(resource_id, str) and isinstance(outcome_id, str):
                    semantic_by_subject[(resource_id, outcome_id)] = item
            elif kind == "hermes_generated_primer" and isinstance(value.get("resource_id"), str):
                primers[value["resource_id"]] = item
            elif kind == "phase_packet" and isinstance(value.get("phase_id"), str):
                phase_packets[value["phase_id"]] = item
            elif kind == "phase_answerability":
                answerability_by_id[object_id] = item
            elif kind == "writing":
                capstone_receipts.append(item)
            elif kind == "closeout_packet":
                closeout_packets.append(item)
            elif kind == "closeout_honesty":
                closeout_reviews[object_id] = item
            elif kind == "field_brief":
                field_briefs[object_id] = item
            elif kind == "archive_manifest":
                archive_manifests.append(item)
            elif kind == "archive_copy_receipt":
                archive_receipts.append(item)

        phase_packet = (
            phase_packets.get(state.current_phase_id)
            if state.current_phase_id is not None
            else None
        )
        if phase_packet is None and phase_packets:
            phase_packet = next(reversed(phase_packets.values()))
        phase_answerability: BoundArtifact | None = None
        effective_as_of = as_of
        if phase_packet is not None:
            answerability_id = phase_packet.payload.get("answerability_object_id")
            if isinstance(answerability_id, str):
                phase_answerability = answerability_by_id.get(answerability_id)
            if effective_as_of is None:
                candidate = phase_packet.payload.get("phase_start_at")
                if isinstance(candidate, str):
                    effective_as_of = candidate

        contract: BoundArtifact | None = None
        approved_contracts = [
            item for item in state.capstone_contracts if item.status is RevisionStatus.APPROVED
        ]
        if len(approved_contracts) == 1:
            reference = approved_contracts[0]
            value = self.store.get_object(reference.object_id)
            if isinstance(value, Mapping):
                contract = bound(reference.object_id, value)

        closeout_packet = closeout_packets[-1] if closeout_packets else None
        closeout_review: BoundArtifact | None = None
        field_brief: BoundArtifact | None = None
        if closeout_packet is not None:
            review_id = closeout_packet.payload.get("honesty_review_hash")
            brief_id = closeout_packet.payload.get("field_brief_hash")
            if isinstance(review_id, str):
                closeout_review = closeout_reviews.get(review_id)
            if isinstance(brief_id, str):
                field_brief = field_briefs.get(brief_id)

        return ValidationInputs(
            plan=plan,
            resource_checks=checks,
            resource_semantic_reviews=tuple(semantic_by_subject.values()),
            primer_packets=primers,
            phase_packet=phase_packet,
            phase_answerability=phase_answerability,
            capstone_contract=contract,
            capstone_receipts=tuple(capstone_receipts),
            closeout_packet=closeout_packet,
            closeout_review=closeout_review,
            field_brief=field_brief,
            archive_manifest=archive_manifests[-1] if archive_manifests else None,
            archive_copy_receipt=archive_receipts[-1] if archive_receipts else None,
            as_of=effective_as_of,
        )

    def _materialize_approved_field_brief(self, state: BurstState) -> None:
        approvals = [event for event in state.events if event.command == "approve_closeout"]
        if state.outcome is None or len(approvals) != 1:
            return
        packet_id = approvals[0].proposal_hash
        if packet_id is None:
            raise CommandPolicyError("approved closeout event has no exact packet hash")
        packet = self.store.get_object(packet_id)
        if not isinstance(packet, Mapping) or packet.get("kind") != "closeout_packet":
            raise CommandPolicyError("approved closeout packet is absent or corrupt")
        if packet.get("field_brief_hash") is None:
            if packet.get("field_brief_content_hash") is not None:
                raise CommandPolicyError("closeout packet has inconsistent field brief hashes")
            return
        brief_id = _hash(packet.get("field_brief_hash"), "field_brief_hash")
        expected_content_hash = _hash(
            packet.get("field_brief_content_hash"), "field_brief_content_hash"
        )
        value = self.store.get_object(brief_id)
        if not isinstance(value, Mapping) or value.get("kind") != "field_brief":
            raise CommandPolicyError("approved field brief object is absent or corrupt")
        raw_content = value.get("content")
        if not isinstance(raw_content, str) or not raw_content:
            raise CommandPolicyError("approved field brief content is missing")
        content = raw_content.encode("utf-8")
        if sha256_bytes(content) != expected_content_hash:
            raise CommandPolicyError("approved field brief content hash is corrupt")
        materialize_field_brief(
            self.store.root,
            FieldBrief(content, expected_content_hash, 0, 0),
            expected_hash=expected_content_hash,
        )

    def _append_event(
        self,
        previous: BurstState,
        prospective: BurstState,
        *,
        command: str,
        payload_hash: str,
        operation_id: str,
        capability: CapabilityContext,
        timestamp: str,
        prepared: _Prepared,
    ) -> tuple[BurstState, EventRecord]:
        seq = previous.last_event_seq + 1
        event = EventRecord(
            seq=seq,
            event_id=f"event-{seq}-{payload_hash[:16]}",
            operation_id=operation_id,
            command=command,
            authorized_role=capability.role,
            prior_stage=previous.stage,
            resulting_stage=prospective.stage,
            prior_condition=previous.condition,
            resulting_condition=prospective.condition,
            payload_hash=payload_hash,
            object_ids=tuple(dict.fromkeys(prepared.object_ids)),
            system_version=previous.system_version,
            policy_version=previous.policy_version,
            timestamp=timestamp,
            reason=EventReason(
                code=prepared.reason_code,
                classification=prepared.reason_classification,
                detail=prepared.reason_detail,
            ),
            proposal_hash=prepared.proposal_hash,
            user_origin_ref=prepared.user_origin_ref,
        )
        operation = OperationRecord(
            command=command,
            payload_hash=payload_hash,
            event_seq=seq,
            event_id=event.event_id,
            result_object_ids=event.object_ids,
        )
        operations = dict(previous.operations)
        operations[operation_id] = operation
        committed = replace(
            prospective,
            updated_at=timestamp,
            last_event_seq=seq,
            events=previous.events + (event,),
            operations=operations,
        )
        committed.validate()
        return committed, event

    def _result(
        self,
        state: BurstState,
        event: EventRecord,
        *,
        replayed: bool,
        data: Mapping[str, Any],
    ) -> CommandResult:
        return CommandResult(
            command=event.command,
            operation_id=event.operation_id,
            event_id=event.event_id,
            event_seq=event.seq,
            replayed=replayed,
            object_ids=event.object_ids,
            stage=state.stage.value,
            condition=state.condition.value if state.condition is not None else None,
            outcome=state.outcome.value if state.outcome is not None else None,
            next_action=state.next_action,
            data=dict(data),
        )

    # ------------------------------------------------------------------
    # Command handlers.  Each returns an in-memory legal state transition;
    # only the commit methods above append events or write authoritative files.

    def _handle_record_intake(
        self,
        state: BurstState,
        payload: dict[str, Any],
        capability: CapabilityContext,
        timestamp: str,
    ) -> _Prepared:
        required = {
            "status",
            "goal",
            "baseline",
            "depth_boundary",
            "out_of_scope",
            "project",
            "confirmation_ref",
        }
        _exact_fields(payload, required, "record_intake")
        if payload["status"] != "confirmed":
            raise CommandPolicyError("planning cannot begin until intake is confirmed")
        _text(payload["confirmation_ref"], "confirmation_ref")
        scope, project = _scope_and_project(payload)
        intake_object = dict(payload)
        object_id = self.store.put_object({"kind": "intake", "version": 1, **intake_object})
        sections = self._sections(state)
        sections["SCOPE"] = scope_section(payload)
        prospective = _transition(
            state,
            stage=Stage.PLANNING,
            scope=scope,
            project=project,
            intake=IntakeRef(IntakeStatus.CONFIRMED, object_id, object_id),
            next_action="Review the proposed minimum roadmap and exact approval hash",
        )
        sections["STATUS"] = status_section(prospective)
        return _Prepared(
            prospective,
            [object_id],
            sections,
            reason_code="intake_recorded",
            reason_detail=payload["confirmation_ref"],
            data={"intake_hash": object_id},
        )

    def _handle_propose_plan(
        self,
        state: BurstState,
        payload: dict[str, Any],
        capability: CapabilityContext,
        timestamp: str,
    ) -> _Prepared:
        if state.intake is None or state.intake.status is not IntakeStatus.CONFIRMED:
            raise CommandPolicyError("confirmed intake is required")
        plan = _validate_plan(payload, state)
        object_id = self.store.put_object({"kind": "plan_revision", "version": 1, **plan})
        revisions = tuple(
            replace(item, status=RevisionStatus.SUPERSEDED)
            if item.status is RevisionStatus.PROPOSED
            else item
            for item in state.plan_revisions
        ) + (
            ProposalRef(
                proposal_id=plan["proposal_id"],
                object_id=object_id,
                content_hash=object_id,
                status=RevisionStatus.PROPOSED,
                created_at=timestamp,
            ),
        )
        prospective = _transition(
            state,
            stage=Stage.PLANNING,
            plan_revisions=revisions,
            next_action=f"Approve plan {plan['proposal_id']} with SHA-256 {object_id}",
        )
        sections = self._sections(state)
        sections["ROADMAP"] = roadmap_section(plan)
        sections["STATUS"] = status_section(prospective)
        return _Prepared(
            prospective,
            [object_id],
            sections,
            reason_code="plan_proposed",
            data={"proposal_id": plan["proposal_id"], "proposal_hash": object_id},
        )

    def _handle_approve_plan(
        self,
        state: BurstState,
        payload: dict[str, Any],
        capability: CapabilityContext,
        timestamp: str,
    ) -> _Prepared:
        _exact_fields(payload, {"proposal_id", "proposal_hash"}, "approve_plan")
        proposal = self._proposal(
            state.plan_revisions,
            _text(payload["proposal_id"], "proposal_id"),
            _hash(payload["proposal_hash"], "proposal_hash"),
        )
        plan = self.store.get_object(proposal.object_id)
        if not isinstance(plan, Mapping) or plan.get("kind") != "plan_revision":
            raise CommandPolicyError("approved plan object has the wrong kind")
        revisions = tuple(
            replace(item, status=RevisionStatus.APPROVED)
            if item.proposal_id == proposal.proposal_id
            else replace(item, status=RevisionStatus.SUPERSEDED)
            if item.status is RevisionStatus.PROPOSED
            else item
            for item in state.plan_revisions
        )
        event_id = f"event-{state.last_event_seq + 1}-{canonical_json_hash(payload)[:16]}"
        approved = ApprovedRef(
            proposal_id=proposal.proposal_id,
            object_id=proposal.object_id,
            content_hash=proposal.content_hash,
            approval_event_id=event_id,
            approved_at=timestamp,
            user_origin_ref=capability.origin_reference,
        )
        prospective = _transition(
            state,
            stage=Stage.RESOURCE_VALIDATION,
            condition=Condition.ACTIVE,
            approved_plan=approved,
            plan_revisions=revisions,
            next_action="Run autonomous resource validation for the first phase",
        )
        sections = self._sections(state)
        sections["STATUS"] = status_section(prospective)
        sections["ROADMAP"] = roadmap_section(plan)
        return _Prepared(
            prospective,
            [],
            sections,
            proposal_hash=proposal.content_hash,
            user_origin_ref=capability.origin_reference,
            reason_code="plan_approved",
            data={"approved_plan_hash": proposal.content_hash},
        )

    def _handle_record_resource_check(
        self,
        state: BurstState,
        payload: dict[str, Any],
        capability: CapabilityContext,
        timestamp: str,
    ) -> _Prepared:
        _exact_fields(payload, {"phase_id", "outcome_id", "phase_start_at", "receipt"}, "record_resource_check")
        plan = self._approved_plan(state)
        phase = _plan_phase(plan, _text(payload["phase_id"], "phase_id"))
        outcome_data = _plan_outcome(phase, _text(payload["outcome_id"], "outcome_id"))
        outcome = _learning_outcome(outcome_data)
        try:
            evaluation = evaluate_resource_receipt(
                _mapping(payload["receipt"], "receipt"),
                outcome=outcome,
                phase_start_at=_text(payload["phase_start_at"], "phase_start_at"),
                approval_envelope=_mapping(plan["approval_envelope"], "approval_envelope"),
            )
        except ResourcePolicyError as exc:
            raise CommandPayloadError(str(exc)) from exc
        wrapper = {
            "kind": "resource_check",
            "version": 1,
            "phase_id": phase["id"],
            "outcome_id": outcome.id,
            # These facts deliberately live at the top level as the stable
            # pure-validator contract.  The complete adapter receipt remains
            # below for replay and independent re-evaluation.
            "resource_id": evaluation.receipt.id,
            "observed_at": evaluation.receipt.observed_at,
            "final_url": evaluation.receipt.final_url,
            "content_fingerprint": evaluation.receipt.content_fingerprint,
            "exact_locator_verified": bool(evaluation.receipt.locator),
            "access_policy_passed": evaluation.receipt.access_passed is True,
            "paywall_or_login_required": bool(
                payload["receipt"].get("paywalled")
                or payload["receipt"].get("login_required")
            ),
            "generic_redirect": payload["receipt"].get("generic_redirect"),
            "linked_asset_required": False,
            "linked_asset_access_passed": payload["receipt"].get(
                "linked_asset_accessible"
            ),
            "approval_envelope_hash": canonical_json_hash(
                _mapping(plan["approval_envelope"], "approval_envelope")
            ),
            "replacement_envelope_match": (
                True if evaluation.receipt.predecessor_resource_id is not None else None
            ),
            "material_change": (
                False if evaluation.receipt.predecessor_resource_id is not None else None
            ),
            "materiality_ambiguous": (
                False if evaluation.receipt.predecessor_resource_id is not None else None
            ),
            "receipt": dict(payload["receipt"]),
            "evaluation": {
                "passed": evaluation.passed,
                "issues": list(evaluation.issues),
                "compact_receipt": asdict(evaluation.receipt),
            },
        }
        object_id = self.store.put_object(wrapper)
        object_ids = [object_id]
        primer_object_id: str | None = None
        if evaluation.primer_payload is not None:
            primer_object_id = self.store.put_object(dict(evaluation.primer_payload))
            if primer_object_id != evaluation.receipt.primer_hash:
                raise CommandPolicyError("generated primer object hash is inconsistent")
            object_ids.append(primer_object_id)
        next_action = (
            "Record exact semantic support for the verified resource"
            if evaluation.passed
            else "Repair or replace the failed resource without changing the approved envelope"
        )
        prospective = _transition(state, next_action=next_action)
        return _Prepared(
            prospective,
            object_ids,
            reason_code="resource_check_pass" if evaluation.passed else "resource_check_fail",
            reason_classification="CORE_ENFORCED",
            reason_detail=f"{phase['id']}:{outcome.id}:{'pass' if evaluation.passed else 'fail'}",
            data={
                "resource_object_id": object_id,
                "primer_object_id": primer_object_id,
                "passed": evaluation.passed,
                "issues": list(evaluation.issues),
            },
        )

    def _handle_record_semantic_support(
        self,
        state: BurstState,
        payload: dict[str, Any],
        capability: CapabilityContext,
        timestamp: str,
    ) -> _Prepared:
        _exact_fields(payload, {"resource_object_id", "support"}, "record_semantic_support")
        resource_object_id = _hash(payload["resource_object_id"], "resource_object_id")
        resource = self.store.get_object(resource_object_id)
        if not isinstance(resource, Mapping) or resource.get("kind") != "resource_check":
            raise CommandPolicyError("semantic receipt does not reference a resource-check object")
        compact = _mapping(_mapping(resource["evaluation"], "evaluation")["compact_receipt"], "compact_receipt")
        support_payload = _mapping(payload["support"], "support")
        plan = self._approved_plan(state)
        phase = _plan_phase(plan, _text(resource["phase_id"], "resource.phase_id"))
        hashes = {item["id"]: item["content_hash"] for item in phase["outcomes"]}
        try:
            support = validate_semantic_support(
                support_payload,
                expected_phase_id=phase["id"],
                expected_resource_id=_text(compact["id"], "resource.id"),
                expected_resource_payload_hash=resource_object_id,
                expected_outcome_hashes=hashes,
            )
        except ResourcePolicyError as exc:
            raise CommandPayloadError(str(exc)) from exc
        if len(hashes) != 1 or resource.get("outcome_id") not in hashes:
            raise CommandPolicyError(
                "MVP semantic resource receipts must bind one exact phase outcome"
            )
        outcome_id = _text(resource["outcome_id"], "resource.outcome_id")
        wrapper = {
            "kind": "resource_support",
            "version": 1,
            **asdict(support),
            "outcome_id": outcome_id,
            "outcome_hash": hashes[outcome_id],
            "resource_fingerprint": compact.get("content_fingerprint"),
        }
        object_id = self.store.put_object(wrapper)
        passed = support.verdict == "pass" and support.answerable
        prospective = _transition(
            state,
            next_action=(
                "Run the deterministic resource gate"
                if passed
                else "Repair semantic support; no learner task may release"
            ),
        )
        return _Prepared(
            prospective,
            [object_id],
            reason_code="semantic_support_pass" if passed else "semantic_support_fail",
            reason_classification="SEMANTIC_REVIEW",
            reason_detail=f"{phase['id']}:{support.resource_id}:{support.verdict}",
            data={"semantic_object_id": object_id, "passed": passed},
        )

    def _handle_pass_resource_gate(
        self,
        state: BurstState,
        payload: dict[str, Any],
        capability: CapabilityContext,
        timestamp: str,
    ) -> _Prepared:
        _exact_fields(payload, {"phase_id", "phase_start_at"}, "pass_resource_gate")
        plan = self._approved_plan(state)
        phase = _plan_phase(plan, _text(payload["phase_id"], "phase_id"))
        accepted, issues = self._accepted_resources(
            state,
            phase,
            plan,
            phase_start_at=_text(payload["phase_start_at"], "phase_start_at"),
        )
        if issues:
            raise CommandPolicyError(issues)
        prospective = _transition(
            state,
            condition=Condition.ACTIVE,
            next_action=f"Release {phase['title']} as the one current phase",
        )
        return _Prepared(
            prospective,
            [],
            reason_code="resource_gate_passed",
            reason_detail=phase["id"],
            data={"phase_id": phase["id"], "resource_ids": [item[0].id for item in accepted]},
        )

    def _handle_release_phase(
        self,
        state: BurstState,
        payload: dict[str, Any],
        capability: CapabilityContext,
        timestamp: str,
    ) -> _Prepared:
        _exact_fields(payload, {"phase_packet", "phase_start_at"}, "release_phase")
        packet = _mapping(payload["phase_packet"], "phase_packet")
        _exact_fields(
            packet,
            {"phase_id", "title", "why", "outcomes", "resource_ids", "task", "answerability"},
            "phase_packet",
        )
        plan = self._approved_plan(state)
        planned = _plan_phase(plan, _text(packet["phase_id"], "phase_id"))
        if _normalised_json(packet["outcomes"]) != _normalised_json(planned["outcomes"]):
            raise CommandPolicyError("released outcomes differ from the exact approved plan")
        if packet["title"] != planned["title"]:
            raise CommandPolicyError("released phase title differs from the approved plan")
        task = _mapping(packet["task"], "task")
        _exact_fields(
            task,
            {"produce", "why", "shape", "example", "do_not", "stop_when", "review_standard"},
            "phase task",
        )
        for field in ("produce", "why", "shape", "do_not", "stop_when", "review_standard"):
            _text(task[field], f"task.{field}")
        if task["example"] is not None:
            _text(task["example"], "task.example")
        _reject_vague_task(task)

        if not state.events or state.events[-1].command != "pass_resource_gate":
            raise CommandPolicyError("the immediately preceding command must pass the resource gate")
        if state.events[-1].reason.detail != planned["id"]:
            raise CommandPolicyError("resource gate PASS belongs to a different phase")
        accepted, issues = self._accepted_resources(
            state,
            planned,
            plan,
            phase_start_at=_text(payload["phase_start_at"], "phase_start_at"),
        )
        if issues:
            raise CommandPolicyError(issues)
        requested_ids = _texts(packet["resource_ids"], "resource_ids")
        accepted_by_id = {receipt.id: (receipt, wrapper_id, wrapper) for receipt, wrapper_id, wrapper in accepted}
        if set(requested_ids) != set(accepted_by_id):
            raise CommandPolicyError("phase packet resource IDs differ from gate-accepted resources")
        answerability = _mapping(packet["answerability"], "answerability")
        _exact_fields(
            answerability,
            {
                "kind",
                "phase_id",
                "task_hash",
                "outcome_hashes",
                "verdict",
                "unstated_prerequisites",
                "limitations",
                "reviewed_at",
            },
            "answerability",
        )
        expected_outcome_hashes = {
            item["id"]: item["content_hash"] for item in planned["outcomes"]
        }
        answerability_issues: list[str] = []
        if answerability.get("kind") != "phase_answerability":
            answerability_issues.append("answerability kind must be phase_answerability")
        if answerability.get("phase_id") != planned["id"]:
            answerability_issues.append("answerability phase is stale")
        if answerability.get("task_hash") != canonical_json_hash(task):
            answerability_issues.append("answerability is not bound to the exact task")
        if _mapping(answerability.get("outcome_hashes"), "answerability.outcome_hashes") != expected_outcome_hashes:
            answerability_issues.append("answerability is not bound to the exact outcomes")
        if answerability.get("verdict") != "pass":
            answerability_issues.append("answerability semantic verdict did not pass")
        unstated = _texts(
            answerability.get("unstated_prerequisites"),
            "answerability.unstated_prerequisites",
            empty=True,
        )
        if unstated:
            answerability_issues.append(
                f"phase task has unstated prerequisites: {list(unstated)!r}"
            )
        _texts(answerability.get("limitations"), "answerability.limitations")
        _text(answerability.get("reviewed_at"), "answerability.reviewed_at")
        if answerability_issues:
            raise CommandPolicyError(answerability_issues)
        answerability_id = self.store.put_object(dict(answerability))

        existing_ids = {phase.id for phase in state.phases}
        if planned["id"] in existing_ids:
            raise CommandPolicyError("phase has already been released")
        prerequisites = tuple(planned["prerequisite_phase_ids"])
        status_by_id = {phase.id: phase.status for phase in state.phases}
        bad_prerequisites = [
            item
            for item in prerequisites
            if status_by_id.get(item)
            not in {PhaseStatus.PASSED, PhaseStatus.DEFERRED_NONBLOCKING}
        ]
        if bad_prerequisites:
            raise CommandPolicyError(
                f"phase prerequisites have not passed: {bad_prerequisites!r}"
            )
        outcomes = tuple(_learning_outcome(item) for item in planned["outcomes"])
        phase = Phase(
            id=planned["id"],
            title=planned["title"],
            status=PhaseStatus.ACTIVE,
            outcomes=outcomes,
            prerequisite_phase_ids=prerequisites,
            resource_ids=requested_ids,
            task_summary=task["produce"],
            review_verdict=None,
            unresolved_questions=(),
        )
        resources_by_id = {item.id: item for item in state.resources}
        for receipt, _, _ in accepted:
            resources_by_id[receipt.id] = receipt
        current_learn = self.store.root.joinpath("LEARN.md").read_bytes()
        comparison = compare_learn_file(
            current_learn,
            expected_learn_hash=state.managed_view.learn_file_hash,
            expected_learner_block_hashes=state.learner_block_hashes,
        )
        bytes_preserved = (
            comparison.file_hash_matches is True
            and not comparison.changed_block_ids
            and not comparison.missing_block_ids
            and not comparison.unexpected_block_ids
        )
        packet_object = {
            "kind": "phase_packet",
            "version": 1,
            **{key: value for key, value in packet.items() if key != "answerability"},
            "outcome_hashes": expected_outcome_hashes,
            "answerability_object_id": answerability_id,
            "learner_integrity": {
                "markers_valid": True,
                "bytes_preserved": bytes_preserved,
                "learner_block_hashes": dict(state.learner_block_hashes),
            },
            "question_dispositions": [],
            "phase_start_at": payload["phase_start_at"],
        }
        packet_id = self.store.put_object(packet_object)
        prospective = _transition(
            state,
            stage=Stage.CONCEPTS,
            condition=Condition.ACTIVE,
            current_phase_id=phase.id,
            phases=state.phases + (phase,),
            resources=tuple(resources_by_id[key] for key in sorted(resources_by_id)),
            next_action=task["produce"],
        )
        readings = []
        for resource_id in requested_ids:
            receipt, _, wrapper = accepted_by_id[resource_id]
            raw = dict(_mapping(wrapper["receipt"], "resource receipt"))
            readings.append(
                {**_normalised_json(asdict(receipt)), "primer": raw.get("primer")}
            )
        sections = self._sections(state)
        sections["CURRENT_PHASE"] = phase_section(
            {
                **{key: value for key, value in packet.items() if key != "answerability"},
                "id": phase.id,
            },
            readings=readings,
        )
        sections["HERMES_REVIEW"] = "### Hermes review\n\nComplete the phase task, then request review."
        sections["STATUS"] = status_section(prospective)
        return _Prepared(
            prospective,
            [packet_id, answerability_id],
            sections,
            reason_code="phase_released",
            reason_detail=phase.id,
            data={
                "phase_id": phase.id,
                "phase_packet_hash": packet_id,
                "answerability_object_id": answerability_id,
                "as_of": payload["phase_start_at"],
            },
        )

    def _handle_sync_learner_edits(
        self,
        state: BurstState,
        payload: dict[str, Any],
        capability: CapabilityContext,
        timestamp: str,
    ) -> _Prepared:
        _exact_fields(payload, {"complete_file_hash"}, "sync_learner_edits")
        expected = _hash(payload["complete_file_hash"], "complete_file_hash")
        learn = self.store.root.joinpath("LEARN.md").read_bytes()
        synced = inspect_learner_edits(
            learn,
            expected_learn_hash=expected,
            previous_learner_block_hashes=state.learner_block_hashes,
        )
        prospective = _transition(
            state,
            managed_view=ManagedView(
                object_id=state.managed_view.object_id,
                learn_file_hash=synced.learn_file_hash,
            ),
            learner_block_hashes=synced.learner_block_hashes,
        )
        return _Prepared(
            prospective,
            [],
            reason_code="learner_edits_synchronized",
            reason_detail=",".join(synced.changed_block_ids) or "no-changed-blocks",
            data={
                "learn_file_hash": synced.learn_file_hash,
                "learner_block_hashes": dict(synced.learner_block_hashes),
                "changed_keys": list(synced.changed_block_ids),
            },
        )

    def _handle_request_phase_review(
        self,
        state: BurstState,
        payload: dict[str, Any],
        capability: CapabilityContext,
        timestamp: str,
    ) -> _Prepared:
        _exact_fields(
            payload,
            {"phase_id", "learn_file_hash", "learner_block_hashes"},
            "request_phase_review",
        )
        phase_id = _text(payload["phase_id"], "phase_id")
        if state.current_phase_id != phase_id:
            raise CommandPolicyError("review request does not identify the current phase")
        if payload["learn_file_hash"] != state.managed_view.learn_file_hash:
            raise CommandPolicyError("review request uses an unsynchronized LEARN.md hash")
        if dict(_mapping(payload["learner_block_hashes"], "learner_block_hashes")) != dict(
            state.learner_block_hashes
        ):
            raise CommandPolicyError("review request uses stale learner-block hashes")
        comparison = compare_learn_file(
            self.store.root.joinpath("LEARN.md").read_bytes(),
            expected_learn_hash=state.managed_view.learn_file_hash,
            expected_learner_block_hashes=state.learner_block_hashes,
        )
        if not comparison.matches:
            raise CommandPolicyError("current learner content does not match synchronized state")
        phases = tuple(
            replace(item, status=PhaseStatus.REVIEW_REQUESTED)
            if item.id == phase_id and item.status is PhaseStatus.ACTIVE
            else item
            for item in state.phases
        )
        if phases == state.phases:
            raise CommandPolicyError("current phase is not active")
        prospective = _transition(
            state,
            phases=phases,
            next_action="Hermes reviews the exact synchronized learner work and answers every question",
        )
        sections = self._sections(state)
        sections["HERMES_REVIEW"] = (
            "### Hermes review\n\nReview requested against the synchronized learner hashes. "
            "Progression remains locked until every question is disposed."
        )
        sections["STATUS"] = status_section(prospective)
        return _Prepared(
            prospective,
            [],
            sections,
            proposal_hash=canonical_json_hash(
                {
                    "phase_id": phase_id,
                    "learn_file_hash": payload["learn_file_hash"],
                    "learner_block_hashes": payload["learner_block_hashes"],
                }
            ),
            user_origin_ref=capability.origin_reference,
            reason_code="phase_review_requested",
            reason_detail=phase_id,
        )

    def _handle_record_phase_review(
        self,
        state: BurstState,
        payload: dict[str, Any],
        capability: CapabilityContext,
        timestamp: str,
    ) -> _Prepared:
        required = {
            "phase_id",
            "learn_file_hash",
            "learner_block_hashes",
            "questions",
            "verdict",
            "review",
            "distilled_takeaway",
            "valid_work",
            "missing_delta",
            "capstone_contract",
        }
        _exact_fields(payload, required, "record_phase_review")
        phase_id = _text(payload["phase_id"], "phase_id")
        phase = _state_phase(state, phase_id)
        if phase.status is not PhaseStatus.REVIEW_REQUESTED:
            raise CommandPolicyError("phase must have an explicit review request")
        if payload["learn_file_hash"] != state.managed_view.learn_file_hash:
            raise CommandPolicyError("review is bound to a stale LEARN.md hash")
        if dict(_mapping(payload["learner_block_hashes"], "learner_block_hashes")) != dict(
            state.learner_block_hashes
        ):
            raise CommandPolicyError("review is bound to stale learner-block hashes")
        questions = _array_of_mappings(payload["questions"], "questions", empty=True)
        unresolved: list[str] = []
        for question in questions:
            _exact_fields(question, {"question", "disposition", "answer"}, "question disposition")
            text = _text(question["question"], "question")
            disposition = _text(question["disposition"], "disposition")
            if disposition not in {"answered", "open"}:
                raise CommandPayloadError("question disposition must be answered or open")
            _text(question["answer"], "answer")
            if disposition == "open":
                unresolved.append(text)
        verdict = _text(payload["verdict"], "verdict")
        if verdict not in {item.value for item in ReviewVerdict}:
            raise CommandPayloadError(f"unknown phase-review verdict: {verdict!r}")
        if unresolved and verdict == ReviewVerdict.PASS.value:
            raise CommandPolicyError("phase cannot pass while a learner question remains open")
        _text(payload["review"], "review")
        _text(payload["distilled_takeaway"], "distilled_takeaway")
        _texts(payload["valid_work"], "valid_work", empty=True)
        if verdict in {ReviewVerdict.TARGETED_REVISION.value, ReviewVerdict.REPLAN.value}:
            _text(payload["missing_delta"], "missing_delta")
        elif payload["missing_delta"] is not None:
            _text(payload["missing_delta"], "missing_delta")

        review_wrapper = {"kind": "phase_review", "version": 1, **payload}
        object_ids: list[str] = []
        contract_ref: ProposalRef | None = None
        if payload["capstone_contract"] is not None:
            plan = self._approved_plan(state)
            if phase_id != plan["phases"][-1]["id"]:
                raise CommandPolicyError("capstone contract may be proposed only with the final phase review")
            contract = _validate_writing_contract(
                _mapping(payload["capstone_contract"], "capstone_contract"), state
            )
            contract_id = self.store.put_object(
                {"kind": "capstone_contract", "version": 1, "contract": contract}
            )
            object_ids.append(contract_id)
            contract_ref = ProposalRef(
                proposal_id=contract["proposal_id"],
                object_id=contract_id,
                content_hash=contract_id,
                status=RevisionStatus.PROPOSED,
                created_at=timestamp,
            )
            review_wrapper["capstone_contract_object_id"] = contract_id
        review_id = self.store.put_object(review_wrapper)
        object_ids.insert(0, review_id)
        phases = tuple(
            replace(item, unresolved_questions=tuple(unresolved)) if item.id == phase_id else item
            for item in state.phases
        )
        contracts = state.capstone_contracts
        if contract_ref is not None:
            contracts = tuple(
                replace(item, status=RevisionStatus.SUPERSEDED)
                if item.status is RevisionStatus.PROPOSED
                else item
                for item in contracts
            ) + (contract_ref,)
        prospective = _transition(
            state,
            phases=phases,
            capstone_contracts=contracts,
            next_action="Apply the deterministic review verdict and choose the next legal stage",
        )
        sections = self._sections(state)
        sections["HERMES_REVIEW"] = review_section(payload)
        sections["STATUS"] = status_section(prospective)
        if contract_ref is not None:
            sections["CAPSTONE"] = capstone_section(payload["capstone_contract"], approved=False)
        return _Prepared(
            prospective,
            object_ids,
            sections,
            reason_code="phase_review_recorded",
            reason_classification="SEMANTIC_REVIEW",
            reason_detail=f"{phase_id}:{verdict}",
            data={"review_object_id": review_id, "capstone_contract_hash": contract_ref.content_hash if contract_ref else None},
        )

    def _handle_advance_phase(
        self,
        state: BurstState,
        payload: dict[str, Any],
        capability: CapabilityContext,
        timestamp: str,
    ) -> _Prepared:
        _exact_fields(payload, {"phase_id", "review_object_id"}, "advance_phase")
        phase_id = _text(payload["phase_id"], "phase_id")
        review_id = _hash(payload["review_object_id"], "review_object_id")
        phase = _state_phase(state, phase_id)
        if phase.status is not PhaseStatus.REVIEW_REQUESTED:
            raise CommandPolicyError("phase is not awaiting deterministic verdict application")
        review = self.store.get_object(review_id)
        if (
            not isinstance(review, Mapping)
            or review.get("kind") != "phase_review"
            or review.get("phase_id") != phase_id
            or _mapping(review.get("learner_block_hashes"), "review learner hashes")
            != dict(state.learner_block_hashes)
        ):
            raise CommandPolicyError("review object is missing, stale, or for another phase")
        verdict = ReviewVerdict(_text(review["verdict"], "review.verdict"))
        if verdict is ReviewVerdict.PASS:
            new_status = PhaseStatus.PASSED
        elif verdict is ReviewVerdict.DEFER_NONBLOCKING:
            new_status = PhaseStatus.DEFERRED_NONBLOCKING
        else:
            new_status = PhaseStatus.REVISION_REQUESTED
        phases = tuple(
            replace(item, status=new_status, review_verdict=verdict)
            if item.id == phase_id
            else item
            for item in state.phases
        )
        sections = self._sections(state)
        reviews = self._review_summaries(state, additional=review)
        sections["REVIEWED_PHASES"] = reviewed_phases_section(reviews)
        if new_status is PhaseStatus.REVISION_REQUESTED:
            next_action = _text(review.get("missing_delta"), "missing_delta")
            prospective = _transition(
                state,
                phases=phases,
                current_phase_id=phase_id,
                next_action=next_action,
            )
            sections["STATUS"] = status_section(prospective)
            return _Prepared(
                prospective,
                [],
                sections,
                reason_code="phase_revision_required",
                reason_detail=f"{phase_id}:{verdict.value}",
            )

        plan = self._approved_plan(state)
        order = [item["id"] for item in plan["phases"]]
        index = order.index(phase_id)
        if index + 1 < len(order):
            next_phase = plan["phases"][index + 1]
            prospective = _transition(
                state,
                stage=Stage.RESOURCE_VALIDATION,
                phases=phases,
                current_phase_id=None,
                next_action=f"Validate resources for {next_phase['title']}",
            )
            sections["CURRENT_PHASE"] = (
                "## Current phase\n\nThe prior phase is reviewed. The next task remains locked "
                "until its resource gate passes.\n\n### Your work"
            )
            detail = f"{phase_id}->{next_phase['id']}"
        else:
            project_type = state.project.type
            if project_type is ProjectType.WRITING:
                proposed = [
                    item for item in state.capstone_contracts if item.status is RevisionStatus.PROPOSED
                ]
                if len(proposed) != 1:
                    raise CommandPolicyError("final phase review must propose exactly one writing contract")
                contract_object = self.store.get_object(proposed[0].object_id)
                contract = _contract_from_object(contract_object)
                prospective = _transition(
                    state,
                    stage=Stage.CAPSTONE,
                    phases=phases,
                    current_phase_id=None,
                    next_action=(
                        f"Approve capstone contract {proposed[0].proposal_id} with SHA-256 "
                        f"{proposed[0].content_hash}"
                    ),
                )
                sections["CURRENT_PHASE"] = (
                    "## Current phase\n\nAll required concept phases are reviewed.\n\n### Your work"
                )
                sections["CAPSTONE"] = capstone_section(contract, approved=False)
                detail = f"{phase_id}->capstone"
            elif project_type is ProjectType.NONE:
                prospective = _transition(
                    state,
                    stage=Stage.CLOSEOUT,
                    phases=phases,
                    current_phase_id=None,
                    next_action="Prepare an evidence-bounded closeout proposal",
                )
                detail = f"{phase_id}->closeout"
            else:
                prospective = _transition(
                    state,
                    stage=Stage.CAPSTONE,
                    condition=Condition.BLOCKED,
                    phases=phases,
                    current_phase_id=None,
                    next_action=f"Choose a supported writing path or defer unsupported {project_type.value} mode",
                )
                detail = f"{phase_id}->unsupported:{project_type.value}"
        sections["STATUS"] = status_section(prospective)
        return _Prepared(
            prospective,
            [],
            sections,
            reason_code="phase_advanced",
            reason_detail=detail,
        )

    def _handle_approve_capstone_contract(
        self,
        state: BurstState,
        payload: dict[str, Any],
        capability: CapabilityContext,
        timestamp: str,
    ) -> _Prepared:
        _exact_fields(payload, {"proposal_id", "proposal_hash"}, "approve_capstone_contract")
        if any(
            phase.status not in {PhaseStatus.PASSED, PhaseStatus.DEFERRED_NONBLOCKING}
            for phase in state.phases
        ):
            raise CommandPolicyError("all released concept phases must be disposed before capstone approval")
        proposal = self._proposal(
            state.capstone_contracts,
            _text(payload["proposal_id"], "proposal_id"),
            _hash(payload["proposal_hash"], "proposal_hash"),
        )
        contract_object = self.store.get_object(proposal.object_id)
        contract = _contract_from_object(contract_object)
        contracts = tuple(
            replace(item, status=RevisionStatus.APPROVED)
            if item.proposal_id == proposal.proposal_id
            else replace(item, status=RevisionStatus.SUPERSEDED)
            if item.status is RevisionStatus.PROPOSED
            else item
            for item in state.capstone_contracts
        )
        # This capability is the only project-agent write surface shipped in
        # MVP.  It creates the real confined artifact root but launches no
        # process and grants no access to the epoch control files.
        ArtifactWorkspace(self.store.root)
        prospective = _transition(
            state,
            stage=Stage.CAPSTONE,
            condition=Condition.ACTIVE,
            capstone_contracts=contracts,
            next_action="Build the approved writing deliverable in artifact/ and record its evidence receipt",
        )
        sections = self._sections(state)
        sections["CAPSTONE"] = capstone_section(contract, approved=True)
        sections["STATUS"] = status_section(prospective)
        return _Prepared(
            prospective,
            [],
            sections,
            proposal_hash=proposal.content_hash,
            user_origin_ref=capability.origin_reference,
            reason_code="capstone_contract_approved",
            reason_detail=proposal.proposal_id,
            data={"approved_contract_hash": proposal.content_hash},
        )

    def _handle_record_session_close(
        self,
        state: BurstState,
        payload: dict[str, Any],
        capability: CapabilityContext,
        timestamp: str,
    ) -> _Prepared:
        if state.archive_status.value != "not_archived":
            raise CommandPolicyError(
                "an archived epoch is immutable except for exact idempotent replay"
            )
        required = {
            "last_completed_action",
            "learning_demonstrated",
            "remaining_confusion",
            "system_defects",
            "unresolved_questions",
            "next_action",
            "condition",
            "condition_reason",
            "capstone_receipt",
            "closeout_evidence",
            "outcome_proposal",
            "closeout_review",
        }
        _exact_fields(payload, required, "record_session_close")
        _text(payload["last_completed_action"], "last_completed_action")
        _texts(payload["learning_demonstrated"], "learning_demonstrated", empty=True)
        _texts(payload["remaining_confusion"], "remaining_confusion", empty=True)
        _texts(payload["system_defects"], "system_defects", empty=True)
        _texts(payload["unresolved_questions"], "unresolved_questions", empty=True)
        if payload["condition"] not in {item.value for item in Condition}:
            raise CommandPayloadError("session condition must be active, paused, or blocked")
        condition = Condition(payload["condition"])
        if condition is not Condition.ACTIVE:
            _text(payload["condition_reason"], "condition_reason")
        elif payload["condition_reason"] is not None:
            _text(payload["condition_reason"], "condition_reason")
        if payload["next_action"] is not None:
            _text(payload["next_action"], "next_action")

        sections = self._sections(state)
        object_ids: list[str] = []
        wrapper: dict[str, Any] = {
            "kind": "session_close",
            "version": 1,
            "recorded_at": timestamp,
            **payload,
        }
        prospective = _transition(
            state,
            condition=condition if state.outcome is None else None,
            next_action=payload["next_action"] if state.outcome is None else None,
        )
        closeout_data: dict[str, Any] | None = None
        closeout_fields = ("closeout_evidence", "outcome_proposal", "closeout_review")
        no_brief_abandonment = (
            payload["capstone_receipt"] is None
            and payload["closeout_evidence"] is None
            and payload["outcome_proposal"] is not None
            and payload["closeout_review"] is not None
        )
        if no_brief_abandonment:
            outcome_proposal = _mapping(payload["outcome_proposal"], "outcome_proposal")
            _exact_fields(
                outcome_proposal,
                {"outcome", "rationale", "unresolved_gaps"},
                "outcome_proposal",
            )
            if outcome_proposal.get("outcome") != Outcome.ABANDONED.value:
                raise CommandPolicyError(
                    "a closeout without a field brief is legal only for abandonment"
                )
            rationale = _text(outcome_proposal.get("rationale"), "outcome rationale")
            gaps = _texts(
                outcome_proposal.get("unresolved_gaps"),
                "unresolved_gaps",
                empty=True,
            )
            raw_review = _mapping(payload["closeout_review"], "closeout_review")
            _exact_fields(
                raw_review,
                {"verdict", "limitations", "reviewed_at"},
                "closeout_review",
            )
            if raw_review.get("verdict") != "pass":
                raise CommandPolicyError("closeout honesty semantic review did not pass")
            limitations = _texts(
                raw_review.get("limitations"), "closeout_review.limitations"
            )
            reviewed_at = _text(
                raw_review.get("reviewed_at"), "closeout_review.reviewed_at"
            )
            outcome_record = {
                "kind": "outcome_record",
                "status": Outcome.ABANDONED.value,
                "reason": rationale,
                "unresolved_gaps": list(gaps),
            }
            outcome_hash = self.store.put_object(outcome_record)
            honesty_object = {
                "kind": "closeout_honesty",
                "version": 1,
                "outcome_hash": outcome_hash,
                "field_brief_hash": None,
                "verdict": "pass",
                "limitations": list(limitations),
                "reviewed_at": reviewed_at,
            }
            honesty_object_id = self.store.put_object(honesty_object)
            closeout_packet = {
                "kind": "closeout_packet",
                "version": 1,
                "outcome_record": outcome_record,
                "outcome_hash": outcome_hash,
                "field_brief_hash": None,
                "field_brief_content_hash": None,
                "supported_understanding": False,
                "honesty_review_hash": honesty_object_id,
                "writing_receipt_hash": None,
            }
            closeout_packet_id = self.store.put_object(closeout_packet)
            approval_hash = canonical_json_hash(
                {
                    "closeout_object_id": closeout_packet_id,
                    "outcome_hash": outcome_hash,
                    "field_brief_hash": None,
                    "field_brief_content_hash": None,
                }
            )
            closeout_data = {
                "outcome_proposal": outcome_proposal,
                "outcome_record": outcome_record,
                "outcome_hash": outcome_hash,
                "field_brief_hash": None,
                "field_brief_content_hash": None,
                "field_brief_object_id": None,
                "closeout_object_id": closeout_packet_id,
                "honesty_review_hash": honesty_object_id,
                "approval_hash": approval_hash,
                "writing_receipt_hash": None,
            }
            object_ids.extend(
                [outcome_hash, honesty_object_id, closeout_packet_id]
            )
            wrapper["closeout"] = closeout_data
            prospective = _transition(
                prospective,
                stage=Stage.CLOSEOUT,
                condition=Condition.ACTIVE,
                next_action=f"Approve abandoned outcome hash {outcome_hash}",
            )
            sections["CLOSEOUT"] = closeout_section(
                outcome=Outcome.ABANDONED.value,
                field_brief_hash=None,
                unresolved_gaps=gaps,
                approved=False,
            )
        elif payload["capstone_receipt"] is not None or any(
            payload[field] is not None for field in closeout_fields
        ):
            if any(payload[field] is None for field in closeout_fields):
                raise CommandPayloadError(
                    "closeout_evidence, outcome_proposal, and closeout_review must be paired"
                )
            writing_receipt: dict[str, Any] | None = None
            writing_object_id: str | None = None
            requested_outcome = _mapping(
                payload["outcome_proposal"], "outcome_proposal"
            ).get("outcome")
            if state.project.type is ProjectType.WRITING:
                abandonment_before_capstone = (
                    requested_outcome == Outcome.ABANDONED.value
                    and payload["capstone_receipt"] is None
                )
                if (
                    not abandonment_before_capstone
                    and (
                        state.stage is not Stage.CAPSTONE
                        or payload["capstone_receipt"] is None
                    )
                ):
                    raise CommandPolicyError(
                        "writing closeout requires capstone stage and a bound capstone receipt"
                    )
                if not abandonment_before_capstone:
                    approved_contracts = [
                        item
                        for item in state.capstone_contracts
                        if item.status is RevisionStatus.APPROVED
                    ]
                    if len(approved_contracts) != 1:
                        raise CommandPolicyError(
                            "one exact capstone contract must be approved"
                        )
                    contract_ref = approved_contracts[0]
                    contract = _contract_from_object(
                        self.store.get_object(contract_ref.object_id)
                    )
                    receipt = _mapping(payload["capstone_receipt"], "capstone_receipt")
                    # Bind the adapter receipt to the exact approved immutable object,
                    # in addition to its semantic contract hash.
                    if receipt.get("approved_contract_object_id") != contract_ref.object_id:
                        raise CommandPolicyError(
                            "capstone receipt is not bound to the approved object"
                        )
                    writing_receipt = dict(receipt)
                    writing_receipt.pop("approved_contract_object_id")
                    validation = validate_writing_receipt(
                        contract,
                        writing_receipt,
                        workspace=ArtifactWorkspace(self.store.root),
                    )
                    if not validation.passed:
                        raise CommandPolicyError(validation.issues)
                    writing_object = {
                        "kind": "writing",
                        "version": 1,
                        **writing_receipt,
                        "verdict": "pass",
                        "evidence_refs": [
                            f"artifact/{writing_receipt['final_path']}",
                            writing_receipt["final_hash"],
                        ],
                    }
                    writing_object_id = self.store.put_object(writing_object)
                    object_ids.append(writing_object_id)
            elif state.project.type is ProjectType.NONE:
                if state.stage is not Stage.CLOSEOUT or payload["capstone_receipt"] is not None:
                    raise CommandPolicyError(
                        "project type none closes directly without a capstone receipt"
                    )
            else:
                if not (
                    requested_outcome == Outcome.ABANDONED.value
                    and payload["capstone_receipt"] is None
                ):
                    raise CommandPolicyError(
                        f"project type {state.project.type.value} is not executable in MVP"
                    )

            outcome_proposal = _mapping(payload["outcome_proposal"], "outcome_proposal")
            _exact_fields(
                outcome_proposal,
                {"outcome", "rationale", "unresolved_gaps"},
                "outcome_proposal",
            )
            outcome_value = _text(outcome_proposal["outcome"], "outcome")
            if outcome_value not in {item.value for item in Outcome}:
                raise CommandPayloadError("unknown terminal outcome proposal")
            _text(outcome_proposal["rationale"], "outcome rationale")
            gaps = _texts(outcome_proposal["unresolved_gaps"], "unresolved_gaps", empty=True)
            if gaps and outcome_value == Outcome.COMPLETED.value:
                raise CommandPolicyError("unresolved gaps require completed_with_gaps or abandoned")
            if (
                writing_receipt is not None
                and writing_receipt["status"] in {"blocked", "revise"}
                and outcome_value == Outcome.COMPLETED.value
            ):
                raise CommandPolicyError("blocked or revision-required capstone cannot produce completed")

            evidence = _mapping(payload["closeout_evidence"], "closeout_evidence")
            if evidence.get("epoch_id") != state.epoch_id or evidence.get("title") != state.title:
                raise CommandPolicyError("field brief evidence belongs to a different epoch")
            if evidence.get("outcome") != outcome_value:
                raise CommandPolicyError("field brief and outcome proposal disagree")
            brief = build_field_brief(evidence)
            supported = tuple(
                {
                    "statement": item["claim"],
                    "evidence_refs": [item["evidence_ref"]],
                }
                for item in _array_of_mappings(
                    evidence["supported_topic_knowledge"],
                    "supported_topic_knowledge",
                )
            )
            demonstrated = tuple(
                {
                    "statement": item["claim"],
                    "evidence_refs": [item["evidence_ref"]],
                }
                for item in _array_of_mappings(
                    evidence["demonstrated_learning"], "demonstrated_learning"
                )
            )
            sourced = tuple(
                {
                    "statement": item["claim"],
                    "source_refs": list(item["source_refs"]),
                    "evidence_refs": list(item["source_refs"]),
                    "as_of": item["as_of"],
                }
                for item in _array_of_mappings(
                    evidence["sourced_claims"], "sourced_claims", empty=True
                )
            )
            brief_object = {
                "kind": "field_brief",
                "version": 1,
                "content": brief.content.decode("utf-8"),
                "content_hash": brief.sha256,
                "supported_topic_knowledge": list(supported),
                "demonstrated_learning": list(demonstrated),
                "exposure_only": list(evidence["exposure_only"]),
                "corrected_misconceptions": list(evidence["corrected_misconceptions"]),
                "unresolved_gaps": list(evidence["unresolved_gaps"]),
                "learner_judgments": list(evidence["learner_judgments"]),
                "sourced_claims": list(sourced),
                "as_of_dates": list(evidence["as_of_dates"]),
                "capstone_result": evidence["capstone_result"],
                "do_not_infer": list(evidence["do_not_infer"]),
                "outcome": outcome_value,
            }
            brief_object_id = self.store.put_object(brief_object)
            object_ids.append(brief_object_id)
            outcome_record = {
                "kind": "outcome_record",
                "status": outcome_value,
                "reason": outcome_proposal["rationale"],
                "unresolved_gaps": list(gaps),
            }
            outcome_hash = self.store.put_object(outcome_record)
            object_ids.append(outcome_hash)
            raw_review = _mapping(payload["closeout_review"], "closeout_review")
            _exact_fields(
                raw_review,
                {"verdict", "limitations", "reviewed_at"},
                "closeout_review",
            )
            if raw_review.get("verdict") != "pass":
                raise CommandPolicyError("closeout honesty semantic review did not pass")
            limitations = _texts(raw_review.get("limitations"), "closeout_review.limitations")
            reviewed_at = _text(raw_review.get("reviewed_at"), "closeout_review.reviewed_at")
            honesty_object = {
                "kind": "closeout_honesty",
                "version": 1,
                "outcome_hash": outcome_hash,
                "field_brief_hash": brief_object_id,
                "verdict": "pass",
                "limitations": list(limitations),
                "reviewed_at": reviewed_at,
            }
            honesty_object_id = self.store.put_object(honesty_object)
            object_ids.append(honesty_object_id)
            closeout_packet = {
                "kind": "closeout_packet",
                "version": 1,
                "outcome_record": outcome_record,
                "outcome_hash": outcome_hash,
                "field_brief_hash": brief_object_id,
                "field_brief_content_hash": brief.sha256,
                "supported_understanding": bool(supported or demonstrated or sourced),
                "honesty_review_hash": honesty_object_id,
                "writing_receipt_hash": writing_object_id,
            }
            closeout_packet_id = self.store.put_object(closeout_packet)
            object_ids.append(closeout_packet_id)
            approval_hash = canonical_json_hash(
                {
                    "closeout_object_id": closeout_packet_id,
                    "outcome_hash": outcome_hash,
                    "field_brief_hash": brief_object_id,
                    "field_brief_content_hash": brief.sha256,
                }
            )
            closeout_data = {
                "outcome_proposal": outcome_proposal,
                "outcome_record": outcome_record,
                "outcome_hash": outcome_hash,
                "field_brief_hash": brief_object_id,
                "field_brief_content_hash": brief.sha256,
                "field_brief_object_id": brief_object_id,
                "closeout_object_id": closeout_packet_id,
                "honesty_review_hash": honesty_object_id,
                "approval_hash": approval_hash,
                "writing_receipt_hash": writing_object_id,
            }
            wrapper["closeout"] = closeout_data
            prospective = _transition(
                prospective,
                stage=Stage.CLOSEOUT,
                condition=Condition.ACTIVE,
                next_action=(
                    f"Approve outcome hash {outcome_hash} and field brief object {brief_object_id}"
                ),
            )
            sections["CLOSEOUT"] = closeout_section(
                outcome=outcome_value,
                field_brief_hash=brief.sha256,
                unresolved_gaps=gaps,
                approved=False,
            )
        session_id = self.store.put_object(wrapper)
        object_ids.insert(0, session_id)
        sections["STATUS"] = status_section(
            prospective, last_completed=payload["last_completed_action"]
        )
        return _Prepared(
            prospective,
            object_ids,
            sections,
            reason_code="session_closed",
            reason_classification="CORE_ENFORCED",
            reason_detail=(
                f"condition:{condition.value}"
                if closeout_data is None
                else f"{state.project.type.value}-reviewed->closeout"
            ),
            data={
                "session_object_id": session_id,
                "closeout": closeout_data,
            },
        )

    def _handle_approve_closeout(
        self,
        state: BurstState,
        payload: dict[str, Any],
        capability: CapabilityContext,
        timestamp: str,
    ) -> _Prepared:
        required = {
            "closeout_object_id",
            "outcome_hash",
            "field_brief_hash",
            "field_brief_content_hash",
            "approval_hash",
        }
        _exact_fields(payload, required, "approve_closeout")
        closeout_object_id = _hash(payload["closeout_object_id"], "closeout_object_id")
        closeout_object = self.store.get_object(closeout_object_id)
        if not isinstance(closeout_object, Mapping) or closeout_object.get("kind") != "closeout_packet":
            raise CommandPolicyError("closeout approval must reference an immutable closeout packet")
        closeout = closeout_object
        outcome_hash = _hash(payload["outcome_hash"], "outcome_hash")
        if outcome_hash != closeout.get("outcome_hash"):
            raise CommandPolicyError(
                "outcome_hash differs from the immutable closeout proposal"
            )
        raw_brief_hash = payload["field_brief_hash"]
        raw_content_hash = payload["field_brief_content_hash"]
        if (raw_brief_hash is None) != (raw_content_hash is None):
            raise CommandPayloadError(
                "field_brief_hash and field_brief_content_hash must both be hashes or both be null"
            )
        field_brief_hash = (
            None if raw_brief_hash is None else _hash(raw_brief_hash, "field_brief_hash")
        )
        field_brief_content_hash = (
            None
            if raw_content_hash is None
            else _hash(raw_content_hash, "field_brief_content_hash")
        )
        if field_brief_hash != closeout.get("field_brief_hash"):
            raise CommandPolicyError(
                "field_brief_hash differs from the immutable closeout proposal"
            )
        if field_brief_content_hash != closeout.get("field_brief_content_hash"):
            raise CommandPolicyError(
                "field_brief_content_hash differs from the immutable closeout proposal"
            )
        expected_approval = canonical_json_hash(
            {
                "closeout_object_id": closeout_object_id,
                "outcome_hash": closeout["outcome_hash"],
                "field_brief_hash": closeout["field_brief_hash"],
                "field_brief_content_hash": closeout["field_brief_content_hash"],
            }
        )
        if _hash(payload["approval_hash"], "approval_hash") != expected_approval:
            raise CommandPolicyError("combined closeout approval hash is invalid")
        if field_brief_hash is None:
            if closeout.get("supported_understanding") is not False:
                raise CommandPolicyError(
                    "a closeout without a field brief must record no supported understanding"
                )
        else:
            if closeout.get("supported_understanding") is not True:
                raise CommandPolicyError(
                    "a closeout with a field brief must record supported understanding"
                )
            brief_object = self.store.get_object(field_brief_hash)
            if (
                not isinstance(brief_object, Mapping)
                or brief_object.get("kind") != "field_brief"
                or brief_object.get("content_hash") != field_brief_content_hash
            ):
                raise CommandPolicyError("approved field brief object is absent or corrupt")
        outcome_record = _mapping(closeout["outcome_record"], "outcome_record")
        if canonical_json_hash(outcome_record) != outcome_hash:
            raise CommandPolicyError("closeout outcome record is corrupt")
        persisted_outcome = self.store.get_object(outcome_hash)
        if not isinstance(persisted_outcome, Mapping) or dict(persisted_outcome) != outcome_record:
            raise CommandPolicyError("approved outcome object is absent or corrupt")
        outcome = Outcome(_text(outcome_record["status"], "outcome_record.status"))
        prospective = _transition(
            state,
            stage=Stage.CLOSEOUT,
            condition=None,
            outcome=outcome,
            next_action=None,
        )
        sections = self._sections(state)
        sections["STATUS"] = status_section(prospective)
        sections["CLOSEOUT"] = closeout_section(
            outcome=outcome.value,
            field_brief_hash=closeout["field_brief_content_hash"],
            unresolved_gaps=outcome_record["unresolved_gaps"],
            approved=True,
        )
        object_ids = [closeout_object_id, outcome_hash]
        if field_brief_hash is not None:
            object_ids.append(field_brief_hash)
        return _Prepared(
            prospective,
            object_ids,
            sections,
            proposal_hash=closeout_object_id,
            user_origin_ref=capability.origin_reference,
            reason_code="closeout_approved",
            reason_detail=outcome.value,
            data={
                "outcome": outcome.value,
                "field_brief_hash": field_brief_hash,
                "field_brief_content_hash": field_brief_content_hash,
            },
        )

    def _handle_archive_copy(
        self,
        state: BurstState,
        payload: dict[str, Any],
        capability: CapabilityContext,
        timestamp: str,
    ) -> _Prepared:
        required = {
            "operation_id",
            "archive_root",
            "destination",
            "manifest",
            "manifest_hash",
            "source_manifest_hash",
            "library_root",
            "library_name",
            "field_brief_hash",
            "field_brief_content_hash",
        }
        _exact_fields(payload, required, "archive_copy")
        if state.outcome is None:
            raise CommandPolicyError("archive copy requires a terminal outcome")
        if state.archive_status.value != "not_archived":
            raise CommandPolicyError("epoch already has a committed archive copy")
        manifest = _mapping(payload["manifest"], "manifest")
        manifest_hash = _hash(payload["manifest_hash"], "manifest_hash")
        if canonical_json_hash(manifest) != manifest_hash:
            raise CommandPolicyError("archive manifest hash does not match its exact payload")
        expected_manifest_facts = {
            "kind": "archive_manifest",
            "mode": "copy",
            "operation_id": payload["operation_id"],
            "archive_root": str(Path(_text(payload["archive_root"], "archive_root")).absolute()),
            "destination": _relative_path(payload["destination"], "destination"),
            "library_root": str(Path(_text(payload["library_root"], "library_root")).absolute()),
            "library_name": _relative_path(payload["library_name"], "library_name"),
            "source_manifest_hash": payload["source_manifest_hash"],
            "field_brief_hash": payload["field_brief_hash"],
            "field_brief_content_hash": payload["field_brief_content_hash"],
        }
        for key, expected in expected_manifest_facts.items():
            if manifest.get(key) != expected:
                raise CommandPolicyError(
                    f"archive manifest {key} differs from the command approval payload"
                )
        source_manifest_hash = _hash(
            payload["source_manifest_hash"], "source_manifest_hash"
        )
        raw_field_brief_hash = payload["field_brief_hash"]
        raw_field_brief_content_hash = payload["field_brief_content_hash"]
        if (raw_field_brief_hash is None) != (raw_field_brief_content_hash is None):
            raise CommandPayloadError(
                "field_brief_hash and field_brief_content_hash must both be hashes or both be null"
            )
        field_brief_hash = (
            None
            if raw_field_brief_hash is None
            else _hash(raw_field_brief_hash, "field_brief_hash")
        )
        field_brief_content_hash = (
            None
            if raw_field_brief_content_hash is None
            else _hash(raw_field_brief_content_hash, "field_brief_content_hash")
        )
        current_manifest = build_archive_manifest(self.store.root)
        approved_source_manifest = archive_manifest_from_dict(
            _mapping(manifest.get("source_manifest"), "manifest.source_manifest")
        )
        if approved_source_manifest.manifest_hash != source_manifest_hash:
            raise CommandPolicyError("archive proposal source-manifest hash is invalid")
        expected_entries = [
            {
                "source_path": item.path,
                "destination_path": f"{expected_manifest_facts['destination']}/{item.path}",
                "sha256": item.sha256,
                "size": item.size,
            }
            for item in approved_source_manifest.files
        ]
        if manifest.get("entries") != expected_entries or manifest.get("file_count") != len(
            expected_entries
        ):
            raise CommandPolicyError("archive manifest entries differ from current epoch bytes")
        field_path = self.store.root / "FIELD_BRIEF.md"
        if field_brief_hash is None:
            if field_path.exists() or field_path.is_symlink():
                raise CommandPolicyError(
                    "unapproved FIELD_BRIEF.md bytes cannot be archived"
                )
        else:
            field_object = self.store.get_object(field_brief_hash)
            if (
                not isinstance(field_object, Mapping)
                or field_object.get("kind") != "field_brief"
                or field_object.get("content_hash") != field_brief_content_hash
            ):
                raise CommandPolicyError("approved field brief object is absent or corrupt")
            if (
                not field_path.is_file()
                or sha256_bytes(field_path.read_bytes()) != field_brief_content_hash
            ):
                raise CommandPolicyError("approved field brief bytes are absent or changed")
        archive_operation_id = _text(payload["operation_id"], "archive operation_id")
        if current_manifest == approved_source_manifest:
            archive_receipt = copy_epoch_archive(
                self.store.root,
                _text(payload["archive_root"], "archive_root"),
                _text(payload["destination"], "destination"),
                operation_id=archive_operation_id,
                approved_manifest_hash=source_manifest_hash,
            )
        else:
            archive_receipt = verify_existing_archive_copy(
                _text(payload["archive_root"], "archive_root"),
                _text(payload["destination"], "destination"),
                operation_id=archive_operation_id,
                manifest=approved_source_manifest,
            )
        promotion = (
            promote_field_brief(
                self.store.root,
                _text(payload["library_root"], "library_root"),
                _text(payload["library_name"], "library_name"),
                operation_id=archive_operation_id,
                approved_field_brief_hash=field_brief_content_hash,
            )
            if field_brief_content_hash is not None
            else None
        )
        persisted_manifest_hash = self.store.put_object(dict(manifest))
        if persisted_manifest_hash != manifest_hash:
            raise CommandPolicyError("persisted archive manifest hash changed")
        checksums = {
            item["destination_path"]: item["sha256"] for item in expected_entries
        }
        receipt_object = {
            "kind": "archive_copy_receipt",
            "version": 1,
            "manifest_hash": manifest_hash,
            "operation_id": archive_operation_id,
            "destination_status": (
                "same_operation" if archive_receipt.idempotent_replay else "new"
            ),
            "checksums": checksums,
            "file_count": len(expected_entries),
            "source_files_moved": False,
            "source_files_deleted": False,
            "promoted_field_brief_hash": field_brief_hash,
            "source_manifest_hash": source_manifest_hash,
            "archive": archive_receipt.to_dict(),
            "field_brief_promotion": promotion.to_dict() if promotion is not None else None,
        }
        receipt_object_id = self.store.put_object(receipt_object)
        prospective = _transition(
            state, archive_status=state.archive_status.__class__.ARCHIVED_COPY
        )
        object_ids = [manifest_hash, receipt_object_id]
        if field_brief_hash is not None:
            object_ids.append(field_brief_hash)
        return _Prepared(
            prospective,
            object_ids,
            proposal_hash=manifest_hash,
            user_origin_ref=capability.origin_reference,
            reason_code="archive_copied",
            reason_detail=archive_receipt.destination,
            data={
                "archive": archive_receipt.to_dict(),
                "field_brief_promotion": (
                    promotion.to_dict() if promotion is not None else None
                ),
                "manifest_object_id": manifest_hash,
                "copy_receipt_object_id": receipt_object_id,
            },
        )

    def _sections(self, state: BurstState) -> dict[str, str]:
        if state.managed_view.object_id is None:
            raise CommandPolicyError("state has no managed-view object")
        return sections_from_object(self.store.get_object(state.managed_view.object_id))

    def _proposal(
        self,
        proposals: Sequence[ProposalRef],
        proposal_id: str,
        proposal_hash: str,
    ) -> ProposalRef:
        matches = [item for item in proposals if item.proposal_id == proposal_id]
        if len(matches) != 1:
            raise CommandPolicyError(f"proposal {proposal_id!r} is not uniquely present")
        proposal = matches[0]
        if proposal.status is not RevisionStatus.PROPOSED:
            raise CommandPolicyError(f"proposal {proposal_id!r} is not awaiting approval")
        if proposal.content_hash != proposal_hash or proposal.object_id != proposal_hash:
            raise CommandPolicyError("approval hash is not the exact immutable proposal hash")
        self.store.verify_object(proposal.object_id)
        return proposal

    def _approved_plan(self, state: BurstState) -> Mapping[str, Any]:
        reference = state.approved_plan
        if reference is None:
            raise CommandPolicyError("an exact approved plan is required")
        value = self.store.get_object(reference.object_id)
        if (
            not isinstance(value, Mapping)
            or value.get("kind") != "plan_revision"
            or canonical_json_hash(value) != reference.content_hash
        ):
            raise CommandPolicyError("approved plan reference is corrupt or not exact")
        return value

    def _accepted_resources(
        self,
        state: BurstState,
        phase: Mapping[str, Any],
        plan: Mapping[str, Any],
        *,
        phase_start_at: str,
    ) -> tuple[
        list[tuple[ResourceReceipt, str, Mapping[str, Any]]],
        list[str],
    ]:
        resources: list[tuple[str, Mapping[str, Any]]] = []
        semantics: dict[str, Mapping[str, Any]] = {}
        for event in state.events:
            for object_id in event.object_ids:
                value = self.store.get_object(object_id)
                if not isinstance(value, Mapping):
                    continue
                if value.get("kind") == "resource_check" and value.get("phase_id") == phase["id"]:
                    resources.append((object_id, value))
                elif value.get("kind") == "resource_support" and value.get("phase_id") == phase["id"]:
                    resource_object_id = value.get("resource_payload_hash")
                    if isinstance(resource_object_id, str):
                        semantics[resource_object_id] = value
        accepted: list[tuple[ResourceReceipt, str, Mapping[str, Any]]] = []
        issues: list[str] = []
        used_resource_ids: set[str] = set()
        envelope = _mapping(plan["approval_envelope"], "approval_envelope")
        expected_hashes = {item["id"]: item["content_hash"] for item in phase["outcomes"]}
        for outcome_data in phase["outcomes"]:
            outcome = _learning_outcome(outcome_data)
            chosen: tuple[ResourceReceipt, str, Mapping[str, Any]] | None = None
            candidate_failures: list[str] = []
            for object_id, wrapper in reversed(resources):
                if wrapper.get("outcome_id") != outcome.id:
                    continue
                try:
                    evaluation = evaluate_resource_receipt(
                        _mapping(wrapper["receipt"], "resource receipt"),
                        outcome=outcome,
                        phase_start_at=phase_start_at,
                        approval_envelope=envelope,
                    )
                except ResourcePolicyError as exc:
                    candidate_failures.append(str(exc))
                    continue
                if not evaluation.passed:
                    candidate_failures.extend(evaluation.issues)
                    continue
                semantic = semantics.get(object_id)
                if semantic is None:
                    candidate_failures.append(
                        f"resource {evaluation.receipt.id} has no hash-bound semantic review"
                    )
                    continue
                semantic_hashes = _mapping(
                    semantic.get("outcome_hashes"), "semantic outcome_hashes"
                )
                if (
                    semantic.get("verdict") != "pass"
                    or semantic.get("answerable") is not True
                    or semantic_hashes != expected_hashes
                ):
                    candidate_failures.append(
                        f"resource {evaluation.receipt.id} semantic review is stale or failing"
                    )
                    continue
                chosen = (evaluation.receipt, object_id, wrapper)
                break
            if chosen is None:
                issues.append(
                    f"outcome {outcome.id!r} has no current deterministic+semantic PASS"
                    + (f": {candidate_failures[-1]}" if candidate_failures else "")
                )
            elif chosen[0].id not in used_resource_ids:
                accepted.append(chosen)
                used_resource_ids.add(chosen[0].id)
        return accepted, issues

    def _review_summaries(
        self,
        state: BurstState,
        *,
        additional: Mapping[str, Any] | None = None,
    ) -> list[Mapping[str, Any]]:
        latest: dict[str, Mapping[str, Any]] = {}
        for event in state.events:
            for object_id in event.object_ids:
                value = self.store.get_object(object_id)
                if isinstance(value, Mapping) and value.get("kind") == "phase_review":
                    phase_id = value.get("phase_id")
                    if isinstance(phase_id, str):
                        latest[phase_id] = value
        if additional is not None:
            phase_id = additional.get("phase_id")
            if isinstance(phase_id, str):
                latest[phase_id] = additional
        titles = {phase.id: phase.title for phase in state.phases}
        order = {phase.id: index for index, phase in enumerate(state.phases)}
        result: list[Mapping[str, Any]] = []
        for phase_id in sorted(latest, key=lambda item: order.get(item, 10_000)):
            result.append(
                {
                    **dict(latest[phase_id]),
                    "phase_title": titles.get(phase_id, phase_id),
                }
            )
        return result


def _timestamp(value: datetime) -> str:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise CommandPayloadError("engine clock must return a timezone-aware datetime")
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _transition(state: BurstState, **changes: Any) -> BurstState:
    """Build an uncommitted state; final event append re-enables validation."""

    return replace(state, _defer_validation=True, **changes)


def _identifier(value: Any, label: str) -> str:
    if not isinstance(value, str) or re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9._:-]{0,159}", value
    ) is None:
        raise CommandPayloadError(f"{label} is not a legal identifier")
    return value


def _relative_path(value: Any, label: str) -> str:
    text = _text(value, label)
    if "\\" in text:
        raise CommandPayloadError(f"{label} must use confined POSIX path separators")
    path = PurePosixPath(text)
    if path.is_absolute() or not path.parts or any(part in {"", ".", ".."} for part in path.parts):
        raise CommandPayloadError(f"{label} must be a confined relative path")
    return path.as_posix()


def _hash(value: Any, label: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise CommandPayloadError(f"{label} must be a lowercase SHA-256 digest")
    return value


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CommandPayloadError(f"{label} must be non-empty text")
    if "\x00" in value:
        raise CommandPayloadError(f"{label} contains NUL")
    return value


def _texts(value: Any, label: str, *, empty: bool = False) -> tuple[str, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise CommandPayloadError(f"{label} must be an array of text")
    result = tuple(_text(item, f"{label}[]") for item in value)
    if not result and not empty:
        raise CommandPayloadError(f"{label} must not be empty")
    if len(result) != len(set(result)):
        raise CommandPayloadError(f"{label} must not contain duplicates")
    return result


def _mapping(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, Mapping) or any(not isinstance(key, str) for key in value):
        raise CommandPayloadError(f"{label} must be an object with string keys")
    return dict(value)


def _array_of_mappings(
    value: Any, label: str, *, empty: bool = False
) -> tuple[dict[str, Any], ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise CommandPayloadError(f"{label} must be an array")
    result = tuple(_mapping(item, f"{label}[]") for item in value)
    if not result and not empty:
        raise CommandPayloadError(f"{label} must not be empty")
    return result


def _exact_fields(value: Mapping[str, Any], expected: set[str], label: str) -> None:
    actual = set(value)
    if actual != expected:
        raise CommandPayloadError(
            f"{label} fields differ from contract; missing={sorted(expected - actual)!r}, "
            f"extra={sorted(actual - expected)!r}"
        )


def _normalised_json(value: Any) -> Any:
    return json.loads(canonical_json_bytes(value))


def _scope_and_project(payload: Mapping[str, Any]) -> tuple[Scope, Project]:
    goal = _text(payload["goal"], "goal")
    baseline = _text(payload["baseline"], "baseline")
    depth = _text(payload["depth_boundary"], "depth_boundary")
    out_of_scope = _texts(payload["out_of_scope"], "out_of_scope", empty=True)
    project_data = _mapping(payload["project"], "project")
    _exact_fields(
        project_data,
        {"type", "goal", "deliverable", "authorship_policy", "acceptance_criteria"},
        "project",
    )
    try:
        project_type = ProjectType(project_data["type"])
    except (TypeError, ValueError) as exc:
        raise CommandPayloadError("invalid project type") from exc
    project_goal = _text(project_data["goal"], "project.goal")
    _text(project_data["deliverable"], "project.deliverable")
    authorship = _text(project_data["authorship_policy"], "project.authorship_policy")
    criteria = _texts(project_data["acceptance_criteria"], "project.acceptance_criteria")
    return (
        Scope(goal, baseline, depth, out_of_scope),
        Project(project_type, project_goal, "artifact/", authorship, criteria),
    )


def _validate_plan(payload: Mapping[str, Any], state: BurstState) -> dict[str, Any]:
    plan = _mapping(payload, "plan")
    _exact_fields(
        plan,
        {"proposal_id", "scope", "project", "phases", "capstone", "approval_envelope"},
        "plan",
    )
    _identifier(plan["proposal_id"], "proposal_id")
    scope = _mapping(plan["scope"], "plan.scope")
    _exact_fields(scope, {"goal", "baseline", "depth_boundary", "out_of_scope"}, "plan.scope")
    if _normalised_json(scope) != _normalised_json(asdict(state.scope)):
        raise CommandPolicyError("plan scope differs from confirmed intake")
    project = _mapping(plan["project"], "plan.project")
    _exact_fields(
        project,
        {"type", "goal", "deliverable", "authorship_policy", "acceptance_criteria"},
        "plan.project",
    )
    if (
        project["type"] != state.project.type.value
        or project["goal"] != state.project.goal
        or project["authorship_policy"] != state.project.authorship_policy
        or tuple(project["acceptance_criteria"]) != state.project.acceptance_criteria
    ):
        raise CommandPolicyError("plan project differs from confirmed intake")
    _text(project["deliverable"], "plan.project.deliverable")

    phases = _array_of_mappings(plan["phases"], "plan.phases")
    if not 2 <= len(phases) <= 5:
        raise CommandPolicyError("MVP plan must contain two to five concept phases")
    seen_phases: list[str] = []
    outcome_hashes: dict[str, str] = {}
    outcome_ids: set[str] = set()
    for phase in phases:
        _exact_fields(
            phase,
            {"id", "title", "summary", "outcomes", "prerequisite_phase_ids", "estimated_minutes"},
            "plan phase",
        )
        phase_id = _identifier(phase["id"], "phase.id")
        if phase_id in seen_phases:
            raise CommandPayloadError("plan phase IDs must be unique")
        _text(phase["title"], "phase.title")
        _text(phase["summary"], "phase.summary")
        minutes = phase["estimated_minutes"]
        if isinstance(minutes, bool) or not isinstance(minutes, int) or minutes < 1:
            raise CommandPayloadError("phase estimated_minutes must be positive")
        prerequisites = _texts(
            phase["prerequisite_phase_ids"], "phase.prerequisite_phase_ids", empty=True
        )
        if any(item not in seen_phases for item in prerequisites):
            raise CommandPolicyError("phase prerequisite must be an earlier planned phase")
        outcomes = _array_of_mappings(phase["outcomes"], "phase.outcomes")
        if not 1 <= len(outcomes) <= 3:
            raise CommandPolicyError("each phase requires one to three outcomes")
        for outcome in outcomes:
            _exact_fields(
                outcome,
                {"id", "statement", "content_hash", "resource_role", "temporal_class", "freshness_budget_days"},
                "learning outcome",
            )
            outcome_id = _identifier(outcome["id"], "outcome.id")
            if outcome_id in outcome_ids:
                raise CommandPayloadError("learning outcome IDs must be unique")
            _text(outcome["statement"], "outcome.statement")
            try:
                ResourceRole(outcome["resource_role"])
                temporal = TemporalClass(outcome["temporal_class"])
            except (TypeError, ValueError) as exc:
                raise CommandPayloadError("invalid outcome resource role or temporal class") from exc
            budget = outcome["freshness_budget_days"]
            if temporal in {TemporalClass.CURRENT, TemporalClass.LIVE}:
                if isinstance(budget, bool) or not isinstance(budget, int) or budget < 0:
                    raise CommandPolicyError("current/live outcomes require a freshness budget")
            elif budget is not None and (
                isinstance(budget, bool) or not isinstance(budget, int) or budget < 0
            ):
                raise CommandPayloadError("freshness budget must be non-negative or null")
            semantic = {key: value for key, value in outcome.items() if key != "content_hash"}
            digest = canonical_json_hash(semantic)
            if _hash(outcome["content_hash"], "outcome.content_hash") != digest:
                raise CommandPolicyError("outcome content_hash is not canonical/exact")
            outcome_hashes[outcome_id] = digest
            outcome_ids.add(outcome_id)
        seen_phases.append(phase_id)

    capstone = _mapping(plan["capstone"], "plan.capstone")
    _exact_fields(capstone, {"outcome", "prerequisite_phase_ids"}, "plan.capstone")
    _text(capstone["outcome"], "capstone.outcome")
    capstone_prereqs = _texts(capstone["prerequisite_phase_ids"], "capstone prerequisites")
    if set(capstone_prereqs) != set(seen_phases):
        raise CommandPolicyError("capstone must map to every required concept phase")

    envelope = _mapping(plan["approval_envelope"], "approval_envelope")
    _exact_fields(
        envelope,
        {
            "outcome_hashes",
            "depth_boundary",
            "workload_minutes",
            "capstone_constraints",
            "temporal_policies",
            "access_policy",
            "privacy_policy",
        },
        "approval_envelope",
    )
    if _mapping(envelope["outcome_hashes"], "outcome_hashes") != outcome_hashes:
        raise CommandPolicyError("approval envelope outcome hashes are not exact")
    if envelope["depth_boundary"] != state.scope.depth_boundary:
        raise CommandPolicyError("approval envelope changes the depth boundary")
    workload = _mapping(envelope["workload_minutes"], "workload_minutes")
    _exact_fields(workload, {"min_per_phase", "max_per_phase", "total_max"}, "workload_minutes")
    values = tuple(workload[key] for key in ("min_per_phase", "max_per_phase", "total_max"))
    if any(isinstance(item, bool) or not isinstance(item, int) or item < 1 for item in values):
        raise CommandPayloadError("workload limits must be positive integers")
    if workload["min_per_phase"] > workload["max_per_phase"]:
        raise CommandPolicyError("minimum phase workload exceeds maximum")
    if any(
        not workload["min_per_phase"] <= phase["estimated_minutes"] <= workload["max_per_phase"]
        for phase in phases
    ):
        raise CommandPolicyError("planned phase workload lies outside approval envelope")
    if sum(phase["estimated_minutes"] for phase in phases) > workload["total_max"]:
        raise CommandPolicyError("planned total workload exceeds approval envelope")
    if not _mapping(envelope["capstone_constraints"], "capstone_constraints"):
        raise CommandPayloadError("capstone_constraints must not be empty")
    temporal_policies = _mapping(envelope["temporal_policies"], "temporal_policies")
    if set(temporal_policies) != outcome_ids:
        raise CommandPolicyError("temporal policies do not cover exact outcomes")
    for phase in phases:
        for outcome in phase["outcomes"]:
            if _normalised_json(temporal_policies[outcome["id"]]) != {
                "freshness_budget_days": outcome["freshness_budget_days"],
                "temporal_class": outcome["temporal_class"],
            }:
                raise CommandPolicyError("temporal policy differs from an outcome")
    access = _mapping(envelope["access_policy"], "access_policy")
    _exact_fields(
        access,
        {"allow_http", "allow_paid", "allow_authenticated", "allowed_local_roots"},
        "access_policy",
    )
    for key in ("allow_http", "allow_paid", "allow_authenticated"):
        if not isinstance(access[key], bool):
            raise CommandPayloadError(f"access_policy.{key} must be boolean")
    _texts(access["allowed_local_roots"], "allowed_local_roots", empty=True)
    privacy = _mapping(envelope["privacy_policy"], "privacy_policy")
    _exact_fields(privacy, {"allow_external_private_content"}, "privacy_policy")
    if not isinstance(privacy["allow_external_private_content"], bool):
        raise CommandPayloadError("privacy policy flag must be boolean")
    return plan


def _plan_phase(plan: Mapping[str, Any], phase_id: str) -> Mapping[str, Any]:
    matches = [item for item in plan["phases"] if item["id"] == phase_id]
    if len(matches) != 1:
        raise CommandPolicyError(f"phase {phase_id!r} is not in the approved plan")
    return matches[0]


def _plan_outcome(phase: Mapping[str, Any], outcome_id: str) -> Mapping[str, Any]:
    matches = [item for item in phase["outcomes"] if item["id"] == outcome_id]
    if len(matches) != 1:
        raise CommandPolicyError(f"outcome {outcome_id!r} is not in phase {phase['id']!r}")
    return matches[0]


def _learning_outcome(value: Mapping[str, Any]) -> LearningOutcome:
    return LearningOutcome(
        id=value["id"],
        statement=value["statement"],
        content_hash=value["content_hash"],
        resource_role=ResourceRole(value["resource_role"]),
        temporal_class=TemporalClass(value["temporal_class"]),
        freshness_budget_days=value["freshness_budget_days"],
    )


def _state_phase(state: BurstState, phase_id: str) -> Phase:
    matches = [item for item in state.phases if item.id == phase_id]
    if len(matches) != 1:
        raise CommandPolicyError(f"phase {phase_id!r} is not in current state")
    return matches[0]


def _reject_vague_task(task: Mapping[str, Any]) -> None:
    issues = []
    for field in ("produce", "shape", "stop_when", "review_standard"):
        text = str(task[field]).strip()
        if text.endswith(":") or len(text.split()) < 3:
            issues.append(f"task.{field} is a label or too vague")
    if task["produce"].strip().lower() in {
        "architecture choices",
        "write thoughts",
        "reflect",
        "explain",
    }:
        issues.append("task does not identify a concrete output")
    if issues:
        raise CommandPolicyError(issues)


def _validate_writing_contract(value: Mapping[str, Any], state: BurstState) -> dict[str, Any]:
    contract = _mapping(value, "writing contract")
    required = {
        "proposal_id",
        "kind",
        "deliverable",
        "audience",
        "thesis_owner",
        "source_policy",
        "structure",
        "length",
        "citation_standard",
        "authorship_policy",
        "allow_ai_first_draft",
        "acceptance_criteria",
        "artifact_path",
        "human_judgment_points",
    }
    _exact_fields(contract, required, "writing contract")
    _identifier(contract["proposal_id"], "capstone proposal_id")
    if contract["kind"] != "writing" or state.project.type is not ProjectType.WRITING:
        raise CommandPolicyError("MVP execution contract must be writing mode")
    for field in (
        "deliverable",
        "audience",
        "source_policy",
        "structure",
        "length",
        "citation_standard",
        "authorship_policy",
    ):
        _text(contract[field], f"contract.{field}")
    if contract["thesis_owner"] != "ali":
        raise CommandPolicyError("Ali must own the capstone thesis")
    if contract["artifact_path"] != "artifact/":
        raise CommandPolicyError("capstone artifact path must be artifact/")
    if not isinstance(contract["allow_ai_first_draft"], bool):
        raise CommandPayloadError("allow_ai_first_draft must be boolean")
    if contract["authorship_policy"] != state.project.authorship_policy:
        raise CommandPolicyError("capstone authorship policy differs from approved project")
    criteria = _texts(contract["acceptance_criteria"], "acceptance_criteria")
    if criteria != state.project.acceptance_criteria:
        raise CommandPolicyError("capstone acceptance criteria differ from approved project")
    _texts(contract["human_judgment_points"], "human_judgment_points")
    return contract


def _contract_from_object(value: Any) -> Mapping[str, Any]:
    if (
        not isinstance(value, Mapping)
        or set(value) != {"kind", "version", "contract"}
        or value.get("kind") != "capstone_contract"
        or value.get("version") != 1
    ):
        raise CommandPolicyError("capstone proposal object has the wrong contract")
    return _mapping(value["contract"], "capstone contract")
