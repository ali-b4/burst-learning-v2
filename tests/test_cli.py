from __future__ import annotations

from dataclasses import replace
from io import StringIO
import json

from burst_learning.cli import main
from burst_learning.models import BurstState, ManagedView
from burst_learning.store import EpochStore, atomic_write_bytes, sha256_bytes


def _write_epoch_pair(epoch, *, epoch_id: str, title: str) -> None:
    epoch.mkdir()
    store = EpochStore(epoch)
    learn = f"# {title}\n\nIntake is ready.\n".encode()
    managed_object = store.put_object({"kind": "managed_view", "stage": "intake"})
    state = replace(
        BurstState.initial(
            epoch_id=epoch_id,
            title=title,
            created_at="2026-08-25T10:00:00Z",
        ),
        managed_view=ManagedView(
            object_id=managed_object,
            learn_file_hash=sha256_bytes(learn),
        ),
    )
    store.save_state(state, expected_event_seq=0)
    atomic_write_bytes(epoch / "LEARN.md", learn, root=epoch)


def test_status_reads_and_validates_state(tmp_path) -> None:
    epoch = tmp_path / "epoch"
    _write_epoch_pair(epoch, epoch_id="2026-08-25_test", title="Test Topic")
    stdout = StringIO()
    stderr = StringIO()

    result = main(["status", str(epoch)], stdout=stdout, stderr=stderr)

    assert result == 0
    assert "Test Topic (2026-08-25_test)" in stdout.getvalue()
    assert "Next action: Complete intake" in stdout.getvalue()
    assert stderr.getvalue() == ""


def test_status_json_has_no_prose_on_stdout(tmp_path) -> None:
    epoch = tmp_path / "epoch"
    _write_epoch_pair(epoch, epoch_id="2026-08-25_test", title="Test Topic")
    stdout = StringIO()

    result = main(["status", str(epoch), "--json"], stdout=stdout, stderr=StringIO())
    payload = json.loads(stdout.getvalue())

    assert result == 0
    assert payload == {
        "command": "status",
        "data": {
            "archive_status": "not_archived",
            "condition": "active",
            "current_phase_id": None,
            "epoch_id": "2026-08-25_test",
            "last_event_seq": 0,
            "next_action": "Complete intake",
            "outcome": None,
            "stage": "intake",
            "title": "Test Topic",
        },
        "error": None,
        "ok": True,
    }


def test_status_json_reports_malformed_epoch_without_stderr(tmp_path) -> None:
    epoch = tmp_path / "epoch"
    epoch.mkdir()
    stdout = StringIO()
    stderr = StringIO()

    result = main(
        ["status", str(epoch), "--json"],
        stdout=stdout,
        stderr=stderr,
    )

    payload = json.loads(stdout.getvalue())
    assert result == 2
    assert payload["ok"] is False
    assert payload["error"]["type"] == "StateNotFoundError"
    assert stderr.getvalue() == ""


def test_status_uses_permission_exit_code_for_symlink_epoch(tmp_path) -> None:
    actual = tmp_path / "actual"
    actual.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(actual, target_is_directory=True)
    stdout = StringIO()

    result = main(
        ["status", str(alias), "--json"],
        stdout=stdout,
        stderr=StringIO(),
    )

    assert result == 4
    assert json.loads(stdout.getvalue())["error"]["type"] == "UnsafeSymlinkError"
