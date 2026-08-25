"""Deterministic validation for resource-verifier receipts.

The core never fetches a URL and never interprets retrieved prose as policy.
It accepts a deliberately explicit receipt from an adapter, checks the parts
that are mechanically decidable, and leaves pedagogical relevance to a
separate, hash-bound semantic receipt.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import ipaddress
from pathlib import PurePosixPath
from typing import Any, Mapping, Sequence
from urllib.parse import urlsplit

from .models import (
    LearningOutcome,
    ResourceReceipt,
    ResourceRole,
    ResourceVerdict,
    TemporalClass,
)
from .store import canonical_json_hash


class ResourcePolicyError(ValueError):
    """A verifier receipt cannot honestly satisfy the deterministic gate."""

    def __init__(self, issues: Sequence[str] | str) -> None:
        self.issues = (issues,) if isinstance(issues, str) else tuple(issues)
        super().__init__("; ".join(self.issues))


@dataclass(frozen=True, slots=True)
class ResourceEvaluation:
    passed: bool
    issues: tuple[str, ...]
    receipt: ResourceReceipt
    payload_hash: str
    primer_payload: Mapping[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class SemanticSupport:
    phase_id: str
    resource_id: str
    resource_payload_hash: str
    outcome_hashes: Mapping[str, str]
    verdict: str
    limitations: tuple[str, ...]
    answerable: bool
    reviewed_at: str


_RESOURCE_REQUIRED = {
    "id",
    "title",
    "role",
    "locator",
    "supports_outcome_ids",
    "does_not_support",
    "temporal_class",
    "canonical_url",
    "local_path",
    "final_url",
    "redirect_chain",
    "resolved_ips",
    "resolved_hops",
    "content_inspected",
    "http_status",
    "soft_404",
    "generic_redirect",
    "login_required",
    "paywalled",
    "linked_asset_accessible",
    "access_passed",
    "human_readable",
    "mime_type",
    "content_fingerprint",
    "etag",
    "last_modified",
    "observed_at",
    "published_at",
    "data_as_of",
    "freshness_budget_days",
    "replacement_reason",
    "predecessor_resource_id",
    "primer",
    "provenance_ids",
    "substitution_assessment",
}


def evaluate_resource_receipt(
    payload: Mapping[str, Any],
    *,
    outcome: LearningOutcome,
    phase_start_at: str,
    approval_envelope: Mapping[str, Any],
) -> ResourceEvaluation:
    """Validate an offline verifier receipt and return its compact state form.

    A FAIL result is still a recordable receipt.  Malformed or policy-injecting
    payloads raise ``ResourcePolicyError`` instead of being persisted.
    """

    raw = _plain_mapping(payload, label="resource receipt")
    unknown = set(raw) - _RESOURCE_REQUIRED
    missing = _RESOURCE_REQUIRED - set(raw)
    if missing or unknown:
        detail: list[str] = []
        if missing:
            detail.append(f"missing fields: {sorted(missing)!r}")
        if unknown:
            detail.append(f"unknown fields: {sorted(unknown)!r}")
        raise ResourcePolicyError(detail)

    issues: list[str] = []
    resource_id = _text(raw["id"], "id")
    title = _text(raw["title"], "title")
    locator = _text(raw["locator"], "locator")
    role = _enum(ResourceRole, raw["role"], "role")
    temporal_class = _enum(TemporalClass, raw["temporal_class"], "temporal_class")
    supported = _text_tuple(raw["supports_outcome_ids"], "supports_outcome_ids")
    limitations = _text_tuple(raw["does_not_support"], "does_not_support", allow_empty=True)
    if outcome.id not in supported:
        issues.append(f"resource does not declare support for outcome {outcome.id!r}")
    if role is not outcome.resource_role:
        issues.append("resource role differs from the approved outcome role")
    if temporal_class is not outcome.temporal_class:
        issues.append("resource temporal class differs from the approved outcome policy")
    if not limitations:
        issues.append("does_not_support must state at least one boundary")

    canonical_url = _optional_text(raw["canonical_url"], "canonical_url")
    local_path = _optional_text(raw["local_path"], "local_path")
    final_url = _optional_text(raw["final_url"], "final_url")
    if (canonical_url is None) == (local_path is None):
        raise ResourcePolicyError("exactly one of canonical_url or local_path is required")

    access_policy = _plain_mapping(
        approval_envelope.get("access_policy"), label="approval_envelope.access_policy"
    )
    allow_http = _bool(access_policy.get("allow_http", False), "access_policy.allow_http")
    allow_paid = _bool(access_policy.get("allow_paid", False), "access_policy.allow_paid")
    allow_authenticated = _bool(
        access_policy.get("allow_authenticated", False),
        "access_policy.allow_authenticated",
    )
    allowed_local_roots = _text_tuple(
        access_policy.get("allowed_local_roots", ()),
        "access_policy.allowed_local_roots",
        allow_empty=True,
    )
    if canonical_url is not None:
        redirect_chain = _text_tuple(raw["redirect_chain"], "redirect_chain", allow_empty=True)
        resolved_ips = _text_tuple(raw["resolved_ips"], "resolved_ips")
        targets = (canonical_url, *redirect_chain)
        if final_url is not None and (not targets or targets[-1] != final_url):
            targets = (*targets, final_url)
        raw_hops = raw["resolved_hops"]
        if not isinstance(raw_hops, Sequence) or isinstance(
            raw_hops, (str, bytes, bytearray)
        ):
            raise ResourcePolicyError("resolved_hops must be an array")
        hops = tuple(
            _plain_mapping(item, label=f"resolved_hops[{index}]")
            for index, item in enumerate(raw_hops)
        )
        if len(hops) != len(targets):
            issues.append("resolved_hops must bind every URL and redirect exactly")
        hop_ip_union: set[str] = set()
        for index, target in enumerate(targets):
            issues.extend(validate_network_target(target, allow_http=allow_http))
            if index >= len(hops):
                continue
            hop = hops[index]
            if set(hop) != {"url", "resolved_ips", "http_status"}:
                raise ResourcePolicyError(
                    "resolved hop fields must be exactly url, resolved_ips, and http_status"
                )
            if hop.get("url") != target:
                issues.append("resolved_hops URL order differs from the redirect chain")
            hop_ips = _text_tuple(
                hop.get("resolved_ips"),
                f"resolved_hops[{index}].resolved_ips",
            )
            for value in hop_ips:
                hop_ip_union.add(value)
                issue = _unsafe_ip_reason(value)
                if issue is not None:
                    issues.append(issue)
            hop_status = hop.get("http_status")
            expected_status = (
                isinstance(hop_status, int)
                and not isinstance(hop_status, bool)
                and (
                    200 <= hop_status < 300
                    if index == len(targets) - 1
                    else 300 <= hop_status < 400
                )
            )
            if not expected_status:
                issues.append(
                    "resolved hop status does not match its redirect/final position"
                )
        if set(resolved_ips) != hop_ip_union:
            issues.append("resolved_ips must equal the addresses bound in resolved_hops")
        status = raw["http_status"]
        if isinstance(status, bool) or not isinstance(status, int) or not 200 <= status < 300:
            issues.append("resource HTTP status is not successful")
        elif hops and hops[-1].get("http_status") != status:
            issues.append("final hop status differs from resource HTTP status")
        if final_url is None:
            issues.append("network resource has no final_url")
    else:
        if (
            raw["redirect_chain"] not in ([], ())
            or raw["resolved_ips"] not in ([], ())
            or raw["resolved_hops"] not in ([], ())
        ):
            raise ResourcePolicyError(
                "local resources cannot declare redirects or resolved IPs"
            )
        if final_url is not None or raw["http_status"] is not None:
            raise ResourcePolicyError("local resources cannot declare URL response fields")
        if local_path is not None:
            candidate = PurePosixPath(local_path)
            candidate_safe = (
                "\\" not in local_path
                and not candidate.is_absolute()
                and bool(candidate.parts)
                and all(part not in {"", ".", ".."} for part in candidate.parts)
            )
            if not candidate_safe:
                issues.append("local_path must be a confined relative path")
            elif not allowed_local_roots:
                issues.append("local resources are not enabled by the approved access policy")
            else:
                approved = False
                for raw_root in allowed_local_roots:
                    root = PurePosixPath(raw_root)
                    root_safe = (
                        "\\" not in raw_root
                        and not root.is_absolute()
                        and bool(root.parts)
                        and all(part not in {"", ".", ".."} for part in root.parts)
                    )
                    if root_safe and candidate.parts[: len(root.parts)] == root.parts:
                        approved = True
                        break
                if not approved:
                    issues.append(
                        "local_path is outside every approved local root"
                    )

    checks = {
        "content body was not inspected": raw["content_inspected"] is True,
        "soft 404 detected": raw["soft_404"] is False,
        "generic redirect detected": raw["generic_redirect"] is False,
        "linked asset is inaccessible": raw["linked_asset_accessible"] is True,
        "access check failed": raw["access_passed"] is True,
        "resource is not human-readable": raw["human_readable"] is True,
    }
    for message, passed in checks.items():
        if not passed:
            issues.append(message)
    login_required = _bool(raw["login_required"], "login_required")
    paywalled = _bool(raw["paywalled"], "paywalled")
    if login_required and not allow_authenticated:
        issues.append("login is required but authenticated sources are not approved")
    if paywalled and not allow_paid:
        issues.append("resource is paywalled but paid sources are not approved")
    mime_type = _text(raw["mime_type"], "mime_type")
    if mime_type not in {
        "text/html",
        "text/plain",
        "text/markdown",
        "application/pdf",
    }:
        issues.append(f"unsupported or active MIME type: {mime_type}")

    observed_at = _timestamp(raw["observed_at"], "observed_at")
    published_at = _optional_timestamp(raw["published_at"], "published_at")
    data_as_of = _optional_timestamp(raw["data_as_of"], "data_as_of")
    phase_start = _timestamp(phase_start_at, "phase_start_at")
    budget = _optional_nonnegative_int(raw["freshness_budget_days"], "freshness_budget_days")
    if budget != outcome.freshness_budget_days:
        issues.append("freshness budget differs from the approved outcome")
    if temporal_class in {TemporalClass.CURRENT, TemporalClass.LIVE}:
        if budget is None:
            issues.append("current/live evidence has no freshness budget")
        if data_as_of is None:
            issues.append("current/live evidence has no underlying data_as_of date")
        elif budget is not None:
            age_days = (phase_start - data_as_of).total_seconds() / 86400
            if age_days < 0:
                issues.append("data_as_of is later than the phase start")
            elif age_days > budget:
                issues.append(
                    f"underlying data is {age_days:.1f} days old, beyond the {budget}-day budget"
                )

    content_fingerprint = _optional_hash(raw["content_fingerprint"], "content_fingerprint")
    if content_fingerprint is None:
        issues.append("content fingerprint is missing")

    replacement_reason = _optional_text(raw["replacement_reason"], "replacement_reason")
    predecessor = _optional_text(raw["predecessor_resource_id"], "predecessor_resource_id")
    if (replacement_reason is None) != (predecessor is None):
        issues.append("replacement_reason and predecessor_resource_id must be paired")
    if predecessor is not None:
        issues.extend(_validate_substitution(raw["substitution_assessment"]))
    elif raw["substitution_assessment"] is not None:
        raise ResourcePolicyError("non-replacement receipt cannot include substitution_assessment")

    primer_payload: Mapping[str, Any] | None = None
    primer_hash: str | None = None
    provenance_ids = _text_tuple(raw["provenance_ids"], "provenance_ids", allow_empty=True)
    if raw["primer"] is not None:
        primer_payload = _validate_primer(raw["primer"], outcome=outcome)
        primer_hash = canonical_json_hash(primer_payload)
        declared = primer_payload.get("content_hash")
        # ``content_hash`` binds the marker-free primer body rather than the
        # whole wrapper, so the full immutable object remains non-circular.
        if not isinstance(declared, str):
            raise ResourcePolicyError("primer content_hash is required")
        if not provenance_ids:
            issues.append("primer has no provenance IDs")
        if temporal_class in {TemporalClass.CURRENT, TemporalClass.LIVE}:
            issues.append("a generated primer cannot satisfy current/live evidence")
    elif provenance_ids:
        raise ResourcePolicyError("provenance_ids require a primer")

    verdict = ResourceVerdict.PASS if not issues else ResourceVerdict.FAIL
    receipt = ResourceReceipt(
        id=resource_id,
        title=title,
        role=role,
        locator=locator,
        content_inspected=raw["content_inspected"] is True,
        observed_at=_format_timestamp(observed_at),
        supports_outcome_ids=supported,
        does_not_support=limitations,
        temporal_class=temporal_class,
        verdict=verdict,
        canonical_url=canonical_url,
        local_path=local_path,
        final_url=final_url,
        content_fingerprint=content_fingerprint,
        etag=_optional_text(raw["etag"], "etag"),
        last_modified=_optional_text(raw["last_modified"], "last_modified"),
        soft_404=raw["soft_404"] if isinstance(raw["soft_404"], bool) else None,
        redirected=bool(raw["redirect_chain"]),
        access_passed=raw["access_passed"] if isinstance(raw["access_passed"], bool) else None,
        human_readable=(
            raw["human_readable"] if isinstance(raw["human_readable"], bool) else None
        ),
        published_at=_format_timestamp(published_at) if published_at else None,
        data_as_of=_format_timestamp(data_as_of) if data_as_of else None,
        freshness_budget_days=budget,
        replacement_reason=replacement_reason,
        predecessor_resource_id=predecessor,
        primer_hash=primer_hash,
        provenance_ids=provenance_ids,
    )
    return ResourceEvaluation(
        passed=not issues,
        issues=tuple(issues),
        receipt=receipt,
        payload_hash=canonical_json_hash(raw),
        primer_payload=primer_payload,
    )


def validate_semantic_support(
    payload: Mapping[str, Any],
    *,
    expected_phase_id: str,
    expected_resource_id: str,
    expected_resource_payload_hash: str,
    expected_outcome_hashes: Mapping[str, str],
) -> SemanticSupport:
    raw = _plain_mapping(payload, label="semantic support")
    required = {
        "phase_id",
        "resource_id",
        "resource_payload_hash",
        "outcome_hashes",
        "verdict",
        "limitations",
        "answerable",
        "reviewed_at",
    }
    if set(raw) != required:
        raise ResourcePolicyError(
            f"semantic support fields must be exactly {sorted(required)!r}"
        )
    hashes = _plain_mapping(raw["outcome_hashes"], label="outcome_hashes")
    if dict(hashes) != dict(expected_outcome_hashes):
        raise ResourcePolicyError("semantic support outcome hashes are not exact")
    if raw["phase_id"] != expected_phase_id:
        raise ResourcePolicyError("semantic support phase_id is stale")
    if raw["resource_id"] != expected_resource_id:
        raise ResourcePolicyError("semantic support resource_id is stale")
    if raw["resource_payload_hash"] != expected_resource_payload_hash:
        raise ResourcePolicyError("semantic support is bound to a different resource payload")
    verdict = _text(raw["verdict"], "verdict")
    if verdict not in {"pass", "fail"}:
        raise ResourcePolicyError("semantic verdict must be pass or fail")
    limitations = _text_tuple(raw["limitations"], "limitations")
    answerable = _bool(raw["answerable"], "answerable")
    reviewed = _timestamp(raw["reviewed_at"], "reviewed_at")
    if verdict == "pass" and not answerable:
        raise ResourcePolicyError("semantic PASS cannot declare the phase unanswerable")
    return SemanticSupport(
        phase_id=expected_phase_id,
        resource_id=expected_resource_id,
        resource_payload_hash=expected_resource_payload_hash,
        outcome_hashes=dict(hashes),
        verdict=verdict,
        limitations=limitations,
        answerable=answerable,
        reviewed_at=_format_timestamp(reviewed),
    )


def validate_network_target(url: str, *, allow_http: bool = False) -> tuple[str, ...]:
    issues: list[str] = []
    try:
        parts = urlsplit(url)
    except ValueError:
        return (f"invalid URL: {url!r}",)
    allowed = {"https"} | ({"http"} if allow_http else set())
    if parts.scheme.lower() not in allowed:
        issues.append(f"URL scheme is not approved: {parts.scheme!r}")
    if not parts.hostname:
        issues.append("URL has no hostname")
    if parts.username is not None or parts.password is not None:
        issues.append("embedded URL credentials are forbidden")
    hostname = (parts.hostname or "").lower().rstrip(".")
    if hostname == "localhost" or hostname.endswith(".localhost"):
        issues.append("loopback hostname is forbidden")
    try:
        literal = ipaddress.ip_address(hostname.strip("[]"))
    except ValueError:
        literal = None
    if literal is not None:
        reason = _unsafe_ip_reason(str(literal))
        if reason is not None:
            issues.append(reason)
    return tuple(issues)


def _unsafe_ip_reason(value: str) -> str | None:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return f"invalid resolved IP address: {value!r}"
    if not address.is_global:
        return f"non-public destination is forbidden: {address}"
    return None


def _validate_substitution(value: Any) -> tuple[str, ...]:
    assessment = _plain_mapping(value, label="substitution_assessment")
    required = {
        "outcomes_unchanged",
        "depth_unchanged",
        "workload_within_range",
        "capstone_unchanged",
        "temporal_policy_unchanged",
        "access_policy_satisfied",
        "privacy_policy_satisfied",
        "ambiguous",
    }
    if set(assessment) != required:
        raise ResourcePolicyError(
            f"substitution assessment fields must be exactly {sorted(required)!r}"
        )
    issues = []
    for field in sorted(required - {"ambiguous"}):
        if _bool(assessment[field], f"substitution_assessment.{field}") is not True:
            issues.append(f"replacement violates approval envelope: {field}")
    if _bool(assessment["ambiguous"], "substitution_assessment.ambiguous"):
        issues.append("replacement materiality is ambiguous and requires reapproval")
    return tuple(issues)


def _validate_primer(value: Any, *, outcome: LearningOutcome) -> Mapping[str, Any]:
    primer = _plain_mapping(value, label="primer")
    required = {
        "label",
        "outcome_id",
        "body",
        "content_hash",
        "provenance_links",
        "observed_at",
        "temporal_class",
        "does_not_establish",
        "estimated_reading_minutes",
    }
    if set(primer) != required:
        raise ResourcePolicyError(f"primer fields must be exactly {sorted(required)!r}")
    if primer["label"] != "Hermes-generated primer":
        raise ResourcePolicyError("primer must be visibly labeled 'Hermes-generated primer'")
    if primer["outcome_id"] != outcome.id:
        raise ResourcePolicyError("primer is bound to a different outcome")
    body = _text(primer["body"], "primer.body")
    if canonical_json_hash({"body": body}) != primer["content_hash"]:
        raise ResourcePolicyError("primer body hash does not match content_hash")
    _text_tuple(primer["provenance_links"], "primer.provenance_links")
    _timestamp(primer["observed_at"], "primer.observed_at")
    temporal = _text(primer["temporal_class"], "primer.temporal_class")
    if temporal not in {"stable", "historical"}:
        raise ResourcePolicyError("primer may teach only stable or historical material")
    _text_tuple(primer["does_not_establish"], "primer.does_not_establish")
    minutes = primer["estimated_reading_minutes"]
    if isinstance(minutes, bool) or not isinstance(minutes, int) or minutes < 1:
        raise ResourcePolicyError("primer estimated_reading_minutes must be positive")
    return dict(primer)


def _plain_mapping(value: Any, *, label: str) -> dict[str, Any]:
    if not isinstance(value, Mapping) or any(not isinstance(key, str) for key in value):
        raise ResourcePolicyError(f"{label} must be an object with string keys")
    return dict(value)


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ResourcePolicyError(f"{label} must be non-empty text")
    return value


def _optional_text(value: Any, label: str) -> str | None:
    if value is None:
        return None
    return _text(value, label)


def _text_tuple(value: Any, label: str, *, allow_empty: bool = False) -> tuple[str, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise ResourcePolicyError(f"{label} must be an array of text")
    result = tuple(_text(item, f"{label}[]") for item in value)
    if not result and not allow_empty:
        raise ResourcePolicyError(f"{label} must not be empty")
    if len(result) != len(set(result)):
        raise ResourcePolicyError(f"{label} must not contain duplicates")
    return result


def _bool(value: Any, label: str) -> bool:
    if not isinstance(value, bool):
        raise ResourcePolicyError(f"{label} must be boolean")
    return value


def _enum(enum_type: type[Any], value: Any, label: str) -> Any:
    try:
        return enum_type(value)
    except (TypeError, ValueError) as exc:
        raise ResourcePolicyError(f"invalid {label}: {value!r}") from exc


def _timestamp(value: Any, label: str) -> datetime:
    if not isinstance(value, str):
        raise ResourcePolicyError(f"{label} must be an RFC 3339 timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ResourcePolicyError(f"invalid {label}: {value!r}") from exc
    if parsed.tzinfo is None:
        raise ResourcePolicyError(f"{label} must include a timezone")
    return parsed.astimezone(UTC)


def _optional_timestamp(value: Any, label: str) -> datetime | None:
    return None if value is None else _timestamp(value, label)


def _format_timestamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _optional_nonnegative_int(value: Any, label: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ResourcePolicyError(f"{label} must be a non-negative integer or null")
    return value


def _optional_hash(value: Any, label: str) -> str | None:
    if value is None:
        return None
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ResourcePolicyError(f"{label} must be a lowercase SHA-256 hash")
    return value
