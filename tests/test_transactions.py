from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from burst_learning.models import (
    AuthorizedRole,
    EventReason,
    EventRecord,
    ManagedView,
    OperationRecord,
    initial_state,
)
from burst_learning.store import (
    EpochStore,
    PathConfinementError,
    UnsafeSymlinkError,
    atomic_write_bytes,
    canonical_json_bytes,
    canonical_json_hash,
    sha256_bytes,
)
from burst_learning.transactions import (
    ConcurrentLearnerEditError,
    FaultPoint,
    RecoveryConflictError,
    TransactionCoordinator,
    TransactionPayloadError,
)


USER_BYTES = "Ali's work:\r\n- naïve prior → corrected view\r\n".encode()
OLD_LEARN = b"# Topic\n\nManaged revision: old\n\n" + USER_BYTES
NEW_LEARN = b"# Topic\n\nManaged revision: new\n\n" + USER_BYTES


class InjectedCrash(RuntimeError):
    pass


@dataclass(frozen=True)
class Scenario:
    epoch: Path
    store: EpochStore
    old_state: object
    new_state: object


def _scenario(tmp_path: Path) -> Scenario:
    epoch = tmp_path / "epoch"
    epoch.mkdir()
    store = EpochStore(epoch)
    old_object = store.put_object({"kind": "managed_view", "revision": 0})
    new_object = store.put_object({"kind": "managed_view", "revision": 1})

    old_state = replace(
        initial_state(
            "2026-08-25_transaction-test",
            "Transaction test",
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
        event_id="event-sync-1",
        operation_id="operation-sync-1",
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
            code="learner_sync",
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
        learner_block_hashes={"work_p1": sha256_bytes(USER_BYTES)},
        events=(event,),
        operations={event.operation_id: operation},
    )
    new_state.validate()
    return Scenario(epoch, store, old_state, new_state)


def _record(coordinator: TransactionCoordinator, transaction_id: str) -> dict:
    return json.loads(coordinator.record_path(transaction_id).read_bytes())


def _rewrite_record(
    coordinator: TransactionCoordinator,
    transaction_id: str,
    record: dict,
) -> None:
    coordinator.record_path(transaction_id).write_bytes(canonical_json_bytes(record))


def test_commit_writes_exact_pair_snapshots_payloads_and_committed_record(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path)
    coordinator = TransactionCoordinator(scenario.store)

    result = coordinator.commit(
        scenario.new_state,
        NEW_LEARN,
        expected_event_seq=0,
        expected_learn_hash=sha256_bytes(OLD_LEARN),
        transaction_id="transaction-1",
    )

    assert scenario.store.state_path.read_bytes() == canonical_json_bytes(
        scenario.new_state
    )
    assert (scenario.epoch / "LEARN.md").read_bytes() == NEW_LEARN
    assert USER_BYTES in (scenario.epoch / "LEARN.md").read_bytes()
    assert result.state_hash == sha256_bytes(canonical_json_bytes(scenario.new_state))
    assert result.learn_hash == sha256_bytes(NEW_LEARN)
    assert coordinator.verify_current_pair().event_seq == 1
    assert coordinator.verify_current_pair().state_hash == result.state_hash
    assert coordinator.verify_current_pair().learn_hash == result.learn_hash
    assert _record(coordinator, "transaction-1")["status"] == "committed"
    assert (
        scenario.store.snapshots_path / "transaction-1.state.old"
    ).read_bytes() == canonical_json_bytes(scenario.old_state)
    assert (
        scenario.store.snapshots_path / "transaction-1.learn.old"
    ).read_bytes() == OLD_LEARN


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
def test_reconcile_completes_hash_proven_transaction_after_each_replace_fault(
    tmp_path: Path,
    fault_point: FaultPoint,
) -> None:
    scenario = _scenario(tmp_path)

    def crash_at(point: FaultPoint) -> None:
        if point is fault_point:
            raise InjectedCrash(point.value)

    with pytest.raises(InjectedCrash, match=fault_point.value):
        TransactionCoordinator(
            scenario.store, fault_injector=crash_at
        ).commit(
            scenario.new_state,
            NEW_LEARN,
            expected_event_seq=0,
            expected_learn_hash=sha256_bytes(OLD_LEARN),
            transaction_id="crash-test",
        )

    coordinator = TransactionCoordinator(scenario.store)
    recovered = coordinator.reconcile()

    assert len(recovered) == 1
    assert recovered[0].disposition == "committed"
    assert scenario.store.state_path.read_bytes() == canonical_json_bytes(
        scenario.new_state
    )
    assert (scenario.epoch / "LEARN.md").read_bytes() == NEW_LEARN
    assert USER_BYTES in (scenario.epoch / "LEARN.md").read_bytes()
    assert _record(coordinator, "crash-test")["status"] == "committed"
    assert coordinator.reconcile() == ()


def test_concurrent_learner_edit_after_prepare_aborts_without_overwrite(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path)
    concurrent_learn = OLD_LEARN + b"\nAli added this while preparation ran.\n"

    def edit_after_prepare(point: FaultPoint) -> None:
        if point is FaultPoint.AFTER_PREPARE:
            atomic_write_bytes(
                scenario.epoch / "LEARN.md",
                concurrent_learn,
                root=scenario.epoch,
            )

    coordinator = TransactionCoordinator(
        scenario.store, fault_injector=edit_after_prepare
    )
    with pytest.raises(ConcurrentLearnerEditError):
        coordinator.commit(
            scenario.new_state,
            NEW_LEARN,
            expected_event_seq=0,
            expected_learn_hash=sha256_bytes(OLD_LEARN),
            transaction_id="concurrent-edit",
        )

    assert scenario.store.state_path.read_bytes() == canonical_json_bytes(
        scenario.old_state
    )
    assert (scenario.epoch / "LEARN.md").read_bytes() == concurrent_learn
    assert _record(coordinator, "concurrent-edit")["status"] == "aborted"


def test_commit_final_replace_boundary_preserves_concurrent_learner_edit(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path)
    concurrent_learn = OLD_LEARN + b"\nEdit at final compare/replace boundary.\n"
    boundary_seen = False

    def edit_at_boundary(point: FaultPoint) -> None:
        nonlocal boundary_seen
        if point is FaultPoint.LEARN_REPLACE_BOUNDARY:
            boundary_seen = True
            assert list(scenario.epoch.glob(".LEARN.md.*.transaction.tmp"))
            atomic_write_bytes(
                scenario.epoch / "LEARN.md",
                concurrent_learn,
                root=scenario.epoch,
            )

    coordinator = TransactionCoordinator(
        scenario.store, fault_injector=edit_at_boundary
    )
    with pytest.raises(ConcurrentLearnerEditError):
        coordinator.commit(
            scenario.new_state,
            NEW_LEARN,
            expected_event_seq=0,
            expected_learn_hash=sha256_bytes(OLD_LEARN),
            transaction_id="final-boundary-edit",
        )

    assert boundary_seen
    assert scenario.store.state_path.read_bytes() == canonical_json_bytes(
        scenario.old_state
    )
    assert (scenario.epoch / "LEARN.md").read_bytes() == concurrent_learn
    assert not list(scenario.epoch.glob(".LEARN.md.*.transaction.tmp"))
    assert _record(coordinator, "final-boundary-edit")["status"] == "aborted"


def test_reconcile_restores_exact_old_pair_when_new_payload_is_corrupt(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path)

    def crash(point: FaultPoint) -> None:
        if point is FaultPoint.AFTER_LEARN_REPLACE:
            raise InjectedCrash(point.value)

    with pytest.raises(InjectedCrash):
        TransactionCoordinator(scenario.store, fault_injector=crash).commit(
            scenario.new_state,
            NEW_LEARN,
            expected_event_seq=0,
            expected_learn_hash=sha256_bytes(OLD_LEARN),
            transaction_id="restore-test",
        )
    prepared_state = (
        scenario.store.transactions_path / "restore-test.state.new"
    )
    prepared_state.write_bytes(b"corrupt prepared state")

    coordinator = TransactionCoordinator(scenario.store)
    recovered = coordinator.reconcile()

    assert recovered[0].disposition == "restored"
    assert scenario.store.state_path.read_bytes() == canonical_json_bytes(
        scenario.old_state
    )
    assert (scenario.epoch / "LEARN.md").read_bytes() == OLD_LEARN
    assert _record(coordinator, "restore-test")["status"] == "restored"


def test_reconcile_preserves_concurrent_learner_bytes_before_state_replacement(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path)

    def crash(point: FaultPoint) -> None:
        if point is FaultPoint.AFTER_LEARN_REPLACE:
            raise InjectedCrash(point.value)

    with pytest.raises(InjectedCrash):
        TransactionCoordinator(scenario.store, fault_injector=crash).commit(
            scenario.new_state,
            NEW_LEARN,
            expected_event_seq=0,
            expected_learn_hash=sha256_bytes(OLD_LEARN),
            transaction_id="recovery-edit",
        )
    learner_edit = NEW_LEARN + b"\nLearner edit after process interruption.\n"
    atomic_write_bytes(
        scenario.epoch / "LEARN.md", learner_edit, root=scenario.epoch
    )

    coordinator = TransactionCoordinator(scenario.store)
    recovered = coordinator.reconcile()

    assert recovered[0].disposition == "aborted_concurrent_learner_edit"
    assert scenario.store.state_path.read_bytes() == canonical_json_bytes(
        scenario.old_state
    )
    assert (scenario.epoch / "LEARN.md").read_bytes() == learner_edit
    assert _record(coordinator, "recovery-edit")["status"] == "aborted"


def test_reconcile_fails_closed_for_unknown_learner_bytes_after_state_replace(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path)

    def crash(point: FaultPoint) -> None:
        if point is FaultPoint.AFTER_STATE_REPLACE:
            raise InjectedCrash(point.value)

    with pytest.raises(InjectedCrash):
        TransactionCoordinator(scenario.store, fault_injector=crash).commit(
            scenario.new_state,
            NEW_LEARN,
            expected_event_seq=0,
            expected_learn_hash=sha256_bytes(OLD_LEARN),
            transaction_id="post-state-edit",
        )
    learner_edit = NEW_LEARN + b"\nLearner edit after state replacement.\n"
    atomic_write_bytes(
        scenario.epoch / "LEARN.md", learner_edit, root=scenario.epoch
    )

    coordinator = TransactionCoordinator(scenario.store)
    with pytest.raises(RecoveryConflictError, match="marker-aware merge"):
        coordinator.reconcile()

    assert scenario.store.state_path.read_bytes() == canonical_json_bytes(
        scenario.new_state
    )
    assert (scenario.epoch / "LEARN.md").read_bytes() == learner_edit
    assert _record(coordinator, "post-state-edit")["status"] == "pending"


def test_recovery_final_replace_boundary_preserves_concurrent_learner_edit(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path)

    def crash_after_prepare(point: FaultPoint) -> None:
        if point is FaultPoint.AFTER_PREPARE:
            raise InjectedCrash(point.value)

    with pytest.raises(InjectedCrash):
        TransactionCoordinator(
            scenario.store, fault_injector=crash_after_prepare
        ).commit(
            scenario.new_state,
            NEW_LEARN,
            expected_event_seq=0,
            expected_learn_hash=sha256_bytes(OLD_LEARN),
            transaction_id="recovery-boundary-edit",
        )

    concurrent_learn = OLD_LEARN + b"\nRecovery-boundary learner edit.\n"
    boundary_seen = False

    def edit_at_boundary(point: FaultPoint) -> None:
        nonlocal boundary_seen
        if point is FaultPoint.LEARN_REPLACE_BOUNDARY:
            boundary_seen = True
            assert list(scenario.epoch.glob(".LEARN.md.*.transaction.tmp"))
            atomic_write_bytes(
                scenario.epoch / "LEARN.md",
                concurrent_learn,
                root=scenario.epoch,
            )

    coordinator = TransactionCoordinator(
        scenario.store, fault_injector=edit_at_boundary
    )
    with pytest.raises(ConcurrentLearnerEditError):
        coordinator.reconcile()

    assert boundary_seen
    assert scenario.store.state_path.read_bytes() == canonical_json_bytes(
        scenario.old_state
    )
    assert (scenario.epoch / "LEARN.md").read_bytes() == concurrent_learn
    assert not list(scenario.epoch.glob(".LEARN.md.*.transaction.tmp"))

    recovered = TransactionCoordinator(scenario.store).reconcile()
    assert recovered[0].disposition == "aborted_concurrent_learner_edit"
    assert (scenario.epoch / "LEARN.md").read_bytes() == concurrent_learn


def test_recovery_rejects_new_state_not_bound_to_wal_learn_hash(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path)

    def crash_after_prepare(point: FaultPoint) -> None:
        if point is FaultPoint.AFTER_PREPARE:
            raise InjectedCrash(point.value)

    coordinator = TransactionCoordinator(
        scenario.store, fault_injector=crash_after_prepare
    )
    with pytest.raises(InjectedCrash):
        coordinator.commit(
            scenario.new_state,
            NEW_LEARN,
            expected_event_seq=0,
            expected_learn_hash=sha256_bytes(OLD_LEARN),
            transaction_id="tampered-new-pair",
        )

    new_state_path = scenario.store.transactions_path / "tampered-new-pair.state.new"
    tampered_state = json.loads(new_state_path.read_bytes())
    tampered_state["managed_view"]["learn_file_hash"] = "f" * 64
    tampered_bytes = canonical_json_bytes(tampered_state)
    new_state_path.write_bytes(tampered_bytes)
    record = _record(coordinator, "tampered-new-pair")
    record["new"]["state_hash"] = sha256_bytes(tampered_bytes)
    _rewrite_record(coordinator, "tampered-new-pair", record)

    recovered = TransactionCoordinator(scenario.store).reconcile()

    assert recovered[0].disposition == "restored"
    assert scenario.store.state_path.read_bytes() == canonical_json_bytes(
        scenario.old_state
    )
    assert (scenario.epoch / "LEARN.md").read_bytes() == OLD_LEARN


def test_recovery_fails_closed_when_old_snapshot_is_not_bound_to_wal_learn_hash(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path)

    def crash_after_prepare(point: FaultPoint) -> None:
        if point is FaultPoint.AFTER_PREPARE:
            raise InjectedCrash(point.value)

    coordinator = TransactionCoordinator(
        scenario.store, fault_injector=crash_after_prepare
    )
    with pytest.raises(InjectedCrash):
        coordinator.commit(
            scenario.new_state,
            NEW_LEARN,
            expected_event_seq=0,
            expected_learn_hash=sha256_bytes(OLD_LEARN),
            transaction_id="tampered-old-pair",
        )

    old_state_path = scenario.store.snapshots_path / "tampered-old-pair.state.old"
    tampered_state = json.loads(old_state_path.read_bytes())
    tampered_state["managed_view"]["learn_file_hash"] = "f" * 64
    tampered_bytes = canonical_json_bytes(tampered_state)
    old_state_path.write_bytes(tampered_bytes)
    record = _record(coordinator, "tampered-old-pair")
    record["old"]["state_hash"] = sha256_bytes(tampered_bytes)
    _rewrite_record(coordinator, "tampered-old-pair", record)

    with pytest.raises(TransactionPayloadError, match="declares learner hash"):
        TransactionCoordinator(scenario.store).reconcile()

    assert scenario.store.state_path.read_bytes() == canonical_json_bytes(
        scenario.old_state
    )
    assert (scenario.epoch / "LEARN.md").read_bytes() == OLD_LEARN
    assert _record(coordinator, "tampered-old-pair")["status"] == "pending"


def test_path_escape_and_symlinked_learner_file_fail_closed(tmp_path: Path) -> None:
    scenario = _scenario(tmp_path)
    outside = tmp_path / "outside.md"
    outside.write_bytes(b"outside sentinel")

    with pytest.raises(PathConfinementError):
        TransactionCoordinator(scenario.store, learn_path="../outside.md")

    learn_path = scenario.epoch / "LEARN.md"
    learn_path.unlink()
    learn_path.symlink_to(outside)
    with pytest.raises(UnsafeSymlinkError):
        TransactionCoordinator(scenario.store).commit(
            scenario.new_state,
            NEW_LEARN,
            expected_event_seq=0,
            expected_learn_hash=sha256_bytes(OLD_LEARN),
            transaction_id="symlink-test",
        )
    assert outside.read_bytes() == b"outside sentinel"
