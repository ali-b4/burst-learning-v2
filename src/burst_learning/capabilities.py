"""Capability context passed to the command engine.

The CLI never accepts a free-form ``--actor`` value.  A hosting adapter must
construct one of these contexts from the invocation surface it controls.  In
the MVP this is an auditable workflow boundary, not proof of human identity.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from .commands import Role


class CapabilitySource(StrEnum):
    ADAPTER = "adapter"
    USER_ACTION = "user_action"
    INTERNAL = "internal"
    LEARNER_FILE = "learner_file"


@dataclass(frozen=True, slots=True)
class CapabilityContext:
    role: Role
    source: CapabilitySource
    origin_reference: str

    def __post_init__(self) -> None:
        if not self.origin_reference.strip():
            raise ValueError("capability origin_reference must not be empty")
        if (
            self.role is Role.ALI_APPROVAL_CHANNEL
            and self.source is not CapabilitySource.USER_ACTION
        ):
            raise ValueError("Ali approval requires a user-action capability source")
        if self.role is Role.DETERMINISTIC_CORE and self.source is not CapabilitySource.INTERNAL:
            raise ValueError("core capability requires an internal source")
        if (
            self.role is Role.ALI_OWNED_FILE_INGESTION
            and self.source is not CapabilitySource.LEARNER_FILE
        ):
            raise ValueError("learner ingestion requires a learner-file source")

    @classmethod
    def adapter(cls, role: Role, *, origin_reference: str) -> "CapabilityContext":
        if role not in {Role.HERMES_CONTROLLER, Role.RESOURCE_VERIFIER}:
            raise ValueError(f"role {role.value} is not an adapter capability")
        return cls(role, CapabilitySource.ADAPTER, origin_reference)

    @classmethod
    def user_approval(cls, *, origin_reference: str) -> "CapabilityContext":
        return cls(Role.ALI_APPROVAL_CHANNEL, CapabilitySource.USER_ACTION, origin_reference)

    @classmethod
    def internal(cls, *, origin_reference: str) -> "CapabilityContext":
        return cls(Role.DETERMINISTIC_CORE, CapabilitySource.INTERNAL, origin_reference)

    @classmethod
    def learner_file(cls, *, origin_reference: str) -> "CapabilityContext":
        return cls(Role.ALI_OWNED_FILE_INGESTION, CapabilitySource.LEARNER_FILE, origin_reference)
