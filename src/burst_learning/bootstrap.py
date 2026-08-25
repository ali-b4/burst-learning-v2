"""Creation of a new, paired epoch without a mutation bypass."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from importlib.resources import files
import os
from pathlib import Path
import re
from typing import Callable

from .learn_file import render_learn_file
from .models import BurstState, ManagedView
from .projection import initial_sections, managed_object
from .store import EpochStore, StateIntegrityError, atomic_write_bytes, sha256_bytes


class BootstrapError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class BootstrapResult:
    epoch_root: Path
    epoch_id: str
    state_hash: str
    learn_hash: str
    managed_object_id: str


def create_epoch(
    topic: str,
    *,
    root: str | os.PathLike[str],
    epoch_id: str | None = None,
    created_at: str | None = None,
    template_path: str | os.PathLike[str] | None = None,
    clock: Callable[[], datetime] | None = None,
) -> BootstrapResult:
    if not isinstance(topic, str) or not topic.strip():
        raise BootstrapError("topic must be non-empty text")
    now = created_at or _timestamp((clock or (lambda: datetime.now(UTC)))())
    identifier = epoch_id or f"{now[:10]}_{_slug(topic)}"
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,159}", identifier):
        raise BootstrapError("epoch_id does not satisfy the state identifier contract")
    epochs_root = Path(root).absolute()
    if not epochs_root.exists() or not epochs_root.is_dir():
        raise BootstrapError(f"epoch root parent must be an existing directory: {epochs_root}")
    epoch = epochs_root / identifier
    try:
        epoch.mkdir(mode=0o700)
    except FileExistsError as exc:
        raise BootstrapError(f"epoch already exists: {epoch}") from exc

    try:
        store = EpochStore(epoch)
        store.ensure_layout()
        if template_path is not None:
            template = Path(template_path).absolute().read_bytes()
        else:
            source_template = (
                Path(__file__).resolve().parents[2] / "templates" / "LEARN.md"
            )
            template = (
                source_template.read_bytes()
                if source_template.is_file()
                else files("burst_learning")
                .joinpath("templates", "LEARN.md")
                .read_bytes()
            )
        sections = initial_sections(topic.strip())
        managed = managed_object(sections)
        managed_id = store.put_object(managed)
        rendered = render_learn_file(template, sections)
        learn_hash = sha256_bytes(rendered.rendered_learn)
        state = replace(
            BurstState.initial(
                epoch_id=identifier,
                title=topic.strip(),
                created_at=now,
            ),
            managed_view=ManagedView(
                object_id=managed_id,
                learn_file_hash=learn_hash,
            ),
            learner_block_hashes=rendered.learner_block_hashes,
        )
        state.validate()
        # A directory is not considered an epoch until state exists.  The
        # learner projection is placed first so the first committed state
        # never points at a missing LEARN.md.
        atomic_write_bytes(epoch / "LEARN.md", rendered.rendered_learn, root=epoch, mode=0o600)
        state_hash = store.save_state(state, expected_event_seq=0)
        return BootstrapResult(epoch, identifier, state_hash, learn_hash, managed_id)
    except BaseException as exc:
        # Fail closed and preserve diagnostics.  We deliberately do not delete
        # a partially created directory; a later retry cannot mistake it for a
        # successful epoch because either state is absent or pair verification
        # fails.
        if isinstance(exc, BootstrapError):
            raise
        raise BootstrapError(f"cannot create epoch {epoch}: {exc}") from exc


def _slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return (slug or "epoch")[:100]


def _timestamp(value: datetime) -> str:
    if value.tzinfo is None:
        raise StateIntegrityError("bootstrap clock must return a timezone-aware datetime")
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
