"""Recoverable updates spanning ``LEARN.md`` and ``.burst.json``.

The store's atomic writer protects one file.  This module adds a small
write-ahead transaction protocol for the learner view/state pair.  Exact old
snapshots and exact prospective payloads are durable before a pending record
becomes authoritative.  Recovery therefore chooses only between two declared,
hash-proven pairs; it never infers content from a partially written file.

The coordinator deliberately accepts already-rendered ``LEARN.md`` bytes.  It
does not parse ownership markers or attempt to merge concurrent learner edits.
"""

from __future__ import annotations

import errno
import json
import os
import re
import stat
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Final, TypeAlias

from .store import (
    AtomicWriteError,
    CommitUncertainError,
    EpochStore,
    JsonValue,
    PathConfinementError,
    StateNotFoundError,
    StoreError,
    StoreReadError,
    UnsafeSymlinkError,
    atomic_write_bytes,
    canonical_json_bytes,
    resolve_confined_path,
    sha256_bytes,
)


Pathish: TypeAlias = str | os.PathLike[str]
FaultInjector: TypeAlias = Callable[["FaultPoint"], None]

_DIGEST_RE: Final = re.compile(r"^[0-9a-f]{64}$")
_TRANSACTION_ID_RE: Final = re.compile(
    r"^[A-Za-z0-9](?:[A-Za-z0-9_-]{0,126}[A-Za-z0-9])?$"
)
_READ_CHUNK_SIZE: Final = 1024 * 1024
_RECORD_VERSION: Final = 1


class TransactionError(StoreError):
    """Base class for deterministic two-file transaction failures."""


class TransactionPreconditionError(TransactionError):
    """The committed pair is absent or does not match caller expectations."""


class ConcurrentLearnerEditError(TransactionPreconditionError):
    """``LEARN.md`` changed after the caller read or transaction prepared it."""

    def __init__(self, expected_hash: str, observed_hash: str) -> None:
        self.expected_hash = expected_hash
        self.observed_hash = observed_hash
        super().__init__(
            "concurrent LEARN.md edit: "
            f"expected {expected_hash}, observed {observed_hash}"
        )


class ConcurrentStateEditError(TransactionPreconditionError):
    """Authoritative state changed despite the held cooperative epoch lock."""


class StateLearnHashMismatchError(TransactionPreconditionError):
    """Typed state does not bind to the complete corresponding learner view."""


class TransactionAlreadyExistsError(TransactionError):
    """A transaction ID would overwrite existing recovery evidence."""


class TransactionRecordError(TransactionError):
    """A durable transaction record is malformed or internally inconsistent."""


class TransactionFileMissingError(TransactionError):
    """A declared snapshot, payload, or authoritative file is missing."""


class TransactionPayloadError(TransactionError):
    """A prepared payload or snapshot does not match its declared hash."""


class PendingTransactionError(TransactionError):
    """More than one incomplete transaction exists for a single epoch."""


class RecoveryConflictError(TransactionError):
    """Filesystem bytes match neither safely recoverable declared pair."""


class FaultPoint(str, Enum):
    """Deterministic crash-injection checkpoints.

    A test injector raises at one of these points.  Recovery-specific points
    make repeated crashes during rollback/roll-forward testable as well.
    """

    AFTER_PREPARE = "after_prepare"
    BEFORE_LEARN_REPLACE = "before_learn_replace"
    AFTER_LEARN_REPLACE = "after_learn_replace"
    BEFORE_STATE_REPLACE = "before_state_replace"
    AFTER_STATE_REPLACE = "after_state_replace"
    LEARN_REPLACE_BOUNDARY = "learn_replace_boundary"
    BEFORE_RESTORE_LEARN = "before_restore_learn"
    AFTER_RESTORE_LEARN = "after_restore_learn"
    BEFORE_RESTORE_STATE = "before_restore_state"
    AFTER_RESTORE_STATE = "after_restore_state"


@dataclass(frozen=True, slots=True)
class TransactionResult:
    """A committed state/view pair."""

    transaction_id: str
    state_hash: str
    learn_hash: str
    record_path: Path


@dataclass(frozen=True, slots=True)
class RecoveryResult:
    """The deterministic disposition of one pending record."""

    transaction_id: str
    disposition: str
    state_hash: str
    learn_hash: str
    record_path: Path


@dataclass(frozen=True, slots=True)
class PairVerification:
    """Hashes and sequence for a coherent, fully validated current pair."""

    state_hash: str
    learn_hash: str
    event_seq: int


class TransactionCoordinator:
    """Commit and recover one epoch's ``LEARN.md``/state pair."""

    def __init__(
        self,
        store: EpochStore,
        *,
        learn_path: Pathish = "LEARN.md",
        lock_timeout: float | None = None,
        fault_injector: FaultInjector | None = None,
    ) -> None:
        self.store = store
        self.learn_path = resolve_confined_path(store.root, learn_path)
        try:
            self.learn_relative = self.learn_path.relative_to(store.root).as_posix()
        except ValueError as exc:  # Defensive; resolve_confined_path already checks.
            raise PathConfinementError(
                f"learner file escapes epoch root: {learn_path}"
            ) from exc
        self.lock_timeout = lock_timeout
        self.fault_injector = fault_injector

    def commit(
        self,
        prospective_state: Any,
        rendered_learn: bytes,
        *,
        expected_event_seq: int,
        expected_learn_hash: str,
        transaction_id: str | None = None,
    ) -> TransactionResult:
        """Durably commit an already-rendered learner view and one state event.

        The expected sequence and complete learner-file hash are checked while
        the advisory lock is held.  Any earlier pending record is reconciled
        before this transaction's preconditions are evaluated.
        """

        if not isinstance(rendered_learn, bytes):
            raise TypeError("rendered_learn must be bytes")
        expected_learn_hash = _digest(expected_learn_hash, "expected_learn_hash")
        transaction_id = _transaction_id(transaction_id or uuid.uuid4().hex)

        with self.store.lock(timeout=self.lock_timeout):
            self.store.ensure_layout()
            self._reconcile_pending_locked()

            if not self.store.state_exists():
                raise TransactionPreconditionError(
                    "two-file transactions require an existing committed .burst.json"
                )
            try:
                old_state = self.store.load_state()
            except StateNotFoundError as exc:  # Covers a direct race outside the lock.
                raise TransactionPreconditionError(str(exc)) from exc
            old_state_bytes = _read_regular_bytes(
                self.store.root, self.store.state_path
            )
            if old_state_bytes != canonical_json_bytes(old_state):
                raise TransactionPreconditionError(
                    "committed .burst.json is not canonically encoded"
                )
            old_state_hash = sha256_bytes(old_state_bytes)

            old_learn = _read_regular_bytes(self.store.root, self.learn_path)
            old_learn_hash = sha256_bytes(old_learn)
            if old_learn_hash != expected_learn_hash:
                raise ConcurrentLearnerEditError(
                    expected_learn_hash, old_learn_hash
                )
            _require_state_learn_hash(
                old_state,
                old_learn_hash,
                label="committed state",
                allow_null=False,
            )

            validated_state = self.store.validate_prospective_state(
                prospective_state,
                expected_event_seq=expected_event_seq,
                verify_objects=True,
            )
            new_state_bytes = canonical_json_bytes(validated_state)
            new_state_hash = sha256_bytes(new_state_bytes)
            new_learn_hash = sha256_bytes(rendered_learn)
            _require_state_learn_hash(
                validated_state,
                new_learn_hash,
                label="prospective state",
                allow_null=False,
            )

            paths = self._paths(transaction_id)
            self._discard_recordless_preparations(paths)
            self._require_paths_unused(paths)

            # The pending record is written last.  A crash before it leaves
            # only inert, uniquely named files and an untouched committed pair.
            atomic_write_bytes(
                paths.old_state,
                old_state_bytes,
                root=self.store.root,
                mode=0o600,
            )
            atomic_write_bytes(
                paths.old_learn,
                old_learn,
                root=self.store.root,
                mode=0o600,
            )
            atomic_write_bytes(
                paths.new_state,
                new_state_bytes,
                root=self.store.root,
                mode=0o600,
            )
            atomic_write_bytes(
                paths.new_learn,
                rendered_learn,
                root=self.store.root,
                mode=0o600,
            )
            record = self._new_record(
                transaction_id=transaction_id,
                expected_event_seq=expected_event_seq,
                paths=paths,
                old_state_hash=old_state_hash,
                old_learn_hash=old_learn_hash,
                new_state_hash=new_state_hash,
                new_learn_hash=new_learn_hash,
            )
            self._write_record(paths.record, record)
            self._checkpoint(FaultPoint.AFTER_PREPARE)

            record["phase"] = "replacing_learn"
            self._write_record(paths.record, record)

            def final_boundary() -> None:
                observed_state = _read_regular_bytes(
                    self.store.root, self.store.state_path
                )
                observed_state_hash = sha256_bytes(observed_state)
                if observed_state_hash != old_state_hash:
                    raise ConcurrentStateEditError(
                        ".burst.json changed after transaction preparation: "
                        f"expected {old_state_hash}, observed {observed_state_hash}"
                    )
                # Both hooks run only after replacement bytes are staged.  The
                # helper's complete LEARN hash comparison follows them and is
                # immediately followed by os.replace.
                self._checkpoint(FaultPoint.BEFORE_LEARN_REPLACE)
                self._checkpoint(FaultPoint.LEARN_REPLACE_BOUNDARY)

            try:
                _replace_prepared_learn(
                    root=self.store.root,
                    prepared_path=paths.new_learn,
                    prepared_hash=new_learn_hash,
                    target_path=self.learn_path,
                    expected_current_hash=old_learn_hash,
                    final_boundary=final_boundary,
                )
            except ConcurrentLearnerEditError:
                self._abort_record(
                    paths.record,
                    record,
                    detail="concurrent_learner_edit",
                )
                raise
            except ConcurrentStateEditError:
                self._abort_record(
                    paths.record,
                    record,
                    detail="concurrent_state_edit",
                )
                raise
            self._checkpoint(FaultPoint.AFTER_LEARN_REPLACE)

            record["phase"] = "learn_replaced"
            self._write_record(paths.record, record)
            record["phase"] = "replacing_state"
            self._write_record(paths.record, record)
            self._checkpoint(FaultPoint.BEFORE_STATE_REPLACE)
            atomic_write_bytes(
                self.store.state_path,
                new_state_bytes,
                root=self.store.root,
                mode=0o600,
            )
            self._checkpoint(FaultPoint.AFTER_STATE_REPLACE)

            self._verify_authoritative_pair(new_state_hash, new_learn_hash)
            record["status"] = "committed"
            record["phase"] = "committed"
            record["detail"] = None
            self._write_record(paths.record, record)
            return TransactionResult(
                transaction_id=transaction_id,
                state_hash=new_state_hash,
                learn_hash=new_learn_hash,
                record_path=paths.record,
            )

    def reconcile(self) -> tuple[RecoveryResult, ...]:
        """Recover the epoch's one permitted incomplete transaction, if any."""

        with self.store.lock(timeout=self.lock_timeout):
            self.store.ensure_layout()
            return self._reconcile_pending_locked()

    def verify_current_pair(self) -> PairVerification:
        """Read-only verification for status/resume after reconciliation.

        A pending WAL is reported rather than changed; callers that are allowed
        to recover must invoke :meth:`reconcile` first.  The complete learner
        hash must equal ``managed_view.learn_file_hash`` in typed state.
        """

        with self.store.lock(timeout=self.lock_timeout):
            self.store.ensure_layout()
            pending = self._pending_records()
            if pending:
                raise PendingTransactionError(
                    "current pair cannot be verified while reconciliation is pending"
                )
            state = self.store.load_state()
            state_bytes = _read_regular_bytes(
                self.store.root, self.store.state_path
            )
            if state_bytes != canonical_json_bytes(state):
                raise TransactionPreconditionError(
                    "committed .burst.json is not canonically encoded"
                )
            learn = _read_regular_bytes(self.store.root, self.learn_path)
            learn_hash = sha256_bytes(learn)
            _require_state_learn_hash(
                state,
                learn_hash,
                label="current state",
                allow_null=False,
            )
            sequence = state.get("last_event_seq")
            if isinstance(sequence, bool) or not isinstance(sequence, int):
                raise TransactionPreconditionError(
                    "current state has no valid last_event_seq"
                )
            return PairVerification(
                state_hash=sha256_bytes(state_bytes),
                learn_hash=learn_hash,
                event_seq=sequence,
            )

    def record_path(self, transaction_id: str) -> Path:
        """Return the confined record path for diagnostics/tests."""

        return self._paths(_transaction_id(transaction_id)).record

    def _reconcile_pending_locked(self) -> tuple[RecoveryResult, ...]:
        pending = self._pending_records()
        if not pending:
            return ()
        if len(pending) != 1:
            ids = ", ".join(item[0]["transaction_id"] for item in pending)
            raise PendingTransactionError(
                f"epoch has multiple incomplete transactions: {ids}"
            )
        record, paths = pending[0]
        return (self._reconcile_one_locked(record, paths),)

    def _reconcile_one_locked(
        self, record: dict[str, JsonValue], paths: "_TransactionPaths"
    ) -> RecoveryResult:
        transaction_id = _record_string(record, "transaction_id")
        old = _record_hash_pair(record, "old")
        new = _record_hash_pair(record, "new")

        old_state = _read_hash_verified(
            self.store.root, paths.old_state, old.state_hash
        )
        old_learn = _read_hash_verified(
            self.store.root, paths.old_learn, old.learn_hash
        )
        self._validate_state_pair(
            old_state,
            learn_hash=old.learn_hash,
            label="old transaction pair",
        )

        new_state: bytes | None = None
        new_learn: bytes | None = None
        new_payload_detail: str | None = None
        try:
            new_state = _read_hash_verified(
                self.store.root, paths.new_state, new.state_hash
            )
            new_learn = _read_hash_verified(
                self.store.root, paths.new_learn, new.learn_hash
            )
            self._validate_state_pair(
                new_state,
                learn_hash=new.learn_hash,
                label="new transaction pair",
            )
        except (TransactionFileMissingError, TransactionPayloadError, StoreReadError) as exc:
            new_state = None
            new_learn = None
            new_payload_detail = type(exc).__name__

        current_state = _read_regular_bytes(
            self.store.root, self.store.state_path
        )
        current_learn = _read_regular_bytes(self.store.root, self.learn_path)
        current_state_hash = sha256_bytes(current_state)
        current_learn_hash = sha256_bytes(current_learn)

        state_known = current_state_hash in {old.state_hash, new.state_hash}
        learn_known = current_learn_hash in {old.learn_hash, new.learn_hash}
        if not state_known:
            raise RecoveryConflictError(
                "authoritative .burst.json matches neither declared transaction hash"
            )
        if not learn_known:
            # State is still old, so no workflow mutation committed.  Preserve
            # the concurrent learner bytes and reject this transaction.
            if current_state_hash == old.state_hash:
                self._abort_record(
                    paths.record,
                    record,
                    detail="concurrent_learner_edit_during_recovery",
                )
                return RecoveryResult(
                    transaction_id=transaction_id,
                    disposition="aborted_concurrent_learner_edit",
                    state_hash=current_state_hash,
                    learn_hash=current_learn_hash,
                    record_path=paths.record,
                )
            raise RecoveryConflictError(
                "LEARN.md changed after state replacement; marker-aware merge is unavailable"
            )

        force_restore = _record_string(record, "phase") == "restoring"
        if new_state is None or new_learn is None or force_restore:
            record["phase"] = "restoring"
            record["detail"] = new_payload_detail or "resume_restore"
            self._write_record(paths.record, record)
            if current_learn_hash != old.learn_hash:
                def restore_boundary() -> None:
                    self._checkpoint(FaultPoint.BEFORE_RESTORE_LEARN)
                    self._checkpoint(FaultPoint.LEARN_REPLACE_BOUNDARY)

                _replace_prepared_learn(
                    root=self.store.root,
                    prepared_path=paths.old_learn,
                    prepared_hash=old.learn_hash,
                    target_path=self.learn_path,
                    expected_current_hash=current_learn_hash,
                    final_boundary=restore_boundary,
                )
                self._checkpoint(FaultPoint.AFTER_RESTORE_LEARN)
            if current_state_hash != old.state_hash:
                self._checkpoint(FaultPoint.BEFORE_RESTORE_STATE)
                atomic_write_bytes(
                    self.store.state_path,
                    old_state,
                    root=self.store.root,
                    mode=0o600,
                )
                self._checkpoint(FaultPoint.AFTER_RESTORE_STATE)
            self._verify_authoritative_pair(old.state_hash, old.learn_hash)
            record["status"] = "restored"
            record["phase"] = "restored"
            self._write_record(paths.record, record)
            return RecoveryResult(
                transaction_id=transaction_id,
                disposition="restored",
                state_hash=old.state_hash,
                learn_hash=old.learn_hash,
                record_path=paths.record,
            )

        record["phase"] = "recovering_commit"
        record["detail"] = "reconcile_pending"
        self._write_record(paths.record, record)
        if current_learn_hash != new.learn_hash:
            _replace_prepared_learn(
                root=self.store.root,
                prepared_path=paths.new_learn,
                prepared_hash=new.learn_hash,
                target_path=self.learn_path,
                expected_current_hash=current_learn_hash,
                final_boundary=lambda: self._checkpoint(
                    FaultPoint.LEARN_REPLACE_BOUNDARY
                ),
            )
        record["phase"] = "recovering_state"
        self._write_record(paths.record, record)
        if current_state_hash != new.state_hash:
            atomic_write_bytes(
                self.store.state_path,
                new_state,
                root=self.store.root,
                mode=0o600,
            )
        self._verify_authoritative_pair(new.state_hash, new.learn_hash)
        record["status"] = "committed"
        record["phase"] = "committed"
        record["detail"] = "reconciled"
        self._write_record(paths.record, record)
        return RecoveryResult(
            transaction_id=transaction_id,
            disposition="committed",
            state_hash=new.state_hash,
            learn_hash=new.learn_hash,
            record_path=paths.record,
        )

    def _validate_state_payload(
        self, data: bytes, *, label: str
    ) -> dict[str, JsonValue]:
        try:
            decoded = json.loads(data)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise TransactionPayloadError(f"invalid {label}: {exc}") from exc
        if not isinstance(decoded, Mapping):
            raise TransactionPayloadError(f"{label} must contain a JSON object")
        try:
            validated = self.store.validate_state(decoded, verify_objects=True)
        except StoreError as exc:
            raise TransactionPayloadError(f"invalid {label}: {exc}") from exc
        if canonical_json_bytes(validated) != data:
            raise TransactionPayloadError(f"{label} is not canonical model JSON")
        return validated

    def _validate_state_pair(
        self,
        state_data: bytes,
        *,
        learn_hash: str,
        label: str,
    ) -> dict[str, JsonValue]:
        validated = self._validate_state_payload(state_data, label=f"{label} state")
        try:
            _require_state_learn_hash(
                validated,
                learn_hash,
                label=f"{label} state",
                allow_null=False,
            )
        except StateLearnHashMismatchError as exc:
            raise TransactionPayloadError(str(exc)) from exc
        return validated

    def _verify_authoritative_pair(
        self, expected_state_hash: str, expected_learn_hash: str
    ) -> None:
        state = _read_hash_verified(
            self.store.root, self.store.state_path, expected_state_hash
        )
        learn = _read_hash_verified(
            self.store.root, self.learn_path, expected_learn_hash
        )
        self._validate_state_pair(
            state,
            learn_hash=expected_learn_hash,
            label="authoritative pair",
        )
        # Keep ``learn`` read and hash-verified without interpreting arbitrary
        # learner-owned bytes.
        if sha256_bytes(learn) != expected_learn_hash:  # pragma: no cover
            raise TransactionPayloadError("authoritative learner hash changed")

    def _pending_records(
        self,
    ) -> list[tuple[dict[str, JsonValue], "_TransactionPaths"]]:
        records: list[tuple[dict[str, JsonValue], _TransactionPaths]] = []
        directory = resolve_confined_path(
            self.store.root, self.store.transactions_path, must_exist=True
        )
        try:
            entries = sorted(os.scandir(directory), key=lambda entry: entry.name)
        except OSError as exc:
            raise TransactionRecordError(
                f"cannot scan transaction directory {directory}: {exc}"
            ) from exc
        for entry in entries:
            if not entry.name.endswith(".json"):
                continue
            record_path = resolve_confined_path(
                self.store.root, directory / entry.name, must_exist=True
            )
            raw = _read_regular_bytes(self.store.root, record_path)
            record = self._decode_record(raw, record_path)
            paths = self._paths(_record_string(record, "transaction_id"))
            if paths.record != record_path:
                raise TransactionRecordError(
                    f"record filename does not match transaction ID: {record_path}"
                )
            self._validate_record_paths(record, paths)
            if record["status"] == "pending":
                records.append((record, paths))
        return records

    def _decode_record(
        self, raw: bytes, path: Path
    ) -> dict[str, JsonValue]:
        try:
            decoded = json.loads(raw, object_pairs_hook=_reject_duplicate_keys)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise TransactionRecordError(
                f"invalid transaction record {path}: {exc}"
            ) from exc
        if not isinstance(decoded, dict):
            raise TransactionRecordError(f"transaction record is not an object: {path}")
        if raw != canonical_json_bytes(decoded):
            raise TransactionRecordError(
                f"transaction record is not canonical JSON: {path}"
            )
        self._validate_record(decoded)
        return decoded

    def _validate_record(self, record: Mapping[str, Any]) -> None:
        required = {
            "version",
            "transaction_id",
            "status",
            "phase",
            "detail",
            "expected_event_seq",
            "state_path",
            "learn_path",
            "old",
            "new",
            "files",
        }
        if set(record) != required:
            raise TransactionRecordError(
                "transaction record fields differ from the version-1 contract"
            )
        if record["version"] != _RECORD_VERSION:
            raise TransactionRecordError("unsupported transaction record version")
        _transaction_id(_record_string(record, "transaction_id"))
        if record["status"] not in {"pending", "committed", "restored", "aborted"}:
            raise TransactionRecordError("invalid transaction status")
        if record["phase"] not in {
            "prepared",
            "replacing_learn",
            "learn_replaced",
            "replacing_state",
            "recovering_commit",
            "recovering_state",
            "restoring",
            "committed",
            "restored",
            "aborted",
        }:
            raise TransactionRecordError("invalid transaction phase")
        detail = record["detail"]
        if detail is not None and not isinstance(detail, str):
            raise TransactionRecordError("transaction detail must be text or null")
        sequence = record["expected_event_seq"]
        if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 0:
            raise TransactionRecordError("expected_event_seq must be non-negative")
        _record_hash_pair(record, "old")
        _record_hash_pair(record, "new")
        files = record["files"]
        if not isinstance(files, Mapping) or set(files) != {
            "old_state",
            "old_learn",
            "new_state",
            "new_learn",
        }:
            raise TransactionRecordError("invalid transaction file manifest")
        if not all(isinstance(value, str) for value in files.values()):
            raise TransactionRecordError("transaction file paths must be strings")

    def _validate_record_paths(
        self, record: Mapping[str, Any], paths: "_TransactionPaths"
    ) -> None:
        if record["state_path"] != self.store.STATE_FILENAME:
            raise TransactionRecordError("transaction state path is not .burst.json")
        if record["learn_path"] != self.learn_relative:
            raise TransactionRecordError(
                "transaction learner path differs from coordinator path"
            )
        files = record["files"]
        assert isinstance(files, Mapping)  # Validated immediately before this call.
        expected = {
            "old_state": _relative(self.store.root, paths.old_state),
            "old_learn": _relative(self.store.root, paths.old_learn),
            "new_state": _relative(self.store.root, paths.new_state),
            "new_learn": _relative(self.store.root, paths.new_learn),
        }
        if dict(files) != expected:
            raise TransactionRecordError(
                "transaction file manifest does not match its transaction ID"
            )

    def _new_record(
        self,
        *,
        transaction_id: str,
        expected_event_seq: int,
        paths: "_TransactionPaths",
        old_state_hash: str,
        old_learn_hash: str,
        new_state_hash: str,
        new_learn_hash: str,
    ) -> dict[str, JsonValue]:
        return {
            "version": _RECORD_VERSION,
            "transaction_id": transaction_id,
            "status": "pending",
            "phase": "prepared",
            "detail": None,
            "expected_event_seq": expected_event_seq,
            "state_path": self.store.STATE_FILENAME,
            "learn_path": self.learn_relative,
            "old": {
                "state_hash": old_state_hash,
                "learn_hash": old_learn_hash,
            },
            "new": {
                "state_hash": new_state_hash,
                "learn_hash": new_learn_hash,
            },
            "files": {
                "old_state": _relative(self.store.root, paths.old_state),
                "old_learn": _relative(self.store.root, paths.old_learn),
                "new_state": _relative(self.store.root, paths.new_state),
                "new_learn": _relative(self.store.root, paths.new_learn),
            },
        }

    def _write_record(
        self, path: Path, record: Mapping[str, Any]
    ) -> None:
        self._validate_record(record)
        self._validate_record_paths(
            record, self._paths(_record_string(record, "transaction_id"))
        )
        atomic_write_bytes(
            path,
            canonical_json_bytes(record),
            root=self.store.root,
            mode=0o600,
        )

    def _abort_record(
        self,
        path: Path,
        record: dict[str, JsonValue],
        *,
        detail: str,
    ) -> None:
        record["status"] = "aborted"
        record["phase"] = "aborted"
        record["detail"] = detail
        self._write_record(path, record)

    def _paths(self, transaction_id: str) -> "_TransactionPaths":
        transaction_id = _transaction_id(transaction_id)
        return _TransactionPaths(
            record=resolve_confined_path(
                self.store.root,
                self.store.transactions_path / f"{transaction_id}.json",
            ),
            old_state=resolve_confined_path(
                self.store.root,
                self.store.snapshots_path / f"{transaction_id}.state.old",
            ),
            old_learn=resolve_confined_path(
                self.store.root,
                self.store.snapshots_path / f"{transaction_id}.learn.old",
            ),
            new_state=resolve_confined_path(
                self.store.root,
                self.store.transactions_path / f"{transaction_id}.state.new",
            ),
            new_learn=resolve_confined_path(
                self.store.root,
                self.store.transactions_path / f"{transaction_id}.learn.new",
            ),
        )

    def _require_paths_unused(self, paths: "_TransactionPaths") -> None:
        for path in paths.all:
            confined = resolve_confined_path(self.store.root, path)
            try:
                os.lstat(confined)
            except FileNotFoundError:
                continue
            except OSError as exc:
                raise TransactionError(f"cannot inspect transaction path {path}: {exc}") from exc
            raise TransactionAlreadyExistsError(
                f"transaction recovery path already exists: {path}"
            )

    def _discard_recordless_preparations(self, paths: "_TransactionPaths") -> None:
        """Remove inert preparation files left before the WAL record existed.

        The record is the commit protocol's authority boundary.  Without it,
        these exact transaction-ID files can neither be recovered nor affect
        the authoritative pair; retaining them would only make an otherwise
        safe same-operation retry impossible.
        """

        try:
            record_info = os.lstat(paths.record)
        except FileNotFoundError:
            record_info = None
        except OSError as exc:
            raise TransactionError(
                f"cannot inspect transaction record {paths.record}: {exc}"
            ) from exc
        if record_info is not None:
            return

        changed_parents: set[Path] = set()
        for path in (paths.old_state, paths.old_learn, paths.new_state, paths.new_learn):
            confined = resolve_confined_path(self.store.root, path)
            try:
                info = os.lstat(confined)
            except FileNotFoundError:
                continue
            except OSError as exc:
                raise TransactionError(
                    f"cannot inspect recordless preparation {confined}: {exc}"
                ) from exc
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
                raise TransactionAlreadyExistsError(
                    f"unsafe recordless transaction path exists: {confined}"
                )
            try:
                os.unlink(confined)
            except OSError as exc:
                raise TransactionError(
                    f"cannot remove inert transaction preparation {confined}: {exc}"
                ) from exc
            changed_parents.add(confined.parent)
        for parent in changed_parents:
            _fsync_directory(parent)

    def _checkpoint(self, point: FaultPoint) -> None:
        if self.fault_injector is not None:
            self.fault_injector(point)


@dataclass(frozen=True, slots=True)
class _TransactionPaths:
    record: Path
    old_state: Path
    old_learn: Path
    new_state: Path
    new_learn: Path

    @property
    def all(self) -> tuple[Path, ...]:
        return (
            self.record,
            self.old_state,
            self.old_learn,
            self.new_state,
            self.new_learn,
        )


@dataclass(frozen=True, slots=True)
class _HashPair:
    state_hash: str
    learn_hash: str


def _transaction_id(value: str) -> str:
    if not isinstance(value, str) or _TRANSACTION_ID_RE.fullmatch(value) is None:
        raise ValueError(
            "transaction_id must be 1-128 ASCII letters, digits, underscores, "
            "or hyphens, and must start/end alphanumerically"
        )
    return value


def _digest(value: Any, label: str) -> str:
    if not isinstance(value, str) or _DIGEST_RE.fullmatch(value) is None:
        raise TransactionRecordError(f"{label} must be a lowercase SHA-256 digest")
    return value


def _record_string(record: Mapping[str, Any], key: str) -> str:
    value = record.get(key)
    if not isinstance(value, str):
        raise TransactionRecordError(f"transaction {key} must be a string")
    return value


def _record_hash_pair(record: Mapping[str, Any], key: str) -> _HashPair:
    value = record.get(key)
    if not isinstance(value, Mapping) or set(value) != {"state_hash", "learn_hash"}:
        raise TransactionRecordError(f"transaction {key} hash pair is invalid")
    return _HashPair(
        state_hash=_digest(value.get("state_hash"), f"{key}.state_hash"),
        learn_hash=_digest(value.get("learn_hash"), f"{key}.learn_hash"),
    )


def _require_state_learn_hash(
    state: Mapping[str, Any],
    expected_hash: str,
    *,
    label: str,
    allow_null: bool,
) -> None:
    managed = state.get("managed_view")
    if not isinstance(managed, Mapping):
        raise StateLearnHashMismatchError(f"{label} has no managed_view object")
    declared = managed.get("learn_file_hash")
    if declared is None and allow_null:
        return
    if declared != expected_hash:
        raise StateLearnHashMismatchError(
            f"{label} declares learner hash {declared!r}, expected {expected_hash}"
        )


def _replace_prepared_learn(
    *,
    root: Path,
    prepared_path: Path,
    prepared_hash: str,
    target_path: Path,
    expected_current_hash: str,
    final_boundary: Callable[[], object],
) -> None:
    """Replace LEARN from durable WAL bytes with a final hash compare.

    The destination temporary is completely written and fsynced before
    ``final_boundary`` runs.  After the callback, the complete current target
    hash is read and checked; ``os.replace`` is the very next operation.  A
    callback may therefore deterministically model an edit at the narrowest
    observable replacement boundary without that edit being overwritten.
    """

    payload = _read_hash_verified(root, prepared_path, prepared_hash)
    target = resolve_confined_path(root, target_path)
    parent = resolve_confined_path(root, target.parent, must_exist=True)
    parent_stat = os.lstat(parent)
    if not stat.S_ISDIR(parent_stat.st_mode):
        raise PathConfinementError(f"learner-file parent is not a directory: {parent}")
    # Validate the existing destination before doing staging work.  The final
    # no-follow read below repeats this validation at the compare boundary.
    _read_regular_bytes(root, target)

    temporary = resolve_confined_path(
        root, parent / f".{target.name}.{uuid.uuid4().hex}.transaction.tmp"
    )
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    replaced = False
    try:
        fd = os.open(temporary, flags, 0o600)
        try:
            view = memoryview(payload)
            written = 0
            while written < len(view):
                count = os.write(fd, view[written:])
                if count <= 0:
                    raise OSError(errno.EIO, "short write")
                written += count
            os.fsync(fd)
        finally:
            os.close(fd)

        final_boundary()
        observed_hash = sha256_bytes(_read_regular_bytes(root, target))
        if observed_hash != expected_current_hash:
            raise ConcurrentLearnerEditError(
                expected_current_hash, observed_hash
            )
        os.replace(temporary, target)
        replaced = True
        try:
            _fsync_directory(parent)
            if _read_hash_verified(root, target, prepared_hash) != payload:
                raise TransactionPayloadError(
                    "learner read-after-replace bytes differ from prepared payload"
                )
        except Exception as exc:
            if isinstance(exc, CommitUncertainError):
                raise
            raise CommitUncertainError(
                target,
                prepared_hash,
                phase="post-replacement durability or read verification",
            ) from exc
    except Exception as exc:
        if replaced:
            if isinstance(exc, CommitUncertainError):
                raise
            raise CommitUncertainError(
                target,
                prepared_hash,
                phase="post-replacement transaction verification",
            ) from exc
        if isinstance(exc, StoreError):
            raise
        if isinstance(exc, OSError):
            raise AtomicWriteError(
                f"cannot replace learner file {target}: {exc}"
            ) from exc
        raise
    finally:
        if not replaced:
            try:
                temp_stat = os.lstat(temporary)
                if stat.S_ISREG(temp_stat.st_mode) and not stat.S_ISLNK(
                    temp_stat.st_mode
                ):
                    os.unlink(temporary)
            except FileNotFoundError:
                pass
            except OSError:
                pass


def _fsync_directory(path: Path) -> None:
    flags = os.O_RDONLY
    if hasattr(os, "O_DIRECTORY"):
        flags |= os.O_DIRECTORY
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    try:
        fd = os.open(path, flags)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError as exc:
        raise AtomicWriteError(f"cannot fsync directory {path}: {exc}") from exc


def _read_regular_bytes(root: Path, path: Pathish) -> bytes:
    """Read a confined regular file without following its final symlink."""

    target = resolve_confined_path(root, path)
    try:
        item_stat = os.lstat(target)
    except FileNotFoundError as exc:
        raise TransactionFileMissingError(f"transaction file is missing: {target}") from exc
    except OSError as exc:
        raise TransactionError(f"cannot inspect transaction file {target}: {exc}") from exc
    if stat.S_ISLNK(item_stat.st_mode):
        raise UnsafeSymlinkError(f"transaction file must not be a symlink: {target}")
    if not stat.S_ISREG(item_stat.st_mode):
        raise PathConfinementError(
            f"transaction path is not a regular file: {target}"
        )

    flags = os.O_RDONLY
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(target, flags)
        try:
            opened = os.fstat(fd)
            if not stat.S_ISREG(opened.st_mode):
                raise PathConfinementError(
                    f"opened transaction path is not a regular file: {target}"
                )
            chunks: list[bytes] = []
            while True:
                chunk = os.read(fd, _READ_CHUNK_SIZE)
                if not chunk:
                    break
                chunks.append(chunk)
            return b"".join(chunks)
        finally:
            os.close(fd)
    except (PathConfinementError, UnsafeSymlinkError):
        raise
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise UnsafeSymlinkError(f"refusing to follow symlink: {target}") from exc
        if exc.errno == errno.ENOENT:
            raise TransactionFileMissingError(
                f"transaction file disappeared while reading: {target}"
            ) from exc
        raise TransactionError(f"cannot read transaction file {target}: {exc}") from exc


def _read_hash_verified(root: Path, path: Pathish, expected_hash: str) -> bytes:
    data = _read_regular_bytes(root, path)
    observed = sha256_bytes(data)
    if observed != expected_hash:
        raise TransactionPayloadError(
            f"transaction payload hash mismatch for {path}: "
            f"expected {expected_hash}, observed {observed}"
        )
    return data


def _relative(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError as exc:  # Defensive; all paths originate from confinement.
        raise PathConfinementError(f"path escapes epoch root: {path}") from exc


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate transaction record key: {key!r}")
        result[key] = value
    return result


# Descriptive compatibility spelling for engine code.
TwoFileTransactionCoordinator = TransactionCoordinator


__all__ = [
    "ConcurrentLearnerEditError",
    "ConcurrentStateEditError",
    "FaultInjector",
    "FaultPoint",
    "PairVerification",
    "PendingTransactionError",
    "RecoveryConflictError",
    "RecoveryResult",
    "StateLearnHashMismatchError",
    "TransactionAlreadyExistsError",
    "TransactionCoordinator",
    "TransactionError",
    "TransactionFileMissingError",
    "TransactionPayloadError",
    "TransactionPreconditionError",
    "TransactionRecordError",
    "TransactionResult",
    "TwoFileTransactionCoordinator",
]
