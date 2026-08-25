"""Strict, byte-preserving support for the learner-facing ``LEARN.md``.

``LEARN.md`` is unusual: most of it is a deterministic projection owned by
the workflow core, while two blocks are edited directly by the learner.  A
normal Markdown parser is the wrong boundary for that contract because it can
normalise newlines or Unicode.  This module therefore parses the ownership
comments directly from bytes and never decodes learner-owned content.

The renderer accepts a *complete* mapping of managed block names to Markdown
bodies.  It replaces only the bytes between managed marker lines.  Everything
else, including every byte between user marker lines, is copied from the
latest verified input.  Callers can pass the result's ``rendered_learn``
directly to :class:`burst_learning.transactions.TransactionCoordinator`.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Final, TypeAlias


ManagedBody: TypeAlias = str | bytes

REQUIRED_MANAGED_REGIONS: Final[tuple[str, ...]] = (
    "TITLE",
    "STATUS",
    "SCOPE",
    "ROADMAP",
    "CURRENT_PHASE",
    "QUESTIONS_HEADING",
    "HERMES_REVIEW",
    "REVIEWED_PHASES",
    "CAPSTONE",
    "CLOSEOUT",
)
REQUIRED_USER_REGIONS: Final[tuple[str, ...]] = ("WORK", "QUESTIONS")

_MARKER_LIKE_RE: Final = re.compile(rb"<!--[ \t]*BL\b")
_MARKER_RE: Final = re.compile(
    rb"<!-- BL:(MANAGED|USER):([A-Z_]+):(START|END)"
    rb"(?: phase=([a-z0-9_-]+))? -->"
)
_PHASE_ID_RE: Final = re.compile(r"^[a-z0-9][a-z0-9_-]{0,159}$")
_SHA256_RE: Final = re.compile(r"^[0-9a-f]{64}$")


class LearnFileError(RuntimeError):
    """Base class for deterministic ``LEARN.md`` failures."""


class LearnFileFormatError(LearnFileError, ValueError):
    """The ownership layout cannot safely be interpreted."""


class MalformedMarkerError(LearnFileFormatError):
    """A Burst Learning-looking marker does not match the exact grammar."""


class MissingMarkerError(LearnFileFormatError):
    """A required region or one edge of a region is absent."""


class DuplicateMarkerError(LearnFileFormatError):
    """An ownership region appears more than once."""


class NestedMarkerError(LearnFileFormatError):
    """A region starts before the preceding region ends."""


class MismatchedMarkerError(LearnFileFormatError):
    """A closing marker does not close the currently open region."""


class UnexpectedMarkerError(LearnFileFormatError):
    """A well-formed marker is outside the closed template contract."""


class ManagedContentError(LearnFileError, ValueError):
    """Managed content cannot be rendered safely or canonically."""


class LearnFileConflictError(LearnFileError):
    """The caller's optimistic view of ``LEARN.md`` is stale."""


class StaleLearnFileError(LearnFileConflictError):
    """The complete file hash differs from the caller's expected hash."""

    def __init__(self, expected_hash: str, observed_hash: str) -> None:
        self.expected_hash = expected_hash
        self.observed_hash = observed_hash
        super().__init__(
            "stale LEARN.md bytes: "
            f"expected complete hash {expected_hash}, observed {observed_hash}"
        )


class StaleLearnerBlocksError(LearnFileConflictError):
    """One or more learner block hashes differ from expected state."""

    def __init__(self, comparison: "LearnComparison") -> None:
        self.comparison = comparison
        details: list[str] = []
        if comparison.changed_block_ids:
            details.append("changed=" + ",".join(comparison.changed_block_ids))
        if comparison.missing_block_ids:
            details.append("missing=" + ",".join(comparison.missing_block_ids))
        if comparison.unexpected_block_ids:
            details.append(
                "unexpected=" + ",".join(comparison.unexpected_block_ids)
            )
        super().__init__(
            "stale learner blocks" + (": " + "; ".join(details) if details else "")
        )


class Owner(str, Enum):
    """The two ownership classes understood by the renderer."""

    MANAGED = "MANAGED"
    USER = "USER"


@dataclass(frozen=True, slots=True, order=True)
class RegionKey:
    """Stable identity carried by a matching ownership-marker pair."""

    owner: Owner
    name: str
    phase_id: str | None = None

    @property
    def learner_block_id(self) -> str:
        """Return the state key used for a learner-owned block hash."""

        if self.owner is not Owner.USER or self.phase_id is None:
            raise ValueError("only user regions have learner block IDs")
        return f"{self.name.lower()}-{self.phase_id}"


@dataclass(frozen=True, slots=True)
class OwnershipRegion:
    """Byte offsets and exact content for one nonnested region.

    ``content_start`` is immediately after the opening marker's physical line
    ending.  ``content_end`` is the first byte of the closing marker line.
    Consequently ``content`` is exactly what the learner or renderer owns;
    neither marker nor its boundary line ending is included.
    """

    key: RegionKey
    start_marker_start: int
    start_marker_end: int
    content_start: int
    content_end: int
    end_marker_start: int
    end_marker_end: int
    content: bytes


@dataclass(frozen=True, slots=True)
class ParsedLearnFile:
    """A fully validated ownership layout and its byte-level evidence."""

    source_bytes: bytes
    learn_file_hash: str
    phase_id: str
    regions: tuple[OwnershipRegion, ...]
    managed_regions: Mapping[str, OwnershipRegion]
    user_regions: Mapping[str, OwnershipRegion]
    learner_blocks: Mapping[str, bytes]
    learner_block_hashes: Mapping[str, str]

    @property
    def file_hash(self) -> str:
        """Compatibility shorthand for ``learn_file_hash``."""

        return self.learn_file_hash

    @property
    def user_blocks(self) -> Mapping[str, bytes]:
        return self.learner_blocks

    @property
    def user_block_hashes(self) -> Mapping[str, str]:
        return self.learner_block_hashes


@dataclass(frozen=True, slots=True)
class LearnSnapshot:
    """The concurrency evidence recorded by learner-edit synchronization."""

    learn_file_hash: str
    phase_id: str
    learner_blocks: Mapping[str, bytes]
    learner_block_hashes: Mapping[str, str]

    @property
    def file_hash(self) -> str:
        return self.learn_file_hash

    @property
    def user_blocks(self) -> Mapping[str, bytes]:
        return self.learner_blocks

    @property
    def user_block_hashes(self) -> Mapping[str, str]:
        return self.learner_block_hashes


@dataclass(frozen=True, slots=True)
class LearnComparison:
    """A non-mutating comparison between observed and expected evidence."""

    observed_learn_hash: str
    expected_learn_hash: str | None
    file_hash_matches: bool | None
    observed_learner_block_hashes: Mapping[str, str]
    expected_learner_block_hashes: Mapping[str, str] | None
    unchanged_block_ids: tuple[str, ...]
    changed_block_ids: tuple[str, ...]
    missing_block_ids: tuple[str, ...]
    unexpected_block_ids: tuple[str, ...]

    @property
    def learner_blocks_match(self) -> bool | None:
        if self.expected_learner_block_hashes is None:
            return None
        return not (
            self.changed_block_ids
            or self.missing_block_ids
            or self.unexpected_block_ids
        )

    @property
    def matches(self) -> bool:
        """Whether every expectation supplied by the caller matches."""

        return self.file_hash_matches is not False and self.learner_blocks_match is not False


@dataclass(frozen=True, slots=True)
class LearnerEditSync:
    """Latest exact learner bytes and the delta from previously stored hashes."""

    learn_file_hash: str
    phase_id: str
    learner_blocks: Mapping[str, bytes]
    learner_block_hashes: Mapping[str, str]
    unchanged_block_ids: tuple[str, ...]
    changed_block_ids: tuple[str, ...]
    removed_block_ids: tuple[str, ...]

    @property
    def file_hash(self) -> str:
        return self.learn_file_hash

    @property
    def user_blocks(self) -> Mapping[str, bytes]:
        return self.learner_blocks

    @property
    def user_block_hashes(self) -> Mapping[str, str]:
        return self.learner_block_hashes


@dataclass(frozen=True, slots=True)
class RenderResult:
    """Deterministic rendered bytes and hashes for a two-file transaction."""

    rendered_learn: bytes
    source_learn_hash: str
    learn_file_hash: str
    phase_id: str
    learner_blocks: Mapping[str, bytes]
    learner_block_hashes: Mapping[str, str]
    managed_block_hashes: Mapping[str, str]

    @property
    def rendered(self) -> bytes:
        return self.rendered_learn

    @property
    def file_hash(self) -> str:
        return self.learn_file_hash

    @property
    def user_blocks(self) -> Mapping[str, bytes]:
        return self.learner_blocks

    @property
    def user_block_hashes(self) -> Mapping[str, str]:
        return self.learner_block_hashes


@dataclass(frozen=True, slots=True)
class _OpenMarker:
    key: RegionKey
    marker_start: int
    marker_end: int
    content_start: int


def sha256_bytes(value: bytes) -> str:
    """Return the lowercase SHA-256 digest used by the learner-file contract."""

    if not isinstance(value, bytes):
        raise TypeError("value must be bytes")
    return hashlib.sha256(value).hexdigest()


def parse_learn_file(
    data: bytes,
    *,
    expected_phase_id: str | None = None,
) -> ParsedLearnFile:
    """Parse and validate the closed, nonnested ``LEARN.md`` marker layout.

    Parsing is performed on bytes.  Lines that contain the reserved
    ``<!-- BL:`` prefix must be exact marker lines; near-miss comments are not
    treated as harmless prose.  The two user regions must carry one identical
    phase ID, but that ID is discovered from the file rather than assumed to
    be ``p1``.
    """

    if not isinstance(data, bytes):
        raise TypeError("data must be bytes")
    if expected_phase_id is not None:
        _validate_phase_id(expected_phase_id, "expected_phase_id")

    regions: list[OwnershipRegion] = []
    started: set[RegionKey] = set()
    open_marker: _OpenMarker | None = None

    for line_start, marker_line, line_end in _physical_lines(data):
        if _MARKER_LIKE_RE.search(marker_line) is None:
            continue
        match = _MARKER_RE.fullmatch(marker_line)
        if match is None:
            preview = marker_line.decode("utf-8", errors="backslashreplace")
            raise MalformedMarkerError(
                f"malformed ownership marker at byte {line_start}: {preview!r}"
            )

        raw_owner, raw_name, raw_edge, raw_phase = match.groups()
        owner = Owner(raw_owner.decode("ascii"))
        name = raw_name.decode("ascii")
        edge = raw_edge.decode("ascii")
        phase_id = raw_phase.decode("ascii") if raw_phase is not None else None

        if owner is Owner.MANAGED and phase_id is not None:
            raise MalformedMarkerError(
                f"managed marker {name!r} must not carry a phase ID"
            )
        if owner is Owner.USER and phase_id is None:
            raise MalformedMarkerError(
                f"user marker {name!r} must carry a phase ID"
            )
        key = RegionKey(owner=owner, name=name, phase_id=phase_id)
        marker_end = line_start + len(marker_line)

        if edge == "START":
            if open_marker is not None:
                raise NestedMarkerError(
                    f"nested ownership region {key!r} inside {open_marker.key!r}"
                )
            if key in started:
                raise DuplicateMarkerError(f"duplicate ownership region {key!r}")
            started.add(key)
            open_marker = _OpenMarker(
                key=key,
                marker_start=line_start,
                marker_end=marker_end,
                content_start=line_end,
            )
            continue

        if open_marker is None:
            raise MismatchedMarkerError(
                f"closing marker {key!r} has no corresponding start marker"
            )
        if key != open_marker.key:
            raise MismatchedMarkerError(
                f"closing marker {key!r} does not match open region "
                f"{open_marker.key!r}"
            )
        regions.append(
            OwnershipRegion(
                key=key,
                start_marker_start=open_marker.marker_start,
                start_marker_end=open_marker.marker_end,
                content_start=open_marker.content_start,
                content_end=line_start,
                end_marker_start=line_start,
                end_marker_end=marker_end,
                content=data[open_marker.content_start:line_start],
            )
        )
        open_marker = None

    if open_marker is not None:
        raise MissingMarkerError(
            f"region {open_marker.key!r} is missing its closing marker"
        )

    managed_regions, user_regions, phase_id = _validate_closed_layout(regions)
    if expected_phase_id is not None and phase_id != expected_phase_id:
        raise LearnFileFormatError(
            f"learner regions belong to phase {phase_id!r}, "
            f"expected {expected_phase_id!r}"
        )

    learner_blocks = {
        region.key.learner_block_id: region.content
        for region in user_regions.values()
    }
    learner_hashes = {
        block_id: sha256_bytes(content)
        for block_id, content in learner_blocks.items()
    }
    return ParsedLearnFile(
        source_bytes=data,
        learn_file_hash=sha256_bytes(data),
        phase_id=phase_id,
        regions=tuple(regions),
        managed_regions=_proxy(managed_regions),
        user_regions=_proxy(user_regions),
        learner_blocks=_proxy(learner_blocks),
        learner_block_hashes=_proxy(learner_hashes),
    )


def snapshot_learn_file(
    data: bytes,
    *,
    expected_phase_id: str | None = None,
) -> LearnSnapshot:
    """Return exact file/block evidence after validating all markers."""

    parsed = parse_learn_file(data, expected_phase_id=expected_phase_id)
    return LearnSnapshot(
        learn_file_hash=parsed.learn_file_hash,
        phase_id=parsed.phase_id,
        learner_blocks=parsed.learner_blocks,
        learner_block_hashes=parsed.learner_block_hashes,
    )


def compare_learn_file(
    data: bytes,
    *,
    expected_learn_hash: str | None = None,
    expected_learner_block_hashes: Mapping[str, str] | None = None,
    expected_phase_id: str | None = None,
) -> LearnComparison:
    """Compare observed bytes with optimistic file and learner-block hashes.

    This helper never raises merely because an expectation is stale; callers
    can inspect ``matches``.  Invalid hashes and invalid ownership markers do
    raise because no safe comparison can be made from them.
    """

    parsed = parse_learn_file(data, expected_phase_id=expected_phase_id)
    expected_hash = (
        _validate_digest(expected_learn_hash, "expected_learn_hash")
        if expected_learn_hash is not None
        else None
    )
    expected_blocks = (
        _validate_hash_mapping(expected_learner_block_hashes)
        if expected_learner_block_hashes is not None
        else None
    )
    unchanged: tuple[str, ...] = ()
    changed: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()
    unexpected: tuple[str, ...] = ()
    if expected_blocks is not None:
        actual_keys = set(parsed.learner_block_hashes)
        expected_keys = set(expected_blocks)
        shared = actual_keys & expected_keys
        unchanged = tuple(
            sorted(
                key
                for key in shared
                if parsed.learner_block_hashes[key] == expected_blocks[key]
            )
        )
        changed = tuple(
            sorted(
                key
                for key in shared
                if parsed.learner_block_hashes[key] != expected_blocks[key]
            )
        )
        missing = tuple(sorted(expected_keys - actual_keys))
        unexpected = tuple(sorted(actual_keys - expected_keys))

    return LearnComparison(
        observed_learn_hash=parsed.learn_file_hash,
        expected_learn_hash=expected_hash,
        file_hash_matches=(
            parsed.learn_file_hash == expected_hash
            if expected_hash is not None
            else None
        ),
        observed_learner_block_hashes=parsed.learner_block_hashes,
        expected_learner_block_hashes=(
            _proxy(expected_blocks) if expected_blocks is not None else None
        ),
        unchanged_block_ids=unchanged,
        changed_block_ids=changed,
        missing_block_ids=missing,
        unexpected_block_ids=unexpected,
    )


def sync_learner_edits(
    data: bytes,
    *,
    expected_learn_hash: str,
    previous_learner_block_hashes: Mapping[str, str] | None = None,
    expected_phase_id: str | None = None,
) -> LearnerEditSync:
    """Validate one complete read and return hashes for a sync command.

    ``expected_learn_hash`` binds the caller's command to the exact bytes
    supplied here.  Previous learner hashes are comparison evidence only: a
    sync is specifically allowed to observe changed learner content.
    """

    parsed = parse_learn_file(data, expected_phase_id=expected_phase_id)
    expected_hash = _validate_digest(expected_learn_hash, "expected_learn_hash")
    if parsed.learn_file_hash != expected_hash:
        raise StaleLearnFileError(expected_hash, parsed.learn_file_hash)

    if previous_learner_block_hashes is None:
        unchanged: tuple[str, ...] = ()
        changed = tuple(sorted(parsed.learner_block_hashes))
        removed: tuple[str, ...] = ()
    else:
        comparison = compare_learn_file(
            data,
            expected_learner_block_hashes=previous_learner_block_hashes,
            expected_phase_id=expected_phase_id,
        )
        unchanged = comparison.unchanged_block_ids
        changed = tuple(
            sorted(
                set(comparison.changed_block_ids)
                | set(comparison.unexpected_block_ids)
            )
        )
        removed = comparison.missing_block_ids

    return LearnerEditSync(
        learn_file_hash=parsed.learn_file_hash,
        phase_id=parsed.phase_id,
        learner_blocks=parsed.learner_blocks,
        learner_block_hashes=parsed.learner_block_hashes,
        unchanged_block_ids=unchanged,
        changed_block_ids=changed,
        removed_block_ids=removed,
    )


def render_learn_file(
    current: bytes,
    managed_content: Mapping[str, ManagedBody],
    *,
    expected_learn_hash: str | None = None,
    expected_learner_block_hashes: Mapping[str, str] | None = None,
    expected_phase_id: str | None = None,
) -> RenderResult:
    """Replace all managed bodies while carrying user bodies forward exactly.

    Managed values are UTF-8 Markdown bodies without ownership comments.
    Their line endings are canonicalised to LF, surrounding blank lines are
    removed, and nonempty blocks receive exactly one final LF.  Mapping order
    is irrelevant; keys must exactly equal ``REQUIRED_MANAGED_REGIONS``.
    """

    parsed = parse_learn_file(current, expected_phase_id=expected_phase_id)
    if expected_learn_hash is not None:
        expected_hash = _validate_digest(expected_learn_hash, "expected_learn_hash")
        if parsed.learn_file_hash != expected_hash:
            raise StaleLearnFileError(expected_hash, parsed.learn_file_hash)

    if expected_learner_block_hashes is not None:
        comparison = compare_learn_file(
            current,
            expected_learner_block_hashes=expected_learner_block_hashes,
            expected_phase_id=expected_phase_id,
        )
        if comparison.learner_blocks_match is not True:
            raise StaleLearnerBlocksError(comparison)

    canonical_managed = _canonical_managed_mapping(managed_content)
    replacements = sorted(
        (
            region.content_start,
            region.content_end,
            canonical_managed[name],
        )
        for name, region in parsed.managed_regions.items()
    )
    chunks: list[bytes] = []
    cursor = 0
    for content_start, content_end, replacement in replacements:
        chunks.append(current[cursor:content_start])
        chunks.append(replacement)
        cursor = content_end
    chunks.append(current[cursor:])
    rendered = b"".join(chunks)

    # Reparse the product as a defense against future grammar/content changes,
    # then prove the byte-preservation invariant rather than assuming splicing
    # got it right.
    product = parse_learn_file(rendered, expected_phase_id=parsed.phase_id)
    if dict(product.learner_blocks) != dict(parsed.learner_blocks):  # pragma: no cover
        raise LearnFileError("internal renderer error: learner bytes changed")

    managed_hashes = {
        name: sha256_bytes(region.content)
        for name, region in product.managed_regions.items()
    }
    return RenderResult(
        rendered_learn=rendered,
        source_learn_hash=parsed.learn_file_hash,
        learn_file_hash=product.learn_file_hash,
        phase_id=product.phase_id,
        learner_blocks=product.learner_blocks,
        learner_block_hashes=product.learner_block_hashes,
        managed_block_hashes=_proxy(managed_hashes),
    )


def _validate_closed_layout(
    regions: list[OwnershipRegion],
) -> tuple[dict[str, OwnershipRegion], dict[str, OwnershipRegion], str]:
    managed: dict[str, OwnershipRegion] = {}
    user: dict[str, OwnershipRegion] = {}
    for region in regions:
        destination = managed if region.key.owner is Owner.MANAGED else user
        if region.key.name in destination:
            # This also rejects two same-name user regions carrying different
            # phase IDs, which would otherwise evade exact-key duplication.
            raise DuplicateMarkerError(
                f"duplicate {region.key.owner.value.lower()} region name "
                f"{region.key.name!r}"
            )
        destination[region.key.name] = region

    required_managed = set(REQUIRED_MANAGED_REGIONS)
    required_user = set(REQUIRED_USER_REGIONS)
    actual_managed = set(managed)
    actual_user = set(user)
    missing_managed = required_managed - actual_managed
    missing_user = required_user - actual_user
    if missing_managed or missing_user:
        details: list[str] = []
        if missing_managed:
            details.append("managed=" + ",".join(sorted(missing_managed)))
        if missing_user:
            details.append("user=" + ",".join(sorted(missing_user)))
        raise MissingMarkerError("missing required regions: " + "; ".join(details))
    extra_managed = actual_managed - required_managed
    extra_user = actual_user - required_user
    if extra_managed or extra_user:
        details = []
        if extra_managed:
            details.append("managed=" + ",".join(sorted(extra_managed)))
        if extra_user:
            details.append("user=" + ",".join(sorted(extra_user)))
        raise UnexpectedMarkerError(
            "unexpected ownership regions: " + "; ".join(details)
        )

    phase_ids = {region.key.phase_id for region in user.values()}
    if None in phase_ids or len(phase_ids) != 1:  # None rejected earlier; defensive.
        raise MismatchedMarkerError(
            "WORK and QUESTIONS user regions must carry the same phase ID"
        )
    phase_id = next(iter(phase_ids))
    assert phase_id is not None
    _validate_phase_id(phase_id, "marker phase ID")
    return managed, user, phase_id


def _canonical_managed_mapping(
    managed_content: Mapping[str, ManagedBody],
) -> dict[str, bytes]:
    if not isinstance(managed_content, Mapping):
        raise TypeError("managed_content must be a mapping")
    keys = set(managed_content)
    if any(not isinstance(key, str) for key in managed_content):
        raise ManagedContentError("managed_content keys must be strings")
    required = set(REQUIRED_MANAGED_REGIONS)
    missing = required - keys
    extra = keys - required
    if missing or extra:
        details: list[str] = []
        if missing:
            details.append("missing=" + ",".join(sorted(missing)))
        if extra:
            details.append("unexpected=" + ",".join(sorted(extra)))
        raise ManagedContentError(
            "managed_content must exactly cover the template: " + "; ".join(details)
        )

    return {
        name: _canonical_managed_body(name, managed_content[name])
        for name in REQUIRED_MANAGED_REGIONS
    }


def _canonical_managed_body(name: str, body: ManagedBody) -> bytes:
    if isinstance(body, str):
        try:
            encoded = body.encode("utf-8", errors="strict")
        except UnicodeEncodeError as exc:
            raise ManagedContentError(
                f"managed region {name!r} is not valid UTF-8 text"
            ) from exc
    elif isinstance(body, bytes):
        encoded = body
        try:
            encoded.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise ManagedContentError(
                f"managed region {name!r} is not valid UTF-8 text"
            ) from exc
    else:
        raise TypeError(f"managed region {name!r} must be str or bytes")

    canonical = encoded.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    canonical = canonical.strip(b"\n")
    if _MARKER_LIKE_RE.search(canonical) is not None:
        raise ManagedContentError(
            f"managed region {name!r} contains a reserved ownership marker"
        )
    if b"\x00" in canonical:
        raise ManagedContentError(f"managed region {name!r} contains a NUL byte")
    return canonical + (b"\n" if canonical else b"")


def _physical_lines(data: bytes):
    """Yield ``(start, body_without_eol, end_after_eol)`` without decoding."""

    offset = 0
    length = len(data)
    while offset < length:
        cr = data.find(b"\r", offset)
        lf = data.find(b"\n", offset)
        candidates = [position for position in (cr, lf) if position >= 0]
        if not candidates:
            yield offset, data[offset:], length
            return
        eol_start = min(candidates)
        if data[eol_start : eol_start + 2] == b"\r\n":
            line_end = eol_start + 2
        else:
            line_end = eol_start + 1
        yield offset, data[offset:eol_start], line_end
        offset = line_end


def _validate_phase_id(value: str, label: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{label} must be a string")
    if _PHASE_ID_RE.fullmatch(value) is None:
        raise LearnFileFormatError(
            f"{label} must match {_PHASE_ID_RE.pattern!r}, got {value!r}"
        )
    return value


def _validate_digest(value: str, label: str) -> str:
    if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
        raise ValueError(f"{label} must be a lowercase SHA-256 digest")
    return value


def _validate_hash_mapping(value: Mapping[str, str]) -> dict[str, str]:
    if not isinstance(value, Mapping):
        raise TypeError("expected_learner_block_hashes must be a mapping")
    result: dict[str, str] = {}
    for key, digest in value.items():
        if not isinstance(key, str) or not key:
            raise ValueError("learner block hash keys must be nonempty strings")
        result[key] = _validate_digest(digest, f"learner block hash {key!r}")
    return result


def _proxy(value: Mapping[str, object]):
    """Copy a mapping before exposing a read-only view from a frozen result."""

    return MappingProxyType(dict(value))


__all__ = [
    "DuplicateMarkerError",
    "LearnComparison",
    "LearnFileConflictError",
    "LearnFileError",
    "LearnFileFormatError",
    "LearnSnapshot",
    "LearnerEditSync",
    "MalformedMarkerError",
    "ManagedBody",
    "ManagedContentError",
    "MismatchedMarkerError",
    "MissingMarkerError",
    "NestedMarkerError",
    "Owner",
    "OwnershipRegion",
    "ParsedLearnFile",
    "REQUIRED_MANAGED_REGIONS",
    "REQUIRED_USER_REGIONS",
    "RegionKey",
    "RenderResult",
    "StaleLearnFileError",
    "StaleLearnerBlocksError",
    "UnexpectedMarkerError",
    "compare_learn_file",
    "parse_learn_file",
    "render_learn_file",
    "sha256_bytes",
    "snapshot_learn_file",
    "sync_learner_edits",
]
