from __future__ import annotations

from dataclasses import replace
from io import StringIO
import json
from pathlib import Path

from burst_learning.cli import main
from burst_learning.bootstrap import create_epoch
from burst_learning.engine import CommandEngine
from burst_learning.models import BurstState, ManagedView
from burst_learning.store import EpochStore, atomic_write_bytes, sha256_bytes
from jsonschema import Draft202012Validator


RESPONSE_SCHEMA = json.loads(
    (Path(__file__).parents[1] / "schemas" / "cli-response.schema.json").read_text()
)


def _assert_response(value: str) -> dict[str, object]:
    payload = json.loads(value)
    Draft202012Validator(RESPONSE_SCHEMA).validate(payload)
    return payload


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
    payload = _assert_response(stdout.getvalue())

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

    payload = _assert_response(stdout.getvalue())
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
    assert _assert_response(stdout.getvalue())["error"]["type"] == "UnsafeSymlinkError"


def test_new_initializes_a_paired_epoch_and_emits_schema_valid_json(tmp_path) -> None:
    root = tmp_path / "epochs"
    stdout = StringIO()

    result = main(
        [
            "new",
            "Failure domains",
            "--root",
            str(root),
            "--epoch-id",
            "2026-08-25_failure-domains",
            "--created-at",
            "2026-08-25T10:00:00Z",
            "--json",
        ],
        stdout=stdout,
        stderr=StringIO(),
    )

    payload = _assert_response(stdout.getvalue())
    epoch = root / "2026-08-25_failure-domains"
    assert result == 0
    assert payload["ok"] is True
    assert payload["data"]["epoch"] == str(epoch)
    assert epoch.joinpath(".burst.json").is_file()
    assert epoch.joinpath("LEARN.md").is_file()
    assert BurstState.from_dict(EpochStore(epoch).load_state()).last_event_seq == 0


def test_new_rejects_a_symlinked_epoch_parent_without_writing_target(tmp_path) -> None:
    target = tmp_path / "actual-epochs"
    target.mkdir()
    alias = tmp_path / "epochs-alias"
    alias.symlink_to(target, target_is_directory=True)
    stdout = StringIO()

    result = main(
        ["new", "Failure domains", "--root", str(alias), "--json"],
        stdout=stdout,
        stderr=StringIO(),
    )

    payload = _assert_response(stdout.getvalue())
    assert result == 4
    assert payload["error"]["type"] == "PathConfinementError"
    assert list(target.iterdir()) == []


def test_apply_derives_capability_from_registry_and_is_retry_safe(tmp_path) -> None:
    epochs = tmp_path / "epochs"
    epochs.mkdir()
    created = create_epoch(
        "Failure domains",
        root=epochs,
        epoch_id="2026-08-25_failure-domains",
        created_at="2026-08-25T10:00:00Z",
    )
    payload = {
        "status": "confirmed",
        "goal": "Understand how failure domains constrain resilient designs.",
        "baseline": "I know that redundancy avoids some single points of failure.",
        "depth_boundary": "Architecture reasoning, not vendor-specific deployment steps.",
        "out_of_scope": ["Detailed cloud pricing"],
        "project": {
            "type": "writing",
            "goal": "Write a concise resilience design note.",
            "deliverable": "A design note with a defended failure-domain model.",
            "authorship_policy": "Ali owns the thesis; AI may organize evidence and edit.",
            "acceptance_criteria": ["Names at least two failure domains"],
        },
        "confirmation_ref": "cli-test:user-confirmed-intake",
    }
    payload_path = tmp_path / "intake.json"
    payload_path.write_text(json.dumps(payload))
    arguments = [
        "apply",
        str(created.epoch_root),
        "record_intake",
        "--payload",
        str(payload_path),
        "--operation-id",
        "cli-record-intake-1",
        "--expected-event-seq",
        "0",
        "--json",
    ]

    first_stdout = StringIO()
    first = main(arguments, stdout=first_stdout, stderr=StringIO())
    second_stdout = StringIO()
    second = main(arguments, stdout=second_stdout, stderr=StringIO())

    first_payload = _assert_response(first_stdout.getvalue())
    second_payload = _assert_response(second_stdout.getvalue())
    assert first == second == 0
    assert first_payload["data"]["stage"] == "planning"
    assert first_payload["data"]["replayed"] is False
    assert second_payload["data"]["replayed"] is True
    assert BurstState.from_dict(EpochStore(created.epoch_root).load_state()).last_event_seq == 1


def test_apply_rejects_unknown_command_before_opening_payload_or_epoch(tmp_path) -> None:
    missing_payload = tmp_path / "does-not-exist.json"
    missing_epoch = tmp_path / "does-not-exist"
    stdout = StringIO()

    result = main(
        [
            "apply",
            str(missing_epoch),
            "invent_event",
            "--payload",
            str(missing_payload),
            "--operation-id",
            "unknown-command-1",
            "--expected-event-seq",
            "0",
            "--json",
        ],
        stdout=stdout,
        stderr=StringIO(),
    )

    payload = _assert_response(stdout.getvalue())
    assert result == 2
    assert payload["error"]["type"] == "UnknownCommandError"
    assert "unknown command" in payload["error"]["message"]


def test_resume_snapshot_and_render_do_not_change_authoritative_files(tmp_path) -> None:
    epochs = tmp_path / "epochs"
    epochs.mkdir()
    created = create_epoch(
        "Failure domains",
        root=epochs,
        epoch_id="2026-08-25_failure-domains",
        created_at="2026-08-25T10:00:00Z",
    )
    epoch = created.epoch_root
    before_state = epoch.joinpath(".burst.json").read_bytes()
    before_learn = epoch.joinpath("LEARN.md").read_bytes()

    resume_out = StringIO()
    assert main(["resume", str(epoch), "--json"], stdout=resume_out, stderr=StringIO()) == 0
    resume = _assert_response(resume_out.getvalue())
    snapshot_out = StringIO()
    assert main(["snapshot", str(epoch), "--json"], stdout=snapshot_out, stderr=StringIO()) == 0
    snapshot = _assert_response(snapshot_out.getvalue())
    render_out = StringIO()
    assert main(["render", str(epoch), "--json"], stdout=render_out, stderr=StringIO()) == 0
    render = _assert_response(render_out.getvalue())

    assert resume["data"]["guard_issues"] == []
    assert snapshot["data"]["read_only"] is True
    assert render["data"]["written"] is False
    assert render["data"]["content"].encode() == before_learn
    assert epoch.joinpath(".burst.json").read_bytes() == before_state
    assert epoch.joinpath("LEARN.md").read_bytes() == before_learn


def test_json_usage_errors_are_single_schema_valid_responses() -> None:
    stdout = StringIO()
    stderr = StringIO()

    result = main(
        ["apply", "epoch", "record_intake", "--json"],
        stdout=stdout,
        stderr=stderr,
    )

    payload = _assert_response(stdout.getvalue())
    assert result == 2
    assert payload["ok"] is False
    assert payload["error"]["type"] == "CLIUsageError"
    assert stderr.getvalue() == ""


def test_unexpected_internal_error_still_emits_one_schema_valid_json_response(
    monkeypatch,
) -> None:
    def fail(_arguments):
        raise RuntimeError("unexpected implementation defect")

    monkeypatch.setattr("burst_learning.cli._run_status", fail)
    stdout = StringIO()
    stderr = StringIO()

    result = main(
        ["status", ".", "--json"],
        stdout=stdout,
        stderr=stderr,
    )

    payload = _assert_response(stdout.getvalue())
    assert result == 3
    assert payload["ok"] is False
    assert payload["error"] == {
        "type": "RuntimeError",
        "code": "internal_error",
        "message": "unexpected implementation defect",
    }
    assert stderr.getvalue() == ""


def test_validate_failure_is_structured_exit_one_and_prints_semantic_boundary(
    tmp_path,
) -> None:
    epochs = tmp_path / "epochs"
    epochs.mkdir()
    created = create_epoch(
        "Failure domains",
        root=epochs,
        epoch_id="2026-08-25_failure-domains",
        created_at="2026-08-25T10:00:00Z",
    )
    stdout = StringIO()

    result = main(
        ["validate", str(created.epoch_root), "--gate", "plan", "--json"],
        stdout=stdout,
        stderr=StringIO(),
    )

    payload = _assert_response(stdout.getvalue())
    assert result == 1
    assert payload["ok"] is False
    assert payload["error"]["code"] == "validation_failed"
    assert payload["data"]["gate"] == "plan"
    assert payload["data"]["passed"] is False
    assert payload["data"]["semantic_boundary"].startswith("Structural PASS")


def test_library_rebuild_emits_a_schema_valid_receipt(tmp_path) -> None:
    library = tmp_path / "library"
    stdout = StringIO()

    result = main(
        ["library", "rebuild", "--root", str(library), "--json"],
        stdout=stdout,
        stderr=StringIO(),
    )

    payload = _assert_response(stdout.getvalue())
    assert result == 0
    assert payload["data"]["brief_count"] == 0
    assert payload["data"]["brief_names"] == []
    assert library.joinpath("INDEX.md").is_file()


def test_archive_prepare_is_read_only_and_returns_the_exact_engine_proposal(
    tmp_path, monkeypatch
) -> None:
    epochs = tmp_path / "epochs"
    epochs.mkdir()
    created = create_epoch(
        "Failure domains",
        root=epochs,
        epoch_id="2026-08-25_failure-domains",
        created_at="2026-08-25T10:00:00Z",
    )
    expected = {
        "operation_id": "archive-copy-1",
        "manifest_hash": "a" * 64,
        "archive_root": str(tmp_path / "archive"),
    }
    captured: dict[str, object] = {}

    def fake_builder(self, **values):
        captured.update(values)
        return expected

    monkeypatch.setattr(CommandEngine, "build_archive_proposal", fake_builder)
    before = created.epoch_root.joinpath(".burst.json").read_bytes()
    stdout = StringIO()

    result = main(
        [
            "archive",
            str(created.epoch_root),
            "--mode",
            "copy",
            "--prepare",
            "--operation-id",
            "archive-copy-1",
            "--archive-root",
            str(tmp_path / "archive"),
            "--destination",
            "2026-08-25_failure-domains",
            "--library-root",
            str(tmp_path / "library"),
            "--library-name",
            "failure-domains.md",
            "--json",
        ],
        stdout=stdout,
        stderr=StringIO(),
    )

    payload = _assert_response(stdout.getvalue())
    assert result == 0
    assert payload["command"] == "archive.prepare"
    assert payload["data"]["proposal"] == expected
    assert captured == {
        "operation_id": "archive-copy-1",
        "archive_root": str(tmp_path / "archive"),
        "destination": "2026-08-25_failure-domains",
        "library_root": str(tmp_path / "library"),
        "library_name": "failure-domains.md",
    }
    assert created.epoch_root.joinpath(".burst.json").read_bytes() == before


def test_archive_apply_requires_the_separately_repeated_exact_manifest_hash(
    tmp_path,
) -> None:
    epochs = tmp_path / "epochs"
    epochs.mkdir()
    created = create_epoch(
        "Failure domains",
        root=epochs,
        epoch_id="2026-08-25_failure-domains",
        created_at="2026-08-25T10:00:00Z",
    )
    proposal = {
        "operation_id": "archive-copy-1",
        "manifest_hash": "a" * 64,
    }
    proposal_path = tmp_path / "archive-proposal.json"
    proposal_path.write_text(
        json.dumps(
            {
                "ok": True,
                "command": "archive.prepare",
                "data": {"mode": "copy", "ready_to_apply": True, "proposal": proposal},
                "error": None,
            }
        )
    )
    stdout = StringIO()

    result = main(
        [
            "archive",
            str(created.epoch_root),
            "--apply",
            str(proposal_path),
            "--operation-id",
            "archive-copy-1",
            "--manifest-hash",
            "b" * 64,
            "--expected-event-seq",
            "0",
            "--json",
        ],
        stdout=stdout,
        stderr=StringIO(),
    )

    payload = _assert_response(stdout.getvalue())
    assert result == 1
    assert payload["error"]["type"] == "CommandPolicyError"
    assert "differs from proposal" in payload["error"]["message"]
