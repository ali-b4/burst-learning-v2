"""Production command-line front door for the Burst Learning v2 core.

The CLI is intentionally a thin adapter. It inspects epochs, constructs a
capability from a command's registry entry, and submits mutations through
``CommandEngine``. It never edits authoritative state or managed ``LEARN.md``
regions directly.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, Mapping, Sequence, TextIO

from . import __version__
from .archive import (
    ArchiveApprovalError,
    ArchiveCollisionError,
    ArchiveError,
    ArchivePathError,
    rebuild_library_index,
)
from .bootstrap import BootstrapError, create_epoch
from .capabilities import CapabilityContext
from .commands import Role, UnknownCommandError, command_spec
from .engine import (
    CommandEngine,
    CommandError,
    CommandPayloadError,
    CommandPermissionError,
    CommandPolicyError,
)
from .learn_file import (
    LearnFileConflictError,
    LearnFileError,
    LearnFileFormatError,
    parse_learn_file,
    render_learn_file,
)
from .models import BurstState, StateValidationError
from .projection import sections_from_object
from .store import (
    ConcurrencyConflictError,
    EpochStore,
    PathConfinementError,
    StateIntegrityError,
    StateNotFoundError,
    StoreError,
    StoreReadError,
    canonical_json_hash,
    sha256_bytes,
)
from .transactions import TransactionCoordinator, TransactionPreconditionError
from .validate import Gate, SEMANTIC_BOUNDARY


class CLIUsageError(ValueError):
    """Raised instead of exiting when argument parsing rejects a request."""


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise CLIUsageError(message)


def _json_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="emit exactly one machine-readable JSON response",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="burst",
        description="Deterministic workflow core for Burst Learning v2",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    new = subparsers.add_parser("new", help="initialize a paired learning epoch")
    new.add_argument("topic", help="topic or learning goal")
    new.add_argument(
        "--root",
        type=Path,
        default=Path("epochs"),
        help="parent directory for epochs (default: ./epochs)",
    )
    new.add_argument("--epoch-id", help="explicit stable epoch identifier")
    new.add_argument("--created-at", help="explicit RFC 3339 creation time")
    new.add_argument("--template", type=Path, help="alternate LEARN.md template")
    _json_flag(new)

    status = subparsers.add_parser("status", help="reconcile and inspect an epoch")
    status.add_argument("epoch", nargs="?", type=Path, default=Path.cwd())
    _json_flag(status)

    resume = subparsers.add_parser(
        "resume", help="recover, verify, and show the exact resume point"
    )
    resume.add_argument("epoch", nargs="?", type=Path, default=Path.cwd())
    _json_flag(resume)

    validate = subparsers.add_parser(
        "validate",
        help="run one pure deterministic gate",
        epilog=SEMANTIC_BOUNDARY,
    )
    validate.add_argument("epoch", type=Path)
    validate.add_argument(
        "--gate",
        required=True,
        choices=[item.value for item in Gate if item is not Gate.STATE],
    )
    validate.add_argument(
        "--as-of", help="explicit RFC 3339 freshness instant for the resources gate"
    )
    _json_flag(validate)

    render = subparsers.add_parser(
        "render", help="preview the exact managed LEARN.md rendering without writing"
    )
    render.add_argument("epoch", type=Path)
    _json_flag(render)

    snapshot = subparsers.add_parser(
        "snapshot", help="emit a read-only, hash-bound epoch snapshot"
    )
    snapshot.add_argument("epoch", type=Path)
    _json_flag(snapshot)

    apply = subparsers.add_parser(
        "apply", help="submit one allowlisted command through the transition engine"
    )
    apply.add_argument("epoch", type=Path)
    apply.add_argument("command", help="name from the normative command registry")
    apply.add_argument("--payload", required=True, help="JSON object path, or - for stdin")
    apply.add_argument("--operation-id", required=True)
    apply.add_argument("--expected-event-seq", required=True, type=int)
    apply.add_argument("--expected-learn-hash")
    apply.add_argument(
        "--origin-reference",
        help="audit reference for this adapter or explicit user action",
    )
    _json_flag(apply)

    archive = subparsers.add_parser(
        "archive", help="prepare or apply an exact copy-only archive proposal"
    )
    archive.add_argument("epoch", type=Path)
    archive.add_argument("--mode", choices=("copy",), default="copy")
    action = archive.add_mutually_exclusive_group(required=True)
    action.add_argument("--prepare", action="store_true", help="build a read-only proposal")
    action.add_argument(
        "--apply",
        dest="apply_proposal",
        type=Path,
        metavar="PROPOSAL",
        help="apply an approved proposal JSON file",
    )
    archive.add_argument("--operation-id")
    archive.add_argument("--archive-root", type=Path)
    archive.add_argument("--destination")
    archive.add_argument("--library-root", type=Path)
    archive.add_argument("--library-name")
    archive.add_argument("--manifest-hash", help="repeat the exact approved manifest hash")
    archive.add_argument("--expected-event-seq", type=int)
    archive.add_argument("--origin-reference")
    _json_flag(archive)

    library = subparsers.add_parser("library", help="manage the field-brief library")
    library_subparsers = library.add_subparsers(dest="library_command", required=True)
    rebuild = library_subparsers.add_parser(
        "rebuild", help="regenerate the deterministic field-brief index"
    )
    rebuild.add_argument(
        "--root",
        type=Path,
        default=Path("library"),
        help="library root (default: ./library)",
    )
    _json_flag(rebuild)
    return parser


def _status_payload(state: BurstState) -> dict[str, object]:
    return {
        "epoch_id": state.epoch_id,
        "title": state.title,
        "stage": state.stage.value,
        "condition": state.condition.value if state.condition is not None else None,
        "outcome": state.outcome.value if state.outcome is not None else None,
        "archive_status": state.archive_status.value,
        "last_event_seq": state.last_event_seq,
        "current_phase_id": state.current_phase_id,
        "next_action": state.next_action,
    }


def _command_result_payload(result: object) -> dict[str, object]:
    value = asdict(result)
    value["object_ids"] = list(value["object_ids"])
    return value


def _emit_json(stream: TextIO, payload: Mapping[str, object]) -> None:
    stream.write(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    )
    stream.write("\n")


def _success(command: str, data: Mapping[str, object]) -> dict[str, object]:
    return {"ok": True, "command": command, "data": dict(data), "error": None}


def _failure(
    command: str,
    exc: BaseException,
    *,
    code: str | None = None,
    data: Mapping[str, object] | None = None,
) -> dict[str, object]:
    error: dict[str, object] = {
        "type": type(exc).__name__,
        "code": code or _error_code(exc),
        "message": str(exc),
    }
    issues = getattr(exc, "issues", None)
    if issues is not None:
        error["issues"] = list(issues)
    return {
        "ok": False,
        "command": command,
        "data": dict(data) if data is not None else None,
        "error": error,
    }


def _error_code(exc: BaseException) -> str:
    name = type(exc).__name__
    with_words = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", name)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", with_words).lower()


def _error_exit_code(exc: BaseException) -> int:
    if isinstance(exc, BootstrapError) and isinstance(
        exc.__cause__, (PathConfinementError, PermissionError)
    ):
        return 4
    if isinstance(
        exc,
        (PathConfinementError, ArchivePathError, CommandPermissionError, PermissionError),
    ):
        return 4
    if isinstance(
        exc,
        (
            ArchiveApprovalError,
            ArchiveCollisionError,
            CommandPolicyError,
            ConcurrencyConflictError,
            LearnFileConflictError,
            TransactionPreconditionError,
        ),
    ):
        return 1
    if isinstance(
        exc,
        (
            CLIUsageError,
            CommandPayloadError,
            LearnFileFormatError,
            StateValidationError,
            StateNotFoundError,
            StateIntegrityError,
            StoreReadError,
            UnknownCommandError,
            json.JSONDecodeError,
            UnicodeDecodeError,
            ValueError,
        ),
    ):
        return 2
    if isinstance(exc, BootstrapError) and (
        "topic" in str(exc)
        or "epoch_id" in str(exc)
        or isinstance(exc.__cause__, (StateValidationError, ValueError))
    ):
        return 2
    return 3


def _read_epoch(epoch: Path, *, reconcile: bool) -> tuple[EpochStore, BurstState]:
    store = EpochStore(epoch)
    coordinator = TransactionCoordinator(store)
    if reconcile:
        coordinator.reconcile()
    coordinator.verify_current_pair()
    return store, BurstState.from_dict(store.load_state())


def _run_new(arguments: argparse.Namespace) -> dict[str, object]:
    root = arguments.root.absolute()
    _reject_symlink_components(root)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    _reject_symlink_components(root)
    result = create_epoch(
        arguments.topic,
        root=root,
        epoch_id=arguments.epoch_id,
        created_at=arguments.created_at,
        template_path=arguments.template,
    )
    return {
        "epoch": os.fspath(result.epoch_root),
        "epoch_id": result.epoch_id,
        "state_hash": result.state_hash,
        "learn_hash": result.learn_hash,
        "managed_object_id": result.managed_object_id,
        "next_action": "Complete intake",
    }


def _reject_symlink_components(path: Path) -> None:
    """Reject an initialization root reached through any existing symlink."""

    for candidate in (path, *path.parents):
        try:
            if candidate.is_symlink():
                raise PathConfinementError(
                    f"epoch parent path may not traverse a symlink: {candidate}"
                )
        except OSError as exc:
            raise PathConfinementError(
                f"cannot inspect epoch parent path {candidate}: {exc}"
            ) from exc


def _run_status(arguments: argparse.Namespace) -> dict[str, object]:
    _, state = _read_epoch(arguments.epoch, reconcile=True)
    return _status_payload(state)


def _run_resume(arguments: argparse.Namespace) -> dict[str, object]:
    result = CommandEngine(arguments.epoch).resume()
    return {
        **_status_payload(result.state),
        "recovered_transactions": list(result.recovered_transactions),
        "learn_hash": result.learn_hash,
        "learner_block_hashes": dict(result.learner_block_hashes),
        "guard_issues": list(result.guard_issues),
    }


def _run_validate(arguments: argparse.Namespace) -> tuple[dict[str, object], bool]:
    _read_epoch(arguments.epoch, reconcile=False)
    engine = CommandEngine(arguments.epoch)
    result = engine.validate(arguments.gate, as_of=arguments.as_of)
    return result.to_dict(), result.passed


def _run_render(arguments: argparse.Namespace) -> dict[str, object]:
    store, state = _read_epoch(arguments.epoch, reconcile=False)
    if state.managed_view.object_id is None:
        raise StateIntegrityError("state has no managed-view object")
    sections = sections_from_object(store.get_object(state.managed_view.object_id))
    current = store.root.joinpath("LEARN.md").read_bytes()
    rendered = render_learn_file(
        current,
        sections,
        expected_learn_hash=state.managed_view.learn_file_hash,
        expected_learner_block_hashes=state.learner_block_hashes,
    )
    return {
        "epoch": os.fspath(store.root),
        "content": rendered.rendered_learn.decode("utf-8"),
        "learn_hash": rendered.learn_file_hash,
        "learner_block_hashes": dict(rendered.learner_block_hashes),
        "changed": rendered.rendered_learn != current,
        "written": False,
    }


def _run_snapshot(arguments: argparse.Namespace) -> dict[str, object]:
    store, state = _read_epoch(arguments.epoch, reconcile=False)
    learn = store.root.joinpath("LEARN.md").read_bytes()
    parsed = parse_learn_file(learn)
    state_bytes = store.state_path.read_bytes()
    return {
        "epoch": os.fspath(store.root),
        "state": state.to_dict(),
        "state_file_hash": sha256_bytes(state_bytes),
        "canonical_state_hash": canonical_json_hash(state.to_dict()),
        "learn_hash": parsed.learn_file_hash,
        "learner_block_hashes": dict(parsed.learner_block_hashes),
        "read_only": True,
    }


def _load_json_object(source: str, *, stdin: TextIO) -> dict[str, Any]:
    if source == "-":
        text = stdin.read()
        label = "stdin"
    else:
        path = Path(source)
        text = path.read_text(encoding="utf-8")
        label = os.fspath(path)

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                raise ValueError(f"duplicate JSON key {key!r} in {label}")
            result[key] = value
        return result

    value = json.loads(
        text,
        object_pairs_hook=pairs,
        parse_constant=lambda item: (_ for _ in ()).throw(
            ValueError(f"non-finite JSON number {item!r} in {label}")
        ),
    )
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise ValueError(f"JSON payload in {label} must be an object")
    return value


def _capability(command: str, origin_reference: str | None) -> CapabilityContext:
    spec = command_spec(command)
    if len(spec.authorized_roles) != 1:
        raise CommandPermissionError(f"command {command!r} has ambiguous capability policy")
    role = next(iter(spec.authorized_roles))
    origin = origin_reference or f"cli:{role.value}:{command}"
    if role is Role.ALI_APPROVAL_CHANNEL:
        return CapabilityContext.user_approval(origin_reference=origin)
    if role is Role.DETERMINISTIC_CORE:
        return CapabilityContext.internal(origin_reference=origin)
    if role is Role.ALI_OWNED_FILE_INGESTION:
        return CapabilityContext.learner_file(origin_reference=origin)
    return CapabilityContext.adapter(role, origin_reference=origin)


def _apply_payload(
    epoch: Path,
    command: str,
    payload: Mapping[str, Any],
    *,
    operation_id: str,
    expected_event_seq: int,
    expected_learn_hash: str | None,
    origin_reference: str | None,
) -> dict[str, object]:
    spec = command_spec(command)
    capability = _capability(command, origin_reference)
    engine = CommandEngine(epoch)
    if spec.internal_only and capability.role is Role.DETERMINISTIC_CORE:
        result = engine.apply_internal(
            command,
            payload,
            operation_id=operation_id,
            expected_event_seq=expected_event_seq,
            origin_reference=capability.origin_reference,
            expected_learn_hash=expected_learn_hash,
        )
    else:
        result = engine.apply(
            command,
            payload,
            operation_id=operation_id,
            expected_event_seq=expected_event_seq,
            capability=capability,
            expected_learn_hash=expected_learn_hash,
        )
    return _command_result_payload(result)


def _run_apply(arguments: argparse.Namespace, *, stdin: TextIO) -> dict[str, object]:
    # Resolve the static allowlist before opening the payload or epoch.
    command_spec(arguments.command)
    payload = _load_json_object(arguments.payload, stdin=stdin)
    return _apply_payload(
        arguments.epoch,
        arguments.command,
        payload,
        operation_id=arguments.operation_id,
        expected_event_seq=arguments.expected_event_seq,
        expected_learn_hash=arguments.expected_learn_hash,
        origin_reference=arguments.origin_reference,
    )


def _required(value: object, option: str) -> object:
    if value is None or (isinstance(value, str) and not value.strip()):
        raise CLIUsageError(f"{option} is required for this archive action")
    return value


def _run_archive(arguments: argparse.Namespace, *, stdin: TextIO) -> dict[str, object]:
    if arguments.prepare:
        engine = CommandEngine(arguments.epoch)
        proposal = engine.build_archive_proposal(
            operation_id=str(_required(arguments.operation_id, "--operation-id")),
            archive_root=os.fspath(_required(arguments.archive_root, "--archive-root")),
            destination=str(_required(arguments.destination, "--destination")),
            library_root=os.fspath(_required(arguments.library_root, "--library-root")),
            library_name=str(_required(arguments.library_name, "--library-name")),
        )
        return {"mode": "copy", "ready_to_apply": True, "proposal": proposal}

    proposal_path = _required(arguments.apply_proposal, "--apply")
    loaded = _load_json_object(os.fspath(proposal_path), stdin=stdin)
    payload = _archive_payload_from_document(loaded)
    operation_id = str(_required(arguments.operation_id, "--operation-id"))
    expected_seq = int(_required(arguments.expected_event_seq, "--expected-event-seq"))
    approved_hash = str(_required(arguments.manifest_hash, "--manifest-hash"))
    if payload.get("manifest_hash") != approved_hash:
        raise CommandPolicyError("approved --manifest-hash differs from proposal payload")
    if payload.get("operation_id") != operation_id:
        raise CommandPolicyError("--operation-id differs from proposal payload")
    return _apply_payload(
        arguments.epoch,
        "archive_copy",
        payload,
        operation_id=operation_id,
        expected_event_seq=expected_seq,
        expected_learn_hash=None,
        origin_reference=arguments.origin_reference,
    )


def _archive_payload_from_document(value: Mapping[str, Any]) -> dict[str, Any]:
    """Accept a raw proposal or redirected plain/JSON prepare output."""

    candidate: object = value
    if value.get("command") == "archive.prepare" and value.get("ok") is True:
        data = value.get("data")
        if not isinstance(data, Mapping):
            raise CLIUsageError("archive prepare response has no data object")
        candidate = data
    if isinstance(candidate, Mapping) and "proposal" in candidate:
        candidate = candidate["proposal"]
    if not isinstance(candidate, Mapping) or any(
        not isinstance(key, str) for key in candidate
    ):
        raise CLIUsageError("archive proposal document has no proposal object")
    return dict(candidate)


def _run_library(arguments: argparse.Namespace) -> dict[str, object]:
    if arguments.library_command != "rebuild":  # pragma: no cover - parser owns this
        raise CLIUsageError(f"unknown library command {arguments.library_command!r}")
    return rebuild_library_index(arguments.root).to_dict()


def _plain_success(command: str, data: Mapping[str, object], stdout: TextIO) -> None:
    if command == "status":
        stdout.write(f"{data['title']} ({data['epoch_id']})\n")
        stdout.write(f"Stage: {data['stage']}\n")
        condition = data["condition"] if data["condition"] is not None else "terminal"
        stdout.write(f"Condition: {condition}\n")
        stdout.write(f"Next action: {data['next_action'] or 'No action required — epoch ended'}\n")
    elif command == "resume":
        stdout.write(f"{data['title']} ({data['epoch_id']})\n")
        stdout.write(f"Resume at: {data['stage']}\n")
        stdout.write(f"Next action: {data['next_action'] or 'No action required — epoch ended'}\n")
        issues = data.get("guard_issues", [])
        if isinstance(issues, Sequence):
            for issue in issues:
                stdout.write(f"Guard: {issue}\n")
    elif command == "render":
        content = str(data["content"])
        stdout.write(content)
        if not content.endswith("\n"):
            stdout.write("\n")
    elif command == "validate":
        stdout.write(f"{data['gate']}: {'PASS' if data['passed'] else 'FAIL'}\n")
        issues = data.get("issues", [])
        if isinstance(issues, Sequence):
            for issue in issues:
                if isinstance(issue, Mapping):
                    stdout.write(f"- {issue.get('code')}: {issue.get('message')}\n")
        stdout.write(f"{data['semantic_boundary']}\n")
    else:
        stdout.write(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True))
        stdout.write("\n")


def _command_label(arguments: argparse.Namespace) -> str:
    if arguments.subcommand == "library":
        return f"library.{arguments.library_command}"
    if arguments.subcommand == "archive":
        return "archive.prepare" if arguments.prepare else "archive.apply"
    return str(arguments.subcommand)


def main(
    argv: Sequence[str] | None = None,
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    input_stream = stdin or sys.stdin
    output = stdout or sys.stdout
    errors = stderr or sys.stderr
    raw_arguments = list(argv) if argv is not None else sys.argv[1:]
    parser = build_parser()
    try:
        arguments = parser.parse_args(raw_arguments)
    except CLIUsageError as exc:
        command = _requested_command(raw_arguments)
        if "--json" in raw_arguments:
            _emit_json(output, _failure(command, exc))
        else:
            errors.write(f"burst {command}: {exc}\n")
        return 2

    command = _command_label(arguments)
    try:
        if arguments.subcommand == "new":
            data = _run_new(arguments)
        elif arguments.subcommand == "status":
            data = _run_status(arguments)
        elif arguments.subcommand == "resume":
            data = _run_resume(arguments)
        elif arguments.subcommand == "validate":
            data, passed = _run_validate(arguments)
            if not passed:
                if arguments.as_json:
                    exc = CommandPolicyError("deterministic validation gate failed")
                    _emit_json(
                        output,
                        _failure(command, exc, code="validation_failed", data=data),
                    )
                else:
                    _plain_success(command, data, output)
                return 1
        elif arguments.subcommand == "render":
            data = _run_render(arguments)
        elif arguments.subcommand == "snapshot":
            data = _run_snapshot(arguments)
        elif arguments.subcommand == "apply":
            data = _run_apply(arguments, stdin=input_stream)
        elif arguments.subcommand == "archive":
            data = _run_archive(arguments, stdin=input_stream)
        elif arguments.subcommand == "library":
            data = _run_library(arguments)
        else:  # pragma: no cover - argparse owns this branch
            raise AssertionError(f"unhandled subcommand: {arguments.subcommand}")
    except (
        OSError,
        ArchiveError,
        BootstrapError,
        CommandError,
        LearnFileError,
        StateValidationError,
        StoreError,
        UnknownCommandError,
        ValueError,
    ) as exc:
        if arguments.as_json:
            _emit_json(output, _failure(command, exc))
        else:
            errors.write(f"burst {command}: {exc}\n")
        return _error_exit_code(exc)
    except Exception as exc:
        # Preserve the JSON transport contract even for an implementation
        # defect. KeyboardInterrupt and SystemExit remain process-control
        # signals because they inherit directly from BaseException.
        if arguments.as_json:
            _emit_json(output, _failure(command, exc, code="internal_error"))
        else:
            errors.write(f"burst {command}: internal error: {exc}\n")
        return 3

    if arguments.as_json:
        _emit_json(output, _success(command, data))
    else:
        _plain_success(command, data, output)
    return 0


def _requested_command(argv: Sequence[str]) -> str:
    for value in argv:
        if not value.startswith("-"):
            return value
    return "cli"


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
