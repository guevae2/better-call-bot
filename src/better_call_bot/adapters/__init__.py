"""Workspace adapter abstractions (`StandaloneAdapter` default + optional `GoogleEcosystemAdapter`)."""

from better_call_bot.adapters.base import (
    StandaloneAdapter,
    WorkspaceAdapter,
    WorkspaceTarget,
    resolve_adapter,
)
from better_call_bot.adapters.ecosystem import GoogleEcosystemAdapter

__all__ = [
    "GoogleEcosystemAdapter",
    "StandaloneAdapter",
    "WorkspaceAdapter",
    "WorkspaceTarget",
    "resolve_adapter",
]
