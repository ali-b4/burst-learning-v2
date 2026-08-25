from __future__ import annotations

from pathlib import Path

import pytest

import burst_learning.writing as writing_module
from burst_learning.store import PathConfinementError, UnsafeSymlinkError, canonical_json_hash
from burst_learning.writing import (
    ArtifactWorkspace,
    WritingPolicyError,
    validate_writing_receipt,
)


def _workspace(tmp_path: Path) -> ArtifactWorkspace:
    epoch = tmp_path / "epoch"
    epoch.mkdir()
    return ArtifactWorkspace(epoch)


def _contract(*, allow_ai_first_draft: bool = False) -> dict[str, object]:
    return {
        "proposal_id": "capstone-v1",
        "kind": "writing",
        "deliverable": "A supported mechanism note.",
        "audience": "A technically curious investor.",
        "thesis_owner": "ali",
        "source_policy": "Cite load-bearing factual claims.",
        "structure": "Mechanism, evidence, thesis, countercase.",
        "length": "400–700 words",
        "citation_standard": "Inline source references.",
        "authorship_policy": "Ali owns thesis and final voice; AI may outline and edit.",
        "allow_ai_first_draft": allow_ai_first_draft,
        "acceptance_criteria": ["Explains the mechanism", "Separates thesis from fact"],
        "artifact_path": "artifact/",
        "human_judgment_points": ["Ali chooses the thesis", "Ali approves final voice"],
    }


def _receipt(
    contract: dict[str, object],
    *,
    final_path: str | None,
    final_hash: str | None,
    status: str = "pass",
    first_draft_generated_by_ai: bool = False,
    ali_final_voice_approved: bool = True,
    provider_incidents: list[str] | None = None,
) -> dict[str, object]:
    return {
        "contract_hash": canonical_json_hash(contract),
        "final_path": final_path,
        "final_hash": final_hash,
        "status": status,
        "claims": [
            {
                "text": "Utilization affects unit cost.",
                "classification": "sourced",
                "load_bearing": True,
                "citation_refs": ["source-1#section-2"],
            },
            {
                "text": "The durability is investable.",
                "classification": "ali_thesis",
                "load_bearing": True,
                "citation_refs": [],
            },
        ],
        "acceptance_results": {
            "Explains the mechanism": True,
            "Separates thesis from fact": True,
        },
        "authorship": {
            "thesis_chosen_by": "ali",
            "first_draft_generated_by_ai": first_draft_generated_by_ai,
            "ali_final_voice_approved": ali_final_voice_approved,
        },
        "provider_incidents": provider_incidents or [],
        "reviewed_at": "2026-08-25T10:00:00Z",
    }


@pytest.mark.parametrize(
    "relative",
    ["../outside.md", "nested/../../outside.md", "/absolute.md", ""],
)
def test_project_workspace_rejects_every_lexical_escape(
    tmp_path: Path,
    relative: str,
) -> None:
    workspace = _workspace(tmp_path)
    outside = tmp_path / "outside.md"

    with pytest.raises(PathConfinementError):
        workspace.write_text(relative, "must stay confined")

    assert not outside.exists()


def test_project_workspace_rejects_symlinked_parent_without_touching_target(
    tmp_path: Path,
) -> None:
    workspace = _workspace(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (workspace.root / "escape").symlink_to(outside, target_is_directory=True)

    with pytest.raises(UnsafeSymlinkError):
        workspace.write_text("escape/result.md", "must not escape")

    assert list(outside.iterdir()) == []


def test_project_workspace_rejects_symlinked_file_on_read_and_manifest(
    tmp_path: Path,
) -> None:
    workspace = _workspace(tmp_path)
    outside = tmp_path / "private.md"
    outside.write_bytes(b"private sentinel")
    (workspace.root / "linked.md").symlink_to(outside)

    with pytest.raises(UnsafeSymlinkError):
        workspace.read_bytes("linked.md")
    with pytest.raises(PathConfinementError):
        workspace.manifest()

    assert outside.read_bytes() == b"private sentinel"


def test_workspace_manifest_is_sorted_and_hashes_exact_real_bytes(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    second = workspace.write_bytes("zeta.md", b"zeta\x00bytes")
    first = workspace.write_text("nested/alpha.md", "α exact text\n")

    manifest = workspace.manifest()

    assert [item.path for item in manifest] == ["nested/alpha.md", "zeta.md"]
    assert manifest[0] == first
    assert manifest[1] == second


def test_workspace_read_loops_until_eof_when_os_returns_short_chunks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = _workspace(tmp_path)
    exact = (b"short-read-boundary\x00" * 100_000) + b"tail"
    written = workspace.write_bytes("large.bin", exact)
    real_read = writing_module.os.read

    def short_read(descriptor: int, count: int) -> bytes:
        return real_read(descriptor, min(count, 37))

    monkeypatch.setattr(writing_module.os, "read", short_read)

    assert workspace.read_bytes("large.bin") == exact
    assert workspace.manifest() == (written,)


def test_ai_first_draft_requires_exact_contract_opt_in(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    final = workspace.write_text("final.md", "# Ali's final note\n")
    contract = _contract(allow_ai_first_draft=False)
    receipt = _receipt(
        contract,
        final_path=final.path,
        final_hash=final.sha256,
        first_draft_generated_by_ai=True,
    )

    rejected = validate_writing_receipt(contract, receipt, workspace=workspace)
    assert rejected.passed is False
    assert "AI first draft was not explicitly opted into by the contract" in rejected.issues

    opted_in = _contract(allow_ai_first_draft=True)
    receipt["contract_hash"] = canonical_json_hash(opted_in)
    accepted = validate_writing_receipt(opted_in, receipt, workspace=workspace)
    assert accepted.passed is True


def test_provider_failure_can_close_honestly_without_fabricating_an_artifact(
    tmp_path: Path,
) -> None:
    workspace = _workspace(tmp_path)
    contract = _contract()
    receipt = _receipt(
        contract,
        final_path=None,
        final_hash=None,
        status="blocked",
        ali_final_voice_approved=False,
        provider_incidents=["Provider unavailable after two bounded retries."],
    )

    result = validate_writing_receipt(contract, receipt, workspace=workspace)

    assert result.passed is True
    assert result.final_file is None


def test_blocked_outcome_requires_an_exact_provider_incident(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    contract = _contract()
    receipt = _receipt(
        contract,
        final_path=None,
        final_hash=None,
        status="blocked",
        ali_final_voice_approved=False,
    )

    result = validate_writing_receipt(contract, receipt, workspace=workspace)

    assert result.passed is False
    assert "blocked provider outcome has no incident explanation" in result.issues


def test_receipt_path_escape_is_a_gate_failure_not_an_external_read(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    outside = tmp_path / "outside.md"
    outside.write_text("outside sentinel")
    contract = _contract()
    receipt = _receipt(
        contract,
        final_path="../outside.md",
        final_hash="a" * 64,
    )

    result = validate_writing_receipt(contract, receipt, workspace=workspace)

    assert result.passed is False
    assert any("final artifact is unavailable" in issue for issue in result.issues)
    assert outside.read_text() == "outside sentinel"


def test_external_receipt_cannot_inject_commands_or_policy_fields(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    final = workspace.write_text("final.md", "# Note\n")
    contract = _contract()
    receipt = _receipt(contract, final_path=final.path, final_hash=final.sha256)
    receipt["command"] = "approve_closeout"

    with pytest.raises(WritingPolicyError, match="receipt fields must be exactly"):
        validate_writing_receipt(contract, receipt, workspace=workspace)


@pytest.mark.parametrize(
    "reviewed_at",
    ["not-a-time", "2026-08-25T10:00:00"],
)
def test_writing_receipt_requires_timezone_bound_review_timestamp(
    tmp_path: Path,
    reviewed_at: str,
) -> None:
    workspace = _workspace(tmp_path)
    final = workspace.write_text("final.md", "# Note\n")
    contract = _contract()
    receipt = _receipt(contract, final_path=final.path, final_hash=final.sha256)
    receipt["reviewed_at"] = reviewed_at

    with pytest.raises(WritingPolicyError, match="reviewed_at"):
        validate_writing_receipt(contract, receipt, workspace=workspace)
