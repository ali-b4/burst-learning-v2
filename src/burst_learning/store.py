"""Durable, confined storage primitives for a Burst Learning epoch.

The workflow engine deliberately does not own filesystem mechanics.  This
module provides the small trusted storage boundary it can build on:

* deterministic JSON bytes and SHA-256 identifiers;
* immutable, content-addressed JSON objects;
* no-follow path confinement beneath one real epoch directory;
* fsync-backed atomic state replacement;
* per-epoch advisory locking and optimistic event-sequence checks; and
* operation-intent lookup for command idempotency.

The public APIs accept mappings as well as objects exposing ``to_dict()`` so
the store stays independent of the state-model implementation.
"""

from __future__ import annotations

import dataclasses
import errno
import fcntl
import hashlib
import json
import math
import os
import re
import stat
import time
import uuid
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from enum import Enum
from pathlib import Path
from typing import Any, Final, TypeAlias


Pathish: TypeAlias = str | os.PathLike[str]
JsonValue: TypeAlias = (
    None | bool | int | float | str | list["JsonValue"] | dict[str, "JsonValue"]
)

_SHA256_RE: Final = re.compile(r"^[0-9a-f]{64}$")
_READ_CHUNK_SIZE: Final = 1024 * 1024


class StoreError(RuntimeError):
    """Base class for deterministic storage failures."""


class SerializationError(StoreError, ValueError):
    """A value cannot be represented by the canonical JSON contract."""


class PathConfinementError(StoreError):
    """A path escapes its epoch root or traverses an unsafe filesystem node."""


class UnsafeSymlinkError(PathConfinementError):
    """A store operation would traverse or replace a symbolic link."""


class AtomicWriteError(StoreError):
    """An atomic, durable replacement could not be completed or verified."""


class CommitUncertainError(AtomicWriteError):
    """Replacement happened, but its durable/verified outcome is uncertain.

    Callers must not retry a mutation blindly after this error.  They must
    reconcile by reading the authoritative file (and, for a multi-file
    transaction, its transaction record) before deciding whether to complete
    or roll back the declared operation.
    """

    def __init__(
        self,
        path: Pathish,
        expected_hash: str,
        *,
        phase: str,
    ) -> None:
        self.path = Path(path)
        self.expected_hash = expected_hash
        self.phase = phase
        super().__init__(
            f"replacement completed for {self.path}, but {phase} failed; "
            "commit outcome is uncertain — reconcile by reading authoritative "
            f"state (expected hash {expected_hash}) before retrying"
        )


class StoreReadError(StoreError):
    """Stored bytes could not be safely read or decoded."""


class StateNotFoundError(StoreReadError):
    """The epoch has no ``.burst.json`` state file."""


class StateIntegrityError(StoreReadError):
    """Persisted state violates a storage-level invariant."""


class ObjectNotFoundError(StoreReadError):
    """A referenced content-addressed object does not exist."""


class ObjectIntegrityError(StoreReadError):
    """An immutable object's bytes do not match its identifier or encoding."""


class ConcurrencyConflictError(StoreError):
    """Base class for optimistic-concurrency and idempotency conflicts."""


class StaleEventSequenceError(ConcurrencyConflictError):
    """The caller based a write on an event sequence that is no longer current."""

    def __init__(self, expected: int, actual: int) -> None:
        self.expected = expected
        self.actual = actual
        super().__init__(
            f"stale expected event sequence: expected {expected}, current is {actual}"
        )


class OperationIntentConflictError(ConcurrencyConflictError):
    """An operation ID was reused for a different command intent."""

    def __init__(
        self,
        operation_id: str,
        *,
        existing_command: str | None,
        existing_payload_hash: str | None,
        requested_command: str | None,
        requested_payload_hash: str | None,
    ) -> None:
        self.operation_id = operation_id
        self.existing_command = existing_command
        self.existing_payload_hash = existing_payload_hash
        self.requested_command = requested_command
        self.requested_payload_hash = requested_payload_hash
        super().__init__(
            "operation ID intent conflict for "
            f"{operation_id!r}: existing=({existing_command!r}, "
            f"{existing_payload_hash!r}), requested=({requested_command!r}, "
            f"{requested_payload_hash!r})"
        )


class SingleFileCommitRejectedError(StoreError):
    """A command's declared recovery protocol forbids direct state commit."""

    def __init__(self, command: str, recovery_behavior: str) -> None:
        self.command = command
        self.recovery_behavior = recovery_behavior
        super().__init__(
            f"command {command!r} cannot use the single-file state writer; "
            f"its recovery behavior is {recovery_behavior!r} and requires its "
            "dedicated coordinator"
        )


class LockError(StoreError):
    """The epoch advisory lock could not be used."""


class LockTimeoutError(LockError):
    """The epoch lock remained held past the requested timeout."""


def _normalise_json(value: Any, *, location: str = "$") -> JsonValue:
    """Convert supported model values to the deliberately small JSON domain."""

    if hasattr(value, "to_dict") and callable(value.to_dict):
        value = value.to_dict()
    elif hasattr(value, "model_dump") and callable(value.model_dump):
        value = value.model_dump(mode="json")
    elif dataclasses.is_dataclass(value) and not isinstance(value, type):
        value = dataclasses.asdict(value)

    if isinstance(value, Enum):
        return _normalise_json(value.value, location=location)
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise SerializationError(f"non-finite number at {location}")
        return value
    if isinstance(value, Mapping):
        result: dict[str, JsonValue] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise SerializationError(
                    f"JSON object key at {location} is not a string: {key!r}"
                )
            result[key] = _normalise_json(item, location=f"{location}.{key}")
        return result
    if isinstance(value, Sequence) and not isinstance(
        value, (str, bytes, bytearray, memoryview)
    ):
        return [
            _normalise_json(item, location=f"{location}[{index}]")
            for index, item in enumerate(value)
        ]
    raise SerializationError(
        f"unsupported JSON value at {location}: {type(value).__name__}"
    )


def canonical_json_bytes(value: Any) -> bytes:
    """Return the canonical UTF-8 JSON representation used for all hashes.

    Canonical JSON in this project means recursively JSON-compatible values,
    lexicographically sorted object keys, no insignificant whitespace, UTF-8
    characters rather than ASCII escapes, and rejection of NaN/infinity.
    """

    try:
        normalised = _normalise_json(value)
        rendered = json.dumps(
            normalised,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except (RecursionError, TypeError, ValueError) as exc:
        if isinstance(exc, SerializationError):
            raise
        raise SerializationError(f"cannot canonicalise JSON: {exc}") from exc
    return rendered.encode("utf-8")


def canonical_json_dumps(value: Any) -> str:
    """Return canonical JSON as text."""

    return canonical_json_bytes(value).decode("utf-8")


def sha256_bytes(data: bytes | bytearray | memoryview) -> str:
    """Return a lowercase, bare SHA-256 digest."""

    return hashlib.sha256(data).hexdigest()


def canonical_json_hash(value: Any) -> str:
    """Hash a value's canonical JSON bytes."""

    return sha256_bytes(canonical_json_bytes(value))


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON object key: {key!r}")
        result[key] = value
    return result


def _reject_non_finite(token: str) -> None:
    raise ValueError(f"non-finite JSON number: {token}")


def _decode_json(data: bytes, *, source: Path) -> JsonValue:
    try:
        text = data.decode("utf-8")
        decoded = json.loads(
            text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_non_finite,
        )
        return _normalise_json(decoded)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise StoreReadError(f"invalid JSON in {source}: {exc}") from exc


def _absolute(path: Pathish) -> Path:
    return Path(os.path.abspath(os.fspath(path)))


def _validated_root(root: Pathish) -> tuple[Path, Path]:
    lexical_root = _absolute(root)
    try:
        root_stat = os.lstat(lexical_root)
    except OSError as exc:
        raise PathConfinementError(
            f"epoch root is unavailable: {lexical_root}: {exc}"
        ) from exc
    if stat.S_ISLNK(root_stat.st_mode):
        raise UnsafeSymlinkError(f"epoch root must not be a symlink: {lexical_root}")
    if not stat.S_ISDIR(root_stat.st_mode):
        raise PathConfinementError(f"epoch root is not a directory: {lexical_root}")
    try:
        real_root = lexical_root.resolve(strict=True)
    except OSError as exc:
        raise PathConfinementError(
            f"cannot resolve epoch root {lexical_root}: {exc}"
        ) from exc
    return lexical_root, real_root


def resolve_confined_path(
    root: Pathish,
    path: Pathish,
    *,
    must_exist: bool = False,
) -> Path:
    """Resolve ``path`` beneath ``root`` without accepting internal symlinks.

    The returned path is rooted at the real (ancestor-symlink-resolved) epoch
    directory.  Parent traversal and absolute paths outside either the lexical
    or real root are rejected.  Every currently existing component below the
    root is checked with ``lstat`` so a symlink is never silently followed.
    """

    lexical_root, real_root = _validated_root(root)
    supplied = Path(path)
    if ".." in supplied.parts:
        raise PathConfinementError(f"parent traversal is forbidden: {supplied}")

    if supplied.is_absolute():
        supplied_absolute = _absolute(supplied)
        relative: Path | None = None
        for candidate_root in (lexical_root, real_root):
            try:
                relative = supplied_absolute.relative_to(candidate_root)
                break
            except ValueError:
                continue
        if relative is None:
            raise PathConfinementError(
                f"path escapes epoch root {real_root}: {supplied_absolute}"
            )
    else:
        relative = supplied

    candidate = Path(os.path.normpath(real_root / relative))
    try:
        candidate.relative_to(real_root)
    except ValueError as exc:
        raise PathConfinementError(
            f"path escapes epoch root {real_root}: {supplied}"
        ) from exc

    current = real_root
    for part in candidate.relative_to(real_root).parts:
        current = current / part
        try:
            item_stat = os.lstat(current)
        except FileNotFoundError:
            break
        except OSError as exc:
            raise PathConfinementError(f"cannot inspect path {current}: {exc}") from exc
        if stat.S_ISLNK(item_stat.st_mode):
            raise UnsafeSymlinkError(f"symlink traversal is forbidden: {current}")
        if current != candidate and not stat.S_ISDIR(item_stat.st_mode):
            raise PathConfinementError(
                f"non-directory path component below epoch root: {current}"
            )

    if must_exist:
        try:
            os.lstat(candidate)
        except FileNotFoundError as exc:
            raise PathConfinementError(f"required path does not exist: {candidate}") from exc
        except OSError as exc:
            raise PathConfinementError(f"cannot inspect path {candidate}: {exc}") from exc
    return candidate


# A shorter, discoverable alias for callers that do not need the implementation
# terminology used in the PRD.
confine_path = resolve_confined_path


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


def _ensure_directory(root: Path, relative: str, *, mode: int = 0o700) -> Path:
    target = resolve_confined_path(root, relative)
    try:
        target_stat = os.lstat(target)
    except FileNotFoundError:
        parent = resolve_confined_path(root, target.parent, must_exist=True)
        try:
            os.mkdir(target, mode)
            _fsync_directory(parent)
        except FileExistsError:
            # A concurrent initializer won.  Validate what it created below.
            pass
        except OSError as exc:
            raise AtomicWriteError(f"cannot create directory {target}: {exc}") from exc
        target_stat = os.lstat(target)
    except OSError as exc:
        raise PathConfinementError(f"cannot inspect directory {target}: {exc}") from exc
    if stat.S_ISLNK(target_stat.st_mode):
        raise UnsafeSymlinkError(f"store directory must not be a symlink: {target}")
    if not stat.S_ISDIR(target_stat.st_mode):
        raise PathConfinementError(f"store path is not a directory: {target}")
    return target


def _safe_lstat_regular(path: Path, *, missing_ok: bool = False) -> os.stat_result | None:
    try:
        item_stat = os.lstat(path)
    except FileNotFoundError:
        if missing_ok:
            return None
        raise
    if stat.S_ISLNK(item_stat.st_mode):
        raise UnsafeSymlinkError(f"store file must not be a symlink: {path}")
    if not stat.S_ISREG(item_stat.st_mode):
        raise PathConfinementError(f"store path is not a regular file: {path}")
    return item_stat


def _read_bytes_no_follow(path: Path, *, root: Pathish) -> bytes:
    confined = resolve_confined_path(root, path, must_exist=True)
    _safe_lstat_regular(confined)
    flags = os.O_RDONLY
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(confined, flags)
        try:
            opened_stat = os.fstat(fd)
            if not stat.S_ISREG(opened_stat.st_mode):
                raise PathConfinementError(
                    f"opened store path is not a regular file: {confined}"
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
            raise UnsafeSymlinkError(f"refusing to follow symlink: {confined}") from exc
        raise StoreReadError(f"cannot read {confined}: {exc}") from exc


def atomic_write_bytes(
    path: Pathish,
    data: bytes,
    *,
    root: Pathish | None = None,
    mode: int = 0o600,
    verify: bool = True,
) -> str:
    """Durably replace one confined regular file and return its SHA-256 hash."""

    target_input = Path(path)
    confinement_root: Pathish = root if root is not None else _absolute(path).parent
    target = resolve_confined_path(confinement_root, target_input)
    parent = resolve_confined_path(confinement_root, target.parent, must_exist=True)
    parent_stat = os.lstat(parent)
    if not stat.S_ISDIR(parent_stat.st_mode):
        raise PathConfinementError(f"target parent is not a directory: {parent}")
    _safe_lstat_regular(target, missing_ok=True)

    temporary = parent / f".{target.name}.{uuid.uuid4().hex}.tmp"
    temporary = resolve_confined_path(confinement_root, temporary)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW

    expected_hash = sha256_bytes(data)
    replaced = False
    try:
        fd = os.open(temporary, flags, mode)
        try:
            view = memoryview(data)
            written = 0
            while written < len(view):
                count = os.write(fd, view[written:])
                if count <= 0:
                    raise OSError(errno.EIO, "short write")
                written += count
            os.fsync(fd)
        finally:
            os.close(fd)

        # Fail closed if the destination changed into a symlink after the first
        # validation and before replacement.
        _safe_lstat_regular(target, missing_ok=True)
        os.replace(temporary, target)
        replaced = True
        _fsync_directory(parent)
        if verify:
            observed = _read_bytes_no_follow(target, root=confinement_root)
            if observed != data:
                raise AtomicWriteError(
                    f"read-after-write verification failed for {target}"
                )
        return expected_hash
    except BaseException as exc:
        if replaced:
            if isinstance(exc, CommitUncertainError):
                raise
            raise CommitUncertainError(
                target,
                expected_hash,
                phase="post-replacement durability or read verification",
            ) from exc
        if isinstance(exc, StoreError):
            raise
        if isinstance(exc, OSError):
            raise AtomicWriteError(f"cannot atomically write {target}: {exc}") from exc
        raise
    finally:
        if not replaced:
            try:
                temp_stat = os.lstat(temporary)
                if stat.S_ISREG(temp_stat.st_mode) and not stat.S_ISLNK(temp_stat.st_mode):
                    os.unlink(temporary)
            except FileNotFoundError:
                pass
            except OSError:
                # Preserve the primary failure.  A uniquely named, confined temp
                # file is recoverable litter, never authoritative state.
                pass


def atomic_write_json(
    path: Pathish,
    value: Any,
    *,
    root: Pathish | None = None,
    mode: int = 0o600,
    verify: bool = True,
) -> str:
    """Canonicalise and atomically persist JSON, returning its content hash."""

    return atomic_write_bytes(
        path,
        canonical_json_bytes(value),
        root=root,
        mode=mode,
        verify=verify,
    )


# Common word order retained as a compatibility/readability alias.
write_json_atomic = atomic_write_json


def read_json_verified(
    path: Pathish,
    *,
    root: Pathish | None = None,
    expected_hash: str | None = None,
    require_canonical: bool = False,
) -> JsonValue:
    """Safely read JSON and optionally verify its bytes and canonical encoding."""

    confinement_root: Pathish = root if root is not None else _absolute(path).parent
    confined = resolve_confined_path(confinement_root, path, must_exist=True)
    data = _read_bytes_no_follow(confined, root=confinement_root)
    if expected_hash is not None:
        expected = _normalise_digest(expected_hash)
        observed = sha256_bytes(data)
        if observed != expected:
            raise StoreReadError(
                f"hash mismatch for {confined}: expected {expected}, observed {observed}"
            )
    decoded = _decode_json(data, source=confined)
    if require_canonical and data != canonical_json_bytes(decoded):
        raise StoreReadError(f"non-canonical JSON encoding in {confined}")
    return decoded


def _event_seq(event: Mapping[str, Any], *, index: int) -> int:
    seq = event.get("seq", event.get("sequence"))
    if isinstance(seq, bool) or not isinstance(seq, int):
        raise StateIntegrityError(f"event at index {index} has no integer sequence")
    return seq


def current_event_seq(state: Mapping[str, Any] | None) -> int:
    """Read and validate the optimistic-concurrency sequence from state."""

    if state is None:
        return 0
    value = state.get("last_event_seq")
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise StateIntegrityError("last_event_seq must be a non-negative integer")
    return value


def verify_event_sequence(state: Mapping[str, Any]) -> None:
    """Verify that the stored append-only event list is complete and contiguous."""

    last = current_event_seq(state)
    events = state.get("events")
    if not isinstance(events, list):
        raise StateIntegrityError("events must be a JSON array")
    if len(events) != last:
        raise StateIntegrityError(
            f"event sequence length mismatch: last_event_seq={last}, events={len(events)}"
        )
    event_ids: set[str] = set()
    operation_intents: dict[str, tuple[str | None, str | None]] = {}
    for index, raw_event in enumerate(events):
        if not isinstance(raw_event, Mapping):
            raise StateIntegrityError(f"event at index {index} is not an object")
        expected_seq = index + 1
        observed_seq = _event_seq(raw_event, index=index)
        if observed_seq != expected_seq:
            raise StateIntegrityError(
                f"non-contiguous event sequence at index {index}: "
                f"expected {expected_seq}, observed {observed_seq}"
            )
        event_id = raw_event.get("event_id")
        if isinstance(event_id, str):
            if event_id in event_ids:
                raise StateIntegrityError(f"duplicate event_id: {event_id}")
            event_ids.add(event_id)
        operation_id = raw_event.get("operation_id")
        if isinstance(operation_id, str):
            intent = (
                _optional_string(raw_event.get("command")),
                _optional_string(raw_event.get("payload_hash")),
            )
            if operation_id in operation_intents:
                raise StateIntegrityError(
                    f"duplicate committed event operation ID: {operation_id}"
                )
            operation_intents[operation_id] = intent


def assert_expected_event_seq(
    state: Mapping[str, Any] | None,
    expected_event_seq: int,
) -> None:
    """Raise a typed conflict if ``expected_event_seq`` is stale."""

    if (
        isinstance(expected_event_seq, bool)
        or not isinstance(expected_event_seq, int)
        or expected_event_seq < 0
    ):
        raise ValueError("expected_event_seq must be a non-negative integer")
    actual = current_event_seq(state)
    if actual != expected_event_seq:
        raise StaleEventSequenceError(expected_event_seq, actual)


# Names that read naturally in command handlers and tests.
check_expected_event_seq = assert_expected_event_seq
require_expected_event_seq = assert_expected_event_seq


def _optional_string(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _mapping_record(value: Any, *, label: str) -> dict[str, JsonValue]:
    normalised = _normalise_json(value, location=label)
    if not isinstance(normalised, dict):
        raise StateIntegrityError(f"{label} must be an object")
    return normalised


def find_operation_intent(
    state: Mapping[str, Any], operation_id: str
) -> dict[str, JsonValue] | None:
    """Find the durable record for an operation ID without changing state.

    The normative ``operations`` index is checked first.  Event lookup remains
    as a defensive fallback and cross-check so old/recovery state can still be
    inspected without weakening intent consistency.
    """

    if not isinstance(operation_id, str) or not operation_id:
        raise ValueError("operation_id must be a non-empty string")

    indexed: dict[str, JsonValue] | None = None
    operations = state.get("operations", {})
    if operations is not None:
        if not isinstance(operations, Mapping):
            raise StateIntegrityError("operations must be an object")
        if operation_id in operations:
            indexed = _mapping_record(
                operations[operation_id], label=f"operations[{operation_id!r}]"
            )

    event_record: dict[str, JsonValue] | None = None
    events = state.get("events", [])
    if not isinstance(events, Sequence) or isinstance(events, (str, bytes, bytearray)):
        raise StateIntegrityError("events must be an array")
    for index, candidate in enumerate(events):
        record = _mapping_record(candidate, label=f"events[{index}]")
        if record.get("operation_id") != operation_id:
            continue
        if event_record is not None:
            old_intent = (
                _optional_string(event_record.get("command")),
                _optional_string(event_record.get("payload_hash")),
            )
            new_intent = (
                _optional_string(record.get("command")),
                _optional_string(record.get("payload_hash")),
            )
            if old_intent != new_intent:
                raise StateIntegrityError(
                    f"operation ID {operation_id!r} has inconsistent event intents"
                )
        else:
            event_record = record

    if indexed is not None and event_record is not None:
        indexed_intent = (
            _optional_string(indexed.get("command")),
            _optional_string(indexed.get("payload_hash")),
        )
        event_intent = (
            _optional_string(event_record.get("command")),
            _optional_string(event_record.get("payload_hash")),
        )
        if indexed_intent != event_intent:
            raise StateIntegrityError(
                f"operation index and event disagree for {operation_id!r}"
            )
    return indexed if indexed is not None else event_record


def lookup_operation_intent(
    state: Mapping[str, Any],
    operation_id: str,
    command: str | None = None,
    payload_hash: str | None = None,
) -> dict[str, JsonValue] | None:
    """Return an idempotent prior intent or reject operation-ID reuse.

    Supplying ``command`` and/or ``payload_hash`` binds the lookup to the
    current request.  Reusing an ID with either value changed raises a
    deterministic conflict instead of silently replaying the wrong operation.
    """

    existing = find_operation_intent(state, operation_id)
    if existing is None:
        return None
    existing_command = _optional_string(existing.get("command"))
    existing_payload_hash = _optional_string(existing.get("payload_hash"))
    command_differs = command is not None and command != existing_command
    payload_differs = (
        payload_hash is not None and payload_hash != existing_payload_hash
    )
    if command_differs or payload_differs:
        raise OperationIntentConflictError(
            operation_id,
            existing_command=existing_command,
            existing_payload_hash=existing_payload_hash,
            requested_command=command,
            requested_payload_hash=payload_hash,
        )
    return existing


find_operation_by_id = find_operation_intent


def _normalise_digest(object_id: str) -> str:
    if not isinstance(object_id, str):
        raise ValueError("SHA-256 identifier must be a string")
    digest = object_id
    for prefix in ("sha256:", "sha256-"):
        if digest.startswith(prefix):
            digest = digest[len(prefix) :]
            break
    if _SHA256_RE.fullmatch(digest) is None:
        raise ValueError(f"invalid SHA-256 identifier: {object_id!r}")
    return digest


class EpochLock:
    """A process-safe POSIX advisory lock for one epoch.

    Lock files are stable and never unlinked: removing a live advisory lock file
    can split contenders across different inodes.  ``timeout=None`` blocks;
    zero performs one non-blocking attempt.
    """

    def __init__(self, store: "EpochStore", *, timeout: float | None = None) -> None:
        if timeout is not None and timeout < 0:
            raise ValueError("lock timeout must be non-negative or None")
        self._store = store
        self.timeout = timeout
        self._fd: int | None = None

    def acquire(self) -> "EpochLock":
        if self._fd is not None:
            raise LockError("this EpochLock instance is already acquired")
        self._store.ensure_layout()
        path = resolve_confined_path(self._store.root, self._store.lock_path)
        _safe_lstat_regular(path, missing_ok=True)
        flags = os.O_RDWR | os.O_CREAT
        if hasattr(os, "O_CLOEXEC"):
            flags |= os.O_CLOEXEC
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        try:
            fd = os.open(path, flags, 0o600)
            opened_stat = os.fstat(fd)
            if not stat.S_ISREG(opened_stat.st_mode):
                raise LockError(f"epoch lock is not a regular file: {path}")
            self._acquire_flock(fd, path)
            self._fd = fd
            return self
        except BaseException:
            if "fd" in locals():
                os.close(fd)
            raise

    def _acquire_flock(self, fd: int, path: Path) -> None:
        if self.timeout is None:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                return
            except OSError as exc:
                raise LockError(f"cannot acquire epoch lock {path}: {exc}") from exc

        deadline = time.monotonic() + self.timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN):
                    raise LockError(f"cannot acquire epoch lock {path}: {exc}") from exc
                if time.monotonic() >= deadline:
                    raise LockTimeoutError(
                        f"timed out acquiring epoch lock {path} after {self.timeout}s"
                    ) from exc
                time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))

    def release(self) -> None:
        if self._fd is None:
            return
        fd, self._fd = self._fd, None
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError as exc:
            raise LockError(f"cannot release epoch lock: {exc}") from exc
        finally:
            os.close(fd)

    def __enter__(self) -> "EpochLock":
        return self.acquire()

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.release()


class EpochStore:
    """Storage facade rooted at one already-created epoch directory."""

    STATE_FILENAME: Final = ".burst.json"
    CONTROL_DIRECTORY: Final = ".burst"
    OBJECT_DIRECTORY: Final = ".burst/objects"
    TRANSACTION_DIRECTORY: Final = ".burst/transactions"
    SNAPSHOT_DIRECTORY: Final = ".burst/snapshots"
    LOCK_FILENAME: Final = ".burst/epoch.lock"

    def __init__(self, epoch_root: Pathish) -> None:
        _, real_root = _validated_root(epoch_root)
        self.root = real_root

    @property
    def state_path(self) -> Path:
        return self.root / self.STATE_FILENAME

    @property
    def control_path(self) -> Path:
        return self.root / self.CONTROL_DIRECTORY

    @property
    def objects_path(self) -> Path:
        return self.root / self.OBJECT_DIRECTORY

    @property
    def transactions_path(self) -> Path:
        return self.root / self.TRANSACTION_DIRECTORY

    @property
    def snapshots_path(self) -> Path:
        return self.root / self.SNAPSHOT_DIRECTORY

    @property
    def lock_path(self) -> Path:
        return self.root / self.LOCK_FILENAME

    def ensure_layout(self) -> None:
        """Create and durably record the hidden storage directories."""

        _ensure_directory(self.root, self.CONTROL_DIRECTORY)
        _ensure_directory(self.root, self.OBJECT_DIRECTORY)
        _ensure_directory(self.root, self.TRANSACTION_DIRECTORY)
        _ensure_directory(self.root, self.SNAPSHOT_DIRECTORY)

    def lock(self, *, timeout: float | None = None) -> EpochLock:
        return EpochLock(self, timeout=timeout)

    def state_exists(self) -> bool:
        resolve_confined_path(self.root, self.state_path)
        return _safe_lstat_regular(self.state_path, missing_ok=True) is not None

    def load_state(self, *, expected_hash: str | None = None) -> dict[str, JsonValue]:
        """Load and fully validate the authoritative typed epoch state.

        Importing the model is intentionally lazy: low-level object and JSON
        recovery primitives remain usable even if a state migration is needed,
        while every normal state read is still bound to the normative schema
        and ``BurstState`` cross-record invariants.
        """

        if not self.state_exists():
            raise StateNotFoundError(f"state file does not exist: {self.state_path}")
        decoded = read_json_verified(
            self.state_path,
            root=self.root,
            expected_hash=expected_hash,
        )
        if not isinstance(decoded, dict):
            raise StateIntegrityError("epoch state must be a JSON object")
        normalised = self.validate_state(decoded, verify_objects=True)
        return normalised

    # Natural aliases used by different layers of the deterministic core.
    read_state = load_state

    def save_state(
        self,
        state: Any,
        *,
        expected_event_seq: int,
        lock_timeout: float | None = None,
        acquire_lock: bool = True,
    ) -> str:
        """Validate and atomically commit exactly one optimistic state step.

        Set ``acquire_lock=False`` only when the caller already owns this
        epoch's advisory lock as part of a larger two-file transaction.  Even
        bootstrap requires the explicit sequence ``0``; omission is never
        interpreted as permission to overwrite whatever state exists.
        """

        normalised = self.validate_state(state, verify_objects=False)

        if acquire_lock:
            with self.lock(timeout=lock_timeout):
                return self._save_state_locked(
                    normalised, expected_event_seq=expected_event_seq
                )
        return self._save_state_locked(normalised, expected_event_seq=expected_event_seq)

    write_state = save_state
    commit_state = save_state

    def _save_state_locked(
        self,
        state: dict[str, JsonValue],
        *,
        expected_event_seq: int,
    ) -> str:
        previous: dict[str, JsonValue] | None
        if self.state_exists():
            previous = self.load_state()
        else:
            previous = None
        assert_expected_event_seq(previous, expected_event_seq)
        _verify_single_state_step(previous, state)
        if previous is not None:
            _require_single_file_recovery_behavior(state)
        self._verify_state_objects(state)

        digest = atomic_write_json(
            self.state_path,
            state,
            root=self.root,
            mode=0o600,
        )
        # Decode and verify from the filesystem, rather than trusting the bytes
        # still resident in memory after replacement.
        try:
            persisted = self.load_state(expected_hash=digest)
            if canonical_json_bytes(persisted) != canonical_json_bytes(state):
                raise StateIntegrityError(
                    "state read-after-write semantic verification failed: "
                    f"{self.state_path}"
                )
        except BaseException as exc:
            if isinstance(exc, CommitUncertainError):
                raise
            raise CommitUncertainError(
                self.state_path,
                digest,
                phase="post-replacement typed-state verification",
            ) from exc
        return digest

    def validate_state(
        self,
        state: Any,
        *,
        verify_objects: bool = True,
    ) -> dict[str, JsonValue]:
        """Return canonical model data after schema and invariant validation.

        This method does not inspect or replace ``.burst.json``.  It is the
        preflight primitive for a transaction coordinator preparing both files
        in memory.  Object verification is enabled by default and may be
        deferred only until immediately before a transaction-owned commit.
        """

        normalised = _normalise_json(state)
        if not isinstance(normalised, dict):
            raise SerializationError("epoch state must serialise to a JSON object")

        # Lazy by design; see ``load_state``.  Importing models at module load
        # would make the generic recovery primitives depend on the current
        # schema implementation.
        from .models import BurstState, StateValidationError

        try:
            typed = BurstState.from_dict(normalised)
        except StateValidationError as exc:
            raise StateIntegrityError(f"invalid BurstState: {exc}") from exc
        except (KeyError, TypeError, ValueError) as exc:
            raise StateIntegrityError(f"cannot construct BurstState: {exc}") from exc
        validated = _normalise_json(typed.to_dict())
        if not isinstance(validated, dict):  # pragma: no cover - model contract
            raise StateIntegrityError("BurstState.to_dict() did not return an object")
        verify_event_sequence(validated)
        if verify_objects:
            self._verify_state_objects(validated)
        return validated

    def validate_prospective_state(
        self,
        state: Any,
        *,
        expected_event_seq: int,
        verify_objects: bool = True,
    ) -> dict[str, JsonValue]:
        """Preflight one bootstrap/commit against current authoritative state.

        A multi-file coordinator must hold ``self.lock()`` around this check and
        its later replacements.  The method itself is read-only so it is also
        useful for dry-run diagnostics.
        """

        normalised = self.validate_state(state, verify_objects=False)
        previous = self.load_state() if self.state_exists() else None
        assert_expected_event_seq(previous, expected_event_seq)
        _verify_single_state_step(previous, normalised)
        if verify_objects:
            self._verify_state_objects(normalised)
        return normalised

    def _verify_state_objects(self, state: Mapping[str, Any]) -> None:
        for object_id, locations in _authoritative_object_references(state).items():
            try:
                self.get_object(object_id)
            except (ObjectNotFoundError, ObjectIntegrityError) as exc:
                joined = ", ".join(locations)
                exc.add_note(
                    f"authoritative state reference {object_id} occurs at {joined}"
                )
                raise

    def object_id(self, payload: Any) -> str:
        return canonical_json_hash(payload)

    def object_path(self, object_id: str) -> Path:
        digest = _normalise_digest(object_id)
        return resolve_confined_path(
            self.root, self.objects_path / f"{digest}.json"
        )

    def put_object(self, payload: Any) -> str:
        """Store canonical JSON immutably and return its bare SHA-256 ID."""

        self.ensure_layout()
        data = canonical_json_bytes(payload)
        digest = sha256_bytes(data)
        destination = self.object_path(digest)

        existing = _safe_lstat_regular(destination, missing_ok=True)
        if existing is not None:
            observed = _read_bytes_no_follow(destination, root=self.root)
            if observed != data:
                raise ObjectIntegrityError(
                    f"existing object {digest} does not match canonical payload"
                )
            self.get_object(digest)
            return digest

        temporary = self.objects_path / f".{digest}.{uuid.uuid4().hex}.tmp"
        temporary = resolve_confined_path(self.root, temporary)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_CLOEXEC"):
            flags |= os.O_CLOEXEC
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        linked = False
        try:
            fd = os.open(temporary, flags, 0o444)
            try:
                view = memoryview(data)
                written = 0
                while written < len(view):
                    count = os.write(fd, view[written:])
                    if count <= 0:
                        raise OSError(errno.EIO, "short write")
                    written += count
                os.fsync(fd)
            finally:
                os.close(fd)

            try:
                # Hard-link publication is an atomic no-replace operation on
                # both Linux and macOS.  It preserves immutability even when two
                # writers publish the same digest concurrently.
                os.link(temporary, destination, follow_symlinks=False)
                linked = True
                _fsync_directory(self.objects_path)
            except FileExistsError:
                observed = _read_bytes_no_follow(destination, root=self.root)
                if observed != data:
                    raise ObjectIntegrityError(
                        f"object ID collision or corruption at {destination}"
                    )
            finally:
                try:
                    os.unlink(temporary)
                    _fsync_directory(self.objects_path)
                except FileNotFoundError:
                    pass
            self.get_object(digest)
            return digest
        except (StoreError, PathConfinementError, UnsafeSymlinkError):
            raise
        except OSError as exc:
            raise AtomicWriteError(
                f"cannot publish immutable object {digest}: {exc}"
            ) from exc
        finally:
            if not linked:
                try:
                    temp_stat = os.lstat(temporary)
                    if stat.S_ISREG(temp_stat.st_mode):
                        os.unlink(temporary)
                except FileNotFoundError:
                    pass
                except OSError:
                    pass

    write_object = put_object
    put_json_object = put_object

    def get_object(self, object_id: str) -> JsonValue:
        """Read an object and verify its path hash and canonical bytes."""

        digest = _normalise_digest(object_id)
        path = self.object_path(digest)
        if _safe_lstat_regular(path, missing_ok=True) is None:
            raise ObjectNotFoundError(f"content object does not exist: {digest}")
        data = _read_bytes_no_follow(path, root=self.root)
        observed = sha256_bytes(data)
        if observed != digest:
            raise ObjectIntegrityError(
                f"object hash mismatch for {path}: expected {digest}, observed {observed}"
            )
        try:
            decoded = _decode_json(data, source=path)
        except StoreReadError as exc:
            raise ObjectIntegrityError(f"invalid JSON object {digest}: {exc}") from exc
        if data != canonical_json_bytes(decoded):
            raise ObjectIntegrityError(
                f"object {digest} is not encoded as canonical JSON"
            )
        return decoded

    read_object = get_object
    get_json_object = get_object

    def has_object(self, object_id: str, *, verify: bool = True) -> bool:
        path = self.object_path(object_id)
        if _safe_lstat_regular(path, missing_ok=True) is None:
            return False
        if verify:
            self.get_object(object_id)
        return True

    def verify_object(self, object_id: str) -> bool:
        self.get_object(object_id)
        return True

    def find_operation(
        self,
        operation_id: str,
        *,
        command: str | None = None,
        payload_hash: str | None = None,
    ) -> dict[str, JsonValue] | None:
        state = self.load_state()
        return lookup_operation_intent(
            state,
            operation_id,
            command=command,
            payload_hash=payload_hash,
        )


def _authoritative_object_references(
    state: Mapping[str, Any],
) -> dict[str, list[str]]:
    """Collect typed state fields that authoritatively address CAS objects."""

    references: dict[str, list[str]] = {}

    def add(value: Any, location: str) -> None:
        if value is None:
            return
        if not isinstance(value, str):  # Model validation should make this unreachable.
            raise StateIntegrityError(f"{location} must be a SHA-256 object ID")
        digest = _normalise_digest(value)
        references.setdefault(digest, []).append(location)

    managed_view = state.get("managed_view")
    if isinstance(managed_view, Mapping):
        add(managed_view.get("object_id"), "managed_view.object_id")

    for singleton_name in ("intake", "approved_plan"):
        singleton = state.get(singleton_name)
        if isinstance(singleton, Mapping):
            add(singleton.get("object_id"), f"{singleton_name}.object_id")

    for collection_name in ("plan_revisions", "capstone_contracts"):
        collection = state.get(collection_name, [])
        if isinstance(collection, Sequence) and not isinstance(
            collection, (str, bytes, bytearray)
        ):
            for index, record in enumerate(collection):
                if isinstance(record, Mapping):
                    add(
                        record.get("object_id"),
                        f"{collection_name}[{index}].object_id",
                    )

    events = state.get("events", [])
    if isinstance(events, Sequence) and not isinstance(
        events, (str, bytes, bytearray)
    ):
        for event_index, event in enumerate(events):
            if not isinstance(event, Mapping):
                continue
            object_ids = event.get("object_ids", [])
            if isinstance(object_ids, Sequence) and not isinstance(
                object_ids, (str, bytes, bytearray)
            ):
                for object_index, object_id in enumerate(object_ids):
                    add(
                        object_id,
                        f"events[{event_index}].object_ids[{object_index}]",
                    )

    operations = state.get("operations", {})
    if isinstance(operations, Mapping):
        for operation_id, operation in operations.items():
            if not isinstance(operation, Mapping):
                continue
            object_ids = operation.get("result_object_ids", [])
            if isinstance(object_ids, Sequence) and not isinstance(
                object_ids, (str, bytes, bytearray)
            ):
                for object_index, object_id in enumerate(object_ids):
                    add(
                        object_id,
                        "operations"
                        f"[{operation_id!r}].result_object_ids[{object_index}]",
                    )
    return references


def _verify_single_state_step(
    previous: Mapping[str, Any] | None,
    prospective: Mapping[str, Any],
) -> None:
    """Require the only two legal persistence shapes: bootstrap or one event."""

    prospective_seq = current_event_seq(prospective)
    if previous is None:
        if prospective_seq != 0:
            raise StateIntegrityError(
                "bootstrap state must have last_event_seq 0 and no committed events"
            )
        return

    previous_seq = current_event_seq(previous)
    if prospective_seq != previous_seq + 1:
        raise StateIntegrityError(
            "an existing-state commit must append exactly one event: "
            f"current sequence {previous_seq}, prospective sequence {prospective_seq}"
        )

    previous_events = previous.get("events")
    prospective_events = prospective.get("events")
    if not isinstance(previous_events, list) or not isinstance(prospective_events, list):
        raise StateIntegrityError("events must be arrays")
    for index, old_event in enumerate(previous_events):
        if canonical_json_bytes(old_event) != canonical_json_bytes(
            prospective_events[index]
        ):
            raise StateIntegrityError(
                f"prospective state rewrites append-only event at sequence {index + 1}"
            )


def _require_single_file_recovery_behavior(state: Mapping[str, Any]) -> None:
    """Bind direct state replacement to the registry's durability protocol.

    The command registry import is lazy so generic storage/recovery primitives
    remain independent of workflow-policy initialization.  Transaction
    preflight intentionally does not call this function; the coordinator is
    the authorized path for commands declared with a two-file protocol.
    """

    events = state.get("events")
    if not isinstance(events, list) or not events:
        raise StateIntegrityError("an existing-state commit requires a final event")
    final_event = events[-1]
    if not isinstance(final_event, Mapping):  # Typed validation is expected first.
        raise StateIntegrityError("prospective final event must be an object")
    command = final_event.get("command")
    if not isinstance(command, str):
        raise StateIntegrityError("prospective final event has no command")

    from .commands import RecoveryBehavior, UnknownCommandError, command_spec

    try:
        recovery_behavior = command_spec(command).recovery_behavior
    except UnknownCommandError as exc:
        raise StateIntegrityError(
            f"prospective final event references an unknown command: {command}"
        ) from exc

    single_file_behaviors = {
        RecoveryBehavior.ATOMIC_STATE_REPLACE,
        RecoveryBehavior.CONTENT_OBJECT_THEN_STATE,
        # The archive coordinator completes and verifies a copy before asking
        # this writer for the final single-file event append.  At the storage
        # layer the remaining durability shape is still one atomic state
        # replacement; archive policy is enforced by that coordinator/engine.
        RecoveryBehavior.VERIFIED_ARCHIVE_COPY,
    }
    if recovery_behavior not in single_file_behaviors:
        raise SingleFileCommitRejectedError(command, recovery_behavior.value)


@contextmanager
def locked_epoch(
    epoch_root: Pathish, *, timeout: float | None = None
) -> Iterator[EpochStore]:
    """Yield an ``EpochStore`` while its advisory lock is held."""

    store = EpochStore(epoch_root)
    with store.lock(timeout=timeout):
        yield store


# ``StateStore`` is kept as a semantically useful spelling for engine code.
StateStore = EpochStore


__all__ = [
    "AtomicWriteError",
    "CommitUncertainError",
    "ConcurrencyConflictError",
    "EpochLock",
    "EpochStore",
    "JsonValue",
    "LockError",
    "LockTimeoutError",
    "ObjectIntegrityError",
    "ObjectNotFoundError",
    "OperationIntentConflictError",
    "PathConfinementError",
    "SerializationError",
    "SingleFileCommitRejectedError",
    "StaleEventSequenceError",
    "StateIntegrityError",
    "StateNotFoundError",
    "StateStore",
    "StoreError",
    "StoreReadError",
    "UnsafeSymlinkError",
    "assert_expected_event_seq",
    "atomic_write_bytes",
    "atomic_write_json",
    "canonical_json_bytes",
    "canonical_json_dumps",
    "canonical_json_hash",
    "check_expected_event_seq",
    "confine_path",
    "current_event_seq",
    "find_operation_by_id",
    "find_operation_intent",
    "locked_epoch",
    "lookup_operation_intent",
    "read_json_verified",
    "require_expected_event_seq",
    "resolve_confined_path",
    "sha256_bytes",
    "verify_event_sequence",
    "write_json_atomic",
]
