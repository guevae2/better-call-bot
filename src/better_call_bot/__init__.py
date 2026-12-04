"""Better Call Bot (`BCB`) standalone repository worker engine."""

from better_call_bot.action_gate import (
    ActionVerdict,
    ActionVerdictError,
    ActionVerdictMismatchError,
    compute_verdict_sha256,
    evaluate_action_verdict,
    verify_verdict_alignment,
)
from better_call_bot.adapters import (
    GoogleEcosystemAdapter,
    StandaloneAdapter,
    WorkspaceAdapter,
    WorkspaceTarget,
    resolve_adapter,
)
from better_call_bot.spec import (
    BotSpec,
    BotSpecError,
    GateThresholds,
    RepoConfig,
    ResourceLimits,
    TriggerConfig,
    load_bot_spec,
    load_repo_config,
    resolve_mode,
)

__all__ = [
    "ActionVerdict",
    "ActionVerdictError",
    "ActionVerdictMismatchError",
    "BotSpec",
    "BotSpecError",
    "GateThresholds",
    "GoogleEcosystemAdapter",
    "RepoConfig",
    "ResourceLimits",
    "StandaloneAdapter",
    "TriggerConfig",
    "WorkspaceAdapter",
    "WorkspaceTarget",
    "__version__",
    "compute_verdict_sha256",
    "evaluate_action_verdict",
    "load_bot_spec",
    "load_repo_config",
    "resolve_adapter",
    "resolve_mode",
    "verify_verdict_alignment",
]

__version__ = "1.0.1"
