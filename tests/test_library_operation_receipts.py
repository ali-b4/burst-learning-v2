from __future__ import annotations

import json
from pathlib import Path

import pytest

from burst_learning.archive import (
    ArchiveCollisionError,
    ArchiveIntegrityError,
    promote_field_brief,
)
from burst_learning.store import canonical_json_bytes, sha256_bytes


def _epoch(tmp_path: Path) -> Path:
    epoch = tmp_path / "2026-08-25_topic"
    epoch.mkdir()
    (epoch / "FIELD_BRIEF.md").write_bytes(b"# Field Brief\n\nSupported.\n")
    return epoch


def test_library_destination_is_bound_to_exact_operation_and_source_epoch(
    tmp_path: Path,
) -> None:
    epoch = _epoch(tmp_path)
    library = tmp_path / "library"
    approved = sha256_bytes((epoch / "FIELD_BRIEF.md").read_bytes())
    first = promote_field_brief(
        epoch,
        library,
        "topic.md",
        operation_id="archive-1",
        approved_field_brief_hash=approved,
    )
    destination = library / first.destination
    exact_bytes = destination.read_bytes()

    with pytest.raises(ArchiveCollisionError, match="different promotion intent"):
        promote_field_brief(
            epoch,
            library,
            "topic.md",
            operation_id="archive-2",
            approved_field_brief_hash=approved,
        )
    assert destination.read_bytes() == exact_bytes
    persisted = json.loads((library / first.receipt_path).read_bytes())
    assert persisted["operation_id"] == "archive-1"
    assert persisted["source_name"] == epoch.name
    assert persisted["status"] == "committed"


def test_prepared_library_receipt_with_exact_destination_recovers_to_committed(
    tmp_path: Path,
) -> None:
    epoch = _epoch(tmp_path)
    library = tmp_path / "library"
    approved = sha256_bytes((epoch / "FIELD_BRIEF.md").read_bytes())
    first = promote_field_brief(
        epoch,
        library,
        "topic.md",
        operation_id="archive-1",
        approved_field_brief_hash=approved,
    )
    receipt_path = library / first.receipt_path
    receipt = json.loads(receipt_path.read_bytes())
    receipt["status"] = "prepared"
    receipt_path.write_bytes(canonical_json_bytes(receipt))

    replay = promote_field_brief(
        epoch,
        library,
        "topic.md",
        operation_id="archive-1",
        approved_field_brief_hash=approved,
    )

    assert replay.idempotent_replay is True
    assert json.loads(receipt_path.read_bytes())["status"] == "committed"
    assert (library / replay.destination).read_bytes() == (
        epoch / "FIELD_BRIEF.md"
    ).read_bytes()


def test_committed_library_receipt_never_masks_a_missing_destination(
    tmp_path: Path,
) -> None:
    epoch = _epoch(tmp_path)
    library = tmp_path / "library"
    approved = sha256_bytes((epoch / "FIELD_BRIEF.md").read_bytes())
    first = promote_field_brief(
        epoch,
        library,
        "topic.md",
        operation_id="archive-1",
        approved_field_brief_hash=approved,
    )
    (library / first.destination).unlink()

    with pytest.raises(ArchiveIntegrityError, match="missing its destination"):
        promote_field_brief(
            epoch,
            library,
            "topic.md",
            operation_id="archive-1",
            approved_field_brief_hash=approved,
        )
