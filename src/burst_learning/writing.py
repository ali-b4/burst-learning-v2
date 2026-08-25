"""Constrained writing-capstone workspace and receipt validation.

The deterministic core does not launch a writing model.  A host may give an
adapter this narrow workspace capability (or provide a stronger OS sandbox),
then submit a hash-bound receipt.  Arbitrary subprocess execution is absent by
design; hosts that cannot enforce a real sandbox must keep it disabled.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import os
from pathlib import Path
import stat
from typing import Any, Mapping, Sequence

from .store import (
    AtomicWriteError,
    PathConfinementError,
    UnsafeSymlinkError,
    atomic_write_bytes,
    canonical_json_hash,
    resolve_confined_path,
    sha256_bytes,
)


class WritingPolicyError(ValueError):
    def __init__(self, issues: Sequence[str] | str) -> None:
        self.issues = (issues,) if isinstance(issues, str) else tuple(issues)
        super().__init__("; ".join(self.issues))


@dataclass(frozen=True, slots=True)
class ArtifactFile:
    path: str
    sha256: str
    size: int


@dataclass(frozen=True, slots=True)
class WritingValidation:
    passed: bool
    issues: tuple[str, ...]
    receipt_hash: str
    final_file: ArtifactFile | None


class ArtifactWorkspace:
    """A capability exposing only confined file operations under artifact/."""

    def __init__(self, epoch_root: str | os.PathLike[str]) -> None:
        self.epoch_root = Path(epoch_root).absolute()
        self.root = resolve_confined_path(self.epoch_root, "artifact")
        self._ensure_root()

    def _ensure_root(self) -> None:
        if self.root.exists():
            info = os.lstat(self.root)
            if stat.S_ISLNK(info.st_mode):
                raise UnsafeSymlinkError(f"artifact root may not be a symlink: {self.root}")
            if not stat.S_ISDIR(info.st_mode):
                raise PathConfinementError(f"artifact root is not a directory: {self.root}")
        else:
            self.root.mkdir(mode=0o700)
        resolved = self.root.resolve(strict=True)
        if resolved != self.root:
            raise UnsafeSymlinkError(f"artifact root contains a symlink: {self.root}")

    def path(self, relative: str, *, must_exist: bool = False) -> Path:
        if not isinstance(relative, str) or not relative or relative.startswith("/"):
            raise PathConfinementError("artifact path must be a non-empty relative path")
        return resolve_confined_path(self.root, relative, must_exist=must_exist)

    def write_bytes(self, relative: str, data: bytes) -> ArtifactFile:
        if not isinstance(data, bytes):
            raise TypeError("artifact data must be bytes")
        destination = self.path(relative)
        parent = destination.parent
        self._mkdirs(parent)
        digest = atomic_write_bytes(destination, data, root=self.root, mode=0o600)
        return ArtifactFile(relative, digest, len(data))

    def write_text(self, relative: str, text: str) -> ArtifactFile:
        if not isinstance(text, str):
            raise TypeError("artifact text must be str")
        return self.write_bytes(relative, text.encode("utf-8"))

    def read_bytes(self, relative: str) -> bytes:
        path = self.path(relative, must_exist=True)
        info = os.lstat(path)
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            raise PathConfinementError(f"artifact is not a regular file: {relative}")
        try:
            flags = os.O_RDONLY
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            fd = os.open(path, flags)
            try:
                opened = os.fstat(fd)
                if not stat.S_ISREG(opened.st_mode):
                    raise PathConfinementError(
                        f"artifact is not a regular file: {relative}"
                    )
                chunks: list[bytes] = []
                while True:
                    chunk = os.read(fd, 1024 * 1024)
                    if not chunk:
                        break
                    chunks.append(chunk)
                finished = os.fstat(fd)
                data = b"".join(chunks)
                if (
                    opened.st_dev != finished.st_dev
                    or opened.st_ino != finished.st_ino
                    or opened.st_size != finished.st_size
                    or len(data) != finished.st_size
                ):
                    raise AtomicWriteError(
                        f"artifact changed while reading: {relative}"
                    )
                return data
            finally:
                os.close(fd)
        except OSError as exc:
            raise AtomicWriteError(f"cannot read artifact {relative}: {exc}") from exc

    def manifest(self) -> tuple[ArtifactFile, ...]:
        files: list[ArtifactFile] = []
        for directory, names, filenames in os.walk(self.root, followlinks=False):
            directory_path = Path(directory)
            for name in names:
                child = directory_path / name
                if stat.S_ISLNK(os.lstat(child).st_mode):
                    raise UnsafeSymlinkError(f"artifact tree contains symlink: {child}")
            for name in filenames:
                path = directory_path / name
                info = os.lstat(path)
                if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
                    raise PathConfinementError(f"unsafe artifact entry: {path}")
                relative = path.relative_to(self.root).as_posix()
                data = self.read_bytes(relative)
                files.append(ArtifactFile(relative, sha256_bytes(data), len(data)))
        return tuple(sorted(files, key=lambda item: item.path))

    def _mkdirs(self, directory: Path) -> None:
        relative_parts = directory.relative_to(self.root).parts
        current = self.root
        for part in relative_parts:
            current = current / part
            if current.exists():
                info = os.lstat(current)
                if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
                    raise UnsafeSymlinkError(f"unsafe artifact parent: {current}")
            else:
                current.mkdir(mode=0o700)


def validate_writing_receipt(
    contract: Mapping[str, Any],
    receipt: Mapping[str, Any],
    *,
    workspace: ArtifactWorkspace,
) -> WritingValidation:
    """Validate the one writing deliverable against its exact contract."""

    contract_data = _object(contract, "contract")
    receipt_data = _object(receipt, "receipt")
    contract_required = {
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
    receipt_required = {
        "contract_hash",
        "final_path",
        "final_hash",
        "status",
        "claims",
        "acceptance_results",
        "authorship",
        "provider_incidents",
        "reviewed_at",
    }
    if set(contract_data) != contract_required:
        raise WritingPolicyError(
            f"writing contract fields must be exactly {sorted(contract_required)!r}"
        )
    if set(receipt_data) != receipt_required:
        raise WritingPolicyError(
            f"writing receipt fields must be exactly {sorted(receipt_required)!r}"
        )
    if contract_data["kind"] != "writing":
        raise WritingPolicyError("MVP writing validator received a non-writing contract")
    if contract_data["thesis_owner"] != "ali":
        raise WritingPolicyError("Ali must own the thesis and private judgments")
    if contract_data["artifact_path"] != "artifact/":
        raise WritingPolicyError("contract artifact_path must be artifact/")
    if receipt_data["contract_hash"] != canonical_json_hash(contract_data):
        raise WritingPolicyError("writing receipt is bound to a different contract")

    issues: list[str] = []
    status = _text(receipt_data["status"], "status")
    if status not in {"pass", "revise", "accepted_gaps", "killed_thesis", "blocked"}:
        raise WritingPolicyError(f"unsupported writing status: {status!r}")
    final_path = receipt_data["final_path"]
    final_file: ArtifactFile | None = None
    if final_path is not None:
        relative = _text(final_path, "final_path")
        try:
            content = workspace.read_bytes(relative)
        except (OSError, PathConfinementError, AtomicWriteError) as exc:
            issues.append(f"final artifact is unavailable: {exc}")
        else:
            final_file = ArtifactFile(relative, sha256_bytes(content), len(content))
            if receipt_data["final_hash"] != final_file.sha256:
                issues.append("final artifact hash does not match the receipt")
    elif receipt_data["final_hash"] is not None:
        raise WritingPolicyError("final_hash must be null when final_path is null")

    if status in {"pass", "accepted_gaps"} and final_file is None:
        issues.append("a successful writing outcome requires a real final document")

    claims = _array_of_objects(receipt_data["claims"], "claims")
    for index, claim in enumerate(claims):
        expected = {"text", "classification", "load_bearing", "citation_refs"}
        if set(claim) != expected:
            raise WritingPolicyError(f"claims[{index}] fields must be exactly {sorted(expected)!r}")
        _text(claim["text"], f"claims[{index}].text")
        classification = _text(claim["classification"], f"claims[{index}].classification")
        if classification not in {"sourced", "ali_thesis", "inference"}:
            raise WritingPolicyError(f"invalid claim classification: {classification!r}")
        load_bearing = claim["load_bearing"]
        if not isinstance(load_bearing, bool):
            raise WritingPolicyError("claim load_bearing must be boolean")
        citations = _texts(claim["citation_refs"], f"claims[{index}].citation_refs", empty=True)
        if load_bearing and classification == "sourced" and not citations:
            issues.append(f"load-bearing sourced claim {index + 1} has no citation")
        if classification in {"ali_thesis", "inference"} and citations:
            # Citations may inform a thesis, but must not relabel its ownership.
            pass

    criteria = _texts(contract_data["acceptance_criteria"], "acceptance_criteria")
    results = _object(receipt_data["acceptance_results"], "acceptance_results")
    if set(results) != set(criteria):
        issues.append("acceptance results do not cover the exact approved criteria")
    elif status == "pass" and not all(value is True for value in results.values()):
        issues.append("writing status is pass while an acceptance criterion failed")

    authorship = _object(receipt_data["authorship"], "authorship")
    if set(authorship) != {"thesis_chosen_by", "first_draft_generated_by_ai", "ali_final_voice_approved"}:
        raise WritingPolicyError("authorship receipt has unexpected fields")
    if authorship["thesis_chosen_by"] != "ali":
        issues.append("receipt does not preserve Ali's thesis ownership")
    generated = authorship["first_draft_generated_by_ai"]
    if not isinstance(generated, bool):
        raise WritingPolicyError("first_draft_generated_by_ai must be boolean")
    if generated and contract_data["allow_ai_first_draft"] is not True:
        issues.append("AI first draft was not explicitly opted into by the contract")
    if status in {"pass", "accepted_gaps"} and authorship["ali_final_voice_approved"] is not True:
        issues.append("Ali has not approved the final voice")

    incidents = _texts(receipt_data["provider_incidents"], "provider_incidents", empty=True)
    if status == "blocked" and not incidents:
        issues.append("blocked provider outcome has no incident explanation")
    if status == "killed_thesis" and final_file is None:
        # A decision memo is still a useful, honest writing artifact.
        issues.append("killed thesis requires a supported decision document")

    reviewed_at = _text(receipt_data["reviewed_at"], "reviewed_at")
    try:
        reviewed_time = datetime.fromisoformat(reviewed_at.replace("Z", "+00:00"))
    except ValueError as exc:
        raise WritingPolicyError("reviewed_at must be an ISO-8601 timestamp") from exc
    if reviewed_time.tzinfo is None or reviewed_time.utcoffset() is None:
        raise WritingPolicyError("reviewed_at must include a timezone")
    reviewed_time.astimezone(UTC)

    return WritingValidation(
        passed=not issues,
        issues=tuple(issues),
        receipt_hash=canonical_json_hash(receipt_data),
        final_file=final_file,
    )


def _object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, Mapping) or any(not isinstance(key, str) for key in value):
        raise WritingPolicyError(f"{label} must be an object")
    return dict(value)


def _array_of_objects(value: Any, label: str) -> tuple[dict[str, Any], ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise WritingPolicyError(f"{label} must be an array")
    return tuple(_object(item, f"{label}[]") for item in value)


def _texts(value: Any, label: str, *, empty: bool = False) -> tuple[str, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise WritingPolicyError(f"{label} must be an array of text")
    result = tuple(_text(item, f"{label}[]") for item in value)
    if not result and not empty:
        raise WritingPolicyError(f"{label} must not be empty")
    if len(result) != len(set(result)):
        raise WritingPolicyError(f"{label} must not contain duplicates")
    return result


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise WritingPolicyError(f"{label} must be non-empty text")
    return value
