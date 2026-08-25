from __future__ import annotations

import json
import os
from copy import deepcopy
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

import pytest

import burst_learning.store as store_module
from burst_learning.commands import command_spec
from burst_learning.models import initial_state
from burst_learning.store import (
    AtomicWriteError,
    CommitUncertainError,
    EpochStore,
    LockTimeoutError,
    ObjectIntegrityError,
    ObjectNotFoundError,
    OperationIntentConflictError,
    PathConfinementError,
    SerializationError,
    SingleFileCommitRejectedError,
    StaleEventSequenceError,
    StateIntegrityError,
    StoreReadError,
    UnsafeSymlinkError,
    assert_expected_event_seq,
    atomic_write_json,
    canonical_json_bytes,
    canonical_json_hash,
    find_operation_intent,
    lookup_operation_intent,
    read_json_verified,
    resolve_confined_path,
    sha256_bytes,
)


NOW = "2026-08-25T10:00:00Z"


def _event(
    seq: int,
    *,
    operation_id: str | None = None,
    command: str = "record_intake",
    payload_hash: str | None = None,
) -> dict[str, object]:
    digest = payload_hash or canonical_json_hash({"seq": seq})
    return {
        "seq": seq,
        "event_id": f"event-{seq}",
        "operation_id": operation_id or f"operation-{seq}",
        "command": command,
        "payload_hash": digest,
    }


def _state(*events: dict[str, object]) -> dict[str, object]:
    return {
        "last_event_seq": len(events),
        "events": list(events),
        "operations": {},
    }


def _initial_state() -> dict[str, object]:
    return initial_state(
        "2026-08-25_storage-test",
        "Storage Test",
        created_at=NOW,
    ).to_dict()


def _concepts_state() -> dict[str, object]:
    state = _initial_state()
    state["stage"] = "concepts"
    state["current_phase_id"] = "phase-1"
    state["next_action"] = "Complete Phase 1"
    state["phases"] = [
        {
            "id": "phase-1",
            "title": "Phase 1",
            "status": "active",
            "outcomes": [
                {
                    "id": "outcome-1",
                    "statement": "Explain the tested mechanism",
                    "content_hash": "c" * 64,
                    "resource_role": "teaching",
                    "temporal_class": "stable",
                    "freshness_budget_days": None,
                }
            ],
            "prerequisite_phase_ids": [],
            "resource_ids": [],
            "task_summary": "Explain the mechanism.",
            "review_verdict": None,
            "unresolved_questions": [],
        }
    ]
    return state


def _append_legal_event(
    state: dict[str, object],
    *,
    command: str = "sync_learner_edits",
    object_ids: list[str] | None = None,
) -> dict[str, object]:
    prospective = deepcopy(state)
    seq = int(prospective["last_event_seq"]) + 1
    operation_id = f"operation-{seq}"
    event_id = f"event-{seq}"
    payload_hash = canonical_json_hash({"command": command, "seq": seq})
    result_object_ids = list(object_ids or [])
    authorized_role = next(iter(command_spec(command).authorized_roles)).value
    event = {
        "seq": seq,
        "event_id": event_id,
        "operation_id": operation_id,
        "command": command,
        "authorized_role": authorized_role,
        "prior_stage": prospective["stage"],
        "resulting_stage": prospective["stage"],
        "prior_condition": prospective["condition"],
        "resulting_condition": prospective["condition"],
        "payload_hash": payload_hash,
        "object_ids": result_object_ids,
        "system_version": prospective["system_version"],
        "policy_version": prospective["policy_version"],
        "timestamp": NOW,
        "reason": {
            "code": "storage-test",
            "classification": "transition",
            "detail": None,
        },
        "proposal_hash": None,
        "user_origin_ref": None,
    }
    events = prospective["events"]
    operations = prospective["operations"]
    assert isinstance(events, list)
    assert isinstance(operations, dict)
    events.append(event)
    operations[operation_id] = {
        "command": command,
        "payload_hash": payload_hash,
        "event_seq": seq,
        "event_id": event_id,
        "result_object_ids": result_object_ids,
    }
    prospective["last_event_seq"] = seq
    prospective["updated_at"] = NOW
    return prospective


def test_canonical_json_is_stable_compact_utf8_and_model_friendly() -> None:
    class Status(Enum):
        ACTIVE = "active"

    @dataclass(frozen=True)
    class Payload:
        z: int
        status: Status

    left = {"é": [3, 2, 1], "a": Payload(z=7, status=Status.ACTIVE)}
    right = {"a": {"status": "active", "z": 7}, "é": [3, 2, 1]}

    assert canonical_json_bytes(left) == (
        b'{"a":{"status":"active","z":7},"\xc3\xa9":[3,2,1]}'
    )
    assert canonical_json_hash(left) == canonical_json_hash(right)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), {1: "bad"}, {1, 2}])
def test_canonical_json_rejects_values_outside_contract(value: object) -> None:
    with pytest.raises(SerializationError):
        canonical_json_bytes(value)


def test_atomic_json_write_is_canonical_fsynced_and_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    epoch = tmp_path / "epoch"
    epoch.mkdir()
    calls: list[int] = []
    real_fsync = store_module.os.fsync

    def recording_fsync(fd: int) -> None:
        calls.append(fd)
        real_fsync(fd)

    monkeypatch.setattr(store_module.os, "fsync", recording_fsync)
    target = epoch / ".burst.json"
    digest = atomic_write_json(target, {"z": 2, "a": 1}, root=epoch)

    assert target.read_bytes() == b'{"a":1,"z":2}'
    assert digest == sha256_bytes(target.read_bytes())
    assert len(calls) >= 2  # temporary file and containing directory
    assert not list(epoch.glob(".*.tmp"))


def test_atomic_write_failure_preserves_previous_file_and_cleans_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    epoch = tmp_path / "epoch"
    epoch.mkdir()
    target = epoch / ".burst.json"
    atomic_write_json(target, {"version": 1}, root=epoch)

    def fail_replace(source: Path, destination: Path) -> None:
        raise OSError("fault before replacement")

    monkeypatch.setattr(store_module.os, "replace", fail_replace)
    with pytest.raises(AtomicWriteError, match="fault before replacement"):
        atomic_write_json(target, {"version": 2}, root=epoch)

    assert json.loads(target.read_text()) == {"version": 1}
    assert not list(epoch.glob(".*.tmp"))


def test_verified_json_read_rejects_wrong_hash_and_duplicate_keys(tmp_path: Path) -> None:
    epoch = tmp_path / "epoch"
    epoch.mkdir()
    target = epoch / "value.json"
    target.write_bytes(b'{"a":1,"a":2}')

    with pytest.raises(StoreReadError, match="hash mismatch"):
        read_json_verified(target, root=epoch, expected_hash="0" * 64)
    with pytest.raises(StoreReadError, match="duplicate JSON object key"):
        read_json_verified(target, root=epoch)


def test_path_confinement_rejects_parent_absolute_escape_and_symlink(
    tmp_path: Path,
) -> None:
    epoch = tmp_path / "epoch"
    outside = tmp_path / "outside"
    epoch.mkdir()
    outside.mkdir()

    with pytest.raises(PathConfinementError):
        resolve_confined_path(epoch, "../outside/file")
    with pytest.raises(PathConfinementError):
        resolve_confined_path(epoch, outside / "file")

    (epoch / "escape").symlink_to(outside, target_is_directory=True)
    with pytest.raises(UnsafeSymlinkError):
        resolve_confined_path(epoch, "escape/file")


def test_epoch_root_and_control_directory_may_not_be_symlinks(tmp_path: Path) -> None:
    real_epoch = tmp_path / "real"
    real_epoch.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(real_epoch, target_is_directory=True)
    with pytest.raises(UnsafeSymlinkError):
        EpochStore(alias)

    epoch = tmp_path / "epoch"
    outside = tmp_path / "outside"
    epoch.mkdir()
    outside.mkdir()
    (epoch / ".burst").symlink_to(outside, target_is_directory=True)
    with pytest.raises(UnsafeSymlinkError):
        EpochStore(epoch).put_object({"must": "stay confined"})
    assert list(outside.iterdir()) == []


def test_state_symlink_is_rejected_without_touching_target(tmp_path: Path) -> None:
    epoch = tmp_path / "epoch"
    epoch.mkdir()
    outside = tmp_path / "outside.json"
    outside.write_text("sentinel")
    (epoch / ".burst.json").symlink_to(outside)

    with pytest.raises(UnsafeSymlinkError):
        EpochStore(epoch).save_state(_initial_state(), expected_event_seq=0)
    assert outside.read_text() == "sentinel"


def test_content_addressed_objects_are_deduplicated_and_verified(tmp_path: Path) -> None:
    epoch = tmp_path / "epoch"
    epoch.mkdir()
    store = EpochStore(epoch)
    payload = {"kind": "plan", "revision": 1, "outcomes": ["understand"]}

    first = store.put_object(payload)
    second = store.put_object({"outcomes": ["understand"], "revision": 1, "kind": "plan"})

    assert first == second == canonical_json_hash(payload)
    assert store.get_object(first) == payload
    assert store.has_object(first)
    assert store.verify_object(first)
    assert list(store.objects_path.glob("*.json")) == [store.object_path(first)]


def test_object_read_detects_hash_corruption(tmp_path: Path) -> None:
    epoch = tmp_path / "epoch"
    epoch.mkdir()
    store = EpochStore(epoch)
    object_id = store.put_object({"approved": True})
    path = store.object_path(object_id)
    path.chmod(0o600)
    path.write_bytes(b'{"approved":false}')

    with pytest.raises(ObjectIntegrityError, match="object hash mismatch"):
        store.get_object(object_id)
    with pytest.raises(ObjectIntegrityError):
        store.put_object({"approved": True})


def test_object_read_rejects_noncanonical_bytes_even_when_path_hash_matches(
    tmp_path: Path,
) -> None:
    epoch = tmp_path / "epoch"
    epoch.mkdir()
    store = EpochStore(epoch)
    store.ensure_layout()
    raw = b'{"a": 1}'
    object_id = sha256_bytes(raw)
    store.object_path(object_id).write_bytes(raw)

    with pytest.raises(ObjectIntegrityError, match="not encoded as canonical JSON"):
        store.get_object(object_id)


def test_missing_object_has_clear_behavior(tmp_path: Path) -> None:
    epoch = tmp_path / "epoch"
    epoch.mkdir()
    store = EpochStore(epoch)
    missing = "a" * 64

    assert store.has_object(missing) is False
    with pytest.raises(ObjectNotFoundError):
        store.get_object(missing)


def test_state_write_checks_expected_sequence_under_lock(tmp_path: Path) -> None:
    epoch = tmp_path / "epoch"
    epoch.mkdir()
    store = EpochStore(epoch)
    bootstrap = _concepts_state()
    store.save_state(bootstrap, expected_event_seq=0)
    first = _append_legal_event(bootstrap)
    store.save_state(first, expected_event_seq=0)
    original = store.state_path.read_bytes()

    second = _append_legal_event(first)
    with pytest.raises(StaleEventSequenceError) as captured:
        store.save_state(second, expected_event_seq=0)

    assert captured.value.expected == 0
    assert captured.value.actual == 1
    assert store.state_path.read_bytes() == original


def test_save_requires_explicit_expected_sequence(tmp_path: Path) -> None:
    epoch = tmp_path / "epoch"
    epoch.mkdir()
    with pytest.raises(TypeError, match="expected_event_seq"):
        EpochStore(epoch).save_state(_initial_state())  # type: ignore[call-arg]


def test_bootstrap_must_have_sequence_zero(tmp_path: Path) -> None:
    epoch = tmp_path / "epoch"
    epoch.mkdir()
    invalid_bootstrap = _append_legal_event(_initial_state())

    with pytest.raises(StateIntegrityError, match="bootstrap state must have"):
        EpochStore(epoch).save_state(invalid_bootstrap, expected_event_seq=0)
    assert not (epoch / ".burst.json").exists()


def test_existing_state_commit_must_append_exactly_one_event(tmp_path: Path) -> None:
    epoch = tmp_path / "epoch"
    epoch.mkdir()
    store = EpochStore(epoch)
    bootstrap = _initial_state()
    store.save_state(bootstrap, expected_event_seq=0)

    with pytest.raises(StateIntegrityError, match="append exactly one event"):
        store.save_state(bootstrap, expected_event_seq=0)

    skipped = _append_legal_event(_append_legal_event(bootstrap))
    with pytest.raises(StateIntegrityError, match="append exactly one event"):
        store.save_state(skipped, expected_event_seq=0)


def test_state_only_command_can_use_single_file_state_writer(tmp_path: Path) -> None:
    epoch = tmp_path / "epoch"
    epoch.mkdir()
    store = EpochStore(epoch)
    bootstrap = _initial_state()
    store.save_state(bootstrap, expected_event_seq=0)
    state_only = _append_legal_event(bootstrap, command="sync_learner_edits")

    store.save_state(state_only, expected_event_seq=0)

    assert store.load_state()["last_event_seq"] == 1


@pytest.mark.parametrize(
    ("command", "recovery_behavior"),
    [
        ("request_phase_review", "state_learn_two_file_transaction"),
        ("record_phase_review", "content_object_then_state_learn_transaction"),
    ],
)
def test_two_file_command_is_preflightable_but_rejected_by_single_file_writer(
    tmp_path: Path,
    command: str,
    recovery_behavior: str,
) -> None:
    epoch = tmp_path / "epoch"
    epoch.mkdir()
    store = EpochStore(epoch)
    bootstrap = _concepts_state()
    store.save_state(bootstrap, expected_event_seq=0)
    prospective = _append_legal_event(bootstrap, command=command)

    assert store.validate_prospective_state(
        prospective,
        expected_event_seq=0,
    )["last_event_seq"] == 1
    with pytest.raises(SingleFileCommitRejectedError) as captured:
        store.save_state(prospective, expected_event_seq=0)

    assert captured.value.command == command
    assert captured.value.recovery_behavior == recovery_behavior
    assert store.load_state()["last_event_seq"] == 0


def test_event_history_cannot_be_rewritten(tmp_path: Path) -> None:
    epoch = tmp_path / "epoch"
    epoch.mkdir()
    store = EpochStore(epoch)
    bootstrap = _initial_state()
    store.save_state(bootstrap, expected_event_seq=0)
    first = _append_legal_event(bootstrap)
    store.save_state(first, expected_event_seq=0)

    rewritten = _append_legal_event(first)
    events = rewritten["events"]
    operations = rewritten["operations"]
    assert isinstance(events, list)
    assert isinstance(operations, dict)
    assert isinstance(events[0], dict)
    assert isinstance(operations["operation-1"], dict)
    events[0]["command"] = "propose_plan"
    events[0]["authorized_role"] = "hermes_controller"
    operations["operation-1"]["command"] = "propose_plan"
    with pytest.raises(StateIntegrityError, match="rewrites append-only event"):
        store.save_state(rewritten, expected_event_seq=1)


def test_state_read_rejects_event_sequence_gap(tmp_path: Path) -> None:
    epoch = tmp_path / "epoch"
    epoch.mkdir()
    malformed = _append_legal_event(_append_legal_event(_initial_state()))
    events = malformed["events"]
    assert isinstance(events, list)
    assert isinstance(events[1], dict)
    events[1]["seq"] = 3
    atomic_write_json(epoch / ".burst.json", malformed, root=epoch)

    with pytest.raises(StateIntegrityError, match="event sequence"):
        EpochStore(epoch).load_state()


def test_state_read_rejects_duplicate_committed_operation_id(tmp_path: Path) -> None:
    epoch = tmp_path / "epoch"
    epoch.mkdir()
    malformed = _append_legal_event(_append_legal_event(_initial_state()))
    events = malformed["events"]
    operations = malformed["operations"]
    assert isinstance(events, list)
    assert isinstance(events[1], dict)
    assert isinstance(operations, dict)
    events[1]["operation_id"] = "operation-1"
    operations.pop("operation-2")
    atomic_write_json(epoch / ".burst.json", malformed, root=epoch)

    with pytest.raises(StateIntegrityError, match="operation IDs must be unique"):
        EpochStore(epoch).load_state()


def test_epoch_state_load_lazily_enforces_normative_schema(tmp_path: Path) -> None:
    epoch = tmp_path / "epoch"
    epoch.mkdir()
    malformed = _initial_state()
    malformed.pop("title")
    atomic_write_json(epoch / ".burst.json", malformed, root=epoch)

    with pytest.raises(StateIntegrityError, match="invalid BurstState"):
        EpochStore(epoch).load_state()


def test_epoch_state_save_lazily_enforces_normative_schema(tmp_path: Path) -> None:
    epoch = tmp_path / "epoch"
    epoch.mkdir()

    with pytest.raises(StateIntegrityError, match="invalid BurstState"):
        EpochStore(epoch).save_state(
            {"last_event_seq": 0, "events": [], "operations": {}},
            expected_event_seq=0,
        )
    assert not (epoch / ".burst.json").exists()


@pytest.mark.parametrize(
    "reference_kind",
    ["managed_view", "intake", "plan_revision", "capstone_contract", "event"],
)
def test_state_save_rejects_every_missing_authoritative_object_reference(
    tmp_path: Path,
    reference_kind: str,
) -> None:
    epoch = tmp_path / "epoch"
    epoch.mkdir()
    store = EpochStore(epoch)
    missing = "a" * 64
    state = _initial_state()

    if reference_kind == "managed_view":
        state["managed_view"] = {
            "object_id": missing,
            "learn_file_hash": "b" * 64,
        }
    elif reference_kind == "intake":
        state["intake"] = {
            "status": "proposed",
            "object_id": missing,
            "content_hash": missing,
        }
    elif reference_kind == "plan_revision":
        state["plan_revisions"] = [
            {
                "proposal_id": "plan-1",
                "object_id": missing,
                "content_hash": missing,
                "status": "proposed",
                "created_at": NOW,
            }
        ]
    elif reference_kind == "capstone_contract":
        state["capstone_contracts"] = [
            {
                "proposal_id": "contract-1",
                "object_id": missing,
                "content_hash": missing,
                "status": "proposed",
                "created_at": NOW,
            }
        ]
    else:
        store.save_state(state, expected_event_seq=0)
        state = _append_legal_event(state, object_ids=[missing])

    expected_seq = 0
    with pytest.raises(ObjectNotFoundError, match=missing):
        store.save_state(state, expected_event_seq=expected_seq)


def test_state_load_reverifies_referenced_object_hash(tmp_path: Path) -> None:
    epoch = tmp_path / "epoch"
    epoch.mkdir()
    store = EpochStore(epoch)
    object_id = store.put_object({"kind": "plan", "revision": 1})
    state = _initial_state()
    state["plan_revisions"] = [
        {
            "proposal_id": "plan-1",
            "object_id": object_id,
            "content_hash": object_id,
            "status": "proposed",
            "created_at": NOW,
        }
    ]

    store.save_state(state, expected_event_seq=0)
    assert store.load_state()["plan_revisions"] == state["plan_revisions"]

    path = store.object_path(object_id)
    path.chmod(0o600)
    path.write_bytes(b'{"kind":"plan","revision":2}')
    with pytest.raises(ObjectIntegrityError, match="object hash mismatch"):
        store.load_state()


def test_post_replace_directory_fsync_fault_is_commit_uncertain_and_reconcilable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    epoch = tmp_path / "epoch"
    epoch.mkdir()
    store = EpochStore(epoch)
    bootstrap = _initial_state()
    store.save_state(bootstrap, expected_event_seq=0)
    prospective = _append_legal_event(bootstrap)
    real_fsync_directory = store_module._fsync_directory

    def fail_directory_fsync(path: Path) -> None:
        raise AtomicWriteError(f"injected directory fsync fault at {path}")

    monkeypatch.setattr(store_module, "_fsync_directory", fail_directory_fsync)
    with pytest.raises(CommitUncertainError, match="reconcile by reading") as captured:
        store.save_state(prospective, expected_event_seq=0)

    assert captured.value.expected_hash == canonical_json_hash(prospective)
    assert captured.value.path == store.state_path
    monkeypatch.setattr(store_module, "_fsync_directory", real_fsync_directory)
    assert store.load_state()["last_event_seq"] == 1


def test_post_replace_read_fault_is_commit_uncertain_and_reconcilable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    epoch = tmp_path / "epoch"
    epoch.mkdir()
    store = EpochStore(epoch)
    bootstrap = _initial_state()
    store.save_state(bootstrap, expected_event_seq=0)
    prospective = _append_legal_event(bootstrap)
    real_read = store_module._read_bytes_no_follow
    state_read_count = 0

    def fail_post_replace_read(path: Path, *, root: os.PathLike[str] | str) -> bytes:
        nonlocal state_read_count
        if Path(path) == store.state_path:
            state_read_count += 1
            if state_read_count == 2:
                raise StoreReadError("injected post-replacement read fault")
        return real_read(path, root=root)

    monkeypatch.setattr(store_module, "_read_bytes_no_follow", fail_post_replace_read)
    with pytest.raises(CommitUncertainError, match="reconcile by reading") as captured:
        store.save_state(prospective, expected_event_seq=0)

    assert captured.value.expected_hash == canonical_json_hash(prospective)
    monkeypatch.setattr(store_module, "_read_bytes_no_follow", real_read)
    assert store.load_state()["last_event_seq"] == 1


def test_expected_sequence_helper_treats_missing_initial_state_as_zero() -> None:
    assert_expected_event_seq(None, 0)
    with pytest.raises(StaleEventSequenceError):
        assert_expected_event_seq(_state(_event(1)), 0)


def test_operation_lookup_finds_indexed_intent_and_allows_exact_replay() -> None:
    payload_hash = canonical_json_hash({"answer": 42})
    record = {
        "operation_id": "op-1",
        "command": "record_intake",
        "payload_hash": payload_hash,
        "event_id": "event-1",
    }
    state = {
        "last_event_seq": 1,
        "events": [
            _event(1, operation_id="op-1", payload_hash=payload_hash)
        ],
        "operations": {"op-1": record},
    }

    assert find_operation_intent(state, "op-1") == record
    assert (
        lookup_operation_intent(
            state,
            "op-1",
            command="record_intake",
            payload_hash=payload_hash,
        )
        == record
    )
    assert lookup_operation_intent(state, "unused") is None


@pytest.mark.parametrize(
    ("command", "payload_hash"),
    [("propose_plan", None), (None, "f" * 64)],
)
def test_operation_lookup_rejects_reused_id_with_changed_intent(
    command: str | None, payload_hash: str | None
) -> None:
    existing_hash = canonical_json_hash({"answer": 42})
    state = {
        "last_event_seq": 0,
        "events": [],
        "operations": {
            "op-1": {
                "operation_id": "op-1",
                "command": "record_intake",
                "payload_hash": existing_hash,
            }
        },
    }
    with pytest.raises(OperationIntentConflictError) as captured:
        lookup_operation_intent(
            state,
            "op-1",
            command=command,
            payload_hash=payload_hash,
        )
    assert captured.value.operation_id == "op-1"


def test_operation_index_and_event_must_agree() -> None:
    event = _event(1, operation_id="op-1")
    state = {
        "last_event_seq": 1,
        "events": [event],
        "operations": {
            "op-1": {
                "operation_id": "op-1",
                "command": "propose_plan",
                "payload_hash": event["payload_hash"],
            }
        },
    }
    with pytest.raises(StateIntegrityError, match="operation index and event disagree"):
        find_operation_intent(state, "op-1")


def test_epoch_advisory_lock_is_exclusive_and_released(tmp_path: Path) -> None:
    epoch = tmp_path / "epoch"
    epoch.mkdir()
    store = EpochStore(epoch)

    with store.lock(timeout=0):
        with pytest.raises(LockTimeoutError):
            with EpochStore(epoch).lock(timeout=0):
                pytest.fail("second lock unexpectedly acquired")

    with EpochStore(epoch).lock(timeout=0):
        assert store.lock_path.is_file()
