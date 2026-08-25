from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any

import pytest

from burst_learning.models import BurstState, initial_state
from burst_learning.store import canonical_json_hash
from burst_learning.validate import (
    BoundArtifact,
    EnforcementClass,
    Gate,
    SEMANTIC_BOUNDARY,
    ValidationInputs,
    validate_archive,
    validate_capstone,
    validate_closeout,
    validate_gate,
    validate_phase,
    validate_plan,
    validate_resources,
    validate_state_integrity,
)


HASH_A = "a" * 64
HASH_B = "b" * 64
CREATED = "2026-08-25T09:00:00Z"
UPDATED = "2026-08-25T11:00:00Z"
AS_OF = "2026-08-25T10:30:00Z"


def _bound(payload: dict[str, Any]) -> BoundArtifact:
    return BoundArtifact(canonical_json_hash(payload), payload)


def _outcome(
    outcome_id: str,
    *,
    role: str,
    temporal: str,
    budget: int | None,
) -> dict[str, Any]:
    return {
        "id": outcome_id,
        "statement": f"Explain and apply {outcome_id}",
        "content_hash": canonical_json_hash({"outcome": outcome_id}),
        "resource_role": role,
        "temporal_class": temporal,
        "freshness_budget_days": budget,
    }


def _phase(
    phase_id: str,
    outcome: dict[str, Any],
    resource_id: str,
    *,
    status: str,
    prerequisite_ids: list[str],
    verdict: str | None,
    questions: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "id": phase_id,
        "title": f"Phase {phase_id}",
        "status": status,
        "outcomes": [deepcopy(outcome)],
        "prerequisite_phase_ids": prerequisite_ids,
        "resource_ids": [resource_id],
        "task_summary": f"Produce the structured {phase_id} comparison.",
        "review_verdict": verdict,
        "unresolved_questions": questions or [],
    }


def _resource(
    resource_id: str,
    outcome_id: str,
    *,
    role: str,
    temporal: str,
    budget: int | None,
    data_as_of: str | None,
) -> dict[str, Any]:
    return {
        "id": resource_id,
        "title": f"Source {resource_id}",
        "role": role,
        "locator": "Section 2, paragraphs 3-6",
        "content_inspected": True,
        "observed_at": "2026-08-25T10:10:00Z",
        "supports_outcome_ids": [outcome_id],
        "does_not_support": ["Does not establish unrelated market forecasts"],
        "temporal_class": temporal,
        "verdict": "pass",
        "canonical_url": f"https://example.com/{resource_id}",
        "local_path": None,
        "final_url": f"https://example.com/{resource_id}/article",
        "content_fingerprint": canonical_json_hash({"resource": resource_id}),
        "etag": None,
        "last_modified": None,
        "soft_404": False,
        "redirected": True,
        "access_passed": True,
        "human_readable": True,
        "published_at": "2026-08-20T00:00:00Z",
        "data_as_of": data_as_of,
        "freshness_budget_days": budget,
        "replacement_reason": None,
        "predecessor_resource_id": None,
        "primer_hash": None,
        "provenance_ids": [],
    }


_ROLE = {
    "approve_plan": "ali_approval_channel",
    "record_resource_check": "resource_verifier",
    "record_semantic_support": "hermes_controller",
    "pass_resource_gate": "deterministic_core",
    "release_phase": "hermes_controller",
    "advance_phase": "deterministic_core",
    "approve_capstone_contract": "ali_approval_channel",
    "record_session_close": "hermes_controller",
    "approve_closeout": "ali_approval_channel",
    "archive_copy": "ali_approval_channel",
}


def _event(
    seq: int,
    command: str,
    prior_stage: str,
    resulting_stage: str,
    *,
    object_ids: list[str] | None = None,
    proposal_hash: str | None = None,
    prior_condition: str | None = "active",
    resulting_condition: str | None = "active",
    operation_id: str | None = None,
) -> dict[str, Any]:
    user_origin = (
        f"chat:user-message:{seq}"
        if command
        in {
            "approve_plan",
            "approve_capstone_contract",
            "approve_closeout",
            "archive_copy",
        }
        else None
    )
    return {
        "seq": seq,
        "event_id": f"event-{seq}",
        "operation_id": operation_id or f"operation-{seq}",
        "command": command,
        "authorized_role": _ROLE[command],
        "prior_stage": prior_stage,
        "resulting_stage": resulting_stage,
        "prior_condition": prior_condition,
        "resulting_condition": resulting_condition,
        "payload_hash": canonical_json_hash({"command": command, "seq": seq}),
        "object_ids": object_ids or [],
        "system_version": "2.0.0",
        "policy_version": "2.0.0",
        "timestamp": f"2026-08-25T10:00:{seq:02d}Z",
        "reason": {
            "code": command.replace("_", "-"),
            "classification": "transition",
            "detail": None,
        },
        "proposal_hash": proposal_hash,
        "user_origin_ref": user_origin,
    }


def _operations(events: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {
        event["operation_id"]: {
            "command": event["command"],
            "payload_hash": event["payload_hash"],
            "event_seq": event["seq"],
            "event_id": event["event_id"],
            "result_object_ids": list(event["object_ids"]),
        }
        for event in events
    }


@dataclass
class ConceptFixture:
    state: BurstState
    raw: dict[str, Any]
    plan: BoundArtifact
    checks: dict[str, BoundArtifact]
    semantic_reviews: tuple[BoundArtifact, ...]
    phase_packet: BoundArtifact
    answerability: BoundArtifact


def _concept_fixture() -> ConceptFixture:
    stable = _outcome("o-stable", role="teaching", temporal="stable", budget=None)
    current = _outcome("o-current", role="evidence", temporal="current", budget=30)
    approval_envelope = {
        "outcome_hashes": {
            stable["id"]: stable["content_hash"],
            current["id"]: current["content_hash"],
        },
        "depth": "operator fluency",
        "phase_workload_minutes": [30, 75],
        "capstone_constraints": ["investor audience"],
        "temporal_policies": {"o-stable": "stable", "o-current": "current:30d"},
        "access_policy": "anonymous public or approved local",
        "privacy_policy": "local by default",
        "paid_authenticated_sources": False,
    }
    plan_payload = {
        "proposal_id": "plan-1",
        "phases": [
            {
                "id": "p0",
                "outcomes": [deepcopy(stable)],
                "prerequisite_phase_ids": [],
            },
            {
                "id": "p1",
                "outcomes": [deepcopy(current)],
                "prerequisite_phase_ids": ["p0"],
            },
        ],
        "capstone_outcomes": [
            {"id": "capstone-paper", "prerequisite_phase_ids": ["p0", "p1"]}
        ],
        "approval_envelope": approval_envelope,
    }
    plan = _bound(plan_payload)

    r0 = _resource(
        "r0",
        "o-stable",
        role="teaching",
        temporal="stable",
        budget=None,
        data_as_of=None,
    )
    r1 = _resource(
        "r1",
        "o-current",
        role="evidence",
        temporal="current",
        budget=30,
        data_as_of="2026-08-20T00:00:00Z",
    )
    envelope_hash = canonical_json_hash(approval_envelope)
    checks: dict[str, BoundArtifact] = {}
    reviews: list[BoundArtifact] = []
    for resource, outcome in ((r0, stable), (r1, current)):
        checks[resource["id"]] = _bound(
            {
                "kind": "resource_check",
                "resource_id": resource["id"],
                "observed_at": resource["observed_at"],
                "final_url": resource["final_url"],
                "content_fingerprint": resource["content_fingerprint"],
                "exact_locator_verified": True,
                "access_policy_passed": True,
                "paywall_or_login_required": False,
                "generic_redirect": False,
                "linked_asset_required": False,
                "approval_envelope_hash": envelope_hash,
            }
        )
        reviews.append(
            _bound(
                {
                    "kind": "resource_support",
                    "resource_id": resource["id"],
                    "resource_fingerprint": resource["content_fingerprint"],
                    "outcome_id": outcome["id"],
                    "outcome_hash": outcome["content_hash"],
                    "verdict": "pass",
                    "limitations": ["Supports only the assigned outcome and locator"],
                }
            )
        )

    task = {
        "produces": "A two-column comparison table and a 150-word judgment",
        "purpose": "Distinguish cost evidence from provider marketing",
        "output_shape": ["Claim", "Evidence", "Confidence"],
        "example_policy": "included",
        "example": "Claim: batching lowers unit cost; Evidence: source section 2",
        "exclusions": ["Do not forecast a provider's stock price"],
        "stop_condition": "Stop after three claims and one judgment",
        "review_criteria": ["Mechanism accuracy", "Evidence boundaries"],
    }
    answerability = _bound(
        {
            "kind": "phase_answerability",
            "phase_id": "p1",
            "task_hash": canonical_json_hash(task),
            "outcome_hashes": {"o-current": current["content_hash"]},
            "verdict": "pass",
            "unstated_prerequisites": [],
        }
    )
    phase_packet = _bound(
        {
            "phase_id": "p1",
            "outcome_hashes": {"o-current": current["content_hash"]},
            "readings": [
                {
                    "resource_id": "r1",
                    "href": r1["final_url"],
                    "locator": r1["locator"],
                }
            ],
            "task": task,
            "learner_integrity": {
                "markers_valid": True,
                "bytes_preserved": True,
                "learner_block_hashes": {"work-p1": HASH_A},
            },
            "question_dispositions": [
                {
                    "question": "What about spot prices?",
                    "status": "open",
                    "reason": "No current public spot-price series exists",
                }
            ],
            "answerability_receipt_hash": answerability.content_hash,
        }
    )

    events = [
        _event(
            1,
            "approve_plan",
            "planning",
            "resource_validation",
            object_ids=[plan.content_hash],
            proposal_hash=plan.content_hash,
        ),
        _event(
            2,
            "record_resource_check",
            "resource_validation",
            "resource_validation",
            object_ids=[check.content_hash for check in checks.values()],
        ),
        _event(
            3,
            "record_semantic_support",
            "resource_validation",
            "resource_validation",
            object_ids=[review.content_hash for review in reviews],
        ),
        _event(4, "pass_resource_gate", "resource_validation", "resource_validation"),
        _event(
            5,
            "release_phase",
            "resource_validation",
            "concepts",
            object_ids=[phase_packet.content_hash, answerability.content_hash],
        ),
    ]
    raw = initial_state(
        "2026-08-25_ai-inference",
        "AI Inference Economics",
        created_at=CREATED,
    ).to_dict()
    raw.update(
        updated_at=UPDATED,
        last_event_seq=len(events),
        stage="concepts",
        condition="active",
        outcome=None,
        current_phase_id="p1",
        next_action="Complete the p1 comparison and request review",
        approved_plan={
            "proposal_id": "plan-1",
            "object_id": plan.content_hash,
            "content_hash": plan.content_hash,
            "approval_event_id": "event-1",
            "approved_at": "2026-08-25T10:00:01Z",
            "user_origin_ref": "chat:user-message:1",
        },
        scope={
            "goal": "Understand AI inference economics",
            "baseline": "Investor fundamentals",
            "depth_boundary": "Operator fluency, not kernel engineering",
            "out_of_scope": ["Trading advice"],
        },
        project={
            "type": "writing",
            "goal": "Write an evidence-bounded investor field paper",
            "artifact_path": "artifact/",
            "authorship_policy": "Ali owns thesis and voice; AI may outline and edit",
            "acceptance_criteria": [
                "Every material claim is sourced",
                "Judgment is separated from evidence",
            ],
        },
        phases=[
            _phase(
                "p0",
                stable,
                "r0",
                status="passed",
                prerequisite_ids=[],
                verdict="pass",
            ),
            _phase(
                "p1",
                current,
                "r1",
                status="active",
                prerequisite_ids=["p0"],
                verdict=None,
                questions=["What about spot prices?"],
            ),
        ],
        resources=[r0, r1],
        learner_block_hashes={"work-p1": HASH_A},
        intake={
            "status": "confirmed",
            "object_id": HASH_B,
            "content_hash": HASH_B,
        },
        plan_revisions=[
            {
                "proposal_id": "plan-1",
                "object_id": plan.content_hash,
                "content_hash": plan.content_hash,
                "status": "approved",
                "created_at": "2026-08-25T09:30:00Z",
            }
        ],
        events=events,
        operations=_operations(events),
    )
    state = BurstState.from_dict(raw)
    return ConceptFixture(
        state=state,
        raw=raw,
        plan=plan,
        checks=checks,
        semantic_reviews=tuple(reviews),
        phase_packet=phase_packet,
        answerability=answerability,
    )


@pytest.fixture
def concept() -> ConceptFixture:
    return _concept_fixture()


def _codes(result: Any) -> set[str]:
    return {issue.code for issue in result.issues}


def _replace_plan_binding(raw: dict[str, Any], plan_hash: str) -> None:
    raw["approved_plan"]["object_id"] = plan_hash
    raw["approved_plan"]["content_hash"] = plan_hash
    raw["plan_revisions"][0]["object_id"] = plan_hash
    raw["plan_revisions"][0]["content_hash"] = plan_hash
    raw["events"][0]["proposal_hash"] = plan_hash
    raw["events"][0]["object_ids"] = [plan_hash]
    raw["operations"]["operation-1"]["result_object_ids"] = [plan_hash]


def test_state_plan_resource_and_phase_gates_pass_complete_fixture(
    concept: ConceptFixture,
) -> None:
    assert validate_state_integrity(concept.state).passed
    assert validate_plan(concept.state, plan=concept.plan).passed
    assert validate_resources(
        concept.state,
        plan=concept.plan,
        resource_checks=concept.checks,
        semantic_reviews=concept.semantic_reviews,
        as_of=AS_OF,
    ).passed
    assert validate_phase(
        concept.state,
        packet=concept.phase_packet,
        answerability=concept.answerability,
    ).passed


def test_every_result_exposes_exact_semantic_boundary(concept: ConceptFixture) -> None:
    results = [
        validate_state_integrity(concept.state),
        validate_plan(concept.state, plan=concept.plan),
        validate_gate(concept.state, "not-a-gate"),
    ]
    for result in results:
        assert result.semantic_boundary == SEMANTIC_BOUNDARY
        assert result.to_dict()["semantic_boundary"] == SEMANTIC_BOUNDARY
    assert not results[-1].passed


def test_validation_is_read_only_and_dispatch_uses_structured_inputs(
    concept: ConceptFixture,
) -> None:
    before = concept.state.to_dict()
    result = validate_gate(
        concept.state,
        Gate.PHASE,
        inputs=ValidationInputs(
            phase_packet=concept.phase_packet,
            phase_answerability=concept.answerability,
        ),
    )
    assert result.passed
    assert concept.state.to_dict() == before


def test_overall_state_integrity_detects_prerequisite_cycle(
    concept: ConceptFixture,
) -> None:
    raw = deepcopy(concept.raw)
    raw["phases"][0]["prerequisite_phase_ids"] = ["p1"]
    state = BurstState.from_dict(raw)

    result = validate_state_integrity(state)

    assert "state.phase_prerequisite_cycle" in _codes(result)


def test_plan_rejects_bad_counts_temporal_policy_and_capstone_mapping(
    concept: ConceptFixture,
) -> None:
    payload = deepcopy(concept.plan.payload)
    payload["phases"] = [
        {
            "id": "only",
            "outcomes": [
                {
                    "id": "bad-current",
                    "content_hash": HASH_A,
                    "resource_role": "evidence",
                    "temporal_class": "current",
                    "freshness_budget_days": None,
                }
            ],
            "prerequisite_phase_ids": [],
        }
    ]
    payload["capstone_outcomes"] = [
        {"id": "cap", "prerequisite_phase_ids": ["missing"]}
    ]
    broken_plan = _bound(payload)
    raw = deepcopy(concept.raw)
    _replace_plan_binding(raw, broken_plan.content_hash)
    state = BurstState.from_dict(raw)

    result = validate_plan(state, plan=broken_plan)

    assert {
        "plan.phase_count",
        "plan.freshness_budget_missing",
        "plan.capstone_prerequisite_unknown",
    } <= _codes(result)


def test_plan_accepts_production_single_capstone_and_envelope_shape(
    concept: ConceptFixture,
) -> None:
    payload = deepcopy(concept.plan.payload)
    payload.update(kind="plan_revision", version=1)
    payload["capstone"] = {
        "outcome": "Write the investor field paper",
        "prerequisite_phase_ids": ["p0", "p1"],
    }
    del payload["capstone_outcomes"]
    envelope = payload["approval_envelope"]
    envelope["depth_boundary"] = envelope.pop("depth")
    envelope["workload_minutes"] = {
        "min_per_phase": 30,
        "max_per_phase": 75,
        "total_max": 150,
    }
    del envelope["phase_workload_minutes"]
    envelope["capstone_constraints"] = {"audience": "investors"}
    envelope["access_policy"] = {
        "allow_http": False,
        "allow_paid": False,
        "allow_authenticated": False,
        "allowed_local_roots": [],
    }
    envelope["privacy_policy"] = {"allow_external_private_content": False}
    del envelope["paid_authenticated_sources"]
    production = _bound(payload)
    raw = deepcopy(concept.raw)
    _replace_plan_binding(raw, production.content_hash)

    result = validate_plan(BurstState.from_dict(raw), plan=production)

    assert result.passed, result.to_dict()


def test_plan_rejects_release_without_new_resource_pass(concept: ConceptFixture) -> None:
    raw = deepcopy(concept.raw)
    event = _event(6, "release_phase", "concepts", "concepts")
    raw["events"].append(event)
    raw["operations"][event["operation_id"]] = _operations([event])[event["operation_id"]]
    raw["last_event_seq"] = 6
    state = BurstState.from_dict(raw)

    result = validate_plan(state, plan=concept.plan)

    assert "plan.phase_released_without_resource_pass" in _codes(result)


def test_resource_gate_requires_explicit_as_of_and_rejects_stale_data(
    concept: ConceptFixture,
) -> None:
    missing_time = validate_resources(
        concept.state,
        plan=concept.plan,
        resource_checks=concept.checks,
        semantic_reviews=concept.semantic_reviews,
    )
    assert "resource.as_of_missing" in _codes(missing_time)

    raw = deepcopy(concept.raw)
    raw["resources"][1]["data_as_of"] = "2025-01-01T00:00:00Z"
    stale = BurstState.from_dict(raw)
    result = validate_resources(
        stale,
        plan=concept.plan,
        resource_checks=concept.checks,
        semantic_reviews=concept.semantic_reviews,
        as_of=AS_OF,
    )
    assert "resource.stale" in _codes(result)


@pytest.mark.parametrize(
    ("field", "value", "expected_code"),
    [
        ("paywall_or_login_required", True, "resource.paywall_or_login"),
        ("generic_redirect", True, "resource.generic_redirect"),
        ("exact_locator_verified", False, "resource.exact_locator_verified"),
    ],
)
def test_resource_gate_rejects_incomplete_deterministic_check_receipts(
    concept: ConceptFixture,
    field: str,
    value: object,
    expected_code: str,
) -> None:
    checks = dict(concept.checks)
    payload = deepcopy(checks["r1"].payload)
    payload[field] = value
    checks["r1"] = _bound(payload)
    # Bind the changed receipt as if it had been legally recorded, so the
    # policy-specific failure is independent of event presence.
    raw = deepcopy(concept.raw)
    raw["events"][1]["object_ids"][1] = checks["r1"].content_hash
    raw["operations"]["operation-2"]["result_object_ids"][1] = checks["r1"].content_hash
    state = BurstState.from_dict(raw)

    result = validate_resources(
        state,
        plan=concept.plan,
        resource_checks=checks,
        semantic_reviews=concept.semantic_reviews,
        as_of=AS_OF,
    )
    assert expected_code in _codes(result)


def test_structurally_valid_resource_semantic_fail_blocks_gate(
    concept: ConceptFixture,
) -> None:
    reviews = list(concept.semantic_reviews)
    payload = deepcopy(reviews[1].payload)
    payload["verdict"] = "fail"
    reviews[1] = _bound(payload)
    raw = deepcopy(concept.raw)
    raw["events"][2]["object_ids"][1] = reviews[1].content_hash
    raw["operations"]["operation-3"]["result_object_ids"][1] = reviews[1].content_hash
    state = BurstState.from_dict(raw)

    result = validate_resources(
        state,
        plan=concept.plan,
        resource_checks=concept.checks,
        semantic_reviews=reviews,
        as_of=AS_OF,
    )

    assert "resource.semantic_review_failed" in _codes(result)
    issue = next(issue for issue in result.issues if issue.code == "resource.semantic_review_failed")
    assert issue.classification is EnforcementClass.SEMANTIC_REVIEW


def test_primer_is_hash_bound_sourced_bounded_and_never_current_evidence(
    concept: ConceptFixture,
) -> None:
    stable_primer = _bound(
        {
            "kind": "hermes_generated_primer",
            "resource_id": "r0",
            "outcome_ids": ["o-stable"],
            "teaching_only": True,
            "bounded": True,
            "limitations": ["Does not establish current provider pricing"],
            "as_of": "2026-08-25T10:10:00Z",
            "estimated_reading_minutes": 7,
            "provenance_ids": ["source-foundation"],
            "source_links": ["https://example.com/foundation"],
        }
    )
    stable_raw = deepcopy(concept.raw)
    stable_raw["resources"][0]["primer_hash"] = stable_primer.content_hash
    stable_raw["resources"][0]["provenance_ids"] = ["source-foundation"]
    stable_state = BurstState.from_dict(stable_raw)
    stable_result = validate_resources(
        stable_state,
        plan=concept.plan,
        resource_checks=concept.checks,
        semantic_reviews=concept.semantic_reviews,
        primer_packets={"r0": stable_primer},
        as_of=AS_OF,
    )
    assert stable_result.passed, stable_result.to_dict()

    primer = _bound(
        {
            "kind": "hermes_generated_primer",
            "resource_id": "r1",
            "outcome_ids": ["o-current"],
            "teaching_only": True,
            "bounded": True,
            "limitations": ["Does not establish current provider pricing"],
            "as_of": "2026-08-25T10:10:00Z",
            "estimated_reading_minutes": 7,
            "provenance_ids": ["r0"],
            "source_links": ["https://example.com/r0/article"],
        }
    )
    raw = deepcopy(concept.raw)
    raw["resources"][1]["primer_hash"] = primer.content_hash
    raw["resources"][1]["provenance_ids"] = ["r0"]
    state = BurstState.from_dict(raw)

    result = validate_resources(
        state,
        plan=concept.plan,
        resource_checks=concept.checks,
        semantic_reviews=concept.semantic_reviews,
        primer_packets={"r1": primer},
        as_of=AS_OF,
    )

    assert {
        "resource.primer_not_teaching_only",
        "resource.primer_used_as_current_evidence",
    } <= _codes(result)


def test_replacement_fails_closed_on_envelope_mismatch_or_ambiguity(
    concept: ConceptFixture,
) -> None:
    raw = deepcopy(concept.raw)
    raw["resources"][1]["predecessor_resource_id"] = "r0"
    raw["resources"][1]["replacement_reason"] = "Original current source failed"
    checks = dict(concept.checks)
    payload = deepcopy(checks["r1"].payload)
    payload.update(
        replacement_envelope_match=False,
        material_change=False,
        materiality_ambiguous=True,
    )
    checks["r1"] = _bound(payload)
    raw["events"][1]["object_ids"][1] = checks["r1"].content_hash
    raw["operations"]["operation-2"]["result_object_ids"][1] = checks[
        "r1"
    ].content_hash
    state = BurstState.from_dict(raw)

    result = validate_resources(
        state,
        plan=concept.plan,
        resource_checks=checks,
        semantic_reviews=concept.semantic_reviews,
        as_of=AS_OF,
    )
    assert "resource.replacement_outside_envelope" in _codes(result)


def test_phase_clarity_is_structured_not_inferred_from_task_summary(
    concept: ConceptFixture,
) -> None:
    payload = deepcopy(concept.phase_packet.payload)
    payload["task"]["produces"] = ""
    packet = _bound(payload)
    result = validate_phase(concept.state, packet=packet, answerability=concept.answerability)
    assert "phase.task_produces_missing" in _codes(result)


def test_structurally_complete_phase_is_rejected_on_semantic_adapter_fail(
    concept: ConceptFixture,
) -> None:
    semantic_payload = deepcopy(concept.answerability.payload)
    semantic_payload["verdict"] = "fail"
    semantic = _bound(semantic_payload)
    packet_payload = deepcopy(concept.phase_packet.payload)
    packet_payload["answerability_receipt_hash"] = semantic.content_hash
    packet = _bound(packet_payload)

    result = validate_phase(concept.state, packet=packet, answerability=semantic)

    assert "phase.semantic_answerability_failed" in _codes(result)
    assert not any(code.startswith("phase.task_") for code in _codes(result))


def test_phase_accepts_production_task_and_packet_field_names(
    concept: ConceptFixture,
) -> None:
    task = {
        "produce": "A two-column comparison table and a 150-word judgment",
        "why": "Distinguish cost evidence from provider marketing",
        "shape": "Claim, Evidence, Confidence",
        "example": "Claim: batching lowers unit cost",
        "do_not": "Do not forecast a provider's stock price",
        "stop_when": "Stop after three claims and one judgment",
        "review_standard": "Mechanism accuracy and evidence boundaries",
    }
    semantic = _bound(
        {
            **deepcopy(concept.answerability.payload),
            "task_hash": canonical_json_hash(task),
        }
    )
    payload = deepcopy(concept.phase_packet.payload)
    payload["outcomes"] = [deepcopy(concept.plan.payload["phases"][1]["outcomes"][0])]
    del payload["outcome_hashes"]
    payload["resource_ids"] = ["r1"]
    del payload["readings"]
    payload["task"] = task
    payload["answerability_object_id"] = semantic.content_hash
    del payload["answerability_receipt_hash"]

    result = validate_phase(
        concept.state,
        packet=_bound(payload),
        answerability=semantic,
    )

    assert result.passed, result.to_dict()


def test_phase_requires_every_question_answered_or_explicitly_open(
    concept: ConceptFixture,
) -> None:
    payload = deepcopy(concept.phase_packet.payload)
    payload["question_dispositions"][0] = {
        "question": "What about spot prices?",
        "status": "pending",
    }
    packet = _bound(payload)

    result = validate_phase(concept.state, packet=packet, answerability=concept.answerability)
    assert "phase.question_undisposed" in _codes(result)


@dataclass
class CapstoneFixture:
    state: BurstState
    raw: dict[str, Any]
    contract: BoundArtifact
    receipts: tuple[BoundArtifact, ...]


def _capstone_fixture(concept: ConceptFixture) -> CapstoneFixture:
    terms = {
        "project_type": "writing",
        "deliverable": "A 2,000-word investor field paper",
        "audience": "Technology investors",
        "artifact_path": "artifact/final.md",
        "acceptance_criteria": [
            "Every material claim is sourced",
            "Judgment is separated from evidence",
        ],
        "evidence_requirements": ["Citation receipt", "Claim-evidence table"],
        "required_phase_ids": ["p0", "p1"],
    }
    contract = _bound(
        {
            "proposal_id": "contract-1",
            "terms": terms,
        }
    )
    receipts = (
        _bound(
            {
                "kind": "writing",
                "contract_hash": contract.content_hash,
                "verdict": "pass",
                "evidence_refs": ["artifact/final.md"],
            }
        ),
        _bound(
            {
                "kind": "citation",
                "contract_hash": contract.content_hash,
                "verdict": "pass",
                "evidence_refs": ["artifact/citations.json"],
            }
        ),
    )
    raw = deepcopy(concept.raw)
    raw["phases"][1]["status"] = "passed"
    raw["phases"][1]["review_verdict"] = "pass"
    raw["current_phase_id"] = None
    advance = _event(6, "advance_phase", "concepts", "capstone")
    approve = _event(
        7,
        "approve_capstone_contract",
        "capstone",
        "capstone",
        object_ids=[contract.content_hash],
        proposal_hash=contract.content_hash,
    )
    raw["events"].extend([advance, approve])
    raw["operations"].update(_operations([advance, approve]))
    raw["last_event_seq"] = 7
    raw["stage"] = "capstone"
    raw["next_action"] = "Review the completed capstone against its contract"
    raw["capstone_contracts"] = [
        {
            "proposal_id": "contract-1",
            "object_id": contract.content_hash,
            "content_hash": contract.content_hash,
            "status": "approved",
            "created_at": "2026-08-25T10:00:06Z",
        }
    ]
    return CapstoneFixture(BurstState.from_dict(raw), raw, contract, receipts)


def test_capstone_gate_passes_exact_contract_path_prerequisites_and_receipts(
    concept: ConceptFixture,
) -> None:
    capstone = _capstone_fixture(concept)
    result = validate_capstone(
        capstone.state,
        contract=capstone.contract,
        receipts=capstone.receipts,
        plan=concept.plan,
    )
    assert result.passed, result.to_dict()


def test_capstone_rejects_path_escape_and_deferred_prerequisite(
    concept: ConceptFixture,
) -> None:
    capstone = _capstone_fixture(concept)
    payload = deepcopy(capstone.contract.payload)
    payload["terms"]["artifact_path"] = "artifact/../outside.md"
    escaped = _bound(payload)
    raw = deepcopy(capstone.raw)
    raw["capstone_contracts"][0]["object_id"] = escaped.content_hash
    raw["capstone_contracts"][0]["content_hash"] = escaped.content_hash
    raw["events"][-1]["proposal_hash"] = escaped.content_hash
    raw["events"][-1]["object_ids"] = [escaped.content_hash]
    raw["operations"]["operation-7"]["result_object_ids"] = [escaped.content_hash]
    raw["phases"][1]["status"] = "deferred_nonblocking"
    raw["phases"][1]["review_verdict"] = "defer_nonblocking"
    state = BurstState.from_dict(raw)

    result = validate_capstone(
        state,
        contract=escaped,
        receipts=capstone.receipts,
        plan=concept.plan,
    )
    assert {
        "capstone.artifact_path_escape",
        "capstone.prerequisite_not_passed",
    } <= _codes(result)


@dataclass
class CloseoutFixture:
    state: BurstState
    raw: dict[str, Any]
    closeout: BoundArtifact
    review: BoundArtifact
    field_brief: BoundArtifact


def _closeout_fixture(concept: ConceptFixture) -> CloseoutFixture:
    capstone = _capstone_fixture(concept)
    field_brief = _bound(
        {
            "supported_topic_knowledge": [
                {
                    "statement": "Batching can lower unit inference cost",
                    "evidence_refs": ["r0:Section 2"],
                }
            ],
            "demonstrated_learning": [
                {
                    "statement": "Separated provider claims from evidence",
                    "evidence_refs": ["artifact/final.md#claim-table"],
                }
            ],
            "exposure_only": ["Kernel-level optimization"],
            "corrected_misconceptions": ["List price is not realized unit cost"],
            "unresolved_gaps": [
                {
                    "statement": "What about spot prices?",
                    "evidence_refs": ["phase:p1:question"],
                }
            ],
            "learner_judgments": ["Provider economics remain workload-specific"],
            "sourced_claims": [
                {
                    "statement": "Current pricing changed in August",
                    "source_refs": ["r1:Section 2"],
                    "as_of": "2026-08-20T00:00:00Z",
                }
            ],
            "do_not_infer": ["Do not infer mastery of inference-kernel engineering"],
            "capstone_result": "Paper completed with one accepted evidence gap",
        }
    )
    outcome_record = {
        "status": "completed_with_gaps",
        "reason": "Capstone met its contract with one unavailable live metric",
        "unresolved_gaps": ["What about spot prices?"],
    }
    outcome_hash = canonical_json_hash(outcome_record)
    review = _bound(
        {
            "kind": "closeout_honesty",
            "outcome_hash": outcome_hash,
            "field_brief_hash": field_brief.content_hash,
            "verdict": "pass",
            "limitations": ["Semantic quality remains a review judgment"],
        }
    )
    closeout = _bound(
        {
            "outcome_record": outcome_record,
            "outcome_hash": outcome_hash,
            "field_brief_hash": field_brief.content_hash,
            "supported_understanding": True,
            "honesty_review_hash": review.content_hash,
        }
    )
    raw = deepcopy(capstone.raw)
    session_close = _event(8, "record_session_close", "capstone", "closeout")
    approve = _event(
        9,
        "approve_closeout",
        "closeout",
        "closeout",
        object_ids=[outcome_hash, field_brief.content_hash, closeout.content_hash],
        proposal_hash=closeout.content_hash,
        resulting_condition=None,
    )
    raw["events"].extend([session_close, approve])
    raw["operations"].update(_operations([session_close, approve]))
    raw["last_event_seq"] = 9
    raw.update(
        stage="closeout",
        condition=None,
        outcome="completed_with_gaps",
        next_action=None,
    )
    return CloseoutFixture(
        BurstState.from_dict(raw), raw, closeout, review, field_brief
    )


def test_closeout_passes_with_evidence_bounded_field_brief(
    concept: ConceptFixture,
) -> None:
    closeout = _closeout_fixture(concept)
    result = validate_closeout(
        closeout.state,
        closeout=closeout.closeout,
        review=closeout.review,
        field_brief=closeout.field_brief,
    )
    assert result.passed, result.to_dict()


def test_closeout_rejects_field_brief_without_supported_understanding(
    concept: ConceptFixture,
) -> None:
    closeout = _closeout_fixture(concept)
    payload = deepcopy(closeout.field_brief.payload)
    payload["supported_topic_knowledge"] = []
    payload["demonstrated_learning"] = []
    empty_brief = _bound(payload)

    result = validate_closeout(
        closeout.state,
        closeout=closeout.closeout,
        review=closeout.review,
        field_brief=empty_brief,
    )
    assert "closeout.unsupported_field_brief" in _codes(result)


def test_closeout_semantic_fail_is_explicit_not_prose_inference(
    concept: ConceptFixture,
) -> None:
    closeout = _closeout_fixture(concept)
    payload = deepcopy(closeout.review.payload)
    payload["verdict"] = "fail"
    failed_review = _bound(payload)
    packet_payload = deepcopy(closeout.closeout.payload)
    packet_payload["honesty_review_hash"] = failed_review.content_hash
    packet = _bound(packet_payload)

    result = validate_closeout(
        closeout.state,
        closeout=packet,
        review=failed_review,
        field_brief=closeout.field_brief,
    )
    assert "closeout.semantic_review_failed" in _codes(result)


@dataclass
class ArchiveFixture:
    state: BurstState
    manifest: BoundArtifact
    receipt: BoundArtifact
    field_brief: BoundArtifact


def _archive_fixture(concept: ConceptFixture) -> ArchiveFixture:
    closeout = _closeout_fixture(concept)
    entries = [
        {
            "source_path": "LEARN.md",
            "destination_path": "archive/v2/epoch/LEARN.md",
            "sha256": HASH_A,
        },
        {
            "source_path": "FIELD_BRIEF.md",
            "destination_path": "archive/v2/epoch/FIELD_BRIEF.md",
            "sha256": closeout.field_brief.content_hash,
        },
    ]
    manifest = _bound(
        {
            "mode": "copy",
            "operation_id": "archive-op",
            "entries": entries,
            "file_count": len(entries),
            "field_brief_hash": closeout.field_brief.content_hash,
            "source_files_moved": False,
            "source_files_deleted": False,
        }
    )
    receipt = _bound(
        {
            "manifest_hash": manifest.content_hash,
            "operation_id": "archive-op",
            "destination_status": "new",
            "checksums": {
                entry["destination_path"]: entry["sha256"] for entry in entries
            },
            "file_count": len(entries),
            "promoted_field_brief_hash": closeout.field_brief.content_hash,
            "source_files_moved": False,
            "source_files_deleted": False,
        }
    )
    raw = deepcopy(closeout.raw)
    event = _event(
        10,
        "archive_copy",
        "closeout",
        "closeout",
        object_ids=[manifest.content_hash, receipt.content_hash],
        proposal_hash=manifest.content_hash,
        prior_condition=None,
        resulting_condition=None,
        operation_id="archive-op",
    )
    raw["events"].append(event)
    raw["operations"].update(_operations([event]))
    raw["last_event_seq"] = 10
    raw["archive_status"] = "archived_copy"
    return ArchiveFixture(
        BurstState.from_dict(raw), manifest, receipt, closeout.field_brief
    )


def test_archive_gate_passes_approved_checksum_verified_copy(
    concept: ConceptFixture,
) -> None:
    archive = _archive_fixture(concept)
    result = validate_archive(
        archive.state,
        manifest=archive.manifest,
        copy_receipt=archive.receipt,
        field_brief=archive.field_brief,
    )
    assert result.passed, result.to_dict()


def test_archive_rejects_checksum_mismatch_and_source_mutation(
    concept: ConceptFixture,
) -> None:
    archive = _archive_fixture(concept)
    payload = deepcopy(archive.receipt.payload)
    payload["checksums"]["archive/v2/epoch/LEARN.md"] = HASH_B
    payload["source_files_deleted"] = True
    receipt = _bound(payload)

    result = validate_archive(
        archive.state,
        manifest=archive.manifest,
        copy_receipt=receipt,
        field_brief=archive.field_brief,
    )
    assert {"archive.checksum_mismatch", "archive.source_mutated"} <= _codes(result)
