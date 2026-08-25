from __future__ import annotations

import pytest

from burst_learning.capabilities import CapabilityContext, CapabilitySource
from burst_learning.commands import Role


def test_user_approval_has_a_nonempty_user_origin() -> None:
    capability = CapabilityContext.user_approval(origin_reference="chat:user-message:42")
    assert capability.role is Role.ALI_APPROVAL_CHANNEL
    assert capability.source is CapabilitySource.USER_ACTION


def test_model_adapter_cannot_be_constructed_as_ali() -> None:
    with pytest.raises(ValueError, match="not an adapter capability"):
        CapabilityContext.adapter(
            Role.ALI_APPROVAL_CHANNEL,
            origin_reference="model-output",
        )


def test_direct_approval_with_adapter_source_is_rejected() -> None:
    with pytest.raises(ValueError, match="user-action"):
        CapabilityContext(
            Role.ALI_APPROVAL_CHANNEL,
            CapabilitySource.ADAPTER,
            "adapter:claimed-user",
        )


def test_capability_requires_audit_reference() -> None:
    with pytest.raises(ValueError, match="must not be empty"):
        CapabilityContext.adapter(Role.HERMES_CONTROLLER, origin_reference="  ")
