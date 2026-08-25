"""Small command-line front door for the deterministic core.

Milestone 1 intentionally exposes read-only status plus version information.
Workflow mutations will be wired through the command registry only after the
two-file ``LEARN.md`` transaction coordinator lands; this module does not
offer a bypass around that boundary.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Sequence, TextIO

from . import __version__
from .models import BurstState, StateValidationError
from .store import (
    EpochStore,
    PathConfinementError,
    StateIntegrityError,
    StateNotFoundError,
    StoreError,
    StoreReadError,
)
from .transactions import TransactionCoordinator


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="burst",
        description="Deterministic workflow core for Burst Learning v2",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    status = subparsers.add_parser("status", help="read and validate an epoch's state")
    status.add_argument("epoch", type=Path, help="path to an epoch directory")
    status.add_argument("--json", action="store_true", dest="as_json")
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


def _emit_json(stream: TextIO, payload: dict[str, object]) -> None:
    stream.write(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    stream.write("\n")


def _error_exit_code(exc: BaseException) -> int:
    if isinstance(exc, PathConfinementError):
        return 4
    if isinstance(
        exc,
        (
            StateValidationError,
            StateNotFoundError,
            StateIntegrityError,
            StoreReadError,
            ValueError,
        ),
    ):
        return 2
    return 3


def _run_status(epoch: Path, *, as_json: bool, stdout: TextIO, stderr: TextIO) -> int:
    try:
        store = EpochStore(epoch)
        coordinator = TransactionCoordinator(store)
        coordinator.reconcile()
        coordinator.verify_current_pair()
        state = BurstState.from_dict(store.load_state())
    except (OSError, StoreError, StateValidationError, ValueError) as exc:
        if as_json:
            _emit_json(
                stdout,
                {
                    "ok": False,
                    "command": "status",
                    "data": None,
                    "error": {"type": type(exc).__name__, "message": str(exc)},
                },
            )
        else:
            stderr.write(f"burst status: {exc}\n")
        return _error_exit_code(exc)

    data = _status_payload(state)
    if as_json:
        _emit_json(
            stdout,
            {"ok": True, "command": "status", "data": data, "error": None},
        )
    else:
        stdout.write(f"{state.title} ({state.epoch_id})\n")
        stdout.write(f"Stage: {state.stage.value}\n")
        stdout.write(
            "Condition: "
            f"{state.condition.value if state.condition is not None else 'terminal'}\n"
        )
        stdout.write(f"Next action: {state.next_action or 'No action required — epoch ended'}\n")
    return 0


def main(
    argv: Sequence[str] | None = None,
    *,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    output = stdout or sys.stdout
    errors = stderr or sys.stderr
    arguments = build_parser().parse_args(argv)
    if arguments.subcommand == "status":
        return _run_status(
            arguments.epoch,
            as_json=arguments.as_json,
            stdout=output,
            stderr=errors,
        )
    raise AssertionError(f"unhandled subcommand: {arguments.subcommand}")


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
