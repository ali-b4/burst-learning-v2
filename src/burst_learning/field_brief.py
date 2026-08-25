"""Evidence-bounded field-brief proposal and materialization."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
from typing import Any, Mapping, Sequence

from .store import atomic_write_bytes, resolve_confined_path, sha256_bytes


class FieldBriefError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class FieldBrief:
    content: bytes
    sha256: str
    demonstrated_count: int
    unresolved_count: int


def build_field_brief(evidence: Mapping[str, Any]) -> FieldBrief:
    """Render only claims explicitly classified by reviewed evidence."""

    raw = _object(evidence, "field brief evidence")
    required = {
        "title",
        "epoch_id",
        "outcome",
        "supported_topic_knowledge",
        "demonstrated_learning",
        "exposure_only",
        "corrected_misconceptions",
        "unresolved_gaps",
        "learner_judgments",
        "sourced_claims",
        "as_of_dates",
        "capstone_result",
        "do_not_infer",
    }
    if set(raw) != required:
        raise FieldBriefError(f"field brief fields must be exactly {sorted(required)!r}")
    title = _text(raw["title"], "title")
    epoch_id = _text(raw["epoch_id"], "epoch_id")
    outcome = _text(raw["outcome"], "outcome")
    if outcome not in {"completed", "completed_with_gaps", "abandoned"}:
        raise FieldBriefError("field brief outcome is invalid")

    supported = _evidence_rows(
        raw["supported_topic_knowledge"], "supported_topic_knowledge"
    )
    demonstrated = _evidence_rows(
        raw["demonstrated_learning"], "demonstrated_learning", allow_empty=True
    )
    exposure = _texts(raw["exposure_only"], "exposure_only", allow_empty=True)
    corrected = _evidence_rows(
        raw["corrected_misconceptions"], "corrected_misconceptions", allow_empty=True
    )
    gaps = _texts(raw["unresolved_gaps"], "unresolved_gaps", allow_empty=True)
    judgments = _evidence_rows(raw["learner_judgments"], "learner_judgments", allow_empty=True)
    sourced = _sourced_rows(raw["sourced_claims"])
    as_of = _texts(raw["as_of_dates"], "as_of_dates", allow_empty=True)
    capstone = _text(raw["capstone_result"], "capstone_result")
    boundaries = _texts(raw["do_not_infer"], "do_not_infer")

    supported_claims = {row["claim"] for row in (*supported, *demonstrated)}
    overlap = supported_claims.intersection(exposure)
    if overlap:
        raise FieldBriefError(
            f"claims cannot be both supported/demonstrated and exposure-only: {sorted(overlap)!r}"
        )
    if outcome == "completed" and gaps:
        raise FieldBriefError("completed outcome cannot conceal unresolved gaps; use completed_with_gaps")
    if outcome == "abandoned" and not supported and not demonstrated and not sourced:
        # No brief should be promoted when there is no supported understanding.
        raise FieldBriefError("abandoned epoch has no supported understanding for a field brief")

    sections = [
        f"# {title} — Field Brief",
        "",
        f"- Epoch: `{epoch_id}`",
        f"- Honest outcome: `{outcome}`",
        "",
        "## Supported topic knowledge",
        "",
        *_render_evidence(supported, empty="No supported topic knowledge recorded."),
        "",
        "## Demonstrated learning",
        "",
        *_render_evidence(demonstrated, empty="No demonstrated learning recorded."),
        "",
        "## Exposure only (not demonstrated)",
        "",
        *_render_bullets(exposure, empty="None recorded."),
        "",
        "## Corrected misconceptions",
        "",
        *_render_evidence(corrected, empty="None recorded."),
        "",
        "## Unresolved gaps",
        "",
        *_render_bullets(gaps, empty="None recorded."),
        "",
        "## Ali's judgments",
        "",
        *_render_evidence(judgments, empty="None recorded."),
        "",
        "## Sourced claims",
        "",
        *_render_sourced(sourced),
        "",
        "## Relevant as-of dates",
        "",
        *_render_bullets(as_of, empty="No time-sensitive claims recorded."),
        "",
        "## Capstone result",
        "",
        capstone,
        "",
        "## Do not infer",
        "",
        *_render_bullets(boundaries),
        "",
    ]
    content = "\n".join(sections).encode("utf-8")
    return FieldBrief(content, sha256_bytes(content), len(demonstrated), len(gaps))


def materialize_field_brief(
    epoch_root: str | os.PathLike[str],
    brief: FieldBrief,
    *,
    expected_hash: str,
) -> Path:
    if brief.sha256 != expected_hash:
        raise FieldBriefError("field brief proposal hash is not exact")
    destination = resolve_confined_path(Path(epoch_root), "FIELD_BRIEF.md")
    if destination.exists():
        existing = destination.read_bytes()
        if sha256_bytes(existing) != expected_hash:
            raise FieldBriefError("existing FIELD_BRIEF.md differs from the approved proposal")
        return destination
    digest = atomic_write_bytes(destination, brief.content, root=Path(epoch_root), mode=0o600)
    if digest != expected_hash:
        raise FieldBriefError("materialized field brief hash mismatch")
    return destination


def _object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, Mapping) or any(not isinstance(key, str) for key in value):
        raise FieldBriefError(f"{label} must be an object")
    return dict(value)


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise FieldBriefError(f"{label} must be non-empty text")
    if "\x00" in value:
        raise FieldBriefError(f"{label} contains a NUL byte")
    return value.strip()


def _texts(value: Any, label: str, *, allow_empty: bool = False) -> tuple[str, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise FieldBriefError(f"{label} must be an array")
    result = tuple(_text(item, f"{label}[]") for item in value)
    if not result and not allow_empty:
        raise FieldBriefError(f"{label} must not be empty")
    if len(result) != len(set(result)):
        raise FieldBriefError(f"{label} contains duplicates")
    return result


def _evidence_rows(
    value: Any, label: str, *, allow_empty: bool = False
) -> tuple[dict[str, str], ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise FieldBriefError(f"{label} must be an array")
    rows = []
    for item in value:
        row = _object(item, f"{label}[]")
        if set(row) != {"claim", "evidence_ref"}:
            raise FieldBriefError(f"{label} rows require claim and evidence_ref")
        rows.append(
            {"claim": _text(row["claim"], "claim"), "evidence_ref": _text(row["evidence_ref"], "evidence_ref")}
        )
    if not rows and not allow_empty:
        raise FieldBriefError(f"{label} must not be empty")
    return tuple(rows)


def _sourced_rows(value: Any) -> tuple[dict[str, Any], ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise FieldBriefError("sourced_claims must be an array")
    rows = []
    for item in value:
        row = _object(item, "sourced_claims[]")
        if set(row) != {"claim", "source_refs", "as_of"}:
            raise FieldBriefError("sourced claim fields must be claim, source_refs, and as_of")
        rows.append(
            {
                "claim": _text(row["claim"], "sourced claim"),
                "source_refs": _texts(row["source_refs"], "source_refs"),
                "as_of": _text(row["as_of"], "as_of"),
            }
        )
    return tuple(rows)


def _render_bullets(values: Sequence[str], *, empty: str | None = None) -> list[str]:
    if not values:
        return [empty or "None recorded."]
    return [f"- {value}" for value in values]


def _render_evidence(rows: Sequence[Mapping[str, str]], *, empty: str) -> list[str]:
    if not rows:
        return [empty]
    return [f"- {row['claim']} _(evidence: `{row['evidence_ref']}`)_" for row in rows]


def _render_sourced(rows: Sequence[Mapping[str, Any]]) -> list[str]:
    if not rows:
        return ["None recorded."]
    return [
        f"- {row['claim']} _(sources: {', '.join(f'`{ref}`' for ref in row['source_refs'])}; as of {row['as_of']})_"
        for row in rows
    ]
