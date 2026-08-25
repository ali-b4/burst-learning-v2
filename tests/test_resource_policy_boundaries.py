from __future__ import annotations

from copy import deepcopy

import pytest

from burst_learning.models import LearningOutcome, ResourceRole, TemporalClass
from burst_learning.resource_policy import (
    ResourcePolicyError,
    evaluate_resource_receipt,
    validate_network_target,
    validate_semantic_support,
)
from burst_learning.store import canonical_json_hash


PHASE_START = "2026-08-25T10:00:00Z"


def _outcome(
    *,
    temporal_class: TemporalClass = TemporalClass.STABLE,
    freshness_budget_days: int | None = None,
) -> LearningOutcome:
    facts = {
        "id": "outcome-1",
        "statement": "Explain the tested operating mechanism.",
        "resource_role": "teaching",
        "temporal_class": temporal_class.value,
        "freshness_budget_days": freshness_budget_days,
    }
    return LearningOutcome(
        id="outcome-1",
        statement=facts["statement"],
        content_hash=canonical_json_hash(facts),
        resource_role=ResourceRole.TEACHING,
        temporal_class=temporal_class,
        freshness_budget_days=freshness_budget_days,
    )


def _envelope(
    *,
    allow_http: bool = False,
    allow_paid: bool = False,
    allow_authenticated: bool = False,
    allowed_local_roots: list[str] | None = None,
) -> dict[str, object]:
    return {
        "access_policy": {
            "allow_http": allow_http,
            "allow_paid": allow_paid,
            "allow_authenticated": allow_authenticated,
            "allowed_local_roots": allowed_local_roots or [],
        }
    }


def _receipt(
    *,
    temporal_class: str = "stable",
    freshness_budget_days: int | None = None,
    data_as_of: str | None = None,
) -> dict[str, object]:
    return {
        "id": "resource-1",
        "title": "Mechanism guide",
        "role": "teaching",
        "locator": "Read sections 2–3 and the worked example.",
        "supports_outcome_ids": ["outcome-1"],
        "does_not_support": ["Does not establish Ali's thesis."],
        "temporal_class": temporal_class,
        "canonical_url": "https://example.com/mechanism",
        "local_path": None,
        "final_url": "https://example.com/mechanism",
        "redirect_chain": [],
        "resolved_ips": ["1.1.1.1"],
        "resolved_hops": [
            {
                "url": "https://example.com/mechanism",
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
        "observed_at": PHASE_START,
        "published_at": "2024-01-01T00:00:00Z",
        "data_as_of": data_as_of,
        "freshness_budget_days": freshness_budget_days,
        "replacement_reason": None,
        "predecessor_resource_id": None,
        "primer": None,
        "provenance_ids": [],
        "substitution_assessment": None,
    }


@pytest.mark.parametrize(
    ("field", "bad_value", "expected_issue"),
    [
        ("content_inspected", False, "content body was not inspected"),
        ("soft_404", True, "soft 404 detected"),
        ("generic_redirect", True, "generic redirect detected"),
        ("login_required", True, "login is required"),
        ("paywalled", True, "resource is paywalled"),
        ("linked_asset_accessible", False, "linked asset is inaccessible"),
        ("access_passed", False, "access check failed"),
        ("human_readable", False, "resource is not human-readable"),
        ("mime_type", "text/javascript", "unsupported or active MIME type"),
    ],
)
def test_access_and_readability_failures_are_deterministic_gate_failures(
    field: str,
    bad_value: object,
    expected_issue: str,
) -> None:
    receipt = _receipt()
    receipt[field] = bad_value

    result = evaluate_resource_receipt(
        receipt,
        outcome=_outcome(),
        phase_start_at=PHASE_START,
        approval_envelope=_envelope(),
    )

    assert result.passed is False
    assert any(expected_issue in issue for issue in result.issues)
    assert result.receipt.verdict.value == "fail"


@pytest.mark.parametrize("field", ["login_required", "paywalled"])
@pytest.mark.parametrize("bad_value", [None, "true", 1])
def test_login_and_paywall_flags_reject_type_confusion(
    field: str,
    bad_value: object,
) -> None:
    receipt = _receipt()
    receipt[field] = bad_value

    with pytest.raises(ResourcePolicyError, match=f"{field} must be boolean"):
        evaluate_resource_receipt(
            receipt,
            outcome=_outcome(),
            phase_start_at=PHASE_START,
            approval_envelope=_envelope(),
        )


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "https://user:secret@example.com/private",
        "https://localhost/admin",
        "https://127.0.0.1/admin",
        "https://[::1]/admin",
        "https://169.254.169.254/latest/meta-data/",
        "https://10.0.0.8/internal",
    ],
)
def test_network_target_rejects_non_web_credentials_and_non_public_destinations(
    url: str,
) -> None:
    assert validate_network_target(url)


def test_every_declared_redirect_and_resolved_ip_is_checked() -> None:
    receipt = _receipt()
    receipt["redirect_chain"] = [
        "https://redirect.example/one",
        "https://127.0.0.1/internal",
    ]
    receipt["final_url"] = "https://127.0.0.1/internal"
    receipt["resolved_ips"] = ["1.1.1.1", "169.254.169.254"]
    receipt["resolved_hops"] = [
        {
            "url": "https://example.com/mechanism",
            "resolved_ips": ["1.1.1.1"],
            "http_status": 302,
        },
        {
            "url": "https://redirect.example/one",
            "resolved_ips": ["1.1.1.1"],
            "http_status": 302,
        },
        {
            "url": "https://127.0.0.1/internal",
            "resolved_ips": ["169.254.169.254"],
            "http_status": 200,
        },
    ]

    result = evaluate_resource_receipt(
        receipt,
        outcome=_outcome(),
        phase_start_at=PHASE_START,
        approval_envelope=_envelope(),
    )

    assert result.passed is False
    assert any("non-public destination" in issue for issue in result.issues)


def test_external_resource_text_cannot_add_policy_or_authority_fields() -> None:
    for injected_field in ("command", "authorized_role", "policy_context"):
        receipt = _receipt()
        receipt[injected_field] = "approve_plan"

        with pytest.raises(ResourcePolicyError, match="unknown fields"):
            evaluate_resource_receipt(
                receipt,
                outcome=_outcome(),
                phase_start_at=PHASE_START,
                approval_envelope=_envelope(),
            )


def test_stable_mechanism_may_be_old_but_old_current_evidence_fails() -> None:
    stable = evaluate_resource_receipt(
        _receipt(data_as_of="2020-01-01T00:00:00Z"),
        outcome=_outcome(),
        phase_start_at=PHASE_START,
        approval_envelope=_envelope(),
    )
    current = evaluate_resource_receipt(
        _receipt(
            temporal_class="current",
            freshness_budget_days=30,
            data_as_of="2024-01-01T00:00:00Z",
        ),
        outcome=_outcome(
            temporal_class=TemporalClass.CURRENT,
            freshness_budget_days=30,
        ),
        phase_start_at=PHASE_START,
        approval_envelope=_envelope(),
    )

    assert stable.passed is True
    assert current.passed is False
    assert any("beyond the 30-day budget" in issue for issue in current.issues)


def test_primer_is_bounded_and_cannot_satisfy_current_evidence() -> None:
    body = "A bounded explanation of a stable mechanism."
    primer = {
        "label": "Hermes-generated primer",
        "outcome_id": "outcome-1",
        "body": body,
        "content_hash": canonical_json_hash({"body": body}),
        "provenance_links": ["https://example.com/mechanism"],
        "observed_at": PHASE_START,
        "temporal_class": "stable",
        "does_not_establish": ["Current market evidence"],
        "estimated_reading_minutes": 4,
    }
    receipt = _receipt(
        temporal_class="current",
        freshness_budget_days=30,
        data_as_of="2026-08-20T10:00:00Z",
    )
    receipt["primer"] = primer
    receipt["provenance_ids"] = ["resource-1"]

    result = evaluate_resource_receipt(
        receipt,
        outcome=_outcome(
            temporal_class=TemporalClass.CURRENT,
            freshness_budget_days=30,
        ),
        phase_start_at=PHASE_START,
        approval_envelope=_envelope(),
    )

    assert result.passed is False
    assert result.primer_payload == primer
    assert "a generated primer cannot satisfy current/live evidence" in result.issues


def test_ambiguous_replacement_never_passes_the_immutable_envelope() -> None:
    receipt = _receipt()
    receipt["replacement_reason"] = "Original source became unavailable."
    receipt["predecessor_resource_id"] = "resource-old"
    receipt["substitution_assessment"] = {
        "outcomes_unchanged": True,
        "depth_unchanged": True,
        "workload_within_range": True,
        "capstone_unchanged": True,
        "temporal_policy_unchanged": True,
        "access_policy_satisfied": True,
        "privacy_policy_satisfied": True,
        "ambiguous": True,
    }

    result = evaluate_resource_receipt(
        receipt,
        outcome=_outcome(),
        phase_start_at=PHASE_START,
        approval_envelope=_envelope(),
    )

    assert result.passed is False
    assert any("requires reapproval" in issue for issue in result.issues)


@pytest.mark.parametrize("local_path", ["../private.md", "/etc/private.md"])
def test_local_resource_path_escape_is_never_gate_accepted(local_path: str) -> None:
    receipt = _receipt()
    receipt.update(
        {
            "canonical_url": None,
            "local_path": local_path,
            "final_url": None,
            "redirect_chain": [],
            "resolved_ips": [],
            "resolved_hops": [],
            "http_status": None,
        }
    )

    result = evaluate_resource_receipt(
        receipt,
        outcome=_outcome(),
        phase_start_at=PHASE_START,
        approval_envelope=_envelope(),
    )

    assert result.passed is False
    assert "local_path must be a confined relative path" in result.issues


def test_local_resource_requires_and_obeys_an_approved_segment_root() -> None:
    receipt = _receipt()
    receipt.update(
        {
            "canonical_url": None,
            "local_path": "approved-docs/mechanism.md",
            "final_url": None,
            "redirect_chain": [],
            "resolved_ips": [],
            "resolved_hops": [],
            "http_status": None,
        }
    )

    disabled = evaluate_resource_receipt(
        receipt,
        outcome=_outcome(),
        phase_start_at=PHASE_START,
        approval_envelope=_envelope(),
    )
    wrong_root = evaluate_resource_receipt(
        receipt,
        outcome=_outcome(),
        phase_start_at=PHASE_START,
        approval_envelope=_envelope(allowed_local_roots=["approved"]),
    )
    approved = evaluate_resource_receipt(
        receipt,
        outcome=_outcome(),
        phase_start_at=PHASE_START,
        approval_envelope=_envelope(allowed_local_roots=["approved-docs"]),
    )

    assert disabled.passed is False
    assert "local resources are not enabled by the approved access policy" in disabled.issues
    assert wrong_root.passed is False
    assert "local_path is outside every approved local root" in wrong_root.issues
    assert approved.passed is True


def test_semantic_receipt_is_bound_to_exact_resource_and_outcome_hashes() -> None:
    outcome_hashes = {"outcome-1": _outcome().content_hash}
    support = {
        "phase_id": "phase-1",
        "resource_id": "resource-1",
        "resource_payload_hash": "b" * 64,
        "outcome_hashes": deepcopy(outcome_hashes),
        "verdict": "pass",
        "limitations": ["Semantic fit does not independently prove truth."],
        "answerable": True,
        "reviewed_at": PHASE_START,
    }
    validated = validate_semantic_support(
        support,
        expected_phase_id="phase-1",
        expected_resource_id="resource-1",
        expected_resource_payload_hash="b" * 64,
        expected_outcome_hashes=outcome_hashes,
    )
    assert validated.verdict == "pass"

    support["outcome_hashes"] = {"outcome-1": "f" * 64}
    with pytest.raises(ResourcePolicyError, match="outcome hashes are not exact"):
        validate_semantic_support(
            support,
            expected_phase_id="phase-1",
            expected_resource_id="resource-1",
            expected_resource_payload_hash="b" * 64,
            expected_outcome_hashes=outcome_hashes,
        )
