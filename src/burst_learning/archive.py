"""Deterministic, copy-only archive and field-brief library primitives.

This module is deliberately local and boring.  It does not know about workflow
state, capabilities, models, or networks.  A caller first computes an exact
manifest, obtains approval for that manifest's hash, and then supplies the
approved hash to :func:`copy_epoch_archive`.

The copied epoch directory contains exactly the manifest-bound source tree.
Operation receipts live beside archive packages under a reserved control
directory so receipt metadata cannot make the copied file count differ from
the approved manifest.  Publishing the same destination again is accepted
only for the same operation ID and exact manifest.
"""

from __future__ import annotations

import errno
import fcntl
import hashlib
import hmac
import json
import os
import re
import stat
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import Any, Final, TypeAlias
from urllib.parse import quote

from burst_learning.store import canonical_json_bytes, canonical_json_hash, sha256_bytes


Pathish: TypeAlias = str | os.PathLike[str]

_CHUNK_SIZE: Final = 1024 * 1024
_NOFOLLOW: Final = getattr(os, "O_NOFOLLOW", 0)
_DIRECTORY: Final = getattr(os, "O_DIRECTORY", 0)
_SHA256_RE: Final = re.compile(r"^[0-9a-f]{64}$")
_MANIFEST_FORMAT: Final = "burst-archive-manifest/v1"
_RECEIPT_FORMAT: Final = "burst-archive-receipt/v1"
_INDEX_FORMAT: Final = "burst-library-index/v1"
_ARCHIVE_RECEIPTS_DIR: Final = ".burst-archive-receipts"
_ARCHIVE_STAGING_DIR: Final = ".burst-archive-staging"
_ARCHIVE_LOCK: Final = ".burst-archive.lock"
_LIBRARY_LOCK: Final = ".burst-library.lock"
_LIBRARY_RECEIPTS_DIR: Final = ".burst-library-receipts"
_LIBRARY_PROMOTION_FORMAT: Final = "burst-field-brief-promotion/v1"


class ArchiveError(RuntimeError):
    """Base class for deterministic archive/library failures."""


class ArchivePathError(ArchiveError):
    """A source or destination path violates the confinement contract."""


class ArchiveSymlinkError(ArchivePathError):
    """An archive operation encountered a symbolic link."""


class ArchiveSpecialFileError(ArchivePathError):
    """An archive tree contains a non-regular, non-directory node."""


class ArchiveApprovalError(ArchiveError):
    """The caller's approval hash does not bind the current bytes."""


class ArchiveCollisionError(ArchiveError):
    """A destination or operation receipt conflicts with this request."""


class ArchiveIntegrityError(ArchiveError):
    """Copied or persisted bytes do not match their declared digest."""


@dataclass(frozen=True, slots=True, order=True)
class ArchiveFile:
    """One manifest-bound regular file, addressed relative to the epoch."""

    path: str
    size: int
    sha256: str

    def to_dict(self) -> dict[str, object]:
        return {"path": self.path, "sha256": self.sha256, "size": self.size}


@dataclass(frozen=True, slots=True)
class ArchiveManifest:
    """Deterministic description of a complete epoch directory tree."""

    source_name: str
    directories: tuple[str, ...]
    files: tuple[ArchiveFile, ...]

    @property
    def file_count(self) -> int:
        return len(self.files)

    @property
    def directory_count(self) -> int:
        return len(self.directories)

    @property
    def total_bytes(self) -> int:
        return sum(item.size for item in self.files)

    @property
    def manifest_hash(self) -> str:
        return canonical_json_hash(self.to_dict())

    def to_dict(self) -> dict[str, object]:
        return {
            "directory_count": self.directory_count,
            "directories": list(self.directories),
            "file_count": self.file_count,
            "files": [item.to_dict() for item in self.files],
            "format": _MANIFEST_FORMAT,
            "source_name": self.source_name,
            "total_bytes": self.total_bytes,
        }


@dataclass(frozen=True, slots=True)
class ArchiveReceipt:
    """Verified result of publishing one exact archive package."""

    operation_id: str
    destination: str
    receipt_path: str
    manifest: ArchiveManifest
    idempotent_replay: bool

    @property
    def manifest_hash(self) -> str:
        return self.manifest.manifest_hash

    def to_dict(self) -> dict[str, object]:
        return {
            "destination": self.destination,
            "file_count": self.manifest.file_count,
            "idempotent_replay": self.idempotent_replay,
            "manifest_hash": self.manifest_hash,
            "operation_id": self.operation_id,
            "receipt_path": self.receipt_path,
            "total_bytes": self.manifest.total_bytes,
        }


@dataclass(frozen=True, slots=True)
class LibraryIndexReceipt:
    """Hash and membership of a deterministically generated library index."""

    index_hash: str
    brief_names: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "brief_count": len(self.brief_names),
            "brief_names": list(self.brief_names),
            "format": _INDEX_FORMAT,
            "index_hash": self.index_hash,
        }


@dataclass(frozen=True, slots=True)
class FieldBriefPromotionReceipt:
    """Verified result of copying an approved field brief into the library."""

    operation_id: str
    destination: str
    field_brief_hash: str
    index: LibraryIndexReceipt
    idempotent_replay: bool
    receipt_path: str

    def to_dict(self) -> dict[str, object]:
        return {
            "destination": self.destination,
            "field_brief_hash": self.field_brief_hash,
            "idempotent_replay": self.idempotent_replay,
            "index": self.index.to_dict(),
            "operation_id": self.operation_id,
            "receipt_path": self.receipt_path,
        }


def _absolute_lexical(path: Pathish) -> Path:
    raw = os.fspath(path)
    if not isinstance(raw, (str, bytes)):
        raise ArchivePathError(f"unsupported path value: {type(raw).__name__}")
    try:
        result = Path(os.path.abspath(raw))
    except (TypeError, ValueError, OSError) as exc:
        raise ArchivePathError(f"invalid filesystem path: {path!r}") from exc
    if "\x00" in os.fspath(result):
        raise ArchivePathError("filesystem paths may not contain NUL")
    return result


def _lstat_optional(path: Path) -> os.stat_result | None:
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ArchivePathError(f"cannot inspect path {path}: {exc}") from exc


def _ensure_directory(path: Pathish, *, create: bool) -> Path:
    """Return an absolute directory after rejecting every symlink component."""

    absolute = _absolute_lexical(path)
    anchor = Path(absolute.anchor)
    current = anchor
    parts = absolute.parts[1:] if absolute.is_absolute() else absolute.parts
    for part in parts:
        current = current / part
        info = _lstat_optional(current)
        if info is None:
            if not create:
                raise ArchivePathError(f"directory does not exist: {current}")
            try:
                os.mkdir(current, 0o755)
                info = os.lstat(current)
            except FileExistsError:
                info = _lstat_optional(current)
            except OSError as exc:
                raise ArchivePathError(f"cannot create directory {current}: {exc}") from exc
        if info is None:
            raise ArchivePathError(f"directory vanished while inspecting it: {current}")
        if stat.S_ISLNK(info.st_mode):
            raise ArchiveSymlinkError(f"symbolic-link directory component rejected: {current}")
        if not stat.S_ISDIR(info.st_mode):
            raise ArchivePathError(f"path component is not a directory: {current}")
    return absolute


def _validate_relative_path(value: Pathish, *, field: str) -> tuple[str, ...]:
    raw = os.fspath(value)
    if not isinstance(raw, str):
        raw = os.fsdecode(raw)
    if not raw or "\x00" in raw:
        raise ArchivePathError(f"{field} must be a non-empty relative path")
    candidate = PurePath(raw)
    if candidate.is_absolute() or candidate.anchor:
        raise ArchivePathError(f"{field} must be relative: {raw!r}")
    if any(part in {"", ".", ".."} for part in candidate.parts):
        raise ArchivePathError(f"{field} may not contain '.' or '..': {raw!r}")
    if not candidate.parts:
        raise ArchivePathError(f"{field} must identify a destination")
    return tuple(candidate.parts)


def _join_confined(root: Path, parts: tuple[str, ...]) -> Path:
    target = root.joinpath(*parts)
    try:
        target.relative_to(root)
    except ValueError as exc:  # defensive; parts are independently validated
        raise ArchivePathError(f"destination escapes its root: {target}") from exc
    return target


def _ensure_relative_directories(root: Path, parts: tuple[str, ...]) -> Path:
    current = root
    for part in parts:
        current = current / part
        info = _lstat_optional(current)
        if info is None:
            try:
                os.mkdir(current, 0o755)
                info = os.lstat(current)
            except FileExistsError:
                info = _lstat_optional(current)
            except OSError as exc:
                raise ArchivePathError(f"cannot create directory {current}: {exc}") from exc
        if info is None:
            raise ArchivePathError(f"directory vanished while creating it: {current}")
        if stat.S_ISLNK(info.st_mode):
            raise ArchiveSymlinkError(f"symbolic-link directory rejected: {current}")
        if not stat.S_ISDIR(info.st_mode):
            raise ArchivePathError(f"expected a directory at {current}")
    return current


def _validate_source_name(source_name: str) -> str:
    if (
        not isinstance(source_name, str)
        or not source_name
        or "\x00" in source_name
        or len(source_name) > 255
    ):
        raise ArchivePathError("source_name must be a non-empty string of at most 255 characters")
    return source_name


def _validate_digest(value: str, *, field: str) -> str:
    if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
        raise ArchiveApprovalError(f"{field} must be a lowercase SHA-256 digest")
    return value


def _validate_operation_id(operation_id: str) -> str:
    if (
        not isinstance(operation_id, str)
        or not operation_id.strip()
        or "\x00" in operation_id
        or len(operation_id) > 256
    ):
        raise ArchivePathError("operation_id must be a non-empty string of at most 256 characters")
    return operation_id


def _assert_regular_stat(info: os.stat_result, path: Path) -> None:
    if stat.S_ISLNK(info.st_mode):
        raise ArchiveSymlinkError(f"symbolic link rejected: {path}")
    if not stat.S_ISREG(info.st_mode):
        raise ArchiveSpecialFileError(f"non-regular file rejected: {path}")


def _open_regular_read(path: Path) -> int:
    try:
        descriptor = os.open(path, os.O_RDONLY | _NOFOLLOW)
    except OSError as exc:
        if exc.errno in {errno.ELOOP, errno.EMLINK}:
            raise ArchiveSymlinkError(f"symbolic link rejected: {path}") from exc
        raise ArchiveIntegrityError(f"cannot open source file {path}: {exc}") from exc
    try:
        _assert_regular_stat(os.fstat(descriptor), path)
    except Exception:
        os.close(descriptor)
        raise
    return descriptor


def _hash_regular_file(path: Path) -> tuple[int, str]:
    descriptor = _open_regular_read(path)
    digest = hashlib.sha256()
    size = 0
    try:
        before = os.fstat(descriptor)
        while True:
            chunk = os.read(descriptor, _CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
        after = os.fstat(descriptor)
    except OSError as exc:
        raise ArchiveIntegrityError(f"cannot hash source file {path}: {exc}") from exc
    finally:
        os.close(descriptor)
    if (
        before.st_dev != after.st_dev
        or before.st_ino != after.st_ino
        or before.st_size != after.st_size
        or before.st_mtime_ns != after.st_mtime_ns
        or size != after.st_size
    ):
        raise ArchiveIntegrityError(f"source file changed while hashing: {path}")
    return size, digest.hexdigest()


def _read_regular_bytes(path: Path) -> bytes:
    descriptor = _open_regular_read(path)
    chunks: list[bytes] = []
    try:
        before = os.fstat(descriptor)
        while True:
            chunk = os.read(descriptor, _CHUNK_SIZE)
            if not chunk:
                break
            chunks.append(chunk)
        after = os.fstat(descriptor)
    except OSError as exc:
        raise ArchiveIntegrityError(f"cannot read file {path}: {exc}") from exc
    finally:
        os.close(descriptor)
    data = b"".join(chunks)
    if (
        before.st_dev != after.st_dev
        or before.st_ino != after.st_ino
        or before.st_size != after.st_size
        or before.st_mtime_ns != after.st_mtime_ns
        or len(data) != after.st_size
    ):
        raise ArchiveIntegrityError(f"file changed while reading: {path}")
    return data


def _scan_tree(root: Path) -> tuple[tuple[str, ...], tuple[ArchiveFile, ...]]:
    directories: list[str] = []
    files: list[ArchiveFile] = []
    pending: list[tuple[Path, tuple[str, ...]]] = [(root, ())]
    while pending:
        directory, relative_parts = pending.pop()
        try:
            entries = sorted(os.scandir(directory), key=lambda item: item.name)
        except OSError as exc:
            raise ArchiveIntegrityError(f"cannot scan directory {directory}: {exc}") from exc
        for entry in entries:
            child_parts = (*relative_parts, entry.name)
            relative = Path(*child_parts).as_posix()
            child = directory / entry.name
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError as exc:
                raise ArchiveIntegrityError(f"cannot inspect source node {child}: {exc}") from exc
            if stat.S_ISLNK(info.st_mode):
                raise ArchiveSymlinkError(f"symbolic link in source tree rejected: {child}")
            if stat.S_ISDIR(info.st_mode):
                directories.append(relative)
                pending.append((child, child_parts))
                continue
            if not stat.S_ISREG(info.st_mode):
                raise ArchiveSpecialFileError(f"special file in source tree rejected: {child}")
            size, digest = _hash_regular_file(child)
            files.append(ArchiveFile(path=relative, size=size, sha256=digest))
    directories.sort()
    files.sort(key=lambda item: item.path)
    return tuple(directories), tuple(files)


def build_archive_manifest(
    source_epoch: Pathish,
    *,
    source_name: str | None = None,
) -> ArchiveManifest:
    """Hash a complete, symlink-free epoch tree without mutating it."""

    source = _ensure_directory(source_epoch, create=False)
    label = _validate_source_name(source_name if source_name is not None else source.name)
    directories, files = _scan_tree(source)
    return ArchiveManifest(source_name=label, directories=directories, files=files)


def archive_manifest_from_dict(value: Mapping[str, Any]) -> ArchiveManifest:
    """Parse an exact canonical manifest payload for recovery verification."""

    expected_keys = {
        "directory_count",
        "directories",
        "file_count",
        "files",
        "format",
        "source_name",
        "total_bytes",
    }
    if not isinstance(value, Mapping) or set(value) != expected_keys:
        raise ArchiveIntegrityError("archive manifest payload has unexpected fields")
    if value.get("format") != _MANIFEST_FORMAT:
        raise ArchiveIntegrityError("archive manifest payload has an unknown format")
    source_name = _validate_source_name(value.get("source_name"))
    raw_directories = value.get("directories")
    raw_files = value.get("files")
    if not isinstance(raw_directories, list) or not isinstance(raw_files, list):
        raise ArchiveIntegrityError("archive manifest directories/files must be arrays")
    directories: list[str] = []
    for raw_path in raw_directories:
        parts = _validate_relative_path(raw_path, field="manifest directory")
        directories.append(Path(*parts).as_posix())
    files: list[ArchiveFile] = []
    for index, raw_file in enumerate(raw_files):
        if not isinstance(raw_file, Mapping) or set(raw_file) != {"path", "sha256", "size"}:
            raise ArchiveIntegrityError(f"archive manifest file {index} is invalid")
        parts = _validate_relative_path(raw_file.get("path"), field="manifest file")
        digest = _validate_digest(raw_file.get("sha256"), field="manifest file sha256")
        size = raw_file.get("size")
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise ArchiveIntegrityError(f"archive manifest file {index} has invalid size")
        files.append(ArchiveFile(Path(*parts).as_posix(), size, digest))
    manifest = ArchiveManifest(
        source_name=source_name,
        directories=tuple(directories),
        files=tuple(files),
    )
    if manifest.to_dict() != dict(value):
        raise ArchiveIntegrityError(
            "archive manifest payload is unsorted, duplicated, or internally inconsistent"
        )
    return manifest


def verify_archive_tree(destination: Pathish, manifest: ArchiveManifest) -> None:
    """Raise unless ``destination`` exactly matches ``manifest``."""

    actual = build_archive_manifest(destination, source_name=manifest.source_name)
    if actual != manifest:
        raise ArchiveIntegrityError(
            "archive tree does not match approved manifest: "
            f"expected {manifest.manifest_hash}, got {actual.manifest_hash}"
        )


def _copy_manifest_file(source: Path, destination: Path, expected: ArchiveFile) -> None:
    source_fd = _open_regular_read(source)
    try:
        destination_fd = os.open(
            destination,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW,
            0o644,
        )
    except OSError as exc:
        os.close(source_fd)
        raise ArchiveCollisionError(f"cannot create archive file {destination}: {exc}") from exc
    digest = hashlib.sha256()
    size = 0
    try:
        while True:
            chunk = os.read(source_fd, _CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
            view = memoryview(chunk)
            while view:
                written = os.write(destination_fd, view)
                view = view[written:]
        os.fsync(destination_fd)
    except OSError as exc:
        raise ArchiveIntegrityError(f"cannot copy {source} to {destination}: {exc}") from exc
    finally:
        os.close(source_fd)
        os.close(destination_fd)
    actual_hash = digest.hexdigest()
    if size != expected.size or not hmac.compare_digest(actual_hash, expected.sha256):
        raise ArchiveIntegrityError(
            f"source changed while copying {expected.path}: expected "
            f"{expected.sha256}/{expected.size}, got {actual_hash}/{size}"
        )


def _fsync_directory(path: Path) -> None:
    try:
        descriptor = os.open(path, os.O_RDONLY | _DIRECTORY | _NOFOLLOW)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    except OSError as exc:
        raise ArchiveIntegrityError(f"cannot durably sync directory {path}: {exc}") from exc


def _atomic_replace_bytes(path: Path, data: bytes, *, root: Path) -> None:
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise ArchivePathError(f"write target escapes its root: {path}") from exc
    _ensure_relative_directories(root, path.relative_to(root).parts[:-1])
    existing = _lstat_optional(path)
    if existing is not None:
        _assert_regular_stat(existing, path)
    temporary = path.parent / f".{path.name}.tmp-{uuid.uuid4().hex}"
    descriptor: int | None = None
    try:
        descriptor = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW,
            0o600,
        )
        view = memoryview(data)
        while view:
            written = os.write(descriptor, view)
            view = view[written:]
        os.fsync(descriptor)
        os.close(descriptor)
        descriptor = None
        os.replace(temporary, path)
        _fsync_directory(path.parent)
    except OSError as exc:
        raise ArchiveIntegrityError(f"cannot atomically write {path}: {exc}") from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
    if sha256_bytes(_read_regular_bytes(path)) != sha256_bytes(data):
        raise ArchiveIntegrityError(f"written bytes failed verification: {path}")


def _atomic_create_bytes(path: Path, data: bytes, *, root: Path) -> None:
    """Publish bytes without ever replacing an existing destination."""

    try:
        path.relative_to(root)
    except ValueError as exc:
        raise ArchivePathError(f"write target escapes its root: {path}") from exc
    _ensure_relative_directories(root, path.relative_to(root).parts[:-1])
    if _lstat_optional(path) is not None:
        raise ArchiveCollisionError(f"destination already exists: {path}")
    temporary = path.parent / f".{path.name}.tmp-{uuid.uuid4().hex}"
    descriptor: int | None = None
    try:
        descriptor = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW,
            0o644,
        )
        view = memoryview(data)
        while view:
            written = os.write(descriptor, view)
            view = view[written:]
        os.fsync(descriptor)
        os.close(descriptor)
        descriptor = None
        os.link(temporary, path, follow_symlinks=False)
        _fsync_directory(path.parent)
    except FileExistsError as exc:
        raise ArchiveCollisionError(f"destination appeared concurrently: {path}") from exc
    except OSError as exc:
        raise ArchiveIntegrityError(f"cannot publish file {path}: {exc}") from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
    if not hmac.compare_digest(sha256_bytes(_read_regular_bytes(path)), sha256_bytes(data)):
        raise ArchiveIntegrityError(f"published bytes failed verification: {path}")


@contextmanager
def _root_lock(root: Path, name: str) -> Iterator[None]:
    lock_path = root / name
    try:
        descriptor = os.open(lock_path, os.O_RDWR | os.O_CREAT | _NOFOLLOW, 0o600)
    except OSError as exc:
        if exc.errno in {errno.ELOOP, errno.EMLINK}:
            raise ArchiveSymlinkError(f"symbolic-link lock rejected: {lock_path}") from exc
        raise ArchivePathError(f"cannot open archive lock {lock_path}: {exc}") from exc
    try:
        _assert_regular_stat(os.fstat(descriptor), lock_path)
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    except OSError as exc:
        raise ArchiveIntegrityError(f"cannot use archive lock {lock_path}: {exc}") from exc
    finally:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)


def _receipt_relative_path(destination: str) -> str:
    digest = sha256_bytes(destination.encode("utf-8"))
    return f"{_ARCHIVE_RECEIPTS_DIR}/{digest}.json"


def _receipt_payload(
    *,
    operation_id: str,
    destination: str,
    manifest: ArchiveManifest,
    status_value: str,
) -> dict[str, object]:
    return {
        "destination": destination,
        "format": _RECEIPT_FORMAT,
        "manifest": manifest.to_dict(),
        "manifest_hash": manifest.manifest_hash,
        "operation_id": operation_id,
        "status": status_value,
    }


def _read_receipt(path: Path) -> Mapping[str, Any] | None:
    info = _lstat_optional(path)
    if info is None:
        return None
    _assert_regular_stat(info, path)
    raw = _read_regular_bytes(path)

    def reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key {key!r}")
            result[key] = value
        return result

    def reject_non_finite(token: str) -> None:
        raise ValueError(f"non-finite JSON number {token!r}")

    try:
        decoded = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=reject_duplicate_keys,
            parse_constant=reject_non_finite,
        )
        if canonical_json_bytes(decoded) != raw:
            raise ValueError("receipt is not canonical JSON")
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise ArchiveCollisionError(f"invalid existing archive receipt {path}: {exc}") from exc
    if not isinstance(decoded, dict):
        raise ArchiveCollisionError(f"existing archive receipt is not an object: {path}")
    return decoded


def _assert_matching_receipt(
    receipt: Mapping[str, Any],
    *,
    operation_id: str,
    destination: str,
    manifest: ArchiveManifest,
    path: Path,
) -> str:
    expected_keys = {
        "destination",
        "format",
        "manifest",
        "manifest_hash",
        "operation_id",
        "status",
    }
    status_value = receipt.get("status")
    if (
        set(receipt) != expected_keys
        or receipt.get("format") != _RECEIPT_FORMAT
        or receipt.get("operation_id") != operation_id
        or receipt.get("destination") != destination
        or receipt.get("manifest_hash") != manifest.manifest_hash
        or receipt.get("manifest") != manifest.to_dict()
        or status_value not in {"prepared", "committed"}
    ):
        raise ArchiveCollisionError(
            f"destination is reserved by a different archive intent: {path}"
        )
    assert isinstance(status_value, str)
    return status_value


def _path_is_within(path: Path, possible_parent: Path) -> bool:
    try:
        path.relative_to(possible_parent)
    except ValueError:
        return False
    return True


def copy_epoch_archive(
    source_epoch: Pathish,
    archive_root: Pathish,
    destination: Pathish,
    *,
    operation_id: str,
    approved_manifest_hash: str,
    source_name: str | None = None,
) -> ArchiveReceipt:
    """Publish a checksum-verified archive copy after exact hash approval.

    ``destination`` is always interpreted relative to ``archive_root``.  The
    source is never renamed, unlinked, chmodded, or otherwise modified.
    Existing destinations are accepted only when the external receipt proves
    they came from the same operation and their complete tree still matches.
    """

    operation_id = _validate_operation_id(operation_id)
    approved_manifest_hash = _validate_digest(
        approved_manifest_hash, field="approved_manifest_hash"
    )
    destination_parts = _validate_relative_path(destination, field="destination")
    destination_text = Path(*destination_parts).as_posix()
    source = _ensure_directory(source_epoch, create=False)
    manifest = build_archive_manifest(source, source_name=source_name)
    if not hmac.compare_digest(manifest.manifest_hash, approved_manifest_hash):
        raise ArchiveApprovalError(
            "approved archive manifest hash does not match current source: "
            f"approved {approved_manifest_hash}, current {manifest.manifest_hash}"
        )

    archive_candidate = _absolute_lexical(archive_root)
    destination_candidate = _join_confined(archive_candidate, destination_parts)
    if _path_is_within(destination_candidate, source):
        raise ArchivePathError("archive destination may not be inside the source epoch")
    archive = _ensure_directory(archive_candidate, create=True)
    destination_path = _join_confined(archive, destination_parts)

    receipt_relative = _receipt_relative_path(destination_text)
    receipt_path = archive.joinpath(*PurePath(receipt_relative).parts)

    with _root_lock(archive, _ARCHIVE_LOCK):
        _ensure_relative_directories(archive, destination_parts[:-1])
        _ensure_relative_directories(archive, (_ARCHIVE_RECEIPTS_DIR,))
        existing_receipt = _read_receipt(receipt_path)
        destination_info = _lstat_optional(destination_path)

        if existing_receipt is None and destination_info is not None:
            if stat.S_ISLNK(destination_info.st_mode):
                raise ArchiveSymlinkError(
                    f"symbolic-link archive destination rejected: {destination_path}"
                )
            raise ArchiveCollisionError(
                f"archive destination exists without its operation receipt: {destination_path}"
            )

        if existing_receipt is not None:
            receipt_status = _assert_matching_receipt(
                existing_receipt,
                operation_id=operation_id,
                destination=destination_text,
                manifest=manifest,
                path=receipt_path,
            )
            if destination_info is not None:
                if stat.S_ISLNK(destination_info.st_mode):
                    raise ArchiveSymlinkError(
                        f"symbolic-link archive destination rejected: {destination_path}"
                    )
                if not stat.S_ISDIR(destination_info.st_mode):
                    raise ArchiveCollisionError(
                        f"archive destination is not a directory: {destination_path}"
                    )
                verify_archive_tree(destination_path, manifest)
                if receipt_status == "prepared":
                    committed = _receipt_payload(
                        operation_id=operation_id,
                        destination=destination_text,
                        manifest=manifest,
                        status_value="committed",
                    )
                    _atomic_replace_bytes(
                        receipt_path, canonical_json_bytes(committed), root=archive
                    )
                return ArchiveReceipt(
                    operation_id=operation_id,
                    destination=destination_text,
                    receipt_path=receipt_relative,
                    manifest=manifest,
                    idempotent_replay=True,
                )
            if receipt_status == "committed":
                raise ArchiveIntegrityError(
                    f"committed archive destination is missing: {destination_path}"
                )
        else:
            prepared = _receipt_payload(
                operation_id=operation_id,
                destination=destination_text,
                manifest=manifest,
                status_value="prepared",
            )
            _atomic_replace_bytes(receipt_path, canonical_json_bytes(prepared), root=archive)

        # Re-hash after receipt preparation so a changed source cannot be
        # published under the already-approved intent.
        if build_archive_manifest(source, source_name=manifest.source_name) != manifest:
            raise ArchiveIntegrityError("source epoch changed after manifest approval")

        staging_root = _ensure_relative_directories(archive, (_ARCHIVE_STAGING_DIR,))
        stage = staging_root / uuid.uuid4().hex
        try:
            os.mkdir(stage, 0o755)
        except OSError as exc:
            raise ArchiveIntegrityError(f"cannot create archive staging directory: {exc}") from exc

        for relative_directory in manifest.directories:
            parts = tuple(PurePath(relative_directory).parts)
            _ensure_relative_directories(stage, parts)
        for item in manifest.files:
            parts = tuple(PurePath(item.path).parts)
            _ensure_relative_directories(stage, parts[:-1])
            _copy_manifest_file(source.joinpath(*parts), stage.joinpath(*parts), item)

        verify_archive_tree(stage, manifest)
        if build_archive_manifest(source, source_name=manifest.source_name) != manifest:
            raise ArchiveIntegrityError("source epoch changed during archive copy")
        _fsync_directory(stage)

        if _lstat_optional(destination_path) is not None:
            raise ArchiveCollisionError(
                f"archive destination appeared concurrently: {destination_path}"
            )
        try:
            os.rename(stage, destination_path)
        except OSError as exc:
            raise ArchiveCollisionError(
                f"cannot publish archive destination {destination_path}: {exc}"
            ) from exc
        _fsync_directory(destination_path.parent)
        verify_archive_tree(destination_path, manifest)

        committed = _receipt_payload(
            operation_id=operation_id,
            destination=destination_text,
            manifest=manifest,
            status_value="committed",
        )
        _atomic_replace_bytes(receipt_path, canonical_json_bytes(committed), root=archive)

        # A final comparison is the direct evidence that this copy-only
        # operation left the complete source package intact.
        if build_archive_manifest(source, source_name=manifest.source_name) != manifest:
            raise ArchiveIntegrityError("source epoch changed while finalizing archive receipt")

    return ArchiveReceipt(
        operation_id=operation_id,
        destination=destination_text,
        receipt_path=receipt_relative,
        manifest=manifest,
        idempotent_replay=False,
    )


def verify_existing_archive_copy(
    archive_root: Pathish,
    destination: Pathish,
    *,
    operation_id: str,
    manifest: ArchiveManifest,
) -> ArchiveReceipt:
    """Verify/recover a copy that published before workflow state committed.

    Unlike a new copy, this path intentionally does not re-hash the mutable
    source epoch.  Authority comes from the exact external operation receipt
    and byte-for-byte destination match to the already approved manifest.
    """

    operation_id = _validate_operation_id(operation_id)
    destination_parts = _validate_relative_path(destination, field="destination")
    destination_text = Path(*destination_parts).as_posix()
    archive = _ensure_directory(archive_root, create=False)
    destination_path = _join_confined(archive, destination_parts)
    receipt_relative = _receipt_relative_path(destination_text)
    receipt_path = archive.joinpath(*PurePath(receipt_relative).parts)
    with _root_lock(archive, _ARCHIVE_LOCK):
        receipt = _read_receipt(receipt_path)
        if receipt is None:
            raise ArchiveCollisionError(
                "no matching external archive receipt exists for interrupted recovery"
            )
        status_value = _assert_matching_receipt(
            receipt,
            operation_id=operation_id,
            destination=destination_text,
            manifest=manifest,
            path=receipt_path,
        )
        info = _lstat_optional(destination_path)
        if info is None:
            raise ArchiveIntegrityError(
                f"archive receipt exists but destination is missing: {destination_path}"
            )
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise ArchiveCollisionError(
                f"archive destination is not a safe directory: {destination_path}"
            )
        verify_archive_tree(destination_path, manifest)
        if status_value == "prepared":
            committed = _receipt_payload(
                operation_id=operation_id,
                destination=destination_text,
                manifest=manifest,
                status_value="committed",
            )
            _atomic_replace_bytes(
                receipt_path,
                canonical_json_bytes(committed),
                root=archive,
            )
    return ArchiveReceipt(
        operation_id=operation_id,
        destination=destination_text,
        receipt_path=receipt_relative,
        manifest=manifest,
        idempotent_replay=True,
    )


def _validate_brief_name(name: str) -> str:
    if not isinstance(name, str) or not name or len(name) > 240:
        raise ArchivePathError("library brief name must contain 1 to 240 characters")
    if PurePath(name).name != name or name in {".", ".."} or name.startswith("."):
        raise ArchivePathError("library brief name must be one visible filename")
    if any(ord(character) < 32 or ord(character) == 127 for character in name):
        raise ArchivePathError("library brief name may not contain control characters")
    if not name.lower().endswith(".md"):
        raise ArchivePathError("library brief name must end in .md")
    return name


def _escape_markdown_label(label: str) -> str:
    return label.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")


def _render_library_index(briefs: tuple[ArchiveFile, ...]) -> bytes:
    lines = [
        "# Field Brief Library",
        "",
        "_Generated from approved, byte-preserved field briefs. Archived process "
        "files are excluded._",
        "",
    ]
    if not briefs:
        lines.append("_No approved field briefs._")
    else:
        for brief in briefs:
            name = Path(brief.path).name
            label = _escape_markdown_label(Path(name).stem)
            target = quote(name, safe="-._~")
            lines.append(
                f"- [{label}](field-briefs/{target}) — `sha256:{brief.sha256}`"
            )
    return ("\n".join(lines) + "\n").encode("utf-8")


def _library_briefs(library_root: Path) -> tuple[ArchiveFile, ...]:
    field_briefs = _ensure_relative_directories(library_root, ("field-briefs",))
    try:
        entries = sorted(
            os.scandir(field_briefs), key=lambda item: (item.name.casefold(), item.name)
        )
    except OSError as exc:
        raise ArchiveIntegrityError(f"cannot scan field-brief library: {exc}") from exc
    briefs: list[ArchiveFile] = []
    for entry in entries:
        path = field_briefs / entry.name
        try:
            info = entry.stat(follow_symlinks=False)
        except OSError as exc:
            raise ArchiveIntegrityError(f"cannot inspect library entry {path}: {exc}") from exc
        if stat.S_ISLNK(info.st_mode):
            raise ArchiveSymlinkError(f"symbolic link in field-brief library rejected: {path}")
        if not stat.S_ISREG(info.st_mode):
            raise ArchiveSpecialFileError(f"non-file field-brief entry rejected: {path}")
        _validate_brief_name(entry.name)
        size, digest = _hash_regular_file(path)
        briefs.append(ArchiveFile(path=entry.name, size=size, sha256=digest))
    return tuple(briefs)


def _rebuild_library_index_locked(library_root: Path) -> LibraryIndexReceipt:
    briefs = _library_briefs(library_root)
    rendered = _render_library_index(briefs)
    index_path = library_root / "INDEX.md"
    _atomic_replace_bytes(index_path, rendered, root=library_root)
    return LibraryIndexReceipt(
        index_hash=sha256_bytes(rendered),
        brief_names=tuple(item.path for item in briefs),
    )


def rebuild_library_index(library_root: Pathish) -> LibraryIndexReceipt:
    """Regenerate ``INDEX.md`` only from byte-preserved field-brief files."""

    library = _ensure_directory(library_root, create=True)
    with _root_lock(library, _LIBRARY_LOCK):
        return _rebuild_library_index_locked(library)


def _library_receipt_payload(
    *,
    operation_id: str,
    destination: str,
    source_name: str,
    field_brief_hash: str,
    status_value: str,
) -> dict[str, object]:
    return {
        "destination": destination,
        "field_brief_hash": field_brief_hash,
        "format": _LIBRARY_PROMOTION_FORMAT,
        "operation_id": operation_id,
        "source_name": source_name,
        "status": status_value,
    }


def _assert_matching_library_receipt(
    receipt: Mapping[str, Any],
    *,
    expected: Mapping[str, object],
    path: Path,
) -> str:
    status_value = receipt.get("status")
    if (
        set(receipt) != set(expected)
        or any(receipt.get(key) != value for key, value in expected.items() if key != "status")
        or status_value not in {"prepared", "committed"}
    ):
        raise ArchiveCollisionError(
            f"library destination is reserved by a different promotion intent: {path}"
        )
    assert isinstance(status_value, str)
    return status_value


def promote_field_brief(
    source_epoch: Pathish,
    library_root: Pathish,
    library_name: str,
    *,
    operation_id: str,
    approved_field_brief_hash: str,
) -> FieldBriefPromotionReceipt:
    """Copy an approved ``FIELD_BRIEF.md`` byte-for-byte into the library."""

    operation_id = _validate_operation_id(operation_id)
    approved = _validate_digest(
        approved_field_brief_hash, field="approved_field_brief_hash"
    )
    library_name = _validate_brief_name(library_name)
    source = _ensure_directory(source_epoch, create=False)
    source_name = _validate_source_name(source.name)
    source_brief = source / "FIELD_BRIEF.md"
    source_data = _read_regular_bytes(source_brief)
    source_hash = sha256_bytes(source_data)
    if not hmac.compare_digest(source_hash, approved):
        raise ArchiveApprovalError(
            "approved field-brief hash does not match current FIELD_BRIEF.md: "
            f"approved {approved}, current {source_hash}"
        )

    library_candidate = _absolute_lexical(library_root)
    destination_candidate = library_candidate / "field-briefs" / library_name
    if _path_is_within(destination_candidate, source):
        raise ArchivePathError("library destination may not be inside the source epoch")
    library = _ensure_directory(library_candidate, create=True)
    destination_text = f"field-briefs/{library_name}"
    receipt_relative = (
        f"{_LIBRARY_RECEIPTS_DIR}/"
        f"{sha256_bytes(destination_text.encode('utf-8'))}.json"
    )
    receipt_path = library.joinpath(*PurePath(receipt_relative).parts)

    with _root_lock(library, _LIBRARY_LOCK):
        field_briefs = _ensure_relative_directories(library, ("field-briefs",))
        _ensure_relative_directories(library, (_LIBRARY_RECEIPTS_DIR,))
        destination = field_briefs / library_name
        expected_receipt = _library_receipt_payload(
            operation_id=operation_id,
            destination=destination_text,
            source_name=source_name,
            field_brief_hash=source_hash,
            status_value="prepared",
        )
        existing_receipt = _read_receipt(receipt_path)
        existing = _lstat_optional(destination)
        replayed = False
        if existing_receipt is None and existing is not None:
            _assert_regular_stat(existing, destination)
            existing_hash = sha256_bytes(_read_regular_bytes(destination))
            if not hmac.compare_digest(existing_hash, source_hash):
                raise ArchiveCollisionError(
                    f"library destination contains different bytes: {destination}"
                )
            raise ArchiveCollisionError(
                f"library destination exists without a matching promotion receipt: {destination}"
            )
        if existing_receipt is not None:
            status_value = _assert_matching_library_receipt(
                existing_receipt,
                expected=expected_receipt,
                path=receipt_path,
            )
            replayed = True
            if existing is None and status_value == "committed":
                raise ArchiveIntegrityError(
                    f"committed library promotion is missing its destination: {destination}"
                )
        else:
            _atomic_create_bytes(
                receipt_path,
                canonical_json_bytes(expected_receipt),
                root=library,
            )

        if existing is None:
            _atomic_create_bytes(destination, source_data, root=library)
        else:
            _assert_regular_stat(existing, destination)
            existing_hash = sha256_bytes(_read_regular_bytes(destination))
            if not hmac.compare_digest(existing_hash, source_hash):
                raise ArchiveCollisionError(
                    f"library destination contains different bytes: {destination}"
                )

        promoted_hash = sha256_bytes(_read_regular_bytes(destination))
        if not hmac.compare_digest(promoted_hash, source_hash):
            raise ArchiveIntegrityError("promoted field brief is not byte-identical")
        if not hmac.compare_digest(
            sha256_bytes(_read_regular_bytes(source_brief)), source_hash
        ):
            raise ArchiveIntegrityError("source field brief changed during promotion")
        index_receipt = _rebuild_library_index_locked(library)
        committed_receipt = _library_receipt_payload(
            operation_id=operation_id,
            destination=destination_text,
            source_name=source_name,
            field_brief_hash=source_hash,
            status_value="committed",
        )
        _atomic_replace_bytes(
            receipt_path,
            canonical_json_bytes(committed_receipt),
            root=library,
        )

    return FieldBriefPromotionReceipt(
        operation_id=operation_id,
        destination=destination_text,
        field_brief_hash=source_hash,
        index=index_receipt,
        idempotent_replay=replayed,
        receipt_path=receipt_relative,
    )


__all__ = [
    "ArchiveApprovalError",
    "ArchiveCollisionError",
    "ArchiveError",
    "ArchiveFile",
    "ArchiveIntegrityError",
    "ArchiveManifest",
    "ArchivePathError",
    "ArchiveReceipt",
    "ArchiveSpecialFileError",
    "ArchiveSymlinkError",
    "FieldBriefPromotionReceipt",
    "LibraryIndexReceipt",
    "build_archive_manifest",
    "archive_manifest_from_dict",
    "copy_epoch_archive",
    "promote_field_brief",
    "rebuild_library_index",
    "verify_archive_tree",
    "verify_existing_archive_copy",
]
