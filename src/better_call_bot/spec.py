"""Declarative `.bots/<name>.md` & `.bcb/config.yaml` parser, 4-tier mode resolver, and ToS validator."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import hashlib
import ipaddress
import math
import os
from pathlib import Path
import posixpath
import re
import stat
from typing import Any
from urllib.parse import unquote, urlparse
import yaml

from better_call_bot.linter import (
    MAX_NOTE_BYTES,
    LintError,
    check_no_banned_prose,
    check_no_secrets,
    normalize_line_breaks,
    validate_markdown_note,
)

BOT_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@-]{0,127}$")
MAX_MODEL_ID_LEN = 128
MAX_WATCH_GLOB_LEN = 256

VALID_ROLES = frozenset(
    {
        "bug_hunter",
        "security_hunter",
        "project_researcher",
        "recursive_improver",
        "custom",
    }
)
VALID_DEPARTMENTS: tuple[str, ...] = ("command", "research", "build", "audit")
VALID_DEPARTMENT_SET = frozenset(VALID_DEPARTMENTS)
NEON_HIGH_BOT_NAMES = frozenset({"project-manager", "planner", "tester", "game-tester"})
THINKING_EFFORT_LEVELS: tuple[str, ...] = ("off", "low", "mid", "high", "xhigh", "max")
THINKING_EFFORT_BUDGETS: dict[str, int] = {
    "off": 0,
    "low": 2048,
    "mid": 8192,
    "high": 16384,
    "xhigh": 32768,
    "max": 65536,
}
MODEL_EFFORT_SUPPORT: dict[str, tuple[str, ...]] = {
    "gemini-4-hydrogen": ("off", "low", "mid", "high", "xhigh"),
    "gemini-4-neon": ("off", "low", "mid", "high", "xhigh"),
    "gemini-4-carbon": ("off", "low", "mid", "high", "xhigh", "max"),
    "gemini-4-argon": ("off", "low", "mid", "high"),
}
LEGACY_TIER_TO_EFFORT: dict[str, str] = {
    "tier_1_local": "low",
    "tier_2_balanced": "mid",
    "tier_3_deep": "high",
}
DEFAULT_NEON_MODEL = "gemini-4-neon"
DEFAULT_HYDROGEN_MODEL = "gemini-4-hydrogen"
DEFAULT_THINKING_EFFORT = "high"
ANTIGRAVITY_MODEL_PRESETS: tuple[tuple[str, str], ...] = (
    ("gemini-4-hydrogen", "Fast & Everyday — Gemini 4 Hydrogen (Default)"),
    ("gemini-4-neon", "Deep Planning & QA — Gemini 4 Neon"),
    ("gemini-4-carbon", "Heavyweight / Complex — Gemini 4 Carbon"),
    ("gemini-4-argon", "Ultra-Light — Gemini 4 Argon"),
)
ENV_VAR_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
SPRINT_ID_SPEC_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
BOT_SKILL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
MAX_SKILLS_PER_BOT = 16
VALID_EMBEDDING_DIMS = frozenset({256, 768, 1536, 3072})
VALID_MODES = frozenset({"semi", "auto"})
VALID_TIERS = frozenset({"tier_1_local", "tier_2_balanced", "tier_3_deep"})
VALID_BACKENDS = frozenset({"local_http", "official_api", "ide"})
VALID_DELIVERIES = frozenset({"local_bundle", "draft_pr", "both"})
VALID_TRIGGER_TYPES = frozenset({"manual", "schedule", "event"})

READ_ONLY_TOOLS = frozenset(
    {
        "read_file",
        "search_ast",
        "git_diff_readonly",
        "git_blame_context",
        "run_oracle_suite",
        "fetch_https_doc_safe",
        "list_hub_index",
        "read_project_snapshot",
        "read_recent_runs",
        "stage_notebook_source",
        "draft_inbox_plan",
    }
)
WORKTREE_WRITE_TOOLS = frozenset({"write_worktree_file"})
ALL_ALLOWED_TOOLS = READ_ONLY_TOOLS | WORKTREE_WRITE_TOOLS

FORBIDDEN_NOTEBOOK_HOST_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:^|[^a-z0-9-])colab\.research\.google\.com\b", re.I),
    re.compile(r"\bcolab\.google\b", re.I),
    re.compile(r"\.colab\.googleusercontent\.com\b", re.I),
    re.compile(r"kaggle\.com/+(?:kernels|code)\b", re.I),
    re.compile(r"lightning\.ai/+studio\b", re.I),
    re.compile(r"(?:^|[^a-z0-9-])ngrok(?:-free)?\.(?:io|app|dev|pro)\b", re.I),
    re.compile(r"(?:^|[^a-z0-9-])trycloudflare\.com\b", re.I),
    re.compile(r"(?:^|[^a-z0-9-])cfargotunnel\.com\b", re.I),
)

FORBIDDEN_OAUTH_SCRAPE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"oauth_creds", re.I),
    re.compile(r"\.gemini/+oauth", re.I),
    re.compile(r"antigravity/+session", re.I),
    re.compile(r"chat\.openai\.com(?::\d+)?/+backend-api", re.I),
    re.compile(r"chatgpt\.com(?::\d+)?/+backend-api", re.I),
    re.compile(r"claude\.ai(?::\d+)?/+api", re.I),
    re.compile(r"gemini\.google\.com(?::\d+)?/+_/BardChatUi", re.I),
)


class BotSpecError(ValueError):
    """Raised when a `.bots/<name>.md` or `.bcb/config.yaml` violates schema, containment, or ToS rules."""

    def __init__(
        self,
        message: str,
        *,
        line: int | None = None,
        path: str | Path | None = None,
    ) -> None:
        loc = ""
        if path is not None and line is not None:
            loc = f"{path}:{line}: "
        elif line is not None:
            loc = f"line {line}: "
        super().__init__(f"{loc}{message}")
        self.line = line
        self.path = str(path) if path is not None else None


@dataclass(frozen=True)
class TriggerConfig:
    type: str = "manual"
    cron: str | None = None
    watch_globs: tuple[str, ...] = ()
    cooldown_seconds: int = 300


@dataclass(frozen=True)
class GateThresholds:
    min_oracle_score: float = 0.75
    max_blast_radius: float = 0.20
    delivery: str = "local_bundle"


@dataclass(frozen=True)
class ResourceLimits:
    max_retries: int = 2
    max_turns: int = 12
    max_runs_per_day: int = 6
    max_tokens_per_execution: int = 16384
    hourly_token_cap: int = 65536
    max_daily_proposals: int = 10
    cost_cap_usd: float = 2.00
    watchdog_timeout_seconds: int = 1800


@dataclass(frozen=True)
class DecisionIntelligenceConfig:
    enabled: bool = False
    model: str = "gemini-decision-1"
    api_key_env: str = "BCB_GEMINI_API_KEY"
    timeout_seconds: float = 8.0
    visual_qa_enabled: bool = False


@dataclass(frozen=True)
class MemoryIntelligenceConfig:
    enabled: bool = False
    model: str = "gemini-embedding-2"
    api_key_env: str = "BCB_GEMINI_API_KEY"
    dimensions: int = 768
    index_path: str | None = None


@dataclass(frozen=True)
class IntelligenceConfig:
    decision: DecisionIntelligenceConfig = field(default_factory=DecisionIntelligenceConfig)
    memory: MemoryIntelligenceConfig = field(default_factory=MemoryIntelligenceConfig)


VALID_HANDOFF_MODES: tuple[str, ...] = ("compact", "balanced", "full_file")
HANDOFF_ARTIFACT_MAX_BYTES = 524_288
WATCHDOG_MIN_CHANGED_FILES = 1
WATCHDOG_MAX_CHANGED_FILES = 500
WATCHDOG_MIN_DIFF_LOC = 50
WATCHDOG_MAX_DIFF_LOC = 50000
HANDOFF_BOUNDS: dict[str, tuple[int, int]] = {
    "goal_max_chars": (240, 16000),
    "contract_max_bytes": (1024, 16384),
    "findings_max_chars": (1500, 48000),
    "rescue_extra_max_chars": (1500, 32000),
    "artifact_max_bytes": (8192, 2_097_152),
}

HANDOFF_PRESETS: dict[str, dict[str, Any]] = {
    "compact": {
        "goal_max_chars": 1000,
        "contract_max_bytes": 2048,
        "findings_max_chars": 4000,
        "rescue_findings_max_chars": 3000,
        "rescue_extra_max_chars": 3500,
        "write_files": False,
    },
    "balanced": {
        "goal_max_chars": 4000,
        "contract_max_bytes": 4096,
        "findings_max_chars": 12000,
        "rescue_findings_max_chars": 8000,
        "rescue_extra_max_chars": 8500,
        "write_files": False,
    },
    "full_file": {
        "goal_max_chars": 16000,
        "contract_max_bytes": 4096,
        "findings_max_chars": 12000,
        "rescue_findings_max_chars": 8000,
        "rescue_extra_max_chars": 8500,
        "write_files": True,
    },
}


@dataclass(frozen=True)
class HandoffConfig:
    mode: str = "full_file"
    goal_max_chars: int | None = None
    contract_max_bytes: int | None = None
    findings_max_chars: int | None = None
    rescue_extra_max_chars: int | None = None
    artifact_max_bytes: int = HANDOFF_ARTIFACT_MAX_BYTES


def _validate_handoff_int(key: str, value: Any, *, allow_none: bool, path: Path | None = None) -> int | None:
    if value is None and allow_none:
        return None
    lo, hi = HANDOFF_BOUNDS[key]
    if isinstance(value, bool) or not isinstance(value, int) or not (lo <= value <= hi):
        suffix = " or null" if allow_none else ""
        raise BotSpecError(
            f"config.handoff.{key} must be an integer in [{lo}, {hi}]{suffix}.",
            line=1,
            path=path,
        )
    return value


def resolve_handoff_limits(cfg: HandoffConfig | None = None) -> dict[str, Any]:
    """Resolve effective handoff envelope limits and file-backed mode from `HandoffConfig`."""
    hc = cfg or HandoffConfig()
    if not isinstance(hc.mode, str) or hc.mode not in HANDOFF_PRESETS:
        raise BotSpecError(f"config.handoff.mode must be one of {list(VALID_HANDOFF_MODES)}.", line=1)
    mode = hc.mode
    base = dict(HANDOFF_PRESETS[mode])
    base["mode"] = mode
    for key in ("goal_max_chars", "contract_max_bytes", "findings_max_chars", "rescue_extra_max_chars"):
        checked = _validate_handoff_int(key, getattr(hc, key), allow_none=True)
        if checked is not None:
            base[key] = checked
    art_checked = _validate_handoff_int("artifact_max_bytes", hc.artifact_max_bytes, allow_none=False)
    base["artifact_max_bytes"] = art_checked
    return base


@dataclass(frozen=True)
class WatchdogConfig:
    stage_stall_seconds: int = 900
    max_changed_files_per_submit: int = 50
    max_diff_loc_per_submit: int = 3000
    alignment_min_confidence: float = 0.70
    auto_rescue_enabled: bool = True


@dataclass(frozen=True)
class RepoConfig:
    version: int = 1
    default_mode: str | None = None
    default_model: str | None = None
    default_thinking_effort: str | None = None
    worker_overrides: dict[str, str] = field(default_factory=dict)
    test_command: tuple[str, ...] = ("pytest", "-q")
    lint_command: tuple[str, ...] = ()
    min_oracle_score: float = 0.75
    borderline_critique_enabled: bool = False
    github_allow_member: bool = False
    model_tier_map: dict[str, str] = field(default_factory=dict)
    intelligence: IntelligenceConfig = field(default_factory=IntelligenceConfig)
    watchdog: WatchdogConfig = field(default_factory=WatchdogConfig)
    handoff: HandoffConfig = field(default_factory=HandoffConfig)


@dataclass(frozen=True)
class BotSpec:
    name: str
    role: str
    mode: str
    enabled: bool
    version: str
    model_tier: str
    llm_backend: str
    llm_endpoint: str | None
    goal: str
    trigger: TriggerConfig
    allowed_tools: tuple[str, ...]
    forbidden_paths: tuple[str, ...]
    gate_thresholds: GateThresholds
    resource_limits: ResourceLimits
    instructions: str
    manifest_sha256: str
    source_path: Path
    model_name: str | None = None
    thinking_effort: str | None = None
    department: str = "build"
    department_explicit: bool = False
    ephemeral: bool = False
    ephemeral_sprint_id: str | None = None
    skills: tuple[str, ...] = ()


def infer_department(name: str, role: str = "custom") -> str:
    """Deterministically infer a bot's department when omitted in legacy `.bots/*.md` manifests."""
    clean_name = str(name or "").strip().lower()
    clean_role = str(role or "custom").strip().lower()
    tokens = set(clean_name.split("-"))
    if clean_name in {"project-manager", "planner"} or "manager" in tokens:
        return "command"
    if clean_role == "project_researcher" or bool(tokens & {"research", "researcher", "scout"}):
        return "research"
    if bool(tokens & {"builder", "designer", "coder", "fixer"}):
        return "build"
    if clean_role == "security_hunter" or bool(
        tokens & {"audit", "auditor", "test", "tester", "qa", "review", "reviewer", "security"}
    ):
        return "audit"
    return "build"


def default_model_for_bot(name: str, role: str = "custom") -> str:
    """Return canonical delegated base model ID: Neon for PM/Planner/Tester, Hydrogen otherwise."""
    clean_name = str(name or "").strip().lower()
    if clean_name in NEON_HIGH_BOT_NAMES:
        return DEFAULT_NEON_MODEL
    return DEFAULT_HYDROGEN_MODEL


def default_thinking_effort_for_bot(name: str, role: str = "custom") -> str:
    """Return delegated default thinking effort level (`high`)."""
    _ = name, role
    return DEFAULT_THINKING_EFFORT


def validate_thinking_effort(
    raw: Any,
    *,
    field_name: str = "thinking_effort",
    line: int | None = 1,
    path: Path | None = None,
) -> str:
    """Validate normalized 6-level thinking effort (`off..max`)."""
    if not isinstance(raw, str):
        raise BotSpecError(
            f"Field '{field_name}' must be one of {list(THINKING_EFFORT_LEVELS)}.",
            line=line,
            path=path,
        )
    cleaned = raw.strip().lower()
    if cleaned not in THINKING_EFFORT_LEVELS:
        raise BotSpecError(
            f"Field '{field_name}' must be one of {list(THINKING_EFFORT_LEVELS)} (got {raw!r}).",
            line=line,
            path=path,
        )
    return cleaned


def split_legacy_model_effort(model_name: str | None) -> tuple[str | None, str | None]:
    """Decompose legacy suffixed Gemini 4 IDs (e.g. `gemini-4-hydrogen-high`) into `(base_model, effort)`."""
    if not isinstance(model_name, str) or not model_name.strip():
        return (None, None)
    cleaned = model_name.strip()
    lower = cleaned.lower()
    for base in MODEL_EFFORT_SUPPORT:
        if lower == base:
            return (base, None)
        for effort in THINKING_EFFORT_LEVELS:
            if lower == f"{base}-{effort}":
                return (base, effort)
    return (cleaned, None)


def resolve_model_and_effort(
    model_name: str | None,
    thinking_effort: str | None = None,
    *,
    model_tier: str = "tier_2_balanced",
) -> tuple[str | None, str, str, int, bool]:
    """Resolve `(base_model, requested_effort, effective_effort, budget_tokens, clamped)` with model ceiling clamping."""
    base_model, legacy_effort = split_legacy_model_effort(model_name)
    if isinstance(thinking_effort, str) and thinking_effort.strip():
        cand = thinking_effort.strip().lower()
        requested_effort = cand if cand in THINKING_EFFORT_LEVELS else "mid"
    elif legacy_effort is not None:
        requested_effort = legacy_effort
    else:
        requested_effort = LEGACY_TIER_TO_EFFORT.get(model_tier, "mid")

    clamped = False
    effective_effort = requested_effort
    if base_model in MODEL_EFFORT_SUPPORT:
        supported = MODEL_EFFORT_SUPPORT[base_model]
        if requested_effort not in supported:
            clamped = True
            req_idx = THINKING_EFFORT_LEVELS.index(requested_effort)
            allowed_indices = [THINKING_EFFORT_LEVELS.index(lvl) for lvl in supported]
            eligible = [idx for idx in allowed_indices if idx <= req_idx]
            best_idx = max(eligible) if eligible else allowed_indices[0]
            effective_effort = THINKING_EFFORT_LEVELS[best_idx]

    budget_tokens = THINKING_EFFORT_BUDGETS[effective_effort]
    return (base_model, requested_effort, effective_effort, budget_tokens, clamped)


def resolve_effective_bot_config(
    spec: BotSpec,
    repo_config: RepoConfig | None = None,
    *,
    tier_override: str | None = None,
) -> dict[str, Any]:
    """Apply strict precedence (`Bot-Profile > Workspace 1. Defaults > model_tier_map/Role Fallback`) & ceiling clamping."""
    effective_tier = tier_override if (tier_override in VALID_TIERS) else spec.model_tier
    mapped_tier_model = (
        repo_config.model_tier_map.get(effective_tier)
        if repo_config is not None
        else None
    )
    if spec.model_name:
        raw_model: str | None = spec.model_name
        model_source = "bot_profile"
    elif repo_config is not None and repo_config.default_model:
        raw_model = repo_config.default_model
        model_source = "workspace_default"
    elif mapped_tier_model:
        raw_model = mapped_tier_model
        model_source = "model_tier_map"
    else:
        raw_model = default_model_for_bot(spec.name, spec.role)
        model_source = "role_fallback"

    base_model, legacy_model_effort = split_legacy_model_effort(raw_model)

    if spec.thinking_effort is not None:
        raw_effort: str | None = spec.thinking_effort
        effort_source = "bot_profile"
    elif spec.model_name is not None and legacy_model_effort is not None:
        raw_effort = legacy_model_effort
        effort_source = "bot_profile"
    elif repo_config is not None and repo_config.default_thinking_effort is not None:
        raw_effort = repo_config.default_thinking_effort
        effort_source = "workspace_default"
    elif repo_config is not None and repo_config.default_model is not None and legacy_model_effort is not None and model_source == "workspace_default":
        raw_effort = legacy_model_effort
        effort_source = "workspace_default"
    elif model_source == "model_tier_map" and legacy_model_effort is not None:
        raw_effort = legacy_model_effort
        effort_source = "model_tier_map"
    elif model_source == "model_tier_map":
        raw_effort = LEGACY_TIER_TO_EFFORT.get(effective_tier, "mid")
        effort_source = "model_tier_map"
    elif model_source == "role_fallback" and tier_override not in VALID_TIERS:
        raw_effort = default_thinking_effort_for_bot(spec.name, spec.role)
        effort_source = "role_fallback"
    else:
        raw_effort = LEGACY_TIER_TO_EFFORT.get(effective_tier, "mid")
        effort_source = "role_fallback"

    resolved_base, req_eff, eff_eff, budget_tokens, clamped = resolve_model_and_effort(
        base_model,
        raw_effort,
        model_tier=effective_tier,
    )
    resolved_mode, mode_source = resolve_mode(spec.name, spec.mode, repo_config=repo_config)
    return {
        "model_name": resolved_base,
        "model_source": model_source,
        "requested_effort": req_eff,
        "effective_effort": eff_eff,
        "effort_source": effort_source,
        "thinking_budget_tokens": budget_tokens,
        "clamped": clamped,
        "mode": resolved_mode,
        "mode_source": mode_source,
    }


_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
_NAT64_WELL_KNOWN_NET = ipaddress.ip_network("64:ff9b::/96")
_NAT64_LOCAL_NET = ipaddress.ip_network("64:ff9b:1::/48")


def _unwrap_ip(ip_str: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    addr = ipaddress.ip_address(ip_str.split("%")[0].strip("[]"))
    mapped = getattr(addr, "ipv4_mapped", None)
    return mapped if mapped is not None else addr


def _has_non_public_embedded_v4(addr: ipaddress.IPv6Address) -> bool:
    if addr.packed[:12] == b"\x00" * 12:
        if is_non_public_ip(str(ipaddress.IPv4Address(addr.packed[12:]))):
            return True
    if addr in _NAT64_WELL_KNOWN_NET or addr in _NAT64_LOCAL_NET:
        if is_non_public_ip(str(ipaddress.IPv4Address(addr.packed[12:]))):
            return True
    sixtofour = getattr(addr, "sixtofour", None)
    if sixtofour is not None and is_non_public_ip(str(sixtofour)):
        return True
    teredo = getattr(addr, "teredo", None)
    if teredo is not None and any(is_non_public_ip(str(part)) for part in teredo):
        return True
    return False


def is_non_public_ip(ip_str: str) -> bool:
    """Return True if `ip_str` (including mapped/NAT64/6to4/Teredo/IPv4-compat) is non-public."""
    addr = _unwrap_ip(ip_str)
    if (
        addr.is_loopback
        or addr.is_private
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_unspecified
        or addr.is_reserved
        or not addr.is_global
    ):
        return True
    if isinstance(addr, ipaddress.IPv4Address):
        return addr in _CGNAT_NET
    return _has_non_public_embedded_v4(addr)


def _is_strict_loopback_host(hostname: str) -> bool:
    host = hostname.strip().lower().strip("[]").rstrip(".")
    if host == "localhost":
        return True
    try:
        ip = _unwrap_ip(host)
        return ip.is_loopback
    except ValueError:
        return False


_NON_CANONICAL_IPV4_LABEL_RE = re.compile(r"^(?:0x[0-9a-f]+|0[0-7]+|[0-9]+)$", re.I)
_FORBIDDEN_ORACLE_SHELLS = frozenset(
    {"sh", "bash", "dash", "zsh", "ksh", "csh", "tcsh", "fish", "cmd", "powershell", "pwsh"}
)


def is_forbidden_oracle_shell(executable: str) -> bool:
    """Return True if `executable` resolves to a forbidden Unix or Windows shell wrapper."""
    base = Path(executable.replace("\\", "/")).name.lower()
    for ext in (".exe", ".cmd", ".bat", ".com"):
        if base.endswith(ext):
            base = base[: -len(ext)]
            break
    return base in _FORBIDDEN_ORACLE_SHELLS
MAX_REPO_CONFIG_BYTES = 256 * 1024


def _normalize_idna_hostname(hostname: str) -> str:
    raw = unquote(hostname).strip().strip("[]").rstrip(".")
    if not raw:
        return ""
    try:
        ipaddress.ip_address(raw)
        return raw.lower()
    except ValueError:
        pass
    try:
        return raw.encode("idna").decode("ascii").rstrip(".").lower()
    except UnicodeError:
        return raw.rstrip(".").lower()


def _is_non_public_ip_literal(hostname: str) -> bool:
    host = _normalize_idna_hostname(hostname)
    if not host:
        return True
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        return True
    parts = host.split(".")
    if 1 <= len(parts) <= 4 and all(_NON_CANONICAL_IPV4_LABEL_RE.match(p) for p in parts):
        # Reject integer/hex/octal/shortened IPv4 literals (e.g. 2130706433, 0x7f000001, 127.1, 0177.0.0.1)
        if len(parts) != 4 or any(
            p.lower().startswith("0x") or (len(p) > 1 and p.startswith("0")) for p in parts
        ):
            return True
    try:
        return is_non_public_ip(host)
    except ValueError:
        return False


def _decode_variants(text: str) -> tuple[str, ...]:
    once = unquote(text)
    twice = unquote(once)
    return (text, once, twice)


def _check_tos_and_oauth(
    text: str,
    *,
    line: int | None = None,
    path: str | Path | None = None,
) -> None:
    variants = list(_decode_variants(text))
    norm_variants: list[str] = []
    for var in variants:
        norm_variants.append(var)
        # Collapse /./ and /../ segments to prevent dot-segment bypasses on host/path rules
        if "/" in var:
            collapsed = re.sub(r"/+", "/", posixpath.normpath(var))
            if collapsed not in norm_variants:
                norm_variants.append(collapsed)
    for variant in norm_variants:
        for pattern in FORBIDDEN_NOTEBOOK_HOST_PATTERNS:
            if pattern.search(variant):
                raise BotSpecError(
                    "Compute ToS violation: persistent interactive cloud notebook or tunnel hosts "
                    "(e.g., Colab/Kaggle/Lightning/ngrok/trycloudflare) are forbidden for BCB worker backends.",
                    line=line,
                    path=path,
                )
        for pattern in FORBIDDEN_OAUTH_SCRAPE_PATTERNS:
            if pattern.search(variant):
                raise BotSpecError(
                    "Compliance violation: consumer IDE/web OAuth credential paths or session-scraping endpoints "
                    "are forbidden.",
                    line=line,
                    path=path,
                )


def validate_backend_config(
    llm_backend: str,
    mode: str,
    llm_endpoint: str | None = None,
    instructions: str = "",
    *,
    path: str | Path | None = None,
    line: int | None = None,
) -> None:
    """Enforce mode-backend rules, loopback-only `local_http`, public HTTPS `official_api`, and ToS bans."""
    if llm_backend not in VALID_BACKENDS:
        raise BotSpecError(
            f"Invalid llm_backend '{llm_backend}'; expected one of {sorted(VALID_BACKENDS)}.",
            line=line,
            path=path,
        )
    if llm_backend == "ide" and mode == "auto":
        raise BotSpecError(
            "llm_backend 'ide' is valid only when mode is 'semi' (forbidden for unattended mode: auto).",
            line=line,
            path=path,
        )

    combined_text = "\n".join(part for part in (llm_endpoint or "", instructions) if part)
    _check_tos_and_oauth(combined_text, line=line, path=path)

    if llm_endpoint is not None:
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in llm_endpoint):
            raise BotSpecError(
                "llm_endpoint must not contain control characters or newlines.",
                line=line,
                path=path,
            )
        endpoint = llm_endpoint.strip()
        if not endpoint:
            raise BotSpecError("llm_endpoint must be non-empty when provided.", line=line, path=path)
        if any(ch.isspace() for ch in endpoint):
            raise BotSpecError(
                "llm_endpoint must not contain whitespace.",
                line=line,
                path=path,
            )
        parsed = urlparse(endpoint)
        try:
            port = parsed.port
        except ValueError as exc:
            raise BotSpecError(
                f"llm_endpoint '{endpoint}' has an invalid port: {exc}",
                line=line,
                path=path,
            ) from exc
        if port is not None and not (1 <= port <= 65535):
            raise BotSpecError(
                f"llm_endpoint '{endpoint}' port must be between 1 and 65535.",
                line=line,
                path=path,
            )
        if parsed.username is not None or parsed.password is not None:
            raise BotSpecError(
                "llm_endpoint must not embed URL userinfo credentials.",
                line=line,
                path=path,
            )
        if parsed.hostname:
            raw_host = unquote(parsed.hostname)
            try:
                norm_host = raw_host.encode("idna").decode("ascii").rstrip(".").lower()
            except UnicodeError as exc:
                raise BotSpecError(
                    f"llm_endpoint '{endpoint}' contains an invalid hostname: {exc}",
                    line=line,
                    path=path,
                ) from exc
            dec_path = unquote(unquote(parsed.path or "/"))
            norm_path = re.sub(r"/+", "/", posixpath.normpath(dec_path if dec_path.startswith("/") else f"/{dec_path}"))
            _check_tos_and_oauth(f"{norm_host}{norm_path}", line=line, path=path)
            if parsed.query or parsed.params:
                _check_tos_and_oauth(f"{norm_host}{norm_path}?{unquote(parsed.params)};{unquote(parsed.query)}", line=line, path=path)

        if llm_backend == "local_http":
            if parsed.scheme != "http" or not parsed.hostname or not _is_strict_loopback_host(parsed.hostname):
                raise BotSpecError(
                    f"local_http endpoint '{endpoint}' must use http:// with a loopback host "
                    "(127.0.0.1, ::1, or localhost).",
                    line=line,
                    path=path,
                )
        elif llm_backend == "official_api":
            if parsed.scheme != "https" or not parsed.hostname or _is_non_public_ip_literal(parsed.hostname):
                raise BotSpecError(
                    f"official_api endpoint '{endpoint}' must use https:// with a public non-local hostname.",
                    line=line,
                    path=path,
                )
        elif parsed.scheme not in ("https", "http") or not parsed.hostname:
            raise BotSpecError(
                f"llm_endpoint '{endpoint}' must use http:// or https:// with a valid hostname.",
                line=line,
                path=path,
            )


def _validate_oracle_command(cmd: Any, field_name: str, p: Path, *, allow_empty: bool) -> list[str]:
    if not isinstance(cmd, list) or (not allow_empty and not cmd) or not all(isinstance(x, str) and x for x in cmd):
        req = "a list" if allow_empty else "a non-empty list"
        raise BotSpecError(f"config.oracle.{field_name} must be {req} of strings.", line=1, path=p)
    for tok in cmd:
        if any(ord(ch) < 32 or ord(ch) == 127 or ch in "\u0085\u2028\u2029" for ch in tok):
            raise BotSpecError(
                f"config.oracle.{field_name} must not contain control characters or newlines.",
                line=1,
                path=p,
            )
    if cmd:
        if is_forbidden_oracle_shell(cmd[0]):
            raise BotSpecError(
                f"config.oracle.{field_name} must not invoke shell wrapper '{cmd[0]}'.",
                line=1,
                path=p,
            )
    return list(cmd)


def load_repo_config(
    config_path: str | Path,
    *,
    repo_root: str | Path | None = None,
    index_repo_root: str | Path | None = None,
) -> RepoConfig:
    """Load optional `.bcb/config.yaml` repository configuration."""
    p = Path(config_path)
    if p.is_symlink() or p.parent.is_symlink():
        raise BotSpecError(f"Repo config path '{p}' (or parent dir) must not be a symlink.", line=1, path=p)
    if repo_root is not None:
        root_real = Path(os.path.realpath(repo_root))
        p_real = Path(os.path.realpath(p))
        try:
            p_real.relative_to(root_real)
        except ValueError as exc:
            raise BotSpecError(f"Repo config path '{p}' escapes '{root_real}'.", line=1, path=p) from exc
    if not p.exists():
        return RepoConfig()
    if not p.is_file():
        raise BotSpecError(f"Repo config path '{p}' must be a regular file.", line=1, path=p)
    try:
        fd = os.open(p, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError as exc:
        raise BotSpecError(f"Unable to read repo config '{p}': {exc}", line=1, path=p) from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise BotSpecError(f"Repo config path '{p}' must be a regular file.", line=1, path=p)
        if st.st_size > MAX_REPO_CONFIG_BYTES:
            raise BotSpecError(f"Repo config '{p}' exceeds {MAX_REPO_CONFIG_BYTES} bytes.", line=1, path=p)
        raw_bytes = os.read(fd, MAX_REPO_CONFIG_BYTES + 1)
        if len(raw_bytes) > MAX_REPO_CONFIG_BYTES:
            raise BotSpecError(f"Repo config '{p}' exceeds {MAX_REPO_CONFIG_BYTES} bytes.", line=1, path=p)
        raw = normalize_line_breaks(raw_bytes.decode("utf-8"))
    except UnicodeDecodeError as exc:
        raise BotSpecError(f"Unable to read repo config '{p}': {exc}", line=1, path=p) from exc
    finally:
        os.close(fd)
    try:
        loaded = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise BotSpecError(f"Malformed repo config YAML: {exc}", line=1, path=p) from exc
    data = {} if loaded is None else loaded
    if not isinstance(data, dict):
        raise BotSpecError("Repo config must be a YAML mapping.", line=1, path=p)

    version = _require_int(data.get("version", 1), "version", 1, p)

    default_mode = data.get("default_mode")
    if default_mode is not None and (not isinstance(default_mode, str) or default_mode not in VALID_MODES):
        raise BotSpecError(f"config.default_mode must be 'semi' or 'auto' (got {default_mode!r}).", line=1, path=p)

    raw_default_model = data.get("default_model")
    default_model: str | None = None
    if raw_default_model is not None:
        if isinstance(raw_default_model, str) and not raw_default_model.strip():
            default_model = None
        else:
            default_model = validate_model_id(
                raw_default_model,
                field_name="config.default_model",
                line=1,
                path=p,
            )

    raw_default_effort = data.get("default_thinking_effort")
    default_thinking_effort: str | None = None
    if raw_default_effort is not None:
        if isinstance(raw_default_effort, str) and not raw_default_effort.strip():
            default_thinking_effort = None
        else:
            default_thinking_effort = validate_thinking_effort(
                raw_default_effort,
                field_name="config.default_thinking_effort",
                line=1,
                path=p,
            )

    raw_overrides = data.get("worker_overrides")
    if raw_overrides is None:
        raw_overrides = {}
    if not isinstance(raw_overrides, dict):
        raise BotSpecError("config.worker_overrides must be a mapping.", line=1, path=p)
    overrides: dict[str, str] = {}
    for k, v in raw_overrides.items():
        if not isinstance(k, str) or not isinstance(v, str) or v not in VALID_MODES:
            raise BotSpecError(f"Invalid worker_overrides entry {k!r}: {v!r}.", line=1, path=p)
        overrides[k] = v

    oracle_cfg = data.get("oracle")
    if oracle_cfg is None:
        oracle_cfg = {}
    if not isinstance(oracle_cfg, dict):
        raise BotSpecError("config.oracle must be a mapping.", line=1, path=p)
    test_cmd = _validate_oracle_command(
        oracle_cfg.get("test_command", ["pytest", "-q"]), "test_command", p, allow_empty=False
    )
    lint_cmd = _validate_oracle_command(
        oracle_cfg.get("lint_command", []), "lint_command", p, allow_empty=True
    )

    judge_cfg = data.get("judge")
    if judge_cfg is None:
        judge_cfg = {}
    if not isinstance(judge_cfg, dict):
        raise BotSpecError("config.judge must be a mapping.", line=1, path=p)
    min_score = judge_cfg.get("min_oracle_score", 0.75)
    if isinstance(min_score, bool) or not isinstance(min_score, (int, float)) or not (0.0 <= float(min_score) <= 1.0):
        raise BotSpecError("config.judge.min_oracle_score must be in [0.0, 1.0].", line=1, path=p)
    critique = judge_cfg.get("borderline_critique_enabled", False)
    if not isinstance(critique, bool):
        raise BotSpecError("config.judge.borderline_critique_enabled must be a boolean.", line=1, path=p)

    raw_allow_member = data.get("github_allow_member", False)
    if type(raw_allow_member) is not bool:
        raise BotSpecError("config.github_allow_member must be a boolean.", line=1, path=p)

    raw_tier_map = data.get("model_tier_map")
    tier_map: dict[str, str] = {}
    if raw_tier_map is not None:
        if not isinstance(raw_tier_map, dict):
            raise BotSpecError("config.model_tier_map must be a mapping.", line=1, path=p)
        for k, v in raw_tier_map.items():
            if not isinstance(k, str) or k not in VALID_TIERS:
                raise BotSpecError(
                    f"config.model_tier_map key {k!r} must be one of {sorted(VALID_TIERS)}.",
                    line=1,
                    path=p,
                )
            if v is None:
                continue
            tier_map[k] = validate_model_id(
                v,
                field_name=f"config.model_tier_map.{k}",
                line=1,
                path=p,
            )

    raw_intel = data.get("intelligence")
    decision_cfg = DecisionIntelligenceConfig()
    memory_cfg = MemoryIntelligenceConfig()
    if raw_intel is not None:
        if not isinstance(raw_intel, dict):
            raise BotSpecError("config.intelligence must be a mapping.", line=1, path=p)
        raw_dec = raw_intel.get("decision")
        if raw_dec is not None:
            if not isinstance(raw_dec, dict):
                raise BotSpecError("config.intelligence.decision must be a mapping.", line=1, path=p)
            d_enabled = raw_dec.get("enabled", False)
            if type(d_enabled) is not bool:
                raise BotSpecError("config.intelligence.decision.enabled must be a boolean.", line=1, path=p)
            d_model = validate_model_id(
                raw_dec.get("model", "gemini-decision-1"),
                field_name="config.intelligence.decision.model",
                line=1,
                path=p,
            )
            d_env = raw_dec.get("api_key_env", "BCB_GEMINI_API_KEY")
            if not isinstance(d_env, str) or not ENV_VAR_NAME_RE.match(d_env.strip()):
                raise BotSpecError(
                    "config.intelligence.decision.api_key_env must be an uppercase env-var name (never a raw key).",
                    line=1,
                    path=p,
                )
            d_timeout = raw_dec.get("timeout_seconds", 8.0)
            if isinstance(d_timeout, bool) or not isinstance(d_timeout, (int, float)) or not (2.0 <= float(d_timeout) <= 20.0):
                raise BotSpecError("config.intelligence.decision.timeout_seconds must be in [2.0, 20.0].", line=1, path=p)
            d_visual = raw_dec.get("visual_qa_enabled", False)
            if type(d_visual) is not bool:
                raise BotSpecError("config.intelligence.decision.visual_qa_enabled must be a boolean.", line=1, path=p)
            decision_cfg = DecisionIntelligenceConfig(
                enabled=d_enabled,
                model=d_model,
                api_key_env=d_env.strip(),
                timeout_seconds=float(d_timeout),
                visual_qa_enabled=d_visual,
            )

        raw_mem = raw_intel.get("memory")
        if raw_mem is not None:
            if not isinstance(raw_mem, dict):
                raise BotSpecError("config.intelligence.memory must be a mapping.", line=1, path=p)
            m_enabled = raw_mem.get("enabled", False)
            if type(m_enabled) is not bool:
                raise BotSpecError("config.intelligence.memory.enabled must be a boolean.", line=1, path=p)
            m_model = validate_model_id(
                raw_mem.get("model", "gemini-embedding-2"),
                field_name="config.intelligence.memory.model",
                line=1,
                path=p,
            )
            m_env = raw_mem.get("api_key_env", "BCB_GEMINI_API_KEY")
            if not isinstance(m_env, str) or not ENV_VAR_NAME_RE.match(m_env.strip()):
                raise BotSpecError(
                    "config.intelligence.memory.api_key_env must be an uppercase env-var name (never a raw key).",
                    line=1,
                    path=p,
                )
            m_dims = raw_mem.get("dimensions", 768)
            if isinstance(m_dims, bool) or not isinstance(m_dims, int) or m_dims not in VALID_EMBEDDING_DIMS:
                raise BotSpecError(
                    f"config.intelligence.memory.dimensions must be one of {sorted(VALID_EMBEDDING_DIMS)}.",
                    line=1,
                    path=p,
                )
            m_index_raw = raw_mem.get("index_path")
            m_index: str | None = None
            if m_index_raw is not None:
                if not isinstance(m_index_raw, str) or not m_index_raw.strip() or any(
                    ord(ch) < 32 or ch in "\x7f\u2028\u2029" for ch in m_index_raw
                ):
                    raise BotSpecError("config.intelligence.memory.index_path must be a clean path string.", line=1, path=p)
                raw_clean = m_index_raw.strip()
                if ".." in Path(raw_clean).parts:
                    raise BotSpecError(
                        "config.intelligence.memory.index_path must not contain '..' path traversal.",
                        line=1,
                        path=p,
                    )
                idx_root = index_repo_root if index_repo_root is not None else repo_root
                cand_p = Path(raw_clean).expanduser()
                if cand_p.suffix.lower() not in (".sqlite", ".db"):
                    raise BotSpecError(
                        "config.intelligence.memory.index_path must use a '.sqlite' or '.db' file extension.",
                        line=1,
                        path=p,
                    )
                if cand_p.is_symlink():
                    raise BotSpecError(
                        "config.intelligence.memory.index_path must not be a symlink.",
                        line=1,
                        path=p,
                    )
                if not cand_p.is_absolute():
                    if idx_root is None:
                        raise BotSpecError(
                            "Relative config.intelligence.memory.index_path requires repo_root containment.",
                            line=1,
                            path=p,
                        )
                    allowed_base = (Path(idx_root).resolve() / ".bcb").resolve()
                    cand_resolved = (Path(idx_root).resolve() / cand_p).resolve()
                    if cand_resolved == allowed_base or allowed_base not in cand_resolved.parents:
                        raise BotSpecError(
                            "Relative config.intelligence.memory.index_path must be a file strictly inside '.bcb/'.",
                            line=1,
                            path=p,
                        )
                    m_index = str(cand_resolved)
                else:
                    # Strictly confine absolute config index_path to <repo>/.bcb/ or ~/.config/better-call-bot/
                    cand_abs = Path(os.path.abspath(cand_p))
                    cur = cand_abs
                    while cur.parent != cur:
                        if cur.is_symlink() and not (str(cur) in {"/tmp", "/var", "/etc", "/home"}):
                            raise BotSpecError(
                                "config.intelligence.memory.index_path must not traverse symlinks.",
                                line=1,
                                path=p,
                            )
                        cur = cur.parent
                    cand_resolved = cand_p.resolve()
                    allowed_bases = [(Path.home() / ".config" / "better-call-bot").resolve()]
                    if idx_root is not None:
                        allowed_bases.append((Path(idx_root).resolve() / ".bcb").resolve())
                    if not any(
                        cand_resolved != base and base in cand_resolved.parents for base in allowed_bases
                    ):
                        raise BotSpecError(
                            "Absolute config.intelligence.memory.index_path must be a file inside ~/.config/better-call-bot/ or .bcb/.",
                            line=1,
                            path=p,
                        )
                    m_index = str(cand_resolved)
            memory_cfg = MemoryIntelligenceConfig(
                enabled=m_enabled,
                model=m_model,
                api_key_env=m_env.strip(),
                dimensions=m_dims,
                index_path=m_index,
            )

    raw_watchdog = data.get("watchdog")
    watchdog_cfg = WatchdogConfig()
    if raw_watchdog is not None:
        if not isinstance(raw_watchdog, dict):
            raise BotSpecError("config.watchdog must be a mapping.", line=1, path=p)
        allowed_w_keys = {
            "stage_stall_seconds",
            "max_changed_files_per_submit",
            "max_diff_loc_per_submit",
            "alignment_min_confidence",
            "auto_rescue_enabled",
        }
        extra_w = sorted(set(raw_watchdog.keys()) - allowed_w_keys)
        if extra_w:
            raise BotSpecError(f"Unknown keys under config.watchdog: {', '.join(extra_w)}.", line=1, path=p)
        w_stall = raw_watchdog.get("stage_stall_seconds", 900)
        if isinstance(w_stall, bool) or not isinstance(w_stall, int) or not (60 <= w_stall <= 86400):
            raise BotSpecError("config.watchdog.stage_stall_seconds must be an integer in [60, 86400].", line=1, path=p)
        w_max_files = raw_watchdog.get("max_changed_files_per_submit", 50)
        if (
            isinstance(w_max_files, bool)
            or not isinstance(w_max_files, int)
            or not (WATCHDOG_MIN_CHANGED_FILES <= w_max_files <= WATCHDOG_MAX_CHANGED_FILES)
        ):
            raise BotSpecError(
                f"config.watchdog.max_changed_files_per_submit must be an integer in [{WATCHDOG_MIN_CHANGED_FILES}, {WATCHDOG_MAX_CHANGED_FILES}].",
                line=1,
                path=p,
            )
        w_max_loc = raw_watchdog.get("max_diff_loc_per_submit", 3000)
        if (
            isinstance(w_max_loc, bool)
            or not isinstance(w_max_loc, int)
            or not (WATCHDOG_MIN_DIFF_LOC <= w_max_loc <= WATCHDOG_MAX_DIFF_LOC)
        ):
            raise BotSpecError(
                f"config.watchdog.max_diff_loc_per_submit must be an integer in [{WATCHDOG_MIN_DIFF_LOC}, {WATCHDOG_MAX_DIFF_LOC}].",
                line=1,
                path=p,
            )
        w_align_conf = raw_watchdog.get("alignment_min_confidence", 0.70)
        if (
            isinstance(w_align_conf, bool)
            or not isinstance(w_align_conf, (int, float))
            or not math.isfinite(float(w_align_conf))
            or not (0.50 <= float(w_align_conf) <= 0.99)
        ):
            raise BotSpecError(
                "config.watchdog.alignment_min_confidence must be a finite number in [0.50, 0.99].",
                line=1,
                path=p,
            )
        w_auto_rescue = raw_watchdog.get("auto_rescue_enabled", True)
        if type(w_auto_rescue) is not bool:
            raise BotSpecError("config.watchdog.auto_rescue_enabled must be a boolean.", line=1, path=p)
        watchdog_cfg = WatchdogConfig(
            stage_stall_seconds=w_stall,
            max_changed_files_per_submit=w_max_files,
            max_diff_loc_per_submit=w_max_loc,
            alignment_min_confidence=float(w_align_conf),
            auto_rescue_enabled=w_auto_rescue,
        )

    raw_handoff = data.get("handoff")
    handoff_cfg = HandoffConfig()
    if raw_handoff is not None:
        if not isinstance(raw_handoff, dict):
            raise BotSpecError("config.handoff must be a mapping.", line=1, path=p)
        allowed_h_keys = {
            "mode",
            "goal_max_chars",
            "contract_max_bytes",
            "findings_max_chars",
            "rescue_extra_max_chars",
            "artifact_max_bytes",
        }
        extra_h = sorted(set(raw_handoff.keys()) - allowed_h_keys)
        if extra_h:
            raise BotSpecError(f"Unknown keys under config.handoff: {', '.join(extra_h)}.", line=1, path=p)
        h_mode_raw = raw_handoff.get("mode", "full_file")
        if not isinstance(h_mode_raw, str) or h_mode_raw.strip().lower() not in VALID_HANDOFF_MODES:
            raise BotSpecError(
                f"config.handoff.mode must be one of {list(VALID_HANDOFF_MODES)}.",
                line=1,
                path=p,
            )
        h_mode = h_mode_raw.strip().lower()

        def _opt_bound_int(key: str, lo: int, hi: int) -> int | None:
            v = raw_handoff.get(key)
            if v is None:
                return None
            if isinstance(v, bool) or not isinstance(v, int) or not (lo <= v <= hi):
                raise BotSpecError(
                    f"config.handoff.{key} must be an integer in [{lo}, {hi}] or null.",
                    line=1,
                    path=p,
                )
            return v

        h_art_raw = raw_handoff.get("artifact_max_bytes", HANDOFF_ARTIFACT_MAX_BYTES)
        if isinstance(h_art_raw, bool) or not isinstance(h_art_raw, int) or not (8192 <= h_art_raw <= 2_097_152):
            raise BotSpecError(
                "config.handoff.artifact_max_bytes must be an integer in [8192, 2097152].",
                line=1,
                path=p,
            )
        handoff_cfg = HandoffConfig(
            mode=h_mode,
            goal_max_chars=_opt_bound_int("goal_max_chars", 240, 16000),
            contract_max_bytes=_opt_bound_int("contract_max_bytes", 1024, 16384),
            findings_max_chars=_opt_bound_int("findings_max_chars", 1500, 48000),
            rescue_extra_max_chars=_opt_bound_int("rescue_extra_max_chars", 1500, 32000),
            artifact_max_bytes=h_art_raw,
        )

    return RepoConfig(
        version=version,
        default_mode=default_mode,
        default_model=default_model,
        default_thinking_effort=default_thinking_effort,
        worker_overrides=overrides,
        test_command=tuple(test_cmd),
        lint_command=tuple(lint_cmd),
        min_oracle_score=float(min_score),
        borderline_critique_enabled=critique,
        github_allow_member=raw_allow_member,
        model_tier_map=tier_map,
        intelligence=IntelligenceConfig(decision=decision_cfg, memory=memory_cfg),
        watchdog=watchdog_cfg,
        handoff=handoff_cfg,
    )


def validate_model_id(
    raw: Any,
    *,
    field_name: str = "model_name",
    line: int | None = 1,
    path: Path | None = None,
) -> str:
    """Validate a concrete LLM model identifier without allowing secrets, URLs, or whitespace."""
    if not isinstance(raw, str):
        raise BotSpecError(f"Field '{field_name}' must be a string.", line=line, path=path)
    if any(ord(ch) < 32 or ord(ch) == 127 or ch in "\u0085\u2028\u2029" for ch in raw):
        raise BotSpecError(
            f"Field '{field_name}' must not contain control or newline characters.",
            line=line,
            path=path,
        )
    cleaned = raw.strip()
    if not cleaned or len(cleaned) > MAX_MODEL_ID_LEN:
        raise BotSpecError(
            f"Field '{field_name}' must be 1..{MAX_MODEL_ID_LEN} characters.",
            line=line,
            path=path,
        )
    if any(ch.isspace() for ch in cleaned) or ".." in cleaned or "://" in cleaned:
        raise BotSpecError(
            f"Field '{field_name}' contains forbidden whitespace, '..', or URL scheme.",
            line=line,
            path=path,
        )
    if not MODEL_ID_RE.match(cleaned):
        raise BotSpecError(
            f"Field '{field_name}' has invalid characters (expected ^[A-Za-z0-9][A-Za-z0-9._:/@-]{{0,127}}$).",
            line=line,
            path=path,
        )
    try:
        check_no_secrets(cleaned, field_name=field_name)
    except LintError as exc:
        raise BotSpecError(str(exc), line=line, path=path) from exc
    _check_tos_and_oauth(cleaned, line=line, path=path)
    return cleaned


def resolve_model_id(
    spec: BotSpec,
    repo_config: RepoConfig | None = None,
    *,
    tier_override: str | None = None,
) -> str:
    """Resolve base HTTP model ID: `spec.model_name` -> `repo_config.default_model` -> `model_tier_map` -> `tier`."""
    effective_tier = tier_override if (tier_override in VALID_TIERS) else spec.model_tier
    if spec.model_name:
        base, _ = split_legacy_model_effort(spec.model_name)
        return base
    if repo_config is not None:
        if repo_config.default_model:
            base, _ = split_legacy_model_effort(repo_config.default_model)
            return base
        mapped = repo_config.model_tier_map.get(effective_tier)
        if mapped:
            base, _ = split_legacy_model_effort(mapped)
            return base
    return effective_tier


def validate_watch_glob(
    raw: Any,
    *,
    line: int | None = 1,
    path: Path | None = None,
) -> str:
    """Validate a repo-relative `trigger.watch_globs` pattern."""
    if not isinstance(raw, str):
        raise BotSpecError("trigger.watch_globs entries must be strings.", line=line, path=path)
    if any(ord(ch) < 32 or ord(ch) == 127 or ch in "\u0085\u2028\u2029" for ch in raw):
        raise BotSpecError(
            "trigger.watch_globs entries must not contain control characters.",
            line=line,
            path=path,
        )
    cleaned = raw.strip()
    if not cleaned or len(cleaned) > MAX_WATCH_GLOB_LEN:
        raise BotSpecError(
            f"trigger.watch_globs entries must be 1..{MAX_WATCH_GLOB_LEN} characters.",
            line=line,
            path=path,
        )
    if "\\" in cleaned or cleaned.startswith("/"):
        raise BotSpecError(
            f"trigger.watch_globs pattern '{cleaned}' must be repo-relative POSIX (no leading '/' or '\\').",
            line=line,
            path=path,
        )
    parts = [p for p in cleaned.split("/") if p]
    if ".." in parts or "." in parts:
        raise BotSpecError(
            f"trigger.watch_globs pattern '{cleaned}' must not contain '.' or '..' segments.",
            line=line,
            path=path,
        )
    return cleaned


def _glob_segment_match(seg: str, pat: str) -> bool:
    """Linear-time two-pointer glob match for a single POSIX path segment (`*` and `?`)."""
    si = pi = 0
    star_pi = -1
    star_si = 0
    slen, plen = len(seg), len(pat)
    while si < slen:
        if pi < plen and (pat[pi] == "?" or pat[pi] == seg[si]):
            si += 1
            pi += 1
        elif pi < plen and pat[pi] == "*":
            star_pi = pi
            star_si = si
            pi += 1
        elif star_pi != -1:
            pi = star_pi + 1
            star_si += 1
            si = star_si
        else:
            return False
    while pi < plen and pat[pi] == "*":
        pi += 1
    return pi == plen


def match_watch_glob(rel_path: str, pattern: str) -> bool:
    """Match a repo-relative POSIX path against a `watch_globs` pattern with `**` support."""
    if not isinstance(rel_path, str) or not isinstance(pattern, str):
        return False
    norm = rel_path.replace("\\", "/").lstrip("/")
    while norm.startswith("./"):
        norm = norm[2:]
    pat = pattern.strip()
    if not norm or not pat or ".." in norm.split("/"):
        return False
    if pat.endswith("/"):
        pat = pat + "**"
    while pat.startswith("./"):
        pat = pat[2:]
    p_parts = [p for p in norm.split("/") if p]
    g_parts = [g for g in pat.split("/") if g]
    if not p_parts or not g_parts:
        return False

    m, n = len(p_parts), len(g_parts)
    dp = [[False] * (n + 1) for _ in range(m + 1)]
    dp[0][0] = True
    for j in range(1, n + 1):
        if g_parts[j - 1] == "**":
            dp[0][j] = dp[0][j - 1]
    for i in range(1, m + 1):
        for j in range(1, n + 1):
            g_seg = g_parts[j - 1]
            if g_seg == "**":
                dp[i][j] = dp[i][j - 1] or dp[i - 1][j]
            elif dp[i - 1][j - 1] and _glob_segment_match(p_parts[i - 1], g_seg):
                dp[i][j] = True
    return dp[m][n]


def match_watch_globs(rel_paths: Sequence[str], patterns: Sequence[str]) -> list[str]:
    """Return sorted unique normalized paths from `rel_paths` matching any pattern in `patterns`."""
    if not patterns:
        return []
    matched: list[str] = []
    seen: set[str] = set()
    for raw in rel_paths:
        if not isinstance(raw, str):
            continue
        norm = raw.replace("\\", "/").strip().lstrip("/")
        while norm.startswith("./"):
            norm = norm[2:]
        if not norm or norm in seen:
            continue
        if any(match_watch_glob(norm, pat) for pat in patterns):
            seen.add(norm)
            matched.append(norm)
    return sorted(matched)


def resolve_mode(
    bot_name: str,
    manifest_mode: str,
    *,
    cli_mode: str | None = None,
    env: Mapping[str, str] | None = None,
    repo_config: RepoConfig | None = None,
) -> tuple[str, str]:
    """Resolve execution mode using strict 4-tier precedence.

    Precedence: `--mode` CLI flag > `BCB_MODE` env > `.bcb/config.yaml` override/default > `.bots/*.md`.
    Returns `(resolved_mode, mode_source)`.
    """
    if cli_mode is not None:
        cleaned = cli_mode.strip().lower()
        if cleaned not in VALID_MODES:
            raise BotSpecError(f"Invalid CLI --mode '{cli_mode}'; expected 'semi' or 'auto'.")
        return cleaned, "cli"

    env_map = os.environ if env is None else env
    env_mode = env_map.get("BCB_MODE")
    if env_mode is not None and env_mode.strip():
        cleaned = env_mode.strip().lower()
        if cleaned not in VALID_MODES:
            raise BotSpecError(f"Invalid BCB_MODE '{env_mode}'; expected 'semi' or 'auto'.")
        return cleaned, "env"

    if repo_config is not None:
        if bot_name in repo_config.worker_overrides:
            return repo_config.worker_overrides[bot_name], "repo_config_override"
        if repo_config.default_mode is not None:
            return repo_config.default_mode, "repo_config_default"

    if manifest_mode not in VALID_MODES:
        raise BotSpecError(f"Invalid manifest mode '{manifest_mode}'; expected 'semi' or 'auto'.")
    return manifest_mode, "bot_manifest"


def _split_frontmatter(normalized_text: str, path: Path) -> tuple[str, str, int]:
    lines = normalized_text.split("\n")
    if not lines or lines[0].strip() != "---":
        raise BotSpecError("Bot manifest must begin with YAML frontmatter '---'.", line=1, path=path)
    closing_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            closing_idx = idx
            break
    if closing_idx is None:
        raise BotSpecError("Unterminated YAML frontmatter (missing closing '---').", line=1, path=path)
    fm_text = "\n".join(lines[1:closing_idx])
    body = "\n".join(lines[closing_idx + 1 :]).strip()
    return fm_text, body, 2


def _collect_key_lines(fm_text: str, base_line: int) -> dict[str, int]:
    key_lines: dict[str, int] = {}
    try:
        node = yaml.compose(fm_text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        err_line = base_line + mark.line if mark is not None else base_line
        raise BotSpecError(f"Malformed YAML frontmatter: {exc}", line=err_line) from exc
    if isinstance(node, yaml.MappingNode):
        for k_node, v_node in node.value:
            key = str(k_node.value)
            key_lines[key] = base_line + k_node.start_mark.line
            if isinstance(v_node, yaml.MappingNode):
                for sub_k, _sub_v in v_node.value:
                    key_lines[f"{key}.{sub_k.value}"] = base_line + sub_k.start_mark.line
            elif isinstance(v_node, yaml.SequenceNode):
                for idx, item in enumerate(v_node.value):
                    key_lines[f"{key}[{idx}]"] = base_line + item.start_mark.line
    return key_lines


def _require_bool(val: Any, name: str, line: int | None, path: Path) -> bool:
    if not isinstance(val, bool):
        raise BotSpecError(f"Field '{name}' must be a boolean.", line=line, path=path)
    return val


def _require_int(val: Any, name: str, line: int | None, path: Path) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise BotSpecError(f"Field '{name}' must be an integer.", line=line, path=path)
    return val


def _require_number(val: Any, name: str, line: int | None, path: Path) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise BotSpecError(f"Field '{name}' must be a number.", line=line, path=path)
    return float(val)


def load_bot_spec(path: str | Path, bots_dir: str | Path) -> BotSpec:
    """Load and validate `<bots_dir>/<name>.md` with symlink/containment, size, and ToS checks."""
    bots_root = Path(os.path.realpath(bots_dir))
    raw_path = Path(path)
    resolved_path = Path(os.path.realpath(raw_path))
    try:
        rel = resolved_path.relative_to(bots_root)
    except ValueError as exc:
        raise BotSpecError(
            f"Bot spec path '{raw_path}' escapes '{bots_root}'.",
            line=1,
            path=raw_path,
        ) from exc
    if raw_path.is_symlink():
        raise BotSpecError(f"Bot spec path '{raw_path}' must not be a symlink.", line=1, path=raw_path)
    if not rel.parts or rel.name == "":
        raise BotSpecError("Bot spec path cannot be the bots directory itself.", line=1, path=raw_path)
    try:
        st = os.lstat(resolved_path)
    except OSError as exc:
        raise BotSpecError(f"Bot spec file not found: {resolved_path}", line=1, path=raw_path) from exc
    if not stat.S_ISREG(st.st_mode):
        raise BotSpecError(f"Bot spec path '{raw_path}' must be a regular file.", line=1, path=raw_path)
    if st.st_size > MAX_NOTE_BYTES:
        raise BotSpecError(
            f"Bot spec exceeds max byte limit ({st.st_size} > {MAX_NOTE_BYTES} bytes).",
            line=1,
            path=raw_path,
        )

    try:
        fd = os.open(resolved_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError as exc:
        raise BotSpecError(f"Bot spec file not readable: {resolved_path}", line=1, path=resolved_path) from exc
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            raise BotSpecError(f"Bot spec path '{raw_path}' must be a regular file.", line=1, path=raw_path)
        if fst.st_size > MAX_NOTE_BYTES:
            raise BotSpecError(
                f"Bot spec exceeds max byte limit ({fst.st_size} > {MAX_NOTE_BYTES} bytes).",
                line=1,
                path=raw_path,
            )
        raw_bytes = os.read(fd, MAX_NOTE_BYTES + 1)
        if len(raw_bytes) > MAX_NOTE_BYTES:
            raise BotSpecError(
                f"Bot spec exceeds max byte limit (> {MAX_NOTE_BYTES} bytes).",
                line=1,
                path=raw_path,
            )
        raw_text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BotSpecError(f"Bot spec file is not valid UTF-8: {resolved_path}", line=1, path=resolved_path) from exc
    finally:
        os.close(fd)
    normalized = normalize_line_breaks(raw_text)
    manifest_sha256 = hashlib.sha256(normalized.encode("utf-8")).hexdigest()

    _check_tos_and_oauth(normalized, line=1, path=resolved_path)
    try:
        validate_markdown_note(normalized, check_banned_prose=False, field_name="bot spec")
    except LintError as exc:
        raise BotSpecError(str(exc), line=1, path=resolved_path) from exc

    fm_text, body, fm_start_line = _split_frontmatter(normalized, resolved_path)
    try:
        key_lines = _collect_key_lines(fm_text, fm_start_line)
        data = yaml.safe_load(fm_text)
    except BotSpecError as exc:
        raise BotSpecError(str(exc), line=exc.line, path=resolved_path) from exc
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        err_line = fm_start_line + mark.line if mark is not None else fm_start_line
        raise BotSpecError(f"Malformed YAML frontmatter: {exc}", line=err_line, path=resolved_path) from exc

    if not isinstance(data, dict):
        raise BotSpecError("Frontmatter must be a YAML mapping.", line=fm_start_line, path=resolved_path)

    def line_of(key: str, default: int = fm_start_line) -> int:
        return key_lines.get(key, default)

    raw_model_name = data.get("model_name")
    model_name: str | None = None
    if raw_model_name is not None:
        model_name = validate_model_id(
            raw_model_name,
            field_name="model_name",
            line=line_of("model_name"),
            path=resolved_path,
        )

    # Check banned vendor/model prose everywhere EXCEPT the structured `model_name` frontmatter value.
    try:
        if model_name is None:
            check_no_banned_prose(normalized, field_name="bot spec")
        else:
            masked_fm = fm_text
            try:
                root_node = yaml.compose(fm_text)
                if isinstance(root_node, yaml.MappingNode):
                    spans: list[tuple[int, int]] = []
                    for k_node, v_node in root_node.value:
                        if getattr(k_node, "value", None) == "model_name":
                            s_idx = getattr(getattr(v_node, "start_mark", None), "index", None)
                            e_idx = getattr(getattr(v_node, "end_mark", None), "index", None)
                            if isinstance(s_idx, int) and isinstance(e_idx, int) and 0 <= s_idx <= e_idx <= len(fm_text):
                                spans.append((s_idx, e_idx))
                    for s_idx, e_idx in sorted(spans, reverse=True):
                        span_text = masked_fm[s_idx:e_idx]
                        first_nl = span_text.find("\n")
                        if first_nl != -1:
                            head_line = span_text[:first_nl]
                            hash_pos = head_line.find("#")
                            comment_tail = head_line[hash_pos:] if hash_pos != -1 else ""
                            trailing_nl = "\n" if span_text.endswith("\n") else ""
                            replacement = f" model_id {comment_tail}\n{trailing_nl}" if comment_tail else f" model_id{trailing_nl}"
                        else:
                            replacement = " model_id"
                        masked_fm = f"{masked_fm[:s_idx]}{replacement}{masked_fm[e_idx:]}"
            except yaml.YAMLError:
                pass
            check_no_banned_prose(f"{masked_fm}\n{body}", field_name="bot spec")
            for k, v in data.items():
                if k == "model_name":
                    continue
                if isinstance(v, str):
                    check_no_banned_prose(v, field_name=f"bot spec ({k})")
                elif isinstance(v, (list, dict)):
                    check_no_banned_prose(yaml.safe_dump(v, sort_keys=False), field_name=f"bot spec ({k})")
    except LintError as exc:
        raise BotSpecError(str(exc), line=1, path=resolved_path) from exc

    name = data.get("name")
    if not isinstance(name, str) or not BOT_NAME_RE.match(name):
        raise BotSpecError(
            "Field 'name' must match ^[a-z0-9][a-z0-9-]{0,63}$.",
            line=line_of("name"),
            path=resolved_path,
        )

    role = data.get("role")
    if not isinstance(role, str) or role not in VALID_ROLES:
        raise BotSpecError(
            f"Field 'role' must be one of {sorted(VALID_ROLES)}.",
            line=line_of("role"),
            path=resolved_path,
        )

    raw_department = data.get("department")
    explicit_department: str | None = None
    if raw_department is not None:
        if not isinstance(raw_department, str) or raw_department.strip().lower() not in VALID_DEPARTMENT_SET:
            raise BotSpecError(
                f"Field 'department' must be one of {list(VALID_DEPARTMENTS)}.",
                line=line_of("department"),
                path=resolved_path,
            )
        explicit_department = raw_department.strip().lower()
    department = explicit_department or infer_department(name, role)

    mode = data.get("mode")
    if not isinstance(mode, str) or mode not in VALID_MODES:
        raise BotSpecError(
            f"Field 'mode' must be one of {sorted(VALID_MODES)}.",
            line=line_of("mode"),
            path=resolved_path,
        )

    enabled = _require_bool(data.get("enabled", False), "enabled", line_of("enabled"), resolved_path)
    raw_version = data.get("version", "1.0.0")
    if isinstance(raw_version, (bool, list, dict)) or raw_version is None or not str(raw_version).strip():
        raise BotSpecError("Field 'version' must be a non-empty string or number.", line=line_of("version"), path=resolved_path)
    version = str(raw_version).strip()
    tier = data.get("model_tier", "tier_2_balanced")
    if not isinstance(tier, str) or tier not in VALID_TIERS:
        raise BotSpecError(
            f"Field 'model_tier' must be one of {sorted(VALID_TIERS)}.",
            line=line_of("model_tier"),
            path=resolved_path,
        )

    llm_backend = data.get("llm_backend", "local_http" if mode == "auto" else "ide")
    if not isinstance(llm_backend, str):
        raise BotSpecError("Field 'llm_backend' must be a string.", line=line_of("llm_backend"), path=resolved_path)
    llm_endpoint = data.get("llm_endpoint")
    if llm_endpoint is not None and not isinstance(llm_endpoint, str):
        raise BotSpecError("Field 'llm_endpoint' must be a string.", line=line_of("llm_endpoint"), path=resolved_path)

    goal = data.get("goal", "")
    if not isinstance(goal, str) or not goal.strip():
        raise BotSpecError("Field 'goal' must be a non-empty string.", line=line_of("goal"), path=resolved_path)

    validate_backend_config(
        llm_backend,
        mode,
        llm_endpoint=llm_endpoint,
        instructions=f"{goal}\n{body}",
        path=resolved_path,
        line=line_of("llm_endpoint", line_of("llm_backend")),
    )

    raw_thinking_effort = data.get("thinking_effort")
    thinking_effort: str | None = None
    if raw_thinking_effort is not None and not (
        isinstance(raw_thinking_effort, str) and not raw_thinking_effort.strip()
    ):
        thinking_effort = validate_thinking_effort(
            raw_thinking_effort,
            field_name="thinking_effort",
            line=line_of("thinking_effort"),
            path=resolved_path,
        )

    raw_ephemeral = data.get("ephemeral", False)
    if type(raw_ephemeral) is not bool:
        raise BotSpecError(
            "Field 'ephemeral' must be a boolean.",
            line=line_of("ephemeral"),
            path=resolved_path,
        )
    ephemeral = raw_ephemeral

    raw_sprint_id = data.get("ephemeral_sprint_id")
    ephemeral_sprint_id: str | None = None
    if raw_sprint_id is not None:
        if not isinstance(raw_sprint_id, str) or not raw_sprint_id.strip():
            raise BotSpecError(
                "Field 'ephemeral_sprint_id' must be a non-empty sprint ID string when provided.",
                line=line_of("ephemeral_sprint_id"),
                path=resolved_path,
            )
        cleaned_sid = raw_sprint_id.strip()
        if not SPRINT_ID_SPEC_RE.match(cleaned_sid):
            raise BotSpecError(
                "Field 'ephemeral_sprint_id' must match ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$.",
                line=line_of("ephemeral_sprint_id"),
                path=resolved_path,
            )
        ephemeral_sprint_id = cleaned_sid

    raw_skills = data.get("skills")
    if raw_skills is None:
        raw_skills = []
    if not isinstance(raw_skills, list):
        raise BotSpecError(
            "Field 'skills' must be a list of skill name strings.",
            line=line_of("skills"),
            path=resolved_path,
        )
    cleaned_skills: list[str] = []
    for s_idx, s_val in enumerate(raw_skills):
        s_line = line_of(f"skills[{s_idx}]", line_of("skills"))
        if not isinstance(s_val, str):
            raise BotSpecError("Field 'skills' entries must be strings.", line=s_line, path=resolved_path)
        clean_s = s_val.strip()
        if (
            not clean_s
            or ".." in clean_s
            or "/" in clean_s
            or "\\" in clean_s
            or not BOT_SKILL_NAME_RE.match(clean_s)
        ):
            raise BotSpecError(
                f"Field 'skills' entry '{clean_s}' must match ^[A-Za-z0-9][A-Za-z0-9._-]{{0,127}}$.",
                line=s_line,
                path=resolved_path,
            )
        if clean_s not in cleaned_skills:
            cleaned_skills.append(clean_s)
    if len(cleaned_skills) > MAX_SKILLS_PER_BOT:
        raise BotSpecError(
            f"Field 'skills' exceeds maximum of {MAX_SKILLS_PER_BOT} entries.",
            line=line_of("skills"),
            path=resolved_path,
        )
    skills_tuple = tuple(cleaned_skills)

    # Trigger config
    raw_trigger = data.get("trigger")
    if raw_trigger is None:
        raw_trigger = {}
    if not isinstance(raw_trigger, dict):
        raise BotSpecError("Field 'trigger' must be a mapping.", line=line_of("trigger"), path=resolved_path)
    t_type = raw_trigger.get("type", "manual")
    if not isinstance(t_type, str) or t_type not in VALID_TRIGGER_TYPES:
        raise BotSpecError(
            f"trigger.type must be one of {sorted(VALID_TRIGGER_TYPES)}.",
            line=line_of("trigger.type", line_of("trigger")),
            path=resolved_path,
        )
    cooldown = _require_int(
        raw_trigger.get("cooldown_seconds", 300),
        "trigger.cooldown_seconds",
        line_of("trigger.cooldown_seconds", line_of("trigger")),
        resolved_path,
    )
    if cooldown < 60:
        raise BotSpecError(
            f"trigger.cooldown_seconds must be >= 60 (got {cooldown}).",
            line=line_of("trigger.cooldown_seconds", line_of("trigger")),
            path=resolved_path,
        )
    raw_globs = raw_trigger.get("watch_globs")
    if raw_globs is None:
        raw_globs = []
    if not isinstance(raw_globs, list):
        raise BotSpecError(
            "trigger.watch_globs must be a list of non-empty glob strings.",
            line=line_of("trigger.watch_globs", line_of("trigger")),
            path=resolved_path,
        )
    cleaned_globs = [
        validate_watch_glob(
            g,
            line=line_of("trigger.watch_globs", line_of("trigger")),
            path=resolved_path,
        )
        for g in raw_globs
    ]
    if t_type == "event" and not cleaned_globs:
        raise BotSpecError(
            "trigger.watch_globs must be non-empty when trigger.type is 'event'.",
            line=line_of("trigger.watch_globs", line_of("trigger")),
            path=resolved_path,
        )
    cron_val = raw_trigger.get("cron")
    cleaned_cron: str | None = None
    if cron_val is not None:
        if not isinstance(cron_val, str) or not cron_val.strip():
            raise BotSpecError(
                "trigger.cron must be a non-empty string when specified.",
                line=line_of("trigger.cron", line_of("trigger")),
                path=resolved_path,
            )
        cleaned_cron = cron_val.strip()
        from better_call_bot.scheduler import validate_cron_expression

        try:
            validate_cron_expression(cleaned_cron)
        except ValueError as exc:
            raise BotSpecError(
                str(exc),
                line=line_of("trigger.cron", line_of("trigger")),
                path=resolved_path,
            ) from exc
    trigger_cfg = TriggerConfig(
        type=t_type,
        cron=cleaned_cron,
        watch_globs=tuple(cleaned_globs),
        cooldown_seconds=cooldown,
    )

    # Allowed tools
    raw_tools = data.get("allowed_tools")
    if not isinstance(raw_tools, list) or not raw_tools:
        raise BotSpecError(
            "Field 'allowed_tools' must be a non-empty list of allowed tool names.",
            line=line_of("allowed_tools"),
            path=resolved_path,
        )
    cleaned_tools: list[str] = []
    for idx, tool in enumerate(raw_tools):
        t_line = line_of(f"allowed_tools[{idx}]", line_of("allowed_tools"))
        if not isinstance(tool, str) or tool not in ALL_ALLOWED_TOOLS:
            raise BotSpecError(
                f"Disallowed or unknown tool '{tool}'. Permitted tools: {sorted(ALL_ALLOWED_TOOLS)}.",
                line=t_line,
                path=resolved_path,
            )
        if tool in WORKTREE_WRITE_TOOLS and mode == "semi":
            raise BotSpecError(
                f"Tool '{tool}' is forbidden in 'mode: semi' (read-only staging mode).",
                line=t_line,
                path=resolved_path,
            )
        if tool in WORKTREE_WRITE_TOOLS and role == "project_researcher":
            raise BotSpecError(
                f"Tool '{tool}' is forbidden for role 'project_researcher' (strict read-only tree).",
                line=t_line,
                path=resolved_path,
            )
        if tool in WORKTREE_WRITE_TOOLS and explicit_department in ("research", "audit"):
            raise BotSpecError(
                f"Tool '{tool}' is forbidden in department '{explicit_department}' (read-only department).",
                line=t_line,
                path=resolved_path,
            )
        cleaned_tools.append(tool)

    # Legacy auto-mode code-editing bots (e.g. security-hunter without explicit department) belong to build department.
    if explicit_department is None and "write_worktree_file" in cleaned_tools and department in ("research", "audit"):
        department = "build"

    raw_forbidden_paths = data.get("forbidden_paths")
    if raw_forbidden_paths is None:
        raw_forbidden_paths = []
    if not isinstance(raw_forbidden_paths, list) or not all(isinstance(p, str) and p.strip() for p in raw_forbidden_paths):
        raise BotSpecError(
            "Field 'forbidden_paths' must be a list of non-empty path/glob strings.",
            line=line_of("forbidden_paths"),
            path=resolved_path,
        )

    # Gate thresholds
    raw_gates = data.get("gate_thresholds")
    if raw_gates is None:
        raw_gates = {}
    if not isinstance(raw_gates, dict):
        raise BotSpecError("Field 'gate_thresholds' must be a mapping.", line=line_of("gate_thresholds"), path=resolved_path)
    min_score = _require_number(
        raw_gates.get("min_oracle_score", 0.75),
        "gate_thresholds.min_oracle_score",
        line_of("gate_thresholds.min_oracle_score", line_of("gate_thresholds")),
        resolved_path,
    )
    if not (0.0 <= min_score <= 1.0):
        raise BotSpecError(
            f"gate_thresholds.min_oracle_score must be in 0.0..1.0 (got {min_score}).",
            line=line_of("gate_thresholds.min_oracle_score", line_of("gate_thresholds")),
            path=resolved_path,
        )
    max_blast = _require_number(
        raw_gates.get("max_blast_radius", 0.20),
        "gate_thresholds.max_blast_radius",
        line_of("gate_thresholds.max_blast_radius", line_of("gate_thresholds")),
        resolved_path,
    )
    if not (0.0 <= max_blast <= 1.0):
        raise BotSpecError(
            f"gate_thresholds.max_blast_radius must be in 0.0..1.0 (got {max_blast}).",
            line=line_of("gate_thresholds.max_blast_radius", line_of("gate_thresholds")),
            path=resolved_path,
        )
    delivery = raw_gates.get("delivery", "local_bundle")
    if not isinstance(delivery, str) or delivery not in VALID_DELIVERIES:
        raise BotSpecError(
            f"gate_thresholds.delivery must be one of {sorted(VALID_DELIVERIES)}.",
            line=line_of("gate_thresholds.delivery", line_of("gate_thresholds")),
            path=resolved_path,
        )
    gate_cfg = GateThresholds(
        min_oracle_score=min_score,
        max_blast_radius=max_blast,
        delivery=delivery,
    )

    # Resource limits
    raw_limits = data.get("resource_limits")
    if raw_limits is None:
        raw_limits = {}
    if not isinstance(raw_limits, dict):
        raise BotSpecError("Field 'resource_limits' must be a mapping.", line=line_of("resource_limits"), path=resolved_path)

    max_retries = _require_int(
        raw_limits.get("max_retries", 2),
        "resource_limits.max_retries",
        line_of("resource_limits.max_retries", line_of("resource_limits")),
        resolved_path,
    )
    if not (0 <= max_retries <= 2):
        raise BotSpecError(
            f"resource_limits.max_retries must be in 0..2 (got {max_retries}).",
            line=line_of("resource_limits.max_retries", line_of("resource_limits")),
            path=resolved_path,
        )

    max_turns = _require_int(
        raw_limits.get("max_turns", 12),
        "resource_limits.max_turns",
        line_of("resource_limits.max_turns", line_of("resource_limits")),
        resolved_path,
    )
    if not (1 <= max_turns <= 15):
        raise BotSpecError(
            f"resource_limits.max_turns must be in 1..15 (got {max_turns}).",
            line=line_of("resource_limits.max_turns", line_of("resource_limits")),
            path=resolved_path,
        )

    max_runs_per_day = _require_int(
        raw_limits.get("max_runs_per_day", 6),
        "resource_limits.max_runs_per_day",
        line_of("resource_limits.max_runs_per_day", line_of("resource_limits")),
        resolved_path,
    )
    if max_runs_per_day < 1:
        raise BotSpecError(
            f"resource_limits.max_runs_per_day must be >= 1 (got {max_runs_per_day}).",
            line=line_of("resource_limits.max_runs_per_day", line_of("resource_limits")),
            path=resolved_path,
        )

    max_tokens_per_execution = _require_int(
        raw_limits.get("max_tokens_per_execution", 16384),
        "resource_limits.max_tokens_per_execution",
        line_of("resource_limits.max_tokens_per_execution", line_of("resource_limits")),
        resolved_path,
    )
    if max_tokens_per_execution < 256:
        raise BotSpecError(
            f"resource_limits.max_tokens_per_execution must be >= 256 (got {max_tokens_per_execution}).",
            line=line_of("resource_limits.max_tokens_per_execution", line_of("resource_limits")),
            path=resolved_path,
        )

    hourly_token_cap = _require_int(
        raw_limits.get("hourly_token_cap", 65536),
        "resource_limits.hourly_token_cap",
        line_of("resource_limits.hourly_token_cap", line_of("resource_limits")),
        resolved_path,
    )
    if hourly_token_cap < max_tokens_per_execution:
        raise BotSpecError(
            "resource_limits.hourly_token_cap must be >= resource_limits.max_tokens_per_execution.",
            line=line_of("resource_limits.hourly_token_cap", line_of("resource_limits")),
            path=resolved_path,
        )

    max_daily_proposals = _require_int(
        raw_limits.get("max_daily_proposals", 10),
        "resource_limits.max_daily_proposals",
        line_of("resource_limits.max_daily_proposals", line_of("resource_limits")),
        resolved_path,
    )
    if max_daily_proposals < 1:
        raise BotSpecError(
            f"resource_limits.max_daily_proposals must be >= 1 (got {max_daily_proposals}).",
            line=line_of("resource_limits.max_daily_proposals", line_of("resource_limits")),
            path=resolved_path,
        )

    cost_cap_usd = _require_number(
        raw_limits.get("cost_cap_usd", 2.00),
        "resource_limits.cost_cap_usd",
        line_of("resource_limits.cost_cap_usd", line_of("resource_limits")),
        resolved_path,
    )
    if not (0.0 <= cost_cap_usd <= 2.00):
        raise BotSpecError(
            f"resource_limits.cost_cap_usd must be in 0.0..2.00 (got {cost_cap_usd}).",
            line=line_of("resource_limits.cost_cap_usd", line_of("resource_limits")),
            path=resolved_path,
        )

    watchdog = _require_int(
        raw_limits.get("watchdog_timeout_seconds", 1800),
        "resource_limits.watchdog_timeout_seconds",
        line_of("resource_limits.watchdog_timeout_seconds", line_of("resource_limits")),
        resolved_path,
    )
    if not (60 <= watchdog <= 1800):
        raise BotSpecError(
            f"resource_limits.watchdog_timeout_seconds must be in 60..1800 (got {watchdog}).",
            line=line_of("resource_limits.watchdog_timeout_seconds", line_of("resource_limits")),
            path=resolved_path,
        )

    limits_cfg = ResourceLimits(
        max_retries=max_retries,
        max_turns=max_turns,
        max_runs_per_day=max_runs_per_day,
        max_tokens_per_execution=max_tokens_per_execution,
        hourly_token_cap=hourly_token_cap,
        max_daily_proposals=max_daily_proposals,
        cost_cap_usd=cost_cap_usd,
        watchdog_timeout_seconds=watchdog,
    )

    return BotSpec(
        name=name,
        role=role,
        mode=mode,
        enabled=enabled,
        version=version,
        model_tier=tier,
        llm_backend=llm_backend,
        llm_endpoint=llm_endpoint.strip() if isinstance(llm_endpoint, str) else None,
        goal=goal.strip(),
        trigger=trigger_cfg,
        allowed_tools=tuple(cleaned_tools),
        forbidden_paths=tuple(raw_forbidden_paths),
        gate_thresholds=gate_cfg,
        resource_limits=limits_cfg,
        instructions=body,
        manifest_sha256=manifest_sha256,
        source_path=resolved_path,
        model_name=model_name,
        thinking_effort=thinking_effort,
        department=department,
        department_explicit=explicit_department is not None,
        ephemeral=ephemeral,
        ephemeral_sprint_id=ephemeral_sprint_id,
        skills=skills_tuple,
    )


def detect_default_test_command(repo_root: str | Path) -> list[str]:
    """Detect the default shell-free oracle test command (`pytest` vs `node --test`) for a repo."""
    root = Path(repo_root)
    if not root.is_dir() or root.is_symlink():
        return ["pytest", "-q"]

    python_markers = ("pyproject.toml", "pytest.ini", ".pytest.ini", "setup.cfg", "setup.py")
    if any((root / name).exists() and not (root / name).is_symlink() for name in python_markers):
        return ["pytest", "-q"]

    for test_dir_name in ("tests", "test"):
        test_dir = root / test_dir_name
        if test_dir.is_dir() and not test_dir.is_symlink():
            if any(p.is_file() and not p.is_symlink() for p in test_dir.glob("*.py")):
                return ["pytest", "-q"]

    pkg_path = root / "package.json"
    if pkg_path.is_file() and not pkg_path.is_symlink():
        return ["node", "--test"]

    for test_dir_name in ("tests", "test", "__tests__"):
        test_dir = root / test_dir_name
        if test_dir.is_dir() and not test_dir.is_symlink():
            for ext in ("*.mjs", "*.js", "*.cjs"):
                if any(p.is_file() and not p.is_symlink() for p in test_dir.glob(ext)):
                    return ["node", "--test"]

    return ["pytest", "-q"]
