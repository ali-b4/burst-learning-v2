from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from burst_learning.archive import (
    ArchiveApprovalError,
    ArchiveCollisionError,
    ArchiveIntegrityError,
    ArchivePathError,
    ArchiveSpecialFileError,
    ArchiveSymlinkError,
    build_archive_manifest,
    copy_epoch_archive,
    promote_field_brief,
    rebuild_library_index,
    verify_existing_archive_copy,
    verify_archive_tree,
)
from burst_learning.store import sha256_bytes


def _epoch(root: Path, name: str = "2026-08-25_topic") -> Path:
    epoch = root / name
    (epoch / ".burst" / "objects").mkdir(parents=True)
    (epoch / ".burst" / "empty").mkdir()
    (epoch / "artifact").mkdir()
    (epoch / "LEARN.md").write_bytes(b"# Learn\n\nlearner text\n")
    (epoch / ".burst.json").write_bytes(b'{"stage":"closeout"}')
    (epoch / ".burst" / "objects" / "a.json").write_bytes(b'{"a":1}')
    (epoch / "artifact" / "final.md").write_bytes(b"# Result\n")
    (epoch / "FIELD_BRIEF.md").write_bytes(b"# Field Brief\n\nSupported.\n")
    return epoch


def _tree_bytes(root: Path) -> dict[str, bytes | None]:
    result: dict[str, bytes | None] = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        result[relative] = None if path.is_dir() else path.read_bytes()
    return result


def test_manifest_is_deterministic_complete_and_metadata_independent(tmp_path: Path) -> None:
    epoch = _epoch(tmp_path)

    first = build_archive_manifest(epoch)
    os.utime(epoch / "LEARN.md", (1_700_000_000, 1_700_000_000))
    second = build_archive_manifest(epoch)

    assert first == second
    assert first.manifest_hash == second.manifest_hash
    assert first.source_name == epoch.name
    assert ".burst/empty" in first.directories
    assert [item.path for item in first.files] == sorted(
        [item.path for item in first.files]
    )
    assert first.file_count == 5
    assert first.total_bytes == sum(
        path.stat().st_size for path in epoch.rglob("*") if path.is_file()
    )
    manifest_dict = first.to_dict()
    assert manifest_dict["directory_count"] == len(first.directories)
    assert manifest_dict["file_count"] == first.file_count


def test_manifest_hash_changes_for_bytes_paths_and_empty_directories(tmp_path: Path) -> None:
    epoch = _epoch(tmp_path)
    baseline = build_archive_manifest(epoch).manifest_hash

    (epoch / "LEARN.md").write_bytes(b"changed")
    changed_bytes = build_archive_manifest(epoch).manifest_hash
    (epoch / "LEARN.md").rename(epoch / "RENAMED.md")
    changed_path = build_archive_manifest(epoch).manifest_hash
    (epoch / "another-empty").mkdir()
    changed_directory = build_archive_manifest(epoch).manifest_hash

    assert len({baseline, changed_bytes, changed_path, changed_directory}) == 4


@pytest.mark.parametrize("link_target", ["LEARN.md", ".burst"])
def test_manifest_rejects_every_source_symlink(tmp_path: Path, link_target: str) -> None:
    epoch = _epoch(tmp_path)
    (epoch / "escape").symlink_to(link_target)

    with pytest.raises(ArchiveSymlinkError, match="symbolic link"):
        build_archive_manifest(epoch)


def test_manifest_rejects_special_files(tmp_path: Path) -> None:
    epoch = _epoch(tmp_path)
    fifo = epoch / "pipe"
    os.mkfifo(fifo)

    with pytest.raises(ArchiveSpecialFileError, match="special file"):
        build_archive_manifest(epoch)


def test_copy_requires_exact_approval_before_creating_archive_root(tmp_path: Path) -> None:
    epoch = _epoch(tmp_path)
    archive_root = tmp_path / "archive"

    with pytest.raises(ArchiveApprovalError, match="does not match"):
        copy_epoch_archive(
            epoch,
            archive_root,
            f"v2/{epoch.name}",
            operation_id="archive-1",
            approved_manifest_hash="0" * 64,
        )

    assert not archive_root.exists()


def test_copy_publishes_exact_tree_receipt_and_never_changes_source(tmp_path: Path) -> None:
    epoch = _epoch(tmp_path)
    before = _tree_bytes(epoch)
    manifest = build_archive_manifest(epoch)
    archive_root = tmp_path / "archive"

    receipt = copy_epoch_archive(
        epoch,
        archive_root,
        f"v2/{epoch.name}",
        operation_id="archive-1",
        approved_manifest_hash=manifest.manifest_hash,
    )

    destination = archive_root / receipt.destination
    assert receipt.idempotent_replay is False
    assert receipt.manifest == manifest
    assert _tree_bytes(epoch) == before
    assert _tree_bytes(destination) == before
    verify_archive_tree(destination, manifest)
    persisted = json.loads((archive_root / receipt.receipt_path).read_text())
    assert persisted["status"] == "committed"
    assert persisted["operation_id"] == "archive-1"
    assert persisted["manifest_hash"] == manifest.manifest_hash
    assert persisted["manifest"] == manifest.to_dict()
    # Receipt/control files are outside the manifest-bound package.
    assert not any(path.name.startswith(".burst-archive") for path in destination.iterdir())


def test_same_operation_and_manifest_is_an_idempotent_replay(tmp_path: Path) -> None:
    epoch = _epoch(tmp_path)
    manifest = build_archive_manifest(epoch)
    arguments = (epoch, tmp_path / "archive", f"v2/{epoch.name}")

    first = copy_epoch_archive(
        *arguments,
        operation_id="archive-1",
        approved_manifest_hash=manifest.manifest_hash,
    )
    second = copy_epoch_archive(
        *arguments,
        operation_id="archive-1",
        approved_manifest_hash=manifest.manifest_hash,
    )

    assert first.idempotent_replay is False
    assert second.idempotent_replay is True
    assert first.manifest_hash == second.manifest_hash


def test_existing_destination_rejects_different_operation_even_if_bytes_match(
    tmp_path: Path,
) -> None:
    epoch = _epoch(tmp_path)
    manifest = build_archive_manifest(epoch)
    arguments = (epoch, tmp_path / "archive", f"v2/{epoch.name}")
    copy_epoch_archive(
        *arguments,
        operation_id="archive-1",
        approved_manifest_hash=manifest.manifest_hash,
    )

    with pytest.raises(ArchiveCollisionError, match="different archive intent"):
        copy_epoch_archive(
            *arguments,
            operation_id="archive-2",
            approved_manifest_hash=manifest.manifest_hash,
        )


def test_existing_destination_without_matching_receipt_is_a_collision(tmp_path: Path) -> None:
    epoch = _epoch(tmp_path)
    manifest = build_archive_manifest(epoch)
    destination = tmp_path / "archive" / "v2" / epoch.name
    destination.mkdir(parents=True)

    with pytest.raises(ArchiveCollisionError, match="without its operation receipt"):
        copy_epoch_archive(
            epoch,
            tmp_path / "archive",
            f"v2/{epoch.name}",
            operation_id="archive-1",
            approved_manifest_hash=manifest.manifest_hash,
        )


def test_replay_detects_destination_tampering(tmp_path: Path) -> None:
    epoch = _epoch(tmp_path)
    manifest = build_archive_manifest(epoch)
    receipt = copy_epoch_archive(
        epoch,
        tmp_path / "archive",
        f"v2/{epoch.name}",
        operation_id="archive-1",
        approved_manifest_hash=manifest.manifest_hash,
    )
    (tmp_path / "archive" / receipt.destination / "LEARN.md").write_bytes(b"tampered")

    with pytest.raises(ArchiveIntegrityError, match="does not match approved manifest"):
        copy_epoch_archive(
            epoch,
            tmp_path / "archive",
            f"v2/{epoch.name}",
            operation_id="archive-1",
            approved_manifest_hash=manifest.manifest_hash,
        )


def test_interrupted_workflow_can_verify_published_copy_after_source_changes(
    tmp_path: Path,
) -> None:
    epoch = _epoch(tmp_path)
    manifest = build_archive_manifest(epoch)
    copy_epoch_archive(
        epoch,
        tmp_path / "archive",
        f"v2/{epoch.name}",
        operation_id="archive-1",
        approved_manifest_hash=manifest.manifest_hash,
    )
    # Workflow object/event persistence legitimately changes the live source
    # after the external copy. Recovery binds to the approved external bytes.
    (epoch / ".burst" / "objects" / "archive-receipt.json").write_bytes(b"{}")

    recovered = verify_existing_archive_copy(
        tmp_path / "archive",
        f"v2/{epoch.name}",
        operation_id="archive-1",
        manifest=manifest,
    )

    assert recovered.idempotent_replay is True
    assert recovered.manifest_hash == manifest.manifest_hash


def test_prepared_receipt_with_published_exact_tree_recovers_to_committed(
    tmp_path: Path,
) -> None:
    epoch = _epoch(tmp_path)
    manifest = build_archive_manifest(epoch)
    receipt = copy_epoch_archive(
        epoch,
        tmp_path / "archive",
        f"v2/{epoch.name}",
        operation_id="archive-1",
        approved_manifest_hash=manifest.manifest_hash,
    )
    receipt_path = tmp_path / "archive" / receipt.receipt_path
    payload = json.loads(receipt_path.read_text())
    payload["status"] = "prepared"
    receipt_path.write_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    )

    recovered = copy_epoch_archive(
        epoch,
        tmp_path / "archive",
        f"v2/{epoch.name}",
        operation_id="archive-1",
        approved_manifest_hash=manifest.manifest_hash,
    )

    assert recovered.idempotent_replay is True
    assert json.loads(receipt_path.read_text())["status"] == "committed"


def test_noncanonical_or_duplicate_receipt_is_never_trusted(tmp_path: Path) -> None:
    epoch = _epoch(tmp_path)
    manifest = build_archive_manifest(epoch)
    receipt = copy_epoch_archive(
        epoch,
        tmp_path / "archive",
        f"v2/{epoch.name}",
        operation_id="archive-1",
        approved_manifest_hash=manifest.manifest_hash,
    )
    receipt_path = tmp_path / "archive" / receipt.receipt_path
    valid = receipt_path.read_text()
    receipt_path.write_text(valid[:-1] + ',"operation_id":"archive-1"}')

    with pytest.raises(ArchiveCollisionError, match="invalid existing archive receipt"):
        copy_epoch_archive(
            epoch,
            tmp_path / "archive",
            f"v2/{epoch.name}",
            operation_id="archive-1",
            approved_manifest_hash=manifest.manifest_hash,
        )


@pytest.mark.parametrize("destination", ["../escape", "/absolute", "v2/../../escape"])
def test_archive_destination_is_confined(tmp_path: Path, destination: str) -> None:
    epoch = _epoch(tmp_path)
    manifest = build_archive_manifest(epoch)

    with pytest.raises(ArchivePathError):
        copy_epoch_archive(
            epoch,
            tmp_path / "archive",
            destination,
            operation_id="archive-1",
            approved_manifest_hash=manifest.manifest_hash,
        )


def test_archive_root_and_destination_symlinks_are_rejected(tmp_path: Path) -> None:
    epoch = _epoch(tmp_path)
    manifest = build_archive_manifest(epoch)
    real_archive = tmp_path / "real-archive"
    real_archive.mkdir()
    linked_archive = tmp_path / "linked-archive"
    linked_archive.symlink_to(real_archive, target_is_directory=True)

    with pytest.raises(ArchiveSymlinkError):
        copy_epoch_archive(
            epoch,
            linked_archive,
            f"v2/{epoch.name}",
            operation_id="archive-1",
            approved_manifest_hash=manifest.manifest_hash,
        )

    destination = real_archive / "v2" / epoch.name
    destination.parent.mkdir()
    destination.symlink_to(epoch, target_is_directory=True)
    with pytest.raises(ArchiveSymlinkError):
        copy_epoch_archive(
            epoch,
            real_archive,
            f"v2/{epoch.name}",
            operation_id="archive-1",
            approved_manifest_hash=manifest.manifest_hash,
        )


def test_archive_destination_inside_source_is_rejected_without_source_mutation(
    tmp_path: Path,
) -> None:
    epoch = _epoch(tmp_path)
    before = _tree_bytes(epoch)
    manifest = build_archive_manifest(epoch)

    with pytest.raises(ArchivePathError, match="inside the source"):
        copy_epoch_archive(
            epoch,
            epoch / "nested-archive",
            "copy",
            operation_id="archive-1",
            approved_manifest_hash=manifest.manifest_hash,
        )

    assert _tree_bytes(epoch) == before
    assert not (epoch / "nested-archive").exists()


def test_source_change_invalidates_approved_manifest(tmp_path: Path) -> None:
    epoch = _epoch(tmp_path)
    approved = build_archive_manifest(epoch).manifest_hash
    (epoch / "LEARN.md").write_bytes(b"new learner text")

    with pytest.raises(ArchiveApprovalError, match="does not match"):
        copy_epoch_archive(
            epoch,
            tmp_path / "archive",
            f"v2/{epoch.name}",
            operation_id="archive-1",
            approved_manifest_hash=approved,
        )


def test_promote_field_brief_is_byte_identical_and_rebuilds_index(tmp_path: Path) -> None:
    epoch = _epoch(tmp_path)
    source_bytes = (epoch / "FIELD_BRIEF.md").read_bytes()
    approved = sha256_bytes(source_bytes)
    library = tmp_path / "library"

    first = promote_field_brief(
        epoch,
        library,
        "2026-08-25_topic.md",
        operation_id="archive-1",
        approved_field_brief_hash=approved,
    )
    second = promote_field_brief(
        epoch,
        library,
        "2026-08-25_topic.md",
        operation_id="archive-1",
        approved_field_brief_hash=approved,
    )

    destination = library / first.destination
    assert destination.read_bytes() == source_bytes
    assert first.idempotent_replay is False
    assert second.idempotent_replay is True
    index = (library / "INDEX.md").read_text()
    assert "[2026-08-25_topic](field-briefs/2026-08-25_topic.md)" in index
    assert f"sha256:{approved}" in index
    assert sha256_bytes((library / "INDEX.md").read_bytes()) == first.index.index_hash


def test_field_brief_approval_mismatch_has_no_library_side_effect(tmp_path: Path) -> None:
    epoch = _epoch(tmp_path)
    library = tmp_path / "library"

    with pytest.raises(ArchiveApprovalError, match="does not match"):
        promote_field_brief(
            epoch,
            library,
            "topic.md",
            operation_id="archive-1",
            approved_field_brief_hash="f" * 64,
        )

    assert not library.exists()


def test_field_brief_collision_never_overwrites_existing_bytes(tmp_path: Path) -> None:
    epoch = _epoch(tmp_path)
    approved = sha256_bytes((epoch / "FIELD_BRIEF.md").read_bytes())
    library = tmp_path / "library"
    destination = library / "field-briefs" / "topic.md"
    destination.parent.mkdir(parents=True)
    destination.write_bytes(b"different")

    with pytest.raises(ArchiveCollisionError, match="different bytes"):
        promote_field_brief(
            epoch,
            library,
            "topic.md",
            operation_id="archive-1",
            approved_field_brief_hash=approved,
        )

    assert destination.read_bytes() == b"different"


@pytest.mark.parametrize("name", ["../brief.md", "/brief.md", ".hidden.md", "brief.txt"])
def test_field_brief_library_name_is_confined(tmp_path: Path, name: str) -> None:
    epoch = _epoch(tmp_path)
    approved = sha256_bytes((epoch / "FIELD_BRIEF.md").read_bytes())

    with pytest.raises(ArchivePathError):
        promote_field_brief(
            epoch,
            tmp_path / "library",
            name,
            operation_id="archive-1",
            approved_field_brief_hash=approved,
        )


def test_library_index_is_sorted_encoded_generated_and_excludes_process_files(
    tmp_path: Path,
) -> None:
    library = tmp_path / "library"
    briefs = library / "field-briefs"
    briefs.mkdir(parents=True)
    (briefs / "zeta.md").write_bytes(b"z")
    (briefs / "Alpha brief.md").write_bytes(b"a")
    (library / "archive" / "epoch").mkdir(parents=True)
    (library / "archive" / "epoch" / "LEARN.md").write_bytes(b"process")

    first = rebuild_library_index(library)
    rendered = (library / "INDEX.md").read_text()
    (library / "INDEX.md").write_text("hand-maintained duplicate\n")
    second = rebuild_library_index(library)

    assert first == second
    assert first.brief_names == ("Alpha brief.md", "zeta.md")
    assert rendered == (library / "INDEX.md").read_text()
    assert rendered.index("Alpha%20brief.md") < rendered.index("zeta.md")
    assert "LEARN.md" not in rendered
    assert "archive/" not in rendered


def test_empty_library_gets_deterministic_index(tmp_path: Path) -> None:
    receipt = rebuild_library_index(tmp_path / "library")

    assert receipt.brief_names == ()
    assert "No approved field briefs" in (tmp_path / "library" / "INDEX.md").read_text()


def test_library_rejects_symlink_and_non_file_entries(tmp_path: Path) -> None:
    library = tmp_path / "library"
    briefs = library / "field-briefs"
    briefs.mkdir(parents=True)
    target = tmp_path / "outside.md"
    target.write_text("outside")
    (briefs / "linked.md").symlink_to(target)

    with pytest.raises(ArchiveSymlinkError):
        rebuild_library_index(library)

    (briefs / "linked.md").unlink()
    (briefs / "nested.md").mkdir()
    with pytest.raises(ArchiveSpecialFileError):
        rebuild_library_index(library)


def test_field_brief_source_symlink_and_nested_library_are_rejected(tmp_path: Path) -> None:
    epoch = _epoch(tmp_path)
    real = epoch / "real-brief.md"
    (epoch / "FIELD_BRIEF.md").rename(real)
    (epoch / "FIELD_BRIEF.md").symlink_to(real)

    with pytest.raises(ArchiveSymlinkError):
        promote_field_brief(
            epoch,
            tmp_path / "library",
            "topic.md",
            operation_id="archive-1",
            approved_field_brief_hash=sha256_bytes(real.read_bytes()),
        )


def test_library_destination_inside_source_is_rejected_without_mutation(tmp_path: Path) -> None:
    epoch = _epoch(tmp_path)
    before = _tree_bytes(epoch)
    approved = sha256_bytes((epoch / "FIELD_BRIEF.md").read_bytes())

    with pytest.raises(ArchivePathError, match="inside the source"):
        promote_field_brief(
            epoch,
            epoch / "library",
            "topic.md",
            operation_id="archive-1",
            approved_field_brief_hash=approved,
        )

    assert _tree_bytes(epoch) == before
    assert not (epoch / "library").exists()
