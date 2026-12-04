"""Workspace adapter abstractions (`StandaloneAdapter` default + optional `GoogleEcosystemAdapter`)."""

from better_call_bot.adapters.base import (
    StandaloneAdapter,
    WorkspaceAdapter,
    WorkspaceTarget,
    discover_inbox_tasks,
    refresh_snapshot,
    resolve_adapter,
    resolve_inbox_dir,
)
from better_call_bot.adapters.ecosystem import GoogleEcosystemAdapter

__all__ = [
    "GoogleEcosystemAdapter",
    "StandaloneAdapter",
    "WorkspaceAdapter",
    "WorkspaceTarget",
    "discover_inbox_tasks",
    "refresh_snapshot",
    "resolve_adapter",
    "resolve_inbox_dir",
]
