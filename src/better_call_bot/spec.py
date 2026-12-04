"""Declarative `.bots/<name>.md` & `.bcb/config.yaml` parser, 4-tier mode resolver, and ToS validator."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import hashlib
import ipaddress
import os
from pathlib import Path
import re
from typing import Any
from urllib.parse import unquote, urlparse
import yaml

from better_call_bot.linter import LintError, normalize_line_breaks, validate_markdown_note

BOT_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")

VALID_ROLES = frozenset(
    {
        "bug_hunter",
        "security_hunter",
        "project_researcher",
        "recursive_improver",
        "custom",
    }
)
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
    re.compile(r"(?:^|[^a-z0-9-])(?:[a-z0-9-]+\.)*ngrok(?:-free)?\.(?:io|app|dev|pro)\b", re.I),
    re.compile(r"(?:^|[^a-z0-9-])(?:[a-z0-9-]+\.)*trycloudflare\.com\b", re.I),
    re.compile(r"(?:^|[^a-z0-9-])(?:[a-z0-9-]+\.)*cfargotunnel\.com\b", re.I),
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
class RepoConfig:
    version: int = 1
    default_mode: str | None = None
    worker_overrides: dict[str, str] = field(default_factory=dict)
    test_command: tuple[str, ...] = ("pytest", "-q")
    lint_command: tuple[str, ...] = ()
    min_oracle_score: float = 0.75
    borderline_critique_enabled: bool = False
    github_allow_member: bool = False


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


def _is_non_public_ip_literal(hostname: str) -> bool:
    host = hostname.strip().lower().strip("[]").rstrip(".")
    if not host:
        return True
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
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
    for variant in _decode_variants(text):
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
            norm_path = re.sub(r"/+", "/", unquote(parsed.path or ""))
            _check_tos_and_oauth(f"{unquote(parsed.hostname)}{norm_path}", line=line, path=path)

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


def load_repo_config(config_path: str | Path, *, repo_root: str | Path | None = None) -> RepoConfig:
    """Load optional `.bcb/config.yaml` repository configuration."""
    p = Path(config_path)
    if repo_root is not None:
        root_real = Path(os.path.realpath(repo_root))
        p_real = Path(os.path.realpath(p))
        try:
            p_real.relative_to(root_real)
        except ValueError as exc:
            raise BotSpecError(f"Repo config path '{p}' escapes '{root_real}'.", line=1, path=p) from exc
    if not p.exists():
        return RepoConfig()
    raw = normalize_line_breaks(p.read_text(encoding="utf-8"))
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
    test_cmd = oracle_cfg.get("test_command", ["pytest", "-q"])
    lint_cmd = oracle_cfg.get("lint_command", [])
    if not isinstance(test_cmd, list) or not test_cmd or not all(isinstance(x, str) and x for x in test_cmd):
        raise BotSpecError("config.oracle.test_command must be a non-empty list of strings.", line=1, path=p)
    if not isinstance(lint_cmd, list) or not all(isinstance(x, str) and x for x in lint_cmd):
        raise BotSpecError("config.oracle.lint_command must be a list of strings.", line=1, path=p)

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

    return RepoConfig(
        version=version,
        default_mode=default_mode,
        worker_overrides=overrides,
        test_command=tuple(test_cmd),
        lint_command=tuple(lint_cmd),
        min_oracle_score=float(min_score),
        borderline_critique_enabled=critique,
        github_allow_member=raw_allow_member,
    )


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
    """Load and validate `<bots_dir>/<name>.md` with `realpath` containment and ToS checks."""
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
    if not rel.parts or rel.name == "":
        raise BotSpecError("Bot spec path cannot be the bots directory itself.", line=1, path=raw_path)
    if not resolved_path.is_file():
        raise BotSpecError(f"Bot spec file not found: {resolved_path}", line=1, path=raw_path)

    raw_text = resolved_path.read_text(encoding="utf-8")
    normalized = normalize_line_breaks(raw_text)
    manifest_sha256 = hashlib.sha256(normalized.encode("utf-8")).hexdigest()

    _check_tos_and_oauth(normalized, line=1, path=resolved_path)
    try:
        validate_markdown_note(normalized, check_banned_prose=True, field_name="bot spec")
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
    if not isinstance(raw_globs, list) or not all(isinstance(g, str) and g.strip() for g in raw_globs):
        raise BotSpecError(
            "trigger.watch_globs must be a list of non-empty glob strings.",
            line=line_of("trigger.watch_globs", line_of("trigger")),
            path=resolved_path,
        )
    cron_val = raw_trigger.get("cron")
    if cron_val is not None and not isinstance(cron_val, str):
        raise BotSpecError(
            "trigger.cron must be a string when specified.",
            line=line_of("trigger.cron", line_of("trigger")),
            path=resolved_path,
        )
    trigger_cfg = TriggerConfig(
        type=t_type,
        cron=cron_val,
        watch_globs=tuple(raw_globs),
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
        cleaned_tools.append(tool)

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
    )
