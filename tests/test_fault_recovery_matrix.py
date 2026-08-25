from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

import burst_learning.transactions as transactions_module
from burst_learning.bootstrap import create_epoch
from burst_learning.capabilities import CapabilityContext
from burst_learning.commands import Role
from burst_learning.engine import CommandEngine
from burst_learning.learn_file import parse_learn_file
from burst_learning.models import (
    AuthorizedRole,
    BurstState,
    EventReason,
    EventRecord,
    ManagedView,
    OperationRecord,
    Stage,
    initial_state,
)
from burst_learning.store import (
    AtomicWriteError,
    EpochStore,
    atomic_write_bytes,
    canonical_json_bytes,
    canonical_json_hash,
    sha256_bytes,
    UnsafeSymlinkError,
)
from burst_learning.transactions import (
    FaultPoint,
    PendingTransactionError,
    TransactionCoordinator,
)


NOW = datetime(2026, 8, 25, 10, 0, tzinfo=UTC)
OLD_LEARN = b"# Recovery fixture\n\nold managed bytes\n\nAli: preserve this exactly.\r\n"
NEW_LEARN = b"# Recovery fixture\n\nnew managed bytes\n\nAli: preserve this exactly.\r\n"


class InjectedCrash(RuntimeError):
    pass


@dataclass(frozen=True)
class PairScenario:
    epoch: Path
    store: EpochStore
    old_state: BurstState
    new_state: BurstState


def _pair_scenario(tmp_path: Path) -> PairScenario:
    epoch = tmp_path / "epoch"
    epoch.mkdir()
    store = EpochStore(epoch)
    old_object = store.put_object({"kind": "managed_view", "revision": 0})
    new_object = store.put_object({"kind": "managed_view", "revision": 1})
    old_state = replace(
        initial_state(
            "2026-08-25_recovery-matrix",
            "Recovery matrix",
            created_at="2026-08-25T10:00:00Z",
        ),
        managed_view=ManagedView(
            object_id=old_object,
            learn_file_hash=sha256_bytes(OLD_LEARN),
        ),
    )
    store.save_state(old_state, expected_event_seq=0)
    atomic_write_bytes(epoch / "LEARN.md", OLD_LEARN, root=epoch)

    payload_hash = canonical_json_hash({"learn_hash": sha256_bytes(NEW_LEARN)})
    event = EventRecord(
        seq=1,
        event_id="event-recovery-matrix-1",
        operation_id="operation-recovery-matrix-1",
        command="sync_learner_edits",
        authorized_role=AuthorizedRole.ALI_OWNED_FILE_INGESTION,
        prior_stage=old_state.stage,
        resulting_stage=old_state.stage,
        prior_condition=old_state.condition,
        resulting_condition=old_state.condition,
        payload_hash=payload_hash,
        object_ids=(new_object,),
        system_version=old_state.system_version,
        policy_version=old_state.policy_version,
        timestamp="2026-08-25T10:01:00Z",
        reason=EventReason(
            code="recovery_matrix",
            classification="workflow",
            detail=None,
        ),
    )
    operation = OperationRecord(
        command=event.command,
        payload_hash=event.payload_hash,
        event_seq=event.seq,
        event_id=event.event_id,
        result_object_ids=event.object_ids,
    )
    new_state = replace(
        old_state,
        updated_at="2026-08-25T10:01:00Z",
        last_event_seq=1,
        managed_view=ManagedView(
            object_id=new_object,
            learn_file_hash=sha256_bytes(NEW_LEARN),
        ),
        events=(event,),
        operations={event.operation_id: operation},
    )
    new_state.validate()
    return PairScenario(epoch, store, old_state, new_state)


def _record(coordinator: TransactionCoordinator, transaction_id: str) -> dict[str, object]:
    return json.loads(coordinator.record_path(transaction_id).read_bytes())


@pytest.mark.parametrize(
    "recovery_fault",
    [
        FaultPoint.BEFORE_RESTORE_LEARN,
        FaultPoint.LEARN_REPLACE_BOUNDARY,
        FaultPoint.AFTER_RESTORE_LEARN,
        FaultPoint.BEFORE_RESTORE_STATE,
        FaultPoint.AFTER_RESTORE_STATE,
    ],
)
def test_repeated_crash_during_restore_converges_to_exact_old_pair(
    tmp_path: Path,
    recovery_fault: FaultPoint,
) -> None:
    """Every rollback checkpoint is itself safely restartable.

    The initial command reaches the new authoritative pair but crashes before
    its transaction record is committed. Corrupting the prepared new state
    then forces reconciliation down the exact-snapshot restore path.
    """

    scenario = _pair_scenario(tmp_path)

    def crash_after_state(point: FaultPoint) -> None:
        if point is FaultPoint.AFTER_STATE_REPLACE:
            raise InjectedCrash(point.value)

    transaction_id = "restore-matrix"
    with pytest.raises(InjectedCrash, match=FaultPoint.AFTER_STATE_REPLACE.value):
        TransactionCoordinator(
            scenario.store,
            fault_injector=crash_after_state,
        ).commit(
            scenario.new_state,
            NEW_LEARN,
            expected_event_seq=0,
            expected_learn_hash=sha256_bytes(OLD_LEARN),
            transaction_id=transaction_id,
        )

    prepared_state = scenario.store.transactions_path / f"{transaction_id}.state.new"
    prepared_state.write_bytes(b"corrupt prepared state")

    def crash_during_restore(point: FaultPoint) -> None:
        if point is recovery_fault:
            raise InjectedCrash(point.value)

    with pytest.raises(InjectedCrash, match=recovery_fault.value):
        TransactionCoordinator(
            scenario.store,
            fault_injector=crash_during_restore,
        ).reconcile()

    recovered = TransactionCoordinator(scenario.store).reconcile()

    assert len(recovered) == 1
    assert recovered[0].disposition == "restored"
    assert scenario.store.state_path.read_bytes() == canonical_json_bytes(
        scenario.old_state
    )
    assert (scenario.epoch / "LEARN.md").read_bytes() == OLD_LEARN
    assert _record(
        TransactionCoordinator(scenario.store), transaction_id
    )["status"] == "restored"
    assert TransactionCoordinator(scenario.store).reconcile() == ()


def test_multiple_pending_transactions_fail_closed_without_choosing_a_winner(
    tmp_path: Path,
) -> None:
    scenario = _pair_scenario(tmp_path)

    def crash_after_prepare(point: FaultPoint) -> None:
        if point is FaultPoint.AFTER_PREPARE:
            raise InjectedCrash(point.value)

    first_id = "pending-first"
    with pytest.raises(InjectedCrash):
        TransactionCoordinator(
            scenario.store,
            fault_injector=crash_after_prepare,
        ).commit(
            scenario.new_state,
            NEW_LEARN,
            expected_event_seq=0,
            expected_learn_hash=sha256_bytes(OLD_LEARN),
            transaction_id=first_id,
        )

    first = _record(TransactionCoordinator(scenario.store), first_id)
    second_id = "pending-second"
    files = first["files"]
    assert isinstance(files, dict)
    for relative in files.values():
        assert isinstance(relative, str)
        source = scenario.epoch / relative
        destination = scenario.epoch / relative.replace(first_id, second_id)
        destination.write_bytes(source.read_bytes())
    first["transaction_id"] = second_id
    first["files"] = {
        key: value.replace(first_id, second_id)
        for key, value in files.items()
    }
    TransactionCoordinator(scenario.store).record_path(second_id).write_bytes(
        canonical_json_bytes(first)
    )
    committed_pair = (
        scenario.store.state_path.read_bytes(),
        (scenario.epoch / "LEARN.md").read_bytes(),
    )

    with pytest.raises(PendingTransactionError, match="multiple incomplete"):
        TransactionCoordinator(scenario.store).reconcile()

    assert (
        scenario.store.state_path.read_bytes(),
        (scenario.epoch / "LEARN.md").read_bytes(),
    ) == committed_pair
    assert _record(TransactionCoordinator(scenario.store), first_id)["status"] == "pending"
    assert _record(TransactionCoordinator(scenario.store), second_id)["status"] == "pending"


@pytest.mark.parametrize("failed_write", [2, 3, 4, 5])
def test_same_id_retry_discards_recordless_preparation_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failed_write: int,
) -> None:
    """A failure before the WAL authority record cannot poison same-ID retry."""

    scenario = _pair_scenario(tmp_path)
    real_atomic_write = transactions_module.atomic_write_bytes
    calls = 0

    def fail_one_preparation(*args: object, **kwargs: object) -> str:
        nonlocal calls
        calls += 1
        if calls == failed_write:
            raise AtomicWriteError("injected preparation failure")
        return real_atomic_write(*args, **kwargs)  # type: ignore[arg-type]

    transaction_id = f"recordless-{failed_write}"
    monkeypatch.setattr(
        transactions_module,
        "atomic_write_bytes",
        fail_one_preparation,
    )
    with pytest.raises(AtomicWriteError, match="injected preparation failure"):
        TransactionCoordinator(scenario.store).commit(
            scenario.new_state,
            NEW_LEARN,
            expected_event_seq=0,
            expected_learn_hash=sha256_bytes(OLD_LEARN),
            transaction_id=transaction_id,
        )
    assert not TransactionCoordinator(scenario.store).record_path(transaction_id).exists()

    monkeypatch.setattr(
        transactions_module,
        "atomic_write_bytes",
        real_atomic_write,
    )
    result = TransactionCoordinator(scenario.store).commit(
        scenario.new_state,
        NEW_LEARN,
        expected_event_seq=0,
        expected_learn_hash=sha256_bytes(OLD_LEARN),
        transaction_id=transaction_id,
    )

    assert result.transaction_id == transaction_id
    assert scenario.store.state_path.read_bytes() == canonical_json_bytes(
        scenario.new_state
    )
    assert (scenario.epoch / "LEARN.md").read_bytes() == NEW_LEARN
    assert _record(TransactionCoordinator(scenario.store), transaction_id)["status"] == "committed"


def test_recordless_cleanup_never_follows_or_removes_a_symlink(
    tmp_path: Path,
) -> None:
    scenario = _pair_scenario(tmp_path)
    outside = tmp_path / "outside-sentinel"
    outside.write_bytes(b"outside must survive")
    transaction_id = "recordless-symlink"
    unsafe = scenario.store.snapshots_path / f"{transaction_id}.state.old"
    unsafe.symlink_to(outside)

    with pytest.raises(UnsafeSymlinkError, match="symlink traversal"):
        TransactionCoordinator(scenario.store).commit(
            scenario.new_state,
            NEW_LEARN,
            expected_event_seq=0,
            expected_learn_hash=sha256_bytes(OLD_LEARN),
            transaction_id=transaction_id,
        )

    assert unsafe.is_symlink()
    assert outside.read_bytes() == b"outside must survive"
    assert scenario.store.state_path.read_bytes() == canonical_json_bytes(
        scenario.old_state
    )
    assert (scenario.epoch / "LEARN.md").read_bytes() == OLD_LEARN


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
        origin_reference="adapter:fault-matrix-controller",
    )


def _synchronize_real_learner_edit(engine: CommandEngine, epoch: Path) -> bytes:
    path = epoch / "LEARN.md"
    original = path.read_bytes()
    parsed = parse_learn_file(original)
    region = parsed.user_regions["WORK"]
    learner_bytes = "\nAli’s exact learner note → naïve prior corrected.\r\n".encode()
    edited = (
        original[: region.content_start]
        + learner_bytes
        + original[region.content_end :]
    )
    path.write_bytes(edited)
    engine.apply(
        "sync_learner_edits",
        {"complete_file_hash": sha256_bytes(edited)},
        operation_id="op-sync-before-fault",
        expected_event_seq=0,
        capability=CapabilityContext.learner_file(
            origin_reference=f"learner-file:{sha256_bytes(edited)}"
        ),
    )
    return learner_bytes


@pytest.mark.parametrize(
    "fault_point",
    [
        FaultPoint.AFTER_PREPARE,
        FaultPoint.BEFORE_LEARN_REPLACE,
        FaultPoint.AFTER_LEARN_REPLACE,
        FaultPoint.BEFORE_STATE_REPLACE,
        FaultPoint.AFTER_STATE_REPLACE,
    ],
)
def test_resume_recovers_interrupted_real_command_after_learner_edit(
    tmp_path: Path,
    fault_point: FaultPoint,
) -> None:
    created = create_epoch(
        "Recovery acceptance",
        root=tmp_path,
        epoch_id=f"2026-08-25_recovery-{fault_point.value}",
        created_at="2026-08-25T10:00:00Z",
    )
    engine = CommandEngine(created.epoch_root, clock=lambda: NOW)
    learner_bytes = _synchronize_real_learner_edit(engine, created.epoch_root)

    def crash(point: FaultPoint) -> None:
        if point is fault_point:
            raise InjectedCrash(point.value)

    engine.coordinator.fault_injector = crash
    with pytest.raises(InjectedCrash, match=fault_point.value):
        engine.apply(
            "record_intake",
            _intake(),
            operation_id=f"op-intake-{fault_point.value}",
            expected_event_seq=1,
            capability=_controller(),
        )

    resumed = CommandEngine(created.epoch_root, clock=lambda: NOW).resume()
    committed = BurstState.from_dict(EpochStore(created.epoch_root).load_state())
    parsed = parse_learn_file((created.epoch_root / "LEARN.md").read_bytes())

    assert resumed.recovered_transactions == (
        f"txn-{sha256_bytes(f'op-intake-{fault_point.value}'.encode())[:32]}",
    )
    assert resumed.guard_issues == ()
    assert committed.stage is Stage.PLANNING
    assert committed.last_event_seq == 2
    assert committed.events[-1].command == "record_intake"
    assert parsed.user_regions["WORK"].content == learner_bytes
    assert parsed.learner_block_hashes == committed.learner_block_hashes
