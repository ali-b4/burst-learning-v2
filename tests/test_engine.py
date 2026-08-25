from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from burst_learning.bootstrap import create_epoch
from burst_learning.archive import build_archive_manifest
from burst_learning.capabilities import CapabilityContext
from burst_learning.commands import Role
from burst_learning.engine import CommandEngine, CommandPermissionError
from burst_learning.engine import CommandPolicyError
from burst_learning.models import BurstState, Stage
from burst_learning.store import EpochStore, canonical_json_hash, sha256_bytes
from burst_learning.writing import ArtifactWorkspace


NOW = datetime(2026, 8, 25, 10, 0, tzinfo=UTC)


def _outcome(
    outcome_id: str,
    statement: str,
    *,
    temporal_class: str = "stable",
    freshness_budget_days: int | None = None,
) -> dict[str, object]:
    value: dict[str, object] = {
        "id": outcome_id,
        "statement": statement,
        "resource_role": "teaching",
        "temporal_class": temporal_class,
        "freshness_budget_days": freshness_budget_days,
    }
    return {**value, "content_hash": canonical_json_hash(value)}


def _intake() -> dict[str, object]:
    return {
        "status": "confirmed",
        "goal": "Explain how an AI inference business turns compute into investor economics.",
        "baseline": "Understands basic software businesses and public-market analysis.",
        "depth_boundary": "Investor/operator mechanisms, not kernel implementation details.",
        "out_of_scope": ["Training-cluster engineering"],
        "project": {
            "type": "writing",
            "goal": "Produce a concise investor field paper with a defensible mechanism map.",
            "deliverable": "A 1,500-word investor field paper.",
            "authorship_policy": "Hermes may outline and edit; a full first draft requires explicit opt-in.",
            "acceptance_criteria": [
                "Explains two load-bearing inference-economics mechanisms",
                "Separates sourced claims from Ali's thesis",
            ],
        },
        "confirmation_ref": "chat:user-message:intake-confirmed",
    }


def _plan() -> dict[str, object]:
    first = _outcome(
        "o-mechanism",
        "Explain how utilization and batching change unit economics.",
    )
    second = _outcome(
        "o-evidence",
        "Evaluate a current claim about inference demand using dated evidence.",
        temporal_class="current",
        freshness_budget_days=45,
    )
    phases = [
        {
            "id": "p1",
            "title": "Inference serving mechanism",
            "summary": "Map utilization, batching, latency, and cost per useful token.",
            "outcomes": [first],
            "prerequisite_phase_ids": [],
            "estimated_minutes": 35,
        },
        {
            "id": "p2",
            "title": "Evidence and investor interpretation",
            "summary": "Separate current evidence from a durable mechanism and thesis.",
            "outcomes": [second],
            "prerequisite_phase_ids": ["p1"],
            "estimated_minutes": 40,
        },
    ]
    return {
        "proposal_id": "plan-v1",
        "scope": {
            "goal": _intake()["goal"],
            "baseline": _intake()["baseline"],
            "depth_boundary": _intake()["depth_boundary"],
            "out_of_scope": _intake()["out_of_scope"],
        },
        "project": _intake()["project"],
        "phases": phases,
        "capstone": {
            "outcome": "Write a sourced investor field paper with an Ali-owned thesis.",
            "prerequisite_phase_ids": ["p1", "p2"],
        },
        "approval_envelope": {
            "outcome_hashes": {
                "o-mechanism": first["content_hash"],
                "o-evidence": second["content_hash"],
            },
            "depth_boundary": _intake()["depth_boundary"],
            "workload_minutes": {
                "min_per_phase": 20,
                "max_per_phase": 60,
                "total_max": 100,
            },
            "capstone_constraints": {"mode": "writing", "max_words": 1800},
            "temporal_policies": {
                "o-mechanism": {
                    "temporal_class": "stable",
                    "freshness_budget_days": None,
                },
                "o-evidence": {
                    "temporal_class": "current",
                    "freshness_budget_days": 45,
                },
            },
            "access_policy": {
                "allow_http": False,
                "allow_paid": False,
                "allow_authenticated": False,
                "allowed_local_roots": [],
            },
            "privacy_policy": {"allow_external_private_content": False},
        },
    }


def _none_intake_and_plan() -> tuple[dict[str, object], dict[str, object]]:
    intake = _intake()
    intake["project"] = {
        **intake["project"],
        "type": "none",
        "goal": "Demonstrate the two approved learning outcomes without a capstone.",
        "deliverable": "Reviewed concept-phase work only.",
        "authorship_policy": "Ali owns all learner work; no capstone is produced.",
        "acceptance_criteria": [
            "Both concept phases pass exact review",
            "Closeout preserves supported understanding and boundaries",
        ],
    }
    plan = _plan()
    plan["project"] = dict(intake["project"])
    plan["scope"] = {
        "goal": intake["goal"],
        "baseline": intake["baseline"],
        "depth_boundary": intake["depth_boundary"],
        "out_of_scope": intake["out_of_scope"],
    }
    plan["capstone"] = {
        "outcome": "No capstone; close honestly from reviewed concept evidence.",
        "prerequisite_phase_ids": ["p1", "p2"],
    }
    plan["approval_envelope"] = {
        **plan["approval_envelope"],
        "capstone_constraints": {"mode": "none"},
    }
    return intake, plan


@pytest.fixture
def epoch(tmp_path: Path) -> Path:
    result = create_epoch(
        "AI Inference Economics",
        root=tmp_path,
        epoch_id="2026-08-25_ai-inference",
        created_at="2026-08-25T10:00:00Z",
    )
    return result.epoch_root


def _controller() -> CapabilityContext:
    return CapabilityContext.adapter(
        Role.HERMES_CONTROLLER, origin_reference="adapter:test-controller"
    )


def _user() -> CapabilityContext:
    return CapabilityContext.user_approval(origin_reference="chat:user-message:approval")


def _verifier() -> CapabilityContext:
    return CapabilityContext.adapter(
        Role.RESOURCE_VERIFIER, origin_reference="adapter:test-resource-verifier"
    )


def _through_plan(engine: CommandEngine) -> str:
    engine.apply(
        "record_intake",
        _intake(),
        operation_id="op-intake",
        expected_event_seq=0,
        capability=_controller(),
    )
    proposed = engine.apply(
        "propose_plan",
        _plan(),
        operation_id="op-plan",
        expected_event_seq=1,
        capability=_controller(),
    )
    proposal_hash = str(proposed.data["proposal_hash"])
    engine.apply(
        "approve_plan",
        {"proposal_id": "plan-v1", "proposal_hash": proposal_hash},
        operation_id="op-plan-approve",
        expected_event_seq=2,
        capability=_user(),
    )
    return proposal_hash


def _resource_receipt(
    *,
    resource_id: str,
    outcome_id: str,
    temporal_class: str,
    freshness_budget_days: int | None,
    data_as_of: str | None,
) -> dict[str, object]:
    return {
        "id": resource_id,
        "title": f"Verified teaching for {outcome_id}",
        "role": "teaching",
        "locator": "Read sections 2–3, especially the worked mechanism example.",
        "supports_outcome_ids": [outcome_id],
        "does_not_support": ["Does not establish Ali's investment thesis."],
        "temporal_class": temporal_class,
        "canonical_url": f"https://example.com/{resource_id}",
        "local_path": None,
        "final_url": f"https://example.com/{resource_id}",
        "redirect_chain": [],
        "resolved_ips": ["1.1.1.1"],
        "resolved_hops": [
            {
                "url": f"https://example.com/{resource_id}",
                "resolved_ips": ["1.1.1.1"],
                "http_status": 200,
            }
        ],
        "content_inspected": True,
        "http_status": 200,
        "soft_404": False,
        "generic_redirect": False,
        "login_required": False,
        "paywalled": False,
        "linked_asset_accessible": True,
        "access_passed": True,
        "human_readable": True,
        "mime_type": "text/html",
        "content_fingerprint": "a" * 64,
        "etag": None,
        "last_modified": None,
        "observed_at": "2026-08-25T10:00:00Z",
        "published_at": "2026-08-20T10:00:00Z",
        "data_as_of": data_as_of,
        "freshness_budget_days": freshness_budget_days,
        "replacement_reason": None,
        "predecessor_resource_id": None,
        "primer": None,
        "provenance_ids": [],
        "substitution_assessment": None,
    }


def _record_support_and_pass(
    engine: CommandEngine,
    *,
    phase_index: int,
    start_seq: int,
) -> int:
    plan = _plan()
    phase = plan["phases"][phase_index]
    outcome = phase["outcomes"][0]
    resource_id = f"r-{phase['id']}"
    receipt = _resource_receipt(
        resource_id=resource_id,
        outcome_id=outcome["id"],
        temporal_class=outcome["temporal_class"],
        freshness_budget_days=outcome["freshness_budget_days"],
        data_as_of=(
            "2026-08-20T10:00:00Z"
            if outcome["temporal_class"] == "current"
            else None
        ),
    )
    checked = engine.apply(
        "record_resource_check",
        {
            "phase_id": phase["id"],
            "outcome_id": outcome["id"],
            "phase_start_at": "2026-08-25T10:00:00Z",
            "receipt": receipt,
        },
        operation_id=f"op-resource-{phase['id']}",
        expected_event_seq=start_seq,
        capability=_verifier(),
    )
    resource_object_id = str(checked.data["resource_object_id"])
    support = engine.apply(
        "record_semantic_support",
        {
            "resource_object_id": resource_object_id,
            "support": {
                "phase_id": phase["id"],
                "resource_id": resource_id,
                "resource_payload_hash": resource_object_id,
                "outcome_hashes": {
                    item["id"]: item["content_hash"] for item in phase["outcomes"]
                },
                "verdict": "pass",
                "limitations": ["Review records semantic fit, not independent truth."],
                "answerable": True,
                "reviewed_at": "2026-08-25T10:00:00Z",
            },
        },
        operation_id=f"op-semantic-{phase['id']}",
        expected_event_seq=start_seq + 1,
        capability=_controller(),
    )
    engine.apply_internal(
        "pass_resource_gate",
        {
            "phase_id": phase["id"],
            "phase_start_at": "2026-08-25T10:00:00Z",
        },
        operation_id=f"op-gate-{phase['id']}",
        expected_event_seq=start_seq + 2,
    )
    assert support.data["semantic_object_id"]
    return start_seq + 3


def _phase_packet(phase_index: int) -> dict[str, object]:
    phase = _plan()["phases"][phase_index]
    task = {
        "produce": "Write a six-row mechanism table in the current work block.",
        "why": "The table exposes causal links before any investment conclusion.",
        "shape": "Use columns for input, mechanism, output, evidence, uncertainty, and implication.",
        "example": "Higher batching → more tokens per accelerator-hour → lower unit cost, conditional on latency.",
        "do_not": "Do not write a bullish or bearish recommendation yet.",
        "stop_when": "Stop after six complete rows and one explicit uncertainty per row.",
        "review_standard": "Hermes checks causal accuracy, source boundaries, and whether each uncertainty is explicit.",
    }
    return {
        "phase_id": phase["id"],
        "title": phase["title"],
        "why": "This mechanism is required to make the capstone's investor claims legible.",
        "outcomes": phase["outcomes"],
        "resource_ids": [f"r-{phase['id']}"],
        "task": task,
        "answerability": {
            "kind": "phase_answerability",
            "phase_id": phase["id"],
            "task_hash": canonical_json_hash(task),
            "outcome_hashes": {
                item["id"]: item["content_hash"] for item in phase["outcomes"]
            },
            "verdict": "pass",
            "unstated_prerequisites": [],
            "limitations": [
                "Semantic answerability review does not prove source truth or learner understanding."
            ],
            "reviewed_at": "2026-08-25T10:00:00Z",
        },
    }


def _capstone_contract() -> dict[str, object]:
    return {
        "proposal_id": "capstone-v1",
        "kind": "writing",
        "deliverable": "A 1,500-word investor field paper.",
        "audience": "A technically curious public-markets investor.",
        "thesis_owner": "ali",
        "source_policy": "Cite every load-bearing factual claim; label Ali's thesis and inference.",
        "structure": "Mechanism map, current evidence, thesis, countercase, and decision implications.",
        "length": "1,200–1,800 words",
        "citation_standard": "Inline source references with a dated source list.",
        "authorship_policy": _intake()["project"]["authorship_policy"],
        "allow_ai_first_draft": False,
        "acceptance_criteria": _intake()["project"]["acceptance_criteria"],
        "artifact_path": "artifact/",
        "human_judgment_points": [
            "Ali chooses the investment thesis",
            "Ali approves uncertainty and final voice",
        ],
    }


def _edit_and_sync(engine: CommandEngine, epoch: Path, *, seq: int, addition: str, op: str) -> int:
    path = epoch / "LEARN.md"
    data = path.read_bytes()
    marker = b"<!-- BL:USER:WORK:END phase=p1 -->"
    insertion = f"\n{addition}\n\n".encode()
    path.write_bytes(data.replace(marker, insertion + marker, 1))
    observed = path.read_bytes()
    engine.apply(
        "sync_learner_edits",
        {"complete_file_hash": sha256_bytes(observed)},
        operation_id=op,
        expected_event_seq=seq,
        capability=CapabilityContext.learner_file(
            origin_reference=f"learner-file:{sha256_bytes(observed)}"
        ),
    )
    return seq + 1


def _review_current_phase(
    engine: CommandEngine,
    *,
    phase_id: str,
    seq: int,
    contract: dict[str, object] | None,
) -> tuple[int, str]:
    state = BurstState.from_dict(engine.store.load_state())
    hashes = dict(state.learner_block_hashes)
    engine.apply(
        "request_phase_review",
        {
            "phase_id": phase_id,
            "learn_file_hash": state.managed_view.learn_file_hash,
            "learner_block_hashes": hashes,
        },
        operation_id=f"op-request-{phase_id}",
        expected_event_seq=seq,
        capability=_user(),
    )
    state = BurstState.from_dict(engine.store.load_state())
    hashes = dict(state.learner_block_hashes)
    review = engine.apply(
        "record_phase_review",
        {
            "phase_id": phase_id,
            "learn_file_hash": state.managed_view.learn_file_hash,
            "learner_block_hashes": hashes,
            "questions": [
                {
                    "question": "Which conclusion is source-backed versus my inference?",
                    "disposition": "answered",
                    "answer": "The mechanism and dated observations are sourced; the investment conclusion remains Ali's inference.",
                }
            ],
            "verdict": "pass",
            "review": "The mechanism is explicit, the evidence boundary is honest, and uncertainty remains visible.",
            "distilled_takeaway": "Utilization changes unit cost, while the investor conclusion also depends on demand and price durability.",
            "valid_work": ["Mechanism chain", "Uncertainty column"],
            "missing_delta": None,
            "capstone_contract": contract,
        },
        operation_id=f"op-review-{phase_id}",
        expected_event_seq=seq + 1,
        capability=_controller(),
    )
    return seq + 2, str(review.data["review_object_id"])


def test_bootstrap_intake_plan_and_exact_approval(epoch: Path) -> None:
    engine = CommandEngine(epoch, clock=lambda: NOW)
    intake = engine.apply(
        "record_intake",
        _intake(),
        operation_id="op-intake",
        expected_event_seq=0,
        capability=_controller(),
    )
    assert intake.stage == "planning"

    proposed = engine.apply(
        "propose_plan",
        _plan(),
        operation_id="op-plan",
        expected_event_seq=1,
        capability=_controller(),
    )
    proposal_hash = proposed.data["proposal_hash"]
    approved = engine.apply(
        "approve_plan",
        {"proposal_id": "plan-v1", "proposal_hash": proposal_hash},
        operation_id="op-plan-approve",
        expected_event_seq=2,
        capability=_user(),
    )

    state = BurstState.from_dict(EpochStore(epoch).load_state())
    assert approved.stage == "resource_validation"
    assert state.stage is Stage.RESOURCE_VALIDATION
    assert state.approved_plan is not None
    assert state.approved_plan.content_hash == proposal_hash
    assert state.approved_plan.user_origin_ref == "chat:user-message:approval"
    assert state.events[-1].proposal_hash == proposal_hash
    assert sha256_bytes((epoch / "LEARN.md").read_bytes()) == state.managed_view.learn_file_hash


def test_unauthorized_command_changes_neither_authoritative_file(epoch: Path) -> None:
    engine = CommandEngine(epoch, clock=lambda: NOW)
    before_state = (epoch / ".burst.json").read_bytes()
    before_learn = (epoch / "LEARN.md").read_bytes()

    with pytest.raises(CommandPermissionError):
        engine.apply(
            "record_intake",
            _intake(),
            operation_id="op-forbidden",
            expected_event_seq=0,
            capability=_user(),
        )

    assert (epoch / ".burst.json").read_bytes() == before_state
    assert (epoch / "LEARN.md").read_bytes() == before_learn


def test_resource_gate_and_phase_release(epoch: Path) -> None:
    engine = CommandEngine(epoch, clock=lambda: NOW)
    _through_plan(engine)
    seq = _record_support_and_pass(engine, phase_index=0, start_seq=3)

    released = engine.apply(
        "release_phase",
        {
            "phase_packet": _phase_packet(0),
            "phase_start_at": "2026-08-25T10:00:00Z",
        },
        operation_id="op-release-p1",
        expected_event_seq=seq,
        capability=_controller(),
    )

    state = BurstState.from_dict(EpochStore(epoch).load_state())
    assert released.stage == "concepts"
    assert state.current_phase_id == "p1"
    assert state.phases[0].resource_ids == ("r-p1",)
    learn = (epoch / "LEARN.md").read_text()
    assert "Write a six-row mechanism table" in learn
    assert "https://example.com/r-p1" in learn
    assert "resource audit" not in learn.lower()


def test_vague_phase_task_is_rejected_before_release(epoch: Path) -> None:
    engine = CommandEngine(epoch, clock=lambda: NOW)
    _through_plan(engine)
    seq = _record_support_and_pass(engine, phase_index=0, start_seq=3)
    packet = _phase_packet(0)
    packet["task"] = {
        **packet["task"],
        "produce": "Architecture choices:",
    }
    state_before = (epoch / ".burst.json").read_bytes()
    learn_before = (epoch / "LEARN.md").read_bytes()

    with pytest.raises(CommandPolicyError, match="vague"):
        engine.apply(
            "release_phase",
            {
                "phase_packet": packet,
                "phase_start_at": "2026-08-25T10:00:00Z",
            },
            operation_id="op-release-vague",
            expected_event_seq=seq,
            capability=_controller(),
        )

    assert (epoch / ".burst.json").read_bytes() == state_before
    assert (epoch / "LEARN.md").read_bytes() == learn_before


def test_complete_writing_epoch_closeout_archive_and_resume(epoch: Path, tmp_path: Path) -> None:
    engine = CommandEngine(epoch, clock=lambda: NOW)
    _through_plan(engine)

    seq = _record_support_and_pass(engine, phase_index=0, start_seq=3)
    engine.apply(
        "release_phase",
        {"phase_packet": _phase_packet(0), "phase_start_at": "2026-08-25T10:00:00Z"},
        operation_id="op-release-p1",
        expected_event_seq=seq,
        capability=_controller(),
    )
    seq += 1
    seq = _edit_and_sync(
        engine,
        epoch,
        seq=seq,
        addition="Ali phase 1: utilization → more useful tokens per accelerator-hour → lower unit cost, bounded by latency and demand.",
        op="op-sync-p1",
    )
    seq, review_id = _review_current_phase(
        engine, phase_id="p1", seq=seq, contract=None
    )
    engine.apply_internal(
        "advance_phase",
        {"phase_id": "p1", "review_object_id": review_id},
        operation_id="op-advance-p1",
        expected_event_seq=seq,
    )
    seq += 1

    seq = _record_support_and_pass(engine, phase_index=1, start_seq=seq)
    engine.apply(
        "release_phase",
        {"phase_packet": _phase_packet(1), "phase_start_at": "2026-08-25T10:00:00Z"},
        operation_id="op-release-p2",
        expected_event_seq=seq,
        capability=_controller(),
    )
    seq += 1
    seq = _edit_and_sync(
        engine,
        epoch,
        seq=seq,
        addition="Ali phase 2: the current demand observation is dated evidence; persistence and valuation remain my thesis under uncertainty.",
        op="op-sync-p2",
    )
    contract = _capstone_contract()
    seq, review_id = _review_current_phase(
        engine, phase_id="p2", seq=seq, contract=contract
    )
    engine.apply_internal(
        "advance_phase",
        {"phase_id": "p2", "review_object_id": review_id},
        operation_id="op-advance-p2",
        expected_event_seq=seq,
    )
    seq += 1
    state = BurstState.from_dict(engine.store.load_state())
    contract_ref = state.capstone_contracts[0]
    engine.apply(
        "approve_capstone_contract",
        {
            "proposal_id": contract_ref.proposal_id,
            "proposal_hash": contract_ref.content_hash,
        },
        operation_id="op-capstone-approve",
        expected_event_seq=seq,
        capability=_user(),
    )
    seq += 1

    workspace = ArtifactWorkspace(epoch)
    final = workspace.write_text(
        "final.md",
        "# Inference Economics\n\nUtilization can lower unit cost [S1]. Demand durability is Ali's thesis, not a sourced fact.\n",
    )
    receipt_without_binding = {
        "contract_hash": canonical_json_hash(contract),
        "final_path": "final.md",
        "final_hash": final.sha256,
        "status": "pass",
        "claims": [
            {
                "text": "Utilization can lower unit cost.",
                "classification": "sourced",
                "load_bearing": True,
                "citation_refs": ["S1"],
            },
            {
                "text": "Demand will remain durable.",
                "classification": "ali_thesis",
                "load_bearing": True,
                "citation_refs": [],
            },
        ],
        "acceptance_results": {
            criterion: True for criterion in contract["acceptance_criteria"]
        },
        "authorship": {
            "thesis_chosen_by": "ali",
            "first_draft_generated_by_ai": False,
            "ali_final_voice_approved": True,
        },
        "provider_incidents": [],
        "reviewed_at": "2026-08-25T10:00:00Z",
    }
    session = engine.apply(
        "record_session_close",
        {
            "last_completed_action": "Ali approved the final paper's thesis and voice.",
            "learning_demonstrated": ["Built a sourced mechanism map"],
            "remaining_confusion": [],
            "system_defects": [],
            "unresolved_questions": [],
            "next_action": "Approve closeout",
            "condition": "active",
            "condition_reason": None,
            "capstone_receipt": {
                "approved_contract_object_id": contract_ref.object_id,
                **receipt_without_binding,
            },
            "closeout_evidence": {
                "title": "AI Inference Economics",
                "epoch_id": "2026-08-25_ai-inference",
                "outcome": "completed",
                "supported_topic_knowledge": [
                    {
                        "claim": "Utilization and batching can change cost per useful token under latency constraints.",
                        "evidence_ref": "phase-review:p1",
                    }
                ],
                "demonstrated_learning": [
                    {
                        "claim": "Can connect utilization and batching to unit cost with explicit uncertainty.",
                        "evidence_ref": "phase-review:p1",
                    }
                ],
                "exposure_only": ["Low-level accelerator kernel optimization"],
                "corrected_misconceptions": [
                    {
                        "claim": "Lower technical cost does not alone prove durable investor returns.",
                        "evidence_ref": "phase-review:p2",
                    }
                ],
                "unresolved_gaps": [],
                "learner_judgments": [
                    {
                        "claim": "Demand durability is the central underwriting uncertainty.",
                        "evidence_ref": "artifact:final.md",
                    }
                ],
                "sourced_claims": [
                    {
                        "claim": "Higher utilization can reduce unit cost.",
                        "source_refs": ["r-p1"],
                        "as_of": "2026-08-25T10:00:00Z",
                    }
                ],
                "as_of_dates": ["Current demand evidence observed 2026-08-25"],
                "capstone_result": "The final paper passed both exact acceptance criteria.",
                "do_not_infer": [
                    "Do not infer mastery of low-level accelerator engineering.",
                    "Do not treat Ali's demand thesis as a sourced fact.",
                ],
            },
            "outcome_proposal": {
                "outcome": "completed",
                "rationale": "Both planned outcomes and the exact writing contract passed review.",
                "unresolved_gaps": [],
            },
            "closeout_review": {
                "verdict": "pass",
                "limitations": [
                    "The honesty review checks evidence boundaries but does not prove durable mastery."
                ],
                "reviewed_at": "2026-08-25T10:00:00Z",
            },
        },
        operation_id="op-session-close",
        expected_event_seq=seq,
        capability=_controller(),
    )
    seq += 1
    closeout = session.data["closeout"]
    engine.apply(
        "approve_closeout",
        {
            "closeout_object_id": closeout["closeout_object_id"],
            "outcome_hash": closeout["outcome_hash"],
            "field_brief_hash": closeout["field_brief_hash"],
            "field_brief_content_hash": closeout["field_brief_content_hash"],
            "approval_hash": closeout["approval_hash"],
        },
        operation_id="op-closeout-approve",
        expected_event_seq=seq,
        capability=_user(),
    )
    seq += 1
    closeout_validation = engine.validate("closeout")
    assert closeout_validation.passed, closeout_validation.to_dict()

    archive_root = tmp_path / "archives"
    library_root = tmp_path / "library"
    archive_payload = engine.build_archive_proposal(
        operation_id="op-archive",
        archive_root=archive_root,
        destination="2026-08-25_ai-inference/v1",
        library_root=library_root,
        library_name="2026-08-25_ai-inference.md",
    )
    archived = engine.apply(
        "archive_copy",
        archive_payload,
        operation_id="op-archive",
        expected_event_seq=seq,
        capability=_user(),
    )

    final_state = BurstState.from_dict(engine.store.load_state())
    archive_validation = engine.validate("archive")
    assert archive_validation.passed, archive_validation.to_dict()
    assert archived.outcome == "completed"
    assert final_state.archive_status.value == "archived_copy"
    assert (archive_root / "2026-08-25_ai-inference/v1/FIELD_BRIEF.md").is_file()
    assert (
        library_root / "field-briefs/2026-08-25_ai-inference.md"
    ).read_bytes() == (epoch / "FIELD_BRIEF.md").read_bytes()
    assert "FIELD_BRIEF.md" not in (library_root / "INDEX.md").read_text()
    assert "2026-08-25_ai-inference.md" in (library_root / "INDEX.md").read_text()
    resumed = engine.resume()
    assert resumed.state.outcome is not None
    assert resumed.guard_issues == ()


def test_project_type_none_closes_directly_from_reviewed_concepts(epoch: Path) -> None:
    engine = CommandEngine(epoch, clock=lambda: NOW)
    intake, plan = _none_intake_and_plan()
    engine.apply(
        "record_intake",
        intake,
        operation_id="op-none-intake",
        expected_event_seq=0,
        capability=_controller(),
    )
    proposed = engine.apply(
        "propose_plan",
        plan,
        operation_id="op-none-plan",
        expected_event_seq=1,
        capability=_controller(),
    )
    engine.apply(
        "approve_plan",
        {"proposal_id": "plan-v1", "proposal_hash": proposed.data["proposal_hash"]},
        operation_id="op-none-plan-approve",
        expected_event_seq=2,
        capability=_user(),
    )

    seq = 3
    for phase_index, phase_id in enumerate(("p1", "p2")):
        seq = _record_support_and_pass(engine, phase_index=phase_index, start_seq=seq)
        engine.apply(
            "release_phase",
            {
                "phase_packet": _phase_packet(phase_index),
                "phase_start_at": "2026-08-25T10:00:00Z",
            },
            operation_id=f"op-none-release-{phase_id}",
            expected_event_seq=seq,
            capability=_controller(),
        )
        seq += 1
        seq = _edit_and_sync(
            engine,
            epoch,
            seq=seq,
            addition=f"Ali {phase_id}: reviewed concept work with an explicit evidence boundary.",
            op=f"op-none-sync-{phase_id}",
        )
        seq, review_id = _review_current_phase(
            engine,
            phase_id=phase_id,
            seq=seq,
            contract=None,
        )
        engine.apply_internal(
            "advance_phase",
            {"phase_id": phase_id, "review_object_id": review_id},
            operation_id=f"op-none-advance-{phase_id}",
            expected_event_seq=seq,
        )
        seq += 1

    state = BurstState.from_dict(engine.store.load_state())
    assert state.stage is Stage.CLOSEOUT
    assert state.current_phase_id is None
    session = engine.apply(
        "record_session_close",
        {
            "last_completed_action": "Both concept phases passed review.",
            "learning_demonstrated": ["Separated mechanisms, evidence, and judgment"],
            "remaining_confusion": [],
            "system_defects": [],
            "unresolved_questions": [],
            "next_action": "Approve closeout",
            "condition": "active",
            "condition_reason": None,
            "capstone_receipt": None,
            "closeout_evidence": {
                "title": "AI Inference Economics",
                "epoch_id": "2026-08-25_ai-inference",
                "outcome": "completed",
                "supported_topic_knowledge": [
                    {
                        "claim": "Utilization affects unit cost only within latency and demand constraints.",
                        "evidence_ref": "phase-review:p1",
                    }
                ],
                "demonstrated_learning": [
                    {
                        "claim": "Can distinguish a dated observation from an investment thesis.",
                        "evidence_ref": "phase-review:p2",
                    }
                ],
                "exposure_only": ["Low-level accelerator kernel engineering"],
                "corrected_misconceptions": [],
                "unresolved_gaps": [],
                "learner_judgments": [],
                "sourced_claims": [
                    {
                        "claim": "Batching can improve accelerator utilization.",
                        "source_refs": ["r-p1"],
                        "as_of": "2026-08-25T10:00:00Z",
                    }
                ],
                "as_of_dates": ["2026-08-25T10:00:00Z"],
                "capstone_result": "No capstone was selected; both concept reviews passed.",
                "do_not_infer": [
                    "Do not infer production inference-engineering capability."
                ],
            },
            "outcome_proposal": {
                "outcome": "completed",
                "rationale": "Every approved concept outcome passed review.",
                "unresolved_gaps": [],
            },
            "closeout_review": {
                "verdict": "pass",
                "limitations": [
                    "The review checks evidence boundaries, not durable mastery."
                ],
                "reviewed_at": "2026-08-25T10:00:00Z",
            },
        },
        operation_id="op-none-session-close",
        expected_event_seq=seq,
        capability=_controller(),
    )
    seq += 1
    closeout = session.data["closeout"]
    engine.apply(
        "approve_closeout",
        {
            "closeout_object_id": closeout["closeout_object_id"],
            "outcome_hash": closeout["outcome_hash"],
            "field_brief_hash": closeout["field_brief_hash"],
            "field_brief_content_hash": closeout["field_brief_content_hash"],
            "approval_hash": closeout["approval_hash"],
        },
        operation_id="op-none-closeout-approve",
        expected_event_seq=seq,
        capability=_user(),
    )

    final = BurstState.from_dict(engine.store.load_state())
    assert final.outcome is not None and final.outcome.value == "completed"
    assert engine.validate("closeout").passed
    assert (epoch / "FIELD_BRIEF.md").is_file()


def test_early_abandonment_closes_and_archives_without_a_field_brief(
    epoch: Path, tmp_path: Path
) -> None:
    engine = CommandEngine(epoch, clock=lambda: NOW)
    session = engine.apply(
        "record_session_close",
        {
            "last_completed_action": "Ali ended the burst before learning began.",
            "learning_demonstrated": [],
            "remaining_confusion": ["The topic was not studied."],
            "system_defects": [],
            "unresolved_questions": [],
            "next_action": "Approve abandoned closeout",
            "condition": "active",
            "condition_reason": None,
            "capstone_receipt": None,
            "closeout_evidence": None,
            "outcome_proposal": {
                "outcome": "abandoned",
                "rationale": "Ali chose not to continue this burst.",
                "unresolved_gaps": ["The topic was not studied."],
            },
            "closeout_review": {
                "verdict": "pass",
                "limitations": [
                    "No supported understanding was established, so no field brief may be emitted."
                ],
                "reviewed_at": "2026-08-25T10:00:00Z",
            },
        },
        operation_id="op-abandon-before-learning",
        expected_event_seq=0,
        capability=_controller(),
    )
    closeout = session.data["closeout"]
    assert closeout["field_brief_hash"] is None
    assert closeout["field_brief_content_hash"] is None
    assert not (epoch / "FIELD_BRIEF.md").exists()

    approved = engine.apply(
        "approve_closeout",
        {
            "closeout_object_id": closeout["closeout_object_id"],
            "outcome_hash": closeout["outcome_hash"],
            "field_brief_hash": None,
            "field_brief_content_hash": None,
            "approval_hash": closeout["approval_hash"],
        },
        operation_id="op-approve-early-abandonment",
        expected_event_seq=1,
        capability=_user(),
    )
    assert approved.outcome == "abandoned"
    assert engine.validate("closeout").passed
    assert not (epoch / "FIELD_BRIEF.md").exists()

    archive_root = tmp_path / "archives"
    library_root = tmp_path / "library"
    archive_payload = engine.build_archive_proposal(
        operation_id="op-archive-early-abandonment",
        archive_root=archive_root,
        destination="2026-08-25_ai-inference/abandoned",
        library_root=library_root,
        library_name="2026-08-25_ai-inference.md",
    )
    assert archive_payload["field_brief_hash"] is None
    assert archive_payload["field_brief_content_hash"] is None
    archived = engine.apply(
        "archive_copy",
        archive_payload,
        operation_id="op-archive-early-abandonment",
        expected_event_seq=2,
        capability=_user(),
    )

    assert archived.data["field_brief_promotion"] is None
    assert engine.validate("archive").passed
    destination = archive_root / "2026-08-25_ai-inference/abandoned"
    assert destination.is_dir()
    assert not (destination / "FIELD_BRIEF.md").exists()
    assert not library_root.exists()
