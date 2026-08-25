from __future__ import annotations

from pathlib import Path

import pytest

from burst_learning.field_brief import (
    FieldBriefError,
    build_field_brief,
    materialize_field_brief,
)
from burst_learning.store import UnsafeSymlinkError, sha256_bytes


def _evidence(*, outcome: str = "completed") -> dict[str, object]:
    return {
        "title": "Inference Economics",
        "epoch_id": "2026-08-25_inference-economics",
        "outcome": outcome,
        "supported_topic_knowledge": [
            {
                "claim": "Utilization and batching jointly shape cost per useful token.",
                "evidence_ref": "phase-review:p1",
            }
        ],
        "demonstrated_learning": [
            {
                "claim": "Can connect utilization to unit cost with an explicit boundary.",
                "evidence_ref": "phase-review:p1",
            }
        ],
        "exposure_only": ["Low-level accelerator kernel optimization"],
        "corrected_misconceptions": [
            {
                "claim": "Lower technical cost does not prove durable returns.",
                "evidence_ref": "phase-review:p2",
            }
        ],
        "unresolved_gaps": [],
        "learner_judgments": [
            {
                "claim": "Demand durability remains the underwriting uncertainty.",
                "evidence_ref": "artifact:final.md",
            }
        ],
        "sourced_claims": [
            {
                "claim": "Higher utilization can reduce unit cost.",
                "source_refs": ["resource:p1#worked-example"],
                "as_of": "2026-08-25T10:00:00Z",
            }
        ],
        "as_of_dates": ["Current evidence observed 2026-08-25"],
        "capstone_result": "The exact writing contract passed review.",
        "do_not_infer": [
            "Do not infer mastery of low-level accelerator engineering.",
            "Do not treat Ali's demand thesis as a sourced fact.",
        ],
    }


def test_field_brief_is_deterministic_and_keeps_evidence_categories_distinct() -> None:
    first = build_field_brief(_evidence())
    second = build_field_brief(_evidence())
    rendered = first.content.decode()

    assert first == second
    assert first.sha256 == sha256_bytes(first.content)
    assert first.demonstrated_count == 1
    assert first.unresolved_count == 0
    assert "## Supported topic knowledge" in rendered
    assert "## Demonstrated learning" in rendered
    assert "## Exposure only (not demonstrated)" in rendered
    assert "## Ali's judgments" in rendered
    assert "## Sourced claims" in rendered
    assert "## Relevant as-of dates" in rendered
    assert "## Do not infer" in rendered
    assert "phase-review:p1" in rendered
    assert "resource:p1#worked-example" in rendered


def test_completed_outcome_cannot_hide_unresolved_gaps() -> None:
    evidence = _evidence()
    evidence["unresolved_gaps"] = ["Demand durability remains unresolved."]

    with pytest.raises(FieldBriefError, match="completed_with_gaps"):
        build_field_brief(evidence)


def test_demonstrated_claim_cannot_also_be_exposure_only() -> None:
    evidence = _evidence()
    evidence["exposure_only"] = [
        "Can connect utilization to unit cost with an explicit boundary."
    ]

    with pytest.raises(FieldBriefError, match="both supported/demonstrated and exposure-only"):
        build_field_brief(evidence)


def test_abandonment_requires_demonstrated_supported_understanding() -> None:
    evidence = _evidence(outcome="abandoned")
    evidence["supported_topic_knowledge"] = []
    evidence["demonstrated_learning"] = []
    evidence["sourced_claims"] = []

    with pytest.raises(FieldBriefError, match="supported_topic_knowledge must not be empty"):
        build_field_brief(evidence)


def test_partial_supported_understanding_gets_an_honest_abandoned_brief() -> None:
    evidence = _evidence(outcome="abandoned")
    evidence["unresolved_gaps"] = ["The capstone was not completed."]

    brief = build_field_brief(evidence)

    assert "Honest outcome: `abandoned`" in brief.content.decode()
    assert "The capstone was not completed." in brief.content.decode()


def test_materialization_requires_exact_hash_and_is_idempotent(tmp_path: Path) -> None:
    epoch = tmp_path / "epoch"
    epoch.mkdir()
    brief = build_field_brief(_evidence())

    with pytest.raises(FieldBriefError, match="proposal hash is not exact"):
        materialize_field_brief(epoch, brief, expected_hash="f" * 64)
    assert not (epoch / "FIELD_BRIEF.md").exists()

    first = materialize_field_brief(epoch, brief, expected_hash=brief.sha256)
    second = materialize_field_brief(epoch, brief, expected_hash=brief.sha256)

    assert first == second == epoch / "FIELD_BRIEF.md"
    assert first.read_bytes() == brief.content


def test_materialization_never_overwrites_different_existing_bytes(tmp_path: Path) -> None:
    epoch = tmp_path / "epoch"
    epoch.mkdir()
    destination = epoch / "FIELD_BRIEF.md"
    destination.write_bytes(b"existing approved bytes")
    brief = build_field_brief(_evidence())

    with pytest.raises(FieldBriefError, match="differs from the approved proposal"):
        materialize_field_brief(epoch, brief, expected_hash=brief.sha256)

    assert destination.read_bytes() == b"existing approved bytes"


def test_materialization_refuses_a_symlinked_destination(tmp_path: Path) -> None:
    epoch = tmp_path / "epoch"
    epoch.mkdir()
    outside = tmp_path / "outside.md"
    outside.write_bytes(b"outside sentinel")
    (epoch / "FIELD_BRIEF.md").symlink_to(outside)
    brief = build_field_brief(_evidence())

    with pytest.raises(UnsafeSymlinkError):
        materialize_field_brief(epoch, brief, expected_hash=brief.sha256)

    assert outside.read_bytes() == b"outside sentinel"
