"""Phase 3 backend actions: Morning Review state, 2-step approval tokens, and audit log."""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping, Sequence, Set as AbstractSet
from datetime import datetime, timedelta, timezone
import difflib
import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
from typing import Any, Literal
import yaml

from better_call_bot import dispatcher, scheduler, sprint
from better_call_bot.action_gate import (
    ActionVerdict,
    ActionVerdictError,
    _compute_verdict_hmac,
    compute_verdict_sha256,
    evaluate_action_verdict,
)
from better_call_bot.adapters import resolve_adapter
from better_call_bot.gates import stop_policy, watchdog
from better_call_bot.gates.judge import ROLE_CRITICALITY
from better_call_bot.linter import (
    LintError,
    archive_to_old,
    check_no_banned_prose,
    check_no_secrets,
    normalize_line_breaks,
    redact_and_clip,
    redact_secrets,
    validate_markdown_note,
)
from better_call_bot.spec import (
    BOT_NAME_RE,
    BOT_SKILL_NAME_RE,
    WATCHDOG_MAX_CHANGED_FILES,
    WATCHDOG_MAX_DIFF_LOC,
    WATCHDOG_MIN_CHANGED_FILES,
    WATCHDOG_MIN_DIFF_LOC,
    MAX_SKILLS_PER_BOT,
    SPRINT_ID_SPEC_RE,
    VALID_BACKENDS,
    VALID_DEPARTMENTS,
    VALID_DEPARTMENT_SET,
    VALID_MODES,
    VALID_ROLES,
    VALID_TIERS,
    VALID_TRIGGER_TYPES,
    BotSpec,
    BotSpecError,
    GateThresholds,
    RepoConfig,
    ResourceLimits,
    default_model_for_bot,
    default_thinking_effort_for_bot,
    detect_default_test_command,
    infer_department,
    load_bot_spec,
    load_repo_config,
    resolve_effective_bot_config,
    validate_backend_config,
    validate_model_id,
    validate_thinking_effort,
    validate_watch_glob,
)
from better_call_bot.storage import bundler, locking, worktree

APPROVAL_TTL_SECONDS = 300
MAX_NOTE_BYTES = 8192
VALID_ACTIONS = frozenset(
    {
        "apply",
        "draft_pr",
        "revise",
        "dismiss",
        "upsert_bot",
        "update_repo_config",
        "queue_task",
        "clear_stuck",
        "init_repo",
        "test_intelligence",
        "index_memory",
        "clean_orphans",
    }
)
VALID_TABS = frozenset({"morning_review", "fleet", "workshop", "history"})
DEFAULT_ACTIVE_TAB = "workshop"
VALID_WORKSHOP_THEMES = frozenset({"studio", "skyship", "island", "cyber"})
ALLOWED_UPSERT_BOT_KEYS = frozenset(
    {
        "name",
        "role",
        "department",
        "mode",
        "llm_backend",
        "llm_endpoint",
        "model_tier",
        "model_name",
        "thinking_effort",
        "ephemeral",
        "ephemeral_sprint_id",
        "skills",
        "goal",
        "instructions",
        "trigger_type",
        "cron",
        "watch_globs",
        "cooldown_seconds",
        "enabled",
        "create_only",
    }
)
ALLOWED_REPO_CONFIG_KEYS = frozenset(
    {
        "default_mode",
        "default_model",
        "default_thinking_effort",
        "min_oracle_score",
        "test_command",
        "lint_command",
        "model_tier_map",
        "intelligence",
        "handoff",
        "watchdog",
    }
)
ALLOWED_TEST_INTELLIGENCE_KEYS = frozenset()
ALLOWED_INDEX_MEMORY_KEYS = frozenset({"all_repos"})
ALLOWED_CLEAN_ORPHANS_KEYS = frozenset()
ALLOWED_REPO_HANDOFF_KEYS = frozenset({"mode"})
ALLOWED_REPO_WATCHDOG_KEYS = frozenset({"max_diff_loc_per_submit", "max_changed_files_per_submit"})
ALLOWED_REPO_INTELLIGENCE_KEYS = frozenset(
    {"decision_enabled", "visual_qa_enabled", "memory_enabled"}
)
ALLOWED_QUEUE_TASK_KEYS = frozenset({"bot_name", "goal", "body", "target_files", "run_now"})
ALLOWED_CLEAR_STUCK_KEYS = frozenset({"bot_key"})
ALLOWED_INIT_REPO_KEYS = frozenset({"include_starter_bots", "test_command"})
MAX_RECENT_REPOS = 20
_STAGE_FRESHNESS_SECONDS = 300.0
_READONLY_READY_TTL_SECONDS = 60.0
_STARTER_BOT_DEFS: tuple[dict[str, str], ...] = (
    {
        "name": "bug-hunter",
        "role": "bug_hunter",
        "department": "build",
        "model_tier": "tier_2_balanced",
        "goal": "Investigate failing tests or reproducible crashes and stage minimal verified fix proposals without altering tests.",
        "instructions": "Work only inside an isolated BCB worktree, never modify existing test files or main directly, and prove fixes with the Gate 2A oracle.",
    },
    {
        "name": "security-hunter",
        "role": "security_hunter",
        "department": "audit",
        "model_tier": "tier_3_deep",
        "goal": "Audit code paths and dependency manifests for security vulnerabilities, XSS, secret exposure, or unsafe deserialization.",
        "instructions": "Operate read-only in semi mode: inspect input/output boundaries carefully and stage verified security findings for For Review.",
    },
    {
        "name": "improver",
        "role": "recursive_improver",
        "department": "build",
        "model_tier": "tier_1_local",
        "goal": "Identify measurable performance or code-quality improvements while skipping cosmetic-only diffs.",
        "instructions": "Target real algorithmic, allocation, or maintainability bottlenecks and stage verified minimal worktree patches.",
    },
    {
        "name": "researcher",
        "role": "project_researcher",
        "department": "research",
        "model_tier": "tier_2_balanced",
        "goal": "Synthesize read-only technical digests and architecture notes for For Review without modifying repository files.",
        "instructions": "Operate strictly read-only. Never mutate repository files; publish concise verified digests for For Review.",
    },
)
_CMD_SHELL_META_RE = re.compile(r"[;|&$`<>()!\n\r\t\x00\u0085\u2028\u2029]")
_DEFAULT_READONLY_TOOLS = (
    "read_file",
    "search_ast",
    "git_diff_readonly",
    "run_oracle_suite",
)
_DEFAULT_FORBIDDEN_PATHS = (".git/", ".bcb/", ".env*", "secrets/")

_SAFE_BOT_KEY_RE = re.compile(r"^[A-Za-z0-9._:-]{1,160}$")
_SAFE_BOT_BRANCH_RE = re.compile(r"^bot/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_IGNORED_PROPOSAL_DIRS = bundler.RESERVED_PROPOSAL_DIRS


class ActionError(ValueError):
    """Raised when a Morning Review backend action receives invalid or unsafe inputs."""


def _utc_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _iso_utc(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _find_enclosing_repo_root(resolved: Path, allowed_real: Path | None = None) -> Path:
    """Walk upward from `resolved` to the nearest Git/BCB workspace root, staying within `allowed_real`."""
    for candidate in (resolved, *resolved.parents):
        if allowed_real is not None:
            try:
                candidate.relative_to(allowed_real)
            except ValueError:
                break
        if (
            (candidate / ".git").exists()
            or (candidate / ".bots").is_dir()
            or (candidate / ".bcb").is_dir()
            or (candidate / ".bot-proposals").is_dir()
        ):
            return candidate
    return resolved


def resolve_safe_repo_path(repo_path: str | Path | None = None) -> Path:
    """Resolve `repo_path` safely, rejecting `..` traversal, null bytes, and root escapes."""
    default_lookup = repo_path is None or (isinstance(repo_path, str) and not repo_path.strip())
    if default_lookup:
        raw_path = Path.cwd()
    else:
        raw_str = str(repo_path)
        if "\x00" in raw_str:
            raise ActionError("Invalid repo_path: null byte is forbidden.")
        parts = raw_str.replace("\\", "/").split("/")
        if ".." in parts:
            raise ActionError(f"Invalid repo_path '{repo_path}': '..' traversal is forbidden.")
        raw_path = Path(raw_str)

    resolved = Path(os.path.realpath(raw_path))
    allowed_root = os.environ.get("BCB_ALLOWED_ROOT", "").strip()
    allowed_real: Path | None = Path(os.path.realpath(allowed_root)) if allowed_root else None
    if allowed_real is not None:
        try:
            resolved.relative_to(allowed_real)
        except ValueError as exc:
            raise ActionError(
                f"repo_path '{repo_path}' escapes allowed root '{allowed_real}'."
            ) from exc
    if default_lookup:
        return _find_enclosing_repo_root(resolved, allowed_real)
    return resolved


def _assert_inside_dir(target: Path, parent: Path, *, label: str = "path") -> Path:
    parent_real = Path(os.path.realpath(parent))
    if target.is_symlink():
        raise ActionError(f"Invalid {label}: symlink '{target}' is forbidden.")
    resolved = Path(os.path.realpath(target))
    try:
        resolved.relative_to(parent_real)
    except ValueError as exc:
        raise ActionError(f"{label} '{target}' escapes '{parent_real}'.") from exc
    return resolved


def _bcb_dir(repo_root: Path) -> Path:
    bcb = repo_root / ".bcb"
    if bcb.exists() or bcb.is_symlink():
        _assert_inside_dir(bcb, repo_root, label=".bcb")
    return bcb


def _proposals_dir(repo_root: Path) -> Path:
    p_dir = repo_root / ".bot-proposals"
    if p_dir.exists() or p_dir.is_symlink():
        _assert_inside_dir(p_dir, repo_root, label=".bot-proposals")
    return p_dir


def _get_ui_state_path(ui_state_path: str | Path | None = None) -> Path:
    if ui_state_path is not None:
        raw_str = str(ui_state_path)
    elif os.environ.get("BCB_UI_STATE_PATH", "").strip():
        raw_str = os.environ["BCB_UI_STATE_PATH"].strip()
    elif os.environ.get("BCB_DATA_DIR", "").strip():
        data_dir_str = os.environ["BCB_DATA_DIR"].strip()
        if "\x00" in data_dir_str or ".." in data_dir_str.replace("\\", "/").split("/"):
            raise ActionError(f"Invalid BCB_DATA_DIR '{data_dir_str}'.")
        return Path(data_dir_str) / "ui_state.json"
    else:
        return Path.home() / ".config" / "better-call-bot" / "ui_state.json"

    if "\x00" in raw_str or ".." in raw_str.replace("\\", "/").split("/"):
        raise ActionError(f"Invalid ui_state_path '{raw_str}'.")
    return Path(raw_str)


def _validate_note(note: str) -> str:
    if not isinstance(note, str):
        raise ActionError("Invalid note: expected string.")
    if "\x00" in note:
        raise ActionError("Invalid note: null byte is forbidden.")
    if len(note.encode("utf-8")) > MAX_NOTE_BYTES:
        raise ActionError(f"Invalid note: exceeds {MAX_NOTE_BYTES} bytes.")
    if note.strip():
        check_no_secrets(note, field_name="note")
        check_no_banned_prose(note, field_name="note")
    return note


def _safe_float(value: Any, *, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"Field '{field_name}' must be numeric.")
    num = float(value)
    if not math.isfinite(num):
        raise ValueError(f"Field '{field_name}' must be a finite number.")
    return num


def _safe_int(value: Any, *, field_name: str) -> int:
    if type(value) is not int:
        raise ValueError(f"Field '{field_name}' must be an integer.")
    return value


def _validate_bot_key(bot_key: str) -> str:
    if not isinstance(bot_key, str):
        raise ActionError("Invalid bot_key: expected string.")
    cleaned = bot_key.strip()
    if (
        not cleaned
        or "/" in cleaned
        or "\\" in cleaned
        or ".." in cleaned
        or "\x00" in cleaned
        or not _SAFE_BOT_KEY_RE.match(cleaned)
    ):
        raise ActionError(f"Invalid bot_key '{bot_key}'.")
    return cleaned


def _validate_draft_pr_branch(branch: str) -> str:
    cleaned = branch.strip()
    if (
        not _SAFE_BOT_BRANCH_RE.match(cleaned)
        or ".." in cleaned
        or "@{" in cleaned
        or ":" in cleaned
        or cleaned.startswith("-")
    ):
        raise bundler.BundleError(f"Invalid branch_name '{branch}' in state-packet.v1.json.")
    return cleaned


def _is_git_repo(repo_root: Path) -> bool:
    if not repo_root.is_dir():
        return False
    proc = locking.run_noninteractive_subprocess(
        ["git", "rev-parse", "--is-inside-work-tree"],
        cwd=repo_root,
        timeout=15.0,
    )
    return proc.returncode == 0 and proc.stdout.strip().lower() == "true"


def _has_git_head(repo_root: Path) -> bool:
    proc = locking.run_noninteractive_subprocess(
        ["git", "rev-parse", "--verify", "--end-of-options", "HEAD^{commit}"],
        cwd=repo_root,
        timeout=15.0,
    )
    return proc.returncode == 0


def _verify_proposal_for_ui(bundle_dir: Path) -> dict[str, Any]:
    """Verify bundle integrity (including read-only research digests) and ActionVerdict SHA."""
    packet_path = bundle_dir / "state-packet.v1.json"
    patch_path = bundle_dir / "patch.diff"
    if packet_path.is_file() and not packet_path.is_symlink() and not patch_path.exists() and not patch_path.is_symlink():
        try:
            packet_raw = json.loads(packet_path.read_bytes().decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise bundler.BundleIntegrityError(f"Malformed state-packet.v1.json in '{bundle_dir.name}': {exc}") from exc
        if isinstance(packet_raw, Mapping) and packet_raw.get("claim_boundary") == "read_only_research_digest":
            if packet_raw.get("role") != "project_researcher":
                raise bundler.BundleIntegrityError(
                    f"Bundle '{bundle_dir.name}' read_only_research_digest is restricted to role project_researcher."
                )
            if packet_raw.get("proposal_id") != bundle_dir.name:
                raise bundler.BundleIntegrityError(
                    f"Bundle '{bundle_dir.name}' state-packet proposal_id '{packet_raw.get('proposal_id')}' does not match directory name."
                )
            verdict_sha = str(packet_raw.get("verdict_sha256") or "")
            if not _SHA256_HEX_RE.match(verdict_sha):
                raise bundler.BundleIntegrityError(
                    f"Bundle '{bundle_dir.name}' has missing or malformed ActionVerdict verdict_sha256."
                )
            summary_path = bundle_dir / "summary.md"
            if not summary_path.is_file() or summary_path.is_symlink():
                raise bundler.BundleIntegrityError(
                    f"Research digest '{bundle_dir.name}' is missing summary.md."
                )
            summary_text = _read_contained_text(bundle_dir, "summary.md")
            if not summary_text.strip():
                raise bundler.BundleIntegrityError(f"Research digest '{bundle_dir.name}' has empty summary.md.")
            try:
                check_no_secrets(summary_text, field_name="research digest summary.md")
            except LintError as exc:
                raise bundler.BundleIntegrityError(
                    f"Research digest '{bundle_dir.name}' summary.md failed security check: {exc}"
                ) from exc
            return {
                "state_packet": dict(packet_raw),
                "oracle": {},
                "judge": {},
                "summary": summary_text,
                "is_digest": True,
            }

    verified = bundler.verify_bundle_integrity(bundle_dir)
    packet = verified["state_packet"]
    oracle_data = verified["oracle"]

    if packet.get("proposal_id") != bundle_dir.name:
        raise bundler.BundleIntegrityError(
            f"Bundle '{bundle_dir.name}' state-packet proposal_id '{packet.get('proposal_id')}' "
            "does not match directory name."
        )

    raw_s_test = oracle_data.get("s_test")
    if type(raw_s_test) is not int or raw_s_test != 1:
        raise bundler.BundleIntegrityError(
            f"Bundle '{bundle_dir.name}' oracle s_test must be integer 1."
        )

    verdict_sha = str(packet.get("verdict_sha256") or "")
    if not _SHA256_HEX_RE.match(verdict_sha):
        raise bundler.BundleIntegrityError(
            f"Bundle '{bundle_dir.name}' has missing or malformed ActionVerdict verdict_sha256."
        )
    if "verdict_sha256" in oracle_data and oracle_data.get("verdict_sha256") != verdict_sha:
        raise bundler.BundleIntegrityError(
            f"Bundle '{bundle_dir.name}' oracle verdict_sha256 disagrees with state-packet."
        )
    claim_boundary = packet.get("claim_boundary")
    if claim_boundary is not None and claim_boundary != "observed_local_oracle":
        raise bundler.BundleIntegrityError(
            f"Bundle '{bundle_dir.name}' has invalid claim_boundary '{claim_boundary}'."
        )
    return verified


def _default_ui_state() -> dict[str, Any]:
    return {
        "selected_repo": None,
        "active_tab": DEFAULT_ACTIVE_TAB,
        "expanded_id": None,
        "filter_role": "all",
        "workshop_theme": "studio",
    }


def load_ui_state(*, ui_state_path: str | Path | None = None) -> dict[str, Any]:
    """Load persisted UI preferences safely, returning defaults when absent, symlinked, or malformed."""
    default = _default_ui_state()
    try:
        path = _get_ui_state_path(ui_state_path)
    except ActionError:
        return default
    if path.is_symlink() or not path.exists():
        return default
    try:
        raw = locking.read_json_locked(path, default=_default_ui_state)
    except (OSError, json.JSONDecodeError, locking.LockError):
        return default
    if not isinstance(raw, dict):
        return default
    active_tab = raw.get("active_tab")
    if not isinstance(active_tab, str) or active_tab not in VALID_TABS:
        active_tab = DEFAULT_ACTIVE_TAB
    selected_repo = raw.get("selected_repo")
    if selected_repo is not None:
        if not isinstance(selected_repo, str) or not selected_repo.strip():
            selected_repo = None
        else:
            try:
                selected_repo = str(resolve_safe_repo_path(selected_repo))
            except ActionError:
                selected_repo = None
    expanded_id = raw.get("expanded_id")
    if expanded_id is not None and (not isinstance(expanded_id, str) or not expanded_id.strip()):
        expanded_id = None
    filter_role = raw.get("filter_role")
    if not isinstance(filter_role, str) or not filter_role.strip():
        filter_role = "all"
    workshop_theme = raw.get("workshop_theme")
    if not isinstance(workshop_theme, str) or workshop_theme not in VALID_WORKSHOP_THEMES:
        workshop_theme = "studio"
    return {
        "selected_repo": selected_repo,
        "active_tab": active_tab,
        "expanded_id": expanded_id,
        "filter_role": filter_role,
        "workshop_theme": workshop_theme,
    }


def save_ui_state(
    active_tab: str,
    selected_repo: str | None = None,
    expanded_id: str | None = None,
    filter_role: str = "all",
    workshop_theme: str = "studio",
    *,
    ui_state_path: str | Path | None = None,
) -> dict[str, Any]:
    """Atomically persist UI preferences to `~/.config/better-call-bot/ui_state.json` (or override)."""
    if not isinstance(active_tab, str) or active_tab not in VALID_TABS:
        raise ActionError(f"Invalid active_tab '{active_tab}'; expected one of {sorted(VALID_TABS)}.")
    if not isinstance(workshop_theme, str) or workshop_theme not in VALID_WORKSHOP_THEMES:
        raise ActionError(
            f"Invalid workshop_theme '{workshop_theme}'; expected one of {sorted(VALID_WORKSHOP_THEMES)}."
        )
    selected_repo_real: str | None = None
    if selected_repo is not None:
        if not isinstance(selected_repo, str) or not selected_repo.strip():
            raise ActionError("Invalid selected_repo: must be a non-empty path or None.")
        selected_repo_real = str(resolve_safe_repo_path(selected_repo))
    if expanded_id is not None:
        if not isinstance(expanded_id, str) or not expanded_id.strip():
            raise ActionError("Invalid expanded_id: must be a non-empty proposal_id or None.")
        expanded_id = bundler._validate_bundle_id(expanded_id, label="expanded_id")

    cleaned_role = (filter_role or "all").strip() or "all"
    path = _get_ui_state_path(ui_state_path)
    if path.is_symlink():
        raise ActionError(f"Invalid ui_state_path '{path}': symlink is forbidden.")
    payload = {
        "selected_repo": selected_repo_real if selected_repo_real is not None else selected_repo,
        "active_tab": active_tab,
        "expanded_id": expanded_id,
        "filter_role": cleaned_role,
        "workshop_theme": workshop_theme,
    }
    with locking.AtomicFileLock(path):
        locking.atomic_write_json(path, payload)
    if selected_repo_real is not None and _is_git_repo(Path(selected_repo_real)):
        try:
            record_recent_repo(selected_repo_real, ui_state_path=ui_state_path)
        except (ActionError, OSError, locking.LockError):
            pass
    return {"saved": True}


def _get_recent_repos_path(ui_state_path: str | Path | None = None) -> Path:
    return _get_ui_state_path(ui_state_path).parent / "recent_repos.json"


def load_recent_repos(*, ui_state_path: str | Path | None = None) -> list[str]:
    """Load validated local repository paths from sibling `recent_repos.json` safely."""
    try:
        path = _get_recent_repos_path(ui_state_path)
    except ActionError:
        return []
    if path.is_symlink() or not path.exists():
        return []
    try:
        raw = locking.read_json_locked(path, default=lambda: {"version": 1, "repos": []})
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, locking.LockError):
        return []
    if not isinstance(raw, dict) or not isinstance(raw.get("repos"), list):
        return []
    seen: set[str] = set()
    cleaned: list[str] = []
    for item in raw["repos"]:
        if not isinstance(item, str) or not item.strip():
            continue
        try:
            resolved = resolve_safe_repo_path(item)
        except ActionError:
            continue
        real_str = str(resolved)
        if real_str in seen or not (resolved.is_dir() and (resolved / ".git").exists()):
            continue
        seen.add(real_str)
        cleaned.append(real_str)
        if len(cleaned) >= MAX_RECENT_REPOS:
            break
    return cleaned


def record_recent_repo(repo_path: str | Path, *, ui_state_path: str | Path | None = None) -> None:
    """Atomically prepend `repo_path` into `recent_repos.json`, capped at `MAX_RECENT_REPOS`."""
    resolved = resolve_safe_repo_path(repo_path)
    if not _is_git_repo(resolved):
        return
    real_str = str(resolved)
    path = _get_recent_repos_path(ui_state_path)
    if path.is_symlink():
        raise ActionError(f"Invalid recent_repos path '{path}': symlink is forbidden.")

    def _updater(state: Any) -> dict[str, Any]:
        existing = state.get("repos") if isinstance(state, dict) and isinstance(state.get("repos"), list) else []
        merged: list[str] = [real_str]
        seen = {real_str}
        for item in existing:
            if not isinstance(item, str) or not item.strip():
                continue
            try:
                cand_str = str(resolve_safe_repo_path(item))
            except ActionError:
                continue
            if cand_str in seen or not Path(cand_str).is_dir():
                continue
            seen.add(cand_str)
            merged.append(cand_str)
            if len(merged) >= MAX_RECENT_REPOS:
                break
        return {"version": 1, "repos": merged}

    locking.update_json_locked(path, _updater, default_factory=lambda: {"version": 1, "repos": []})


def discover_dashboard_workspaces(
    repo_root: Path,
    *,
    ui_state_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Return deduplicated local git/BCB workspace entries for header switching."""
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()

    def _add(candidate: Path, source: str) -> None:
        try:
            real_path = resolve_safe_repo_path(candidate) if source != "active" else Path(os.path.realpath(candidate))
        except (ActionError, OSError):
            return
        real_str = str(real_path)
        if real_str in seen:
            return
        if source != "active" and not real_path.is_dir():
            return
        seen.add(real_str)
        bots_dir = real_path / ".bots"
        try:
            has_bots = (
                bots_dir.is_dir()
                and not bots_dir.is_symlink()
                and any(p.is_file() and not p.is_symlink() for p in bots_dir.glob("*.md"))
            )
        except OSError:
            has_bots = False
        entries.append(
            {
                "repo_path": real_str,
                "name": real_path.name or real_str,
                "source": source,
                "has_bots": has_bots,
            }
        )

    _add(repo_root, "active")

    try:
        from better_call_bot.adapters.base import resolve_adapter

        adapter = resolve_adapter(repo_root)
        for target in adapter.discover_workspaces():
            _add(target.repo_path, "registered")
    except Exception:
        pass

    for recent_path in load_recent_repos(ui_state_path=ui_state_path):
        _add(Path(recent_path), "recent")

    return entries


def _read_contained_text(bundle_dir: Path, filename: str, *, max_bytes: int = 2_097_152) -> str:
    path = bundle_dir / filename
    _assert_inside_dir(path, bundle_dir, label=filename)
    if path.is_symlink() or not path.exists():
        return ""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return ""
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return ""
        if st.st_size > max_bytes:
            raise ActionError(f"Contained file '{filename}' exceeds {max_bytes} byte limit.")
        raw = os.read(fd, max_bytes + 1)
        if len(raw) > max_bytes:
            raise ActionError(f"Contained file '{filename}' exceeds {max_bytes} byte limit.")
        return raw.decode("utf-8", errors="replace")
    finally:
        os.close(fd)


def _read_contained_json(bundle_dir: Path, filename: str) -> dict[str, Any]:
    text = _read_contained_text(bundle_dir, filename)
    if not text.strip():
        return {}
    data = json.loads(text)
    return data if isinstance(data, dict) else {}


def _scan_proposals(
    repo_root: Path,
    p_dir: Path,
    exceptions: list[dict[str, str]],
) -> list[dict[str, Any]]:
    if not p_dir.is_dir():
        return []

    proposals: list[dict[str, Any]] = []
    sort_keys: dict[str, tuple[Any, ...]] = {}

    for entry in sorted(p_dir.iterdir()):
        if entry.name in _IGNORED_PROPOSAL_DIRS or entry.name.startswith("."):
            continue
        if entry.is_symlink():
            exceptions.append(
                {
                    "kind": "integrity",
                    "source": entry.name,
                    "detail": f"Proposal entry '{entry.name}' must not be a symlink.",
                }
            )
            continue
        if not entry.is_dir():
            continue

        try:
            bundler._validate_bundle_id(entry.name, label="proposal_id")
            _assert_inside_dir(entry, p_dir, label="proposal_dir")
        except (bundler.BundleError, ActionError) as exc:
            exceptions.append({"kind": "integrity", "source": entry.name, "detail": str(exc)})
            continue

        try:
            packet = _read_contained_json(entry, "state-packet.v1.json")
            oracle_data = _read_contained_json(entry, "oracle.json")
            judge_data = _read_contained_json(entry, "judge.json")
            patch_diff = _read_contained_text(entry, "patch.diff")
            summary = _read_contained_text(entry, "summary.md")
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ActionError) as exc:
            exceptions.append({"kind": "integrity", "source": entry.name, "detail": redact_secrets(str(exc))})
            continue

        if not packet and not patch_diff:
            continue

        proposal_id = entry.name
        integrity_error: str | None = None
        try:
            _verify_proposal_for_ui(entry)
        except (bundler.BundleError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            integrity_error = redact_secrets(str(exc))
            exceptions.append(
                {
                    "kind": "integrity",
                    "source": proposal_id,
                    "detail": integrity_error,
                }
            )

        rebase_status = (
            "DIGEST"
            if (
                packet.get("claim_boundary") == "read_only_research_digest"
                and packet.get("role") == "project_researcher"
                and not patch_diff
            )
            else str(packet.get("rebase_status") or "UNKNOWN")
        )
        raw_s_test = oracle_data.get("s_test", 0)
        s_test = raw_s_test if type(raw_s_test) is int else 0
        try:
            q_score = _safe_float(judge_data.get("q_score", 0.0), field_name="q_score")
            blast_radius_loc = _safe_int(
                judge_data.get("blast_radius_loc", 0), field_name="blast_radius_loc"
            )
            upstream_dep_order = _safe_int(
                judge_data.get("upstream_dep_order", 0), field_name="upstream_dep_order"
            )
            s_blast = _safe_float(judge_data.get("s_blast", 0.0), field_name="s_blast")
        except ValueError as exc:
            q_score = 0.0
            blast_radius_loc = 0
            upstream_dep_order = 0
            s_blast = 0.0
            if integrity_error is None:
                integrity_error = redact_secrets(f"Malformed judge.json in '{proposal_id}': {exc}")
                exceptions.append(
                    {
                        "kind": "integrity",
                        "source": proposal_id,
                        "detail": integrity_error,
                    }
                )

        role = str(packet.get("role") or "custom")
        raw_files = judge_data.get("files_touched") or []
        files_touched = [str(f) for f in raw_files] if isinstance(raw_files, list) else []
        merge_ready = bool(integrity_error is None and s_test == 1 and rebase_status == "CLEAN")

        proposals.append(
            {
                "proposal_id": proposal_id,
                "bot_name": str(packet.get("bot_name") or ""),
                "role": role,
                "q_score": q_score,
                "s_test": s_test,
                "rebase_status": rebase_status,
                "merge_ready": merge_ready,
                "integrity_error": integrity_error,
                "files_touched": files_touched,
                "blast_radius_loc": blast_radius_loc,
                "summary": redact_secrets(summary),
                "patch_diff": redact_secrets(patch_diff),
                "branch_name": str(packet.get("branch_name") or ""),
                "created_at": str(packet.get("created_at") or ""),
            }
        )
        sort_keys[proposal_id] = (
            -q_score,
            ROLE_CRITICALITY.get(role, 99),
            upstream_dep_order,
            s_blast,
            proposal_id,
        )

    proposals.sort(key=lambda item: sort_keys.get(item["proposal_id"], (0.0, 99, 0, 0.0, item["proposal_id"])))
    return proposals


def _parse_iso_optional(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    try:
        return stop_policy._parse_iso(cleaned)
    except (ValueError, TypeError):
        return None


def _redact_and_truncate(text: str | None, limit: int) -> str | None:
    if not text:
        return None
    cleaned = " ".join(redact_secrets(str(text)).split()).strip()
    if not cleaned:
        return None
    if len(cleaned) <= limit:
        return cleaned
    if limit <= 3:
        return cleaned[:limit]
    return f"{cleaned[: limit - 3].rstrip()}..."


def _extract_proposal_title(proposal: Mapping[str, Any]) -> str | None:
    raw_summary = str(proposal.get("summary") or "")
    for line in raw_summary.splitlines():
        cleaned = line.strip().lstrip("#").strip()
        if cleaned:
            return _redact_and_truncate(cleaned, 80)
    proposal_id = str(proposal.get("proposal_id") or "").strip()
    return _redact_and_truncate(proposal_id, 80)


def _scan_bots_and_exceptions(
    repo_root: Path,
    bcb_dir: Path,
    exceptions: list[dict[str, str]],
    *,
    proposals: Sequence[Mapping[str, Any]] | None = None,
    now: datetime | None = None,
    repo_config: RepoConfig | None = None,
) -> list[dict[str, Any]]:
    bots_by_key: dict[str, dict[str, Any]] = {}
    failure_sig_by_key: dict[str, str | None] = {}
    ledger_blocked_reason_by_key: dict[str, str | None] = {}
    spec_mtime_by_key: dict[str, datetime] = {}
    ledger_path = bcb_dir / "bot-ledger.json"
    now_dt = _utc_now(now)
    stall_threshold_s = (
        repo_config.watchdog.stage_stall_seconds
        if repo_config is not None
        else 900
    )
    live_lease_ids_cached: set[str] | None = None

    def _has_active_live_lease() -> bool:
        nonlocal live_lease_ids_cached
        if live_lease_ids_cached is not None:
            return bool(live_lease_ids_cached)
        leases_path = bcb_dir / "leases.json"
        if not leases_path.exists() and not leases_path.is_symlink():
            live_lease_ids_cached = set()
            return False
        try:
            _assert_inside_dir(leases_path, bcb_dir, label="leases.json")
            reg = locking.ProcessLeaseRegistry(leases_path)
            now_epoch = now_dt.timestamp()
            live_lease_ids_cached = {
                rec.lease_id
                for rec in reg.list_active()
                if (now_epoch - rec.acquired_at) <= reg.ttl_seconds
                and locking.is_pid_alive(rec.pid, rec.process_start_time)
            }
        except (ActionError, OSError, UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError, ValueError, locking.LockError):
            live_lease_ids_cached = set()
        return bool(live_lease_ids_cached)

    if ledger_path.exists() or ledger_path.is_symlink():
        try:
            _assert_inside_dir(ledger_path, bcb_dir, label="bot-ledger.json")
            ledger = locking.read_json_locked(ledger_path, default=lambda: {"version": 1, "bots": {}})
            stalled_by_key = {
                item["bot_key"]: int(item["stale_seconds"])
                for item in watchdog.check_stage_stalls(
                    ledger,
                    stall_seconds=stall_threshold_s,
                    now=now_dt,
                )
            }
            raw_bots = ledger.get("bots") if isinstance(ledger, dict) else {}
            if isinstance(raw_bots, dict):
                for key, entry in sorted(raw_bots.items()):
                    if not isinstance(entry, dict):
                        continue
                    status = str(entry.get("status") or "idle")
                    enabled = bool(entry.get("enabled", True))
                    raw_runs = entry.get("runs_today", 0)
                    try:
                        runs_today = _safe_int(raw_runs if raw_runs is not None else 0, field_name="runs_today")
                    except ValueError as exc:
                        runs_today = 0
                        exceptions.append(
                            {
                                "kind": "source_unavailable",
                                "source": str(key),
                                "detail": f"Malformed bot-ledger entry for '{key}': {exc}",
                            }
                        )
                    last_run = entry.get("last_run_at")
                    raw_stage = entry.get("stage")
                    stage = (
                        str(raw_stage)
                        if isinstance(raw_stage, str) and raw_stage in stop_policy.VALID_BOT_STAGES
                        else ("stuck" if status == "STUCK" else "idle")
                    )
                    raw_stage_ts = entry.get("stage_updated_at")
                    stage_updated_at = (
                        str(raw_stage_ts)
                        if isinstance(raw_stage_ts, str) and raw_stage_ts.strip()
                        else None
                    )
                    raw_task_id = entry.get("active_task_id")
                    active_task_id = (
                        str(raw_task_id)
                        if isinstance(raw_task_id, str) and raw_task_id.strip()
                        else None
                    )
                    raw_stage_note = entry.get("stage_note")
                    stage_note: str | None = None
                    if isinstance(raw_stage_note, str) and raw_stage_note.strip():
                        stage_note = _redact_and_truncate(raw_stage_note, 140)

                    if stage in stop_policy.ACTIVE_BOT_STAGES:
                        stale_by_age = True
                        if stage_updated_at is not None:
                            try:
                                updated_dt = stop_policy._parse_iso(stage_updated_at)
                                stale_by_age = (now_dt - updated_dt).total_seconds() > _STAGE_FRESHNESS_SECONDS
                            except ValueError:
                                stale_by_age = True
                        if not _has_active_live_lease() and stale_by_age:
                            stage = "stuck" if status == "STUCK" else "idle"
                            active_task_id = None
                            stage_note = None

                    bots_by_key[str(key)] = {
                        "bot_key": str(key),
                        "enabled": enabled,
                        "manifest_enabled": True,
                        "status": status,
                        "runs_today": runs_today,
                        "last_run_at": str(last_run) if isinstance(last_run, str) else None,
                        "stage": stage,
                        "stage_updated_at": stage_updated_at,
                        "active_task_id": active_task_id,
                        "stage_note": stage_note,
                        "stage_log": stop_policy.sanitize_stage_log(entry.get("stage_log")),
                        "rescue_attempted": bool(entry.get("rescue_attempted", False)),
                        "stale_stage_seconds": stalled_by_key.get(str(key)),
                    }
                    raw_sig = entry.get("last_failure_sig")
                    failure_sig_by_key[str(key)] = (
                        _redact_and_truncate(str(raw_sig), 128)
                        if raw_sig is not None and str(raw_sig).strip()
                        else None
                    )
                    raw_br = entry.get("blocked_reason")
                    ledger_blocked_reason_by_key[str(key)] = (
                        _redact_and_truncate(raw_br, 140)
                        if isinstance(raw_br, str) and raw_br.strip()
                        else None
                    )
                    if status == "STUCK":
                        sig = failure_sig_by_key.get(str(key))
                        exceptions.append(
                            {
                                "kind": "STUCK",
                                "source": str(key),
                                "detail": f"Bot '{key}' is locked STUCK (last_failure_sig={sig}).",
                            }
                        )
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, locking.LockError, ActionError) as exc:
            exceptions.append(
                {
                    "kind": "source_unavailable",
                    "source": "bot-ledger.json",
                    "detail": str(exc),
                }
            )

    bots_dir = repo_root / ".bots"
    if bots_dir.is_symlink():
        exceptions.append(
            {
                "kind": "source_unavailable",
                "source": ".bots",
                "detail": "Invalid .bots directory: symlink is forbidden.",
            }
        )
    elif bots_dir.is_dir():
        for md in sorted(bots_dir.glob("*.md")):
            try:
                spec = load_bot_spec(md, bots_dir)
            except (BotSpecError, OSError) as exc:
                exceptions.append(
                    {
                        "kind": "source_unavailable",
                        "source": md.name,
                        "detail": str(exc),
                    }
                )
                continue
            scoped_key = f"{repo_root.name}::{spec.name}"
            target_key = (
                scoped_key
                if scoped_key in bots_by_key
                else (spec.name if spec.name in bots_by_key else scoped_key)
            )
            if target_key not in bots_by_key:
                bots_by_key[target_key] = {
                    "bot_key": target_key,
                    "enabled": bool(spec.enabled),
                    "manifest_enabled": bool(spec.enabled),
                    "status": "idle",
                    "runs_today": 0,
                    "last_run_at": None,
                    "stage": "idle",
                    "stage_updated_at": None,
                    "active_task_id": None,
                    "stage_note": None,
                    "stage_log": [],
                    "rescue_attempted": False,
                    "stale_stage_seconds": None,
                    "department": spec.department,
                    "model_name": None,
                    "watch_globs": [],
                }
            bots_by_key[target_key].update(
                {
                    "enabled": bool(bots_by_key[target_key]["enabled"] and spec.enabled),
                    "manifest_enabled": bool(spec.enabled),
                    "name": spec.name,
                    "role": spec.role,
                    "department": spec.department,
                    "mode": spec.mode,
                    "llm_backend": spec.llm_backend,
                    "llm_endpoint": spec.llm_endpoint,
                    "model_tier": spec.model_tier,
                    "model_name": spec.model_name,
                    "thinking_effort": spec.thinking_effort,
                    "ephemeral": bool(spec.ephemeral),
                    "ephemeral_sprint_id": spec.ephemeral_sprint_id,
                    "skills": list(spec.skills),
                    "goal": spec.goal,
                    "instructions": spec.instructions,
                    "trigger_type": spec.trigger.type,
                    "cron": spec.trigger.cron,
                    "watch_globs": list(spec.trigger.watch_globs),
                    "cooldown_seconds": spec.trigger.cooldown_seconds,
                }
            )
            eff_cfg = resolve_effective_bot_config(spec, repo_config)
            bots_by_key[target_key].update(
                {
                    "effective_model": eff_cfg["model_name"],
                    "effective_effort": eff_cfg["effective_effort"],
                    "requested_effort": eff_cfg["requested_effort"],
                    "thinking_budget_tokens": eff_cfg["thinking_budget_tokens"],
                    "effort_clamped": bool(eff_cfg["clamped"]),
                    "model_source": eff_cfg["model_source"],
                    "effort_source": eff_cfg["effort_source"],
                    "effective_mode": eff_cfg["mode"],
                }
            )
            try:
                if not md.is_symlink():
                    spec_mtime_by_key[target_key] = datetime.fromtimestamp(
                        md.stat().st_mtime, tz=timezone.utc
                    )
            except OSError:
                pass

    effective_proposals: Sequence[Mapping[str, Any]]
    if proposals is not None:
        effective_proposals = proposals
    else:
        raw_p_dir = repo_root / ".bot-proposals"
        if raw_p_dir.is_symlink():
            if not any(
                exc.get("kind") == "source_unavailable" and exc.get("source") == ".bot-proposals"
                for exc in exceptions
            ):
                exceptions.append(
                    {
                        "kind": "source_unavailable",
                        "source": ".bot-proposals",
                        "detail": "Invalid .bot-proposals directory: symlink is forbidden.",
                    }
                )
            effective_proposals = ()
        elif raw_p_dir.is_dir():
            try:
                p_dir = _proposals_dir(repo_root)
                effective_proposals = _scan_proposals(repo_root, p_dir, exceptions)
            except ActionError as exc:
                if not any(
                    item.get("kind") == "source_unavailable" and item.get("source") == ".bot-proposals"
                    for item in exceptions
                ):
                    exceptions.append(
                        {
                            "kind": "source_unavailable",
                            "source": ".bot-proposals",
                            "detail": str(exc),
                        }
                    )
                effective_proposals = ()
        else:
            effective_proposals = ()

    min_utc = datetime.min.replace(tzinfo=timezone.utc)
    newest_prop_by_bot: dict[
        str, tuple[tuple[int, datetime, str], Mapping[str, Any], datetime | None]
    ] = {}
    for prop in effective_proposals:
        if not isinstance(prop, Mapping):
            continue
        p_bot_name = str(prop.get("bot_name") or "").strip()
        if not p_bot_name:
            continue
        created_dt = _parse_iso_optional(prop.get("created_at"))
        prop_id = str(prop.get("proposal_id") or "")
        sort_key = (1 if created_dt is not None else 0, created_dt or min_utc, prop_id)
        existing = newest_prop_by_bot.get(p_bot_name)
        if existing is None or sort_key > existing[0]:
            newest_prop_by_bot[p_bot_name] = (sort_key, prop, created_dt)

    stuck_detail_by_source: dict[str, str] = {}
    for exc in exceptions:
        if exc.get("kind") == "STUCK":
            src = str(exc.get("source") or "").strip()
            detail = str(exc.get("detail") or "").strip()
            if src and detail and src not in stuck_detail_by_source:
                stuck_detail_by_source[src] = detail

    result: list[dict[str, Any]] = []
    for key in sorted(bots_by_key):
        bot = bots_by_key[key]
        bot_name = str(bot.get("name") or key.split("::")[-1]).strip()
        matched = newest_prop_by_bot.get(bot_name) if bot_name else None
        newest_prop = matched[1] if matched is not None else None
        prop_created_dt = matched[2] if matched is not None else None

        if bot.get("stage") == "ready" and matched is None:
            stale_ready = True
            raw_ready_ts = bot.get("stage_updated_at")
            if isinstance(raw_ready_ts, str) and raw_ready_ts.strip():
                try:
                    ready_dt = stop_policy._parse_iso(raw_ready_ts)
                    stale_ready = (now_dt - ready_dt).total_seconds() > _READONLY_READY_TTL_SECONDS
                except ValueError:
                    stale_ready = True
            if stale_ready:
                bot["stage"] = "idle"
                bot["active_task_id"] = None
                bot["stage_note"] = None

        ts_candidates: list[datetime] = []
        for raw_ts in (bot.get("stage_updated_at"), bot.get("last_run_at")):
            parsed = _parse_iso_optional(raw_ts)
            if parsed is not None:
                ts_candidates.append(parsed)
        if prop_created_dt is not None:
            ts_candidates.append(prop_created_dt)
        spec_mtime = spec_mtime_by_key.get(key)
        if spec_mtime is not None:
            ts_candidates.append(spec_mtime)

        last_updated = _iso_utc(max(ts_candidates)) if ts_candidates else None
        last_title = _extract_proposal_title(newest_prop) if newest_prop is not None else None

        blocked_reason: str | None = None
        if bot.get("status") == "STUCK" or bot.get("stage") == "stuck":
            sig = failure_sig_by_key.get(key)
            ledger_br = ledger_blocked_reason_by_key.get(key)
            exc_detail = stuck_detail_by_source.get(key) or (
                stuck_detail_by_source.get(bot_name) if bot_name else None
            )
            if ledger_br:
                raw_reason = ledger_br
            elif sig and (not exc_detail or len(exc_detail) > 140):
                raw_reason = f"STUCK (last_failure_sig={sig})"
            elif exc_detail:
                raw_reason = exc_detail
            elif sig:
                raw_reason = f"STUCK (last_failure_sig={sig})"
            else:
                raw_reason = f"Bot '{key}' is stuck."
            blocked_reason = _redact_and_truncate(raw_reason, 140)
        elif newest_prop is not None:
            raw_err = newest_prop.get("integrity_error")
            if isinstance(raw_err, str) and raw_err.strip():
                blocked_reason = _redact_and_truncate(raw_err, 140)

        bot["last_updated"] = last_updated
        bot["last_title"] = last_title
        bot["blocked_reason"] = blocked_reason
        bot["last_failure_sig"] = failure_sig_by_key.get(key)
        bot.setdefault("rescue_attempted", False)
        bot.setdefault("stale_stage_seconds", None)
        result.append(bot)
    return result


def _repo_config_summary(cfg: RepoConfig) -> dict[str, Any]:
    return {
        "default_mode": cfg.default_mode,
        "default_model": cfg.default_model,
        "default_thinking_effort": cfg.default_thinking_effort,
        "min_oracle_score": cfg.min_oracle_score,
        "test_command": list(cfg.test_command),
        "lint_command": list(cfg.lint_command),
        "model_tier_map": dict(cfg.model_tier_map),
        "handoff_mode": cfg.handoff.mode,
        "max_diff_loc_per_submit": int(cfg.watchdog.max_diff_loc_per_submit),
        "max_changed_files_per_submit": int(cfg.watchdog.max_changed_files_per_submit),
    }


def _orphan_summary_readonly(repo_root: Path) -> dict[str, Any]:
    bcb_dir = repo_root / ".bcb"
    try:
        res = worktree.clean_sprint_artifacts(
            repo_root,
            bcb_dir,
            locking.ProcessLeaseRegistry(bcb_dir / "leases.json"),
            dry_run=True,
        )
        wts = list(res.get("reclaimed_worktrees") or [])
        caches = list(res.get("removed_caches") or [])
        runs = list(res.get("removed_run_dirs") or [])
        return {
            "worktree_count": len(wts),
            "cache_count": len(caches),
            "run_dir_count": len(runs),
            "worktrees": wts[:32],
            "caches": caches[:32],
            "run_dirs": runs[:32],
            "degraded": False,
            "error_code": None,
        }
    except (worktree.WorktreeError, locking.LockError, OSError) as exc:
        code = getattr(exc, "code", None) or "orphan_scan_failed"
        return {
            "worktree_count": 0,
            "cache_count": 0,
            "run_dir_count": 0,
            "worktrees": [],
            "caches": [],
            "run_dirs": [],
            "degraded": True,
            "error_code": str(code),
        }


def _intelligence_config_summary(cfg: RepoConfig) -> dict[str, Any]:
    from better_call_bot.intelligence import resolve_gemini_api_key

    d_env = cfg.intelligence.decision.api_key_env
    m_env = cfg.intelligence.memory.api_key_env
    try:
        d_key, d_detected_env = resolve_gemini_api_key(d_env)
    except ValueError:
        d_key, d_detected_env = "", None
    try:
        m_key, m_detected_env = resolve_gemini_api_key(m_env)
    except ValueError:
        m_key, m_detected_env = "", None
    detected_env = d_detected_env or m_detected_env
    return {
        "decision_enabled": bool(cfg.intelligence.decision.enabled),
        "decision_model": cfg.intelligence.decision.model,
        "decision_api_key_env": d_env,
        "decision_api_key_detected": bool(d_key),
        "decision_detected_env": d_detected_env,
        "visual_qa_enabled": bool(cfg.intelligence.decision.visual_qa_enabled),
        "memory_enabled": bool(cfg.intelligence.memory.enabled),
        "memory_model": cfg.intelligence.memory.model,
        "memory_dimensions": int(cfg.intelligence.memory.dimensions),
        "memory_api_key_env": m_env,
        "memory_api_key_detected": bool(m_key),
        "memory_detected_env": m_detected_env,
        "api_key_detected": bool(d_key or m_key),
        "detected_env_var": detected_env,
    }


def get_dashboard_state(
    repo_path: str | Path | None = None,
    *,
    run_conflict_tagger: bool = True,
    ui_state_path: str | Path | None = None,
    now: datetime | None = None,
    config_dir: Path | None = None,
) -> dict[str, Any]:
    """Return full Morning Review dashboard state matching the locked backend/UI JSON contract."""
    repo_root = resolve_safe_repo_path(repo_path)
    ui_state = load_ui_state(ui_state_path=ui_state_path)
    exceptions: list[dict[str, str]] = []
    schedule_status = scheduler.inspect_schedule_status(repo_root, config_dir=config_dir)

    if not repo_root.is_dir():
        exceptions.append(
            {
                "kind": "source_unavailable",
                "source": str(repo_root),
                "detail": f"Repository directory does not exist: {repo_root}",
            }
        )
        return {
            "repo_path": str(repo_root),
            "proposals": [],
            "exceptions": exceptions,
            "bots": [],
            "ui_state": ui_state,
            "repo_config": _repo_config_summary(RepoConfig()),
            "intelligence_config": _intelligence_config_summary(RepoConfig()),
            "schedule_status": schedule_status,
            "sprint_state": None,
            "workspaces": discover_dashboard_workspaces(repo_root, ui_state_path=ui_state_path),
        }

    bcb_dir_ok = True
    try:
        bcb_dir = _bcb_dir(repo_root)
    except ActionError as exc:
        bcb_dir = repo_root / ".bcb"
        bcb_dir_ok = False
        exceptions.append({"kind": "source_unavailable", "source": ".bcb", "detail": str(exc)})
    p_dir_ok = True
    try:
        p_dir = _proposals_dir(repo_root)
    except ActionError as exc:
        p_dir = repo_root / ".bot-proposals"
        p_dir_ok = False
        exceptions.append({"kind": "source_unavailable", "source": ".bot-proposals", "detail": str(exc)})

    cfg_path = bcb_dir / "config.yaml"
    if not bcb_dir_ok:
        repo_cfg = RepoConfig()
    elif cfg_path.is_symlink():
        exceptions.append(
            {
                "kind": "source_unavailable",
                "source": "config.yaml",
                "detail": "Invalid config.yaml: symlink is forbidden.",
            }
        )
        repo_cfg = RepoConfig()
    else:
        try:
            repo_cfg = load_repo_config(cfg_path, repo_root=repo_root)
        except (BotSpecError, OSError) as exc:
            exceptions.append(
                {
                    "kind": "source_unavailable",
                    "source": "config.yaml",
                    "detail": str(exc),
                }
            )
            repo_cfg = RepoConfig()

    is_git = _is_git_repo(repo_root)
    if not is_git:
        exceptions.append(
            {
                "kind": "source_unavailable",
                "source": str(repo_root),
                "detail": "Directory is not a git repository worktree.",
            }
        )
    elif run_conflict_tagger and p_dir_ok and p_dir.is_dir() and _has_git_head(repo_root):
        try:
            has_symlink_entry = any(entry.is_symlink() for entry in p_dir.iterdir())
            if not has_symlink_entry:
                worktree.tag_proposal_conflicts(repo_root, p_dir)
        except (worktree.WorktreeError, OSError, UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError) as exc:
            exceptions.append(
                {
                    "kind": "source_unavailable",
                    "source": "conflict_tagger",
                    "detail": str(exc),
                }
            )

    sprint_state: dict[str, Any] | None = None
    if bcb_dir_ok:
        try:
            sprint_state = sprint.load_sprint_state(repo_root)
        except (sprint.SprintError, OSError, json.JSONDecodeError, locking.LockError) as exc:
            exceptions.append(
                {
                    "kind": "source_unavailable",
                    "source": "sprint.json",
                    "detail": str(exc),
                }
            )

    for exc in exceptions:
        if isinstance(exc, dict) and isinstance(exc.get("detail"), str):
            exc["detail"] = redact_secrets(exc["detail"])

    proposals = _scan_proposals(repo_root, p_dir, exceptions) if p_dir_ok else []
    bots = (
        _scan_bots_and_exceptions(
            repo_root,
            bcb_dir,
            exceptions,
            proposals=proposals,
            now=now,
            repo_config=repo_cfg,
        )
        if bcb_dir_ok
        else []
    )
    for exc in exceptions:
        if isinstance(exc, dict) and isinstance(exc.get("detail"), str):
            exc["detail"] = redact_secrets(exc["detail"])

    return {
        "repo_path": str(repo_root),
        "proposals": proposals,
        "exceptions": exceptions,
        "bots": bots,
        "ui_state": ui_state,
        "repo_config": _repo_config_summary(repo_cfg),
        "intelligence_config": _intelligence_config_summary(repo_cfg),
        "schedule_status": schedule_status,
        "sprint_state": sprint_state,
        "orphan_summary": _orphan_summary_readonly(repo_root),
        "workspaces": discover_dashboard_workspaces(repo_root, ui_state_path=ui_state_path),
    }


def _redact_audit_value(val: Any) -> Any:
    if isinstance(val, str):
        return redact_secrets(val)
    if isinstance(val, dict):
        return {k: _redact_audit_value(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_redact_audit_value(v) for v in val]
    if isinstance(val, tuple):
        return [_redact_audit_value(v) for v in val]
    return val


def _append_audit_event(repo_root: Path, record: dict[str, Any]) -> None:
    bcb_dir = _bcb_dir(repo_root)
    audit_path = bcb_dir / "audit.jsonl"
    if audit_path.exists() or audit_path.is_symlink():
        _assert_inside_dir(audit_path, bcb_dir, label="audit.jsonl")
    sanitized = _redact_audit_value(dict(record))
    locking.append_jsonl_locked(audit_path, sanitized)


def _dry_run_apply(repo_root: Path, patch_path: Path) -> tuple[bool, str]:
    if not _is_git_repo(repo_root) or not _has_git_head(repo_root):
        return False, "Target directory is not a git repository with an initial commit."
    proc = locking.run_noninteractive_subprocess(
        ["git", "-c", "core.hooksPath=/dev/null", "apply", "--check", "--3way", "--", str(patch_path)],
        cwd=repo_root,
        timeout=30.0,
    )
    stderr_lower = proc.stderr.lower()
    if proc.returncode == 0 and "with conflicts" not in stderr_lower:
        return True, "Clean dry-run apply check passed; ready for git am --3way."
    detail = (proc.stderr or proc.stdout).strip() or f"exit {proc.returncode}"
    return False, redact_secrets(f"Dry-run apply check failed: {detail}")


def _mint_approval_token(
    bcb_dir: Path,
    token_record: dict[str, Any],
    now_dt: datetime,
) -> tuple[str, datetime]:
    """Atomically prune expired tokens and persist a new single-use 300s `approval_id`."""
    expires_dt = now_dt + timedelta(seconds=APPROVAL_TTL_SECONDS)
    approval_id = str(token_record.get("approval_id") or secrets.token_urlsafe(24))
    approvals_path = bcb_dir / "approvals.json"
    if approvals_path.exists() or approvals_path.is_symlink():
        _assert_inside_dir(approvals_path, bcb_dir, label="approvals.json")

    now_epoch = now_dt.timestamp()
    stored_record = dict(token_record)
    stored_record["approval_id"] = approval_id
    stored_record["created_at"] = _iso_utc(now_dt)
    stored_record["expires_at"] = _iso_utc(expires_dt)
    stored_record["created_epoch"] = now_epoch
    stored_record["expires_epoch"] = expires_dt.timestamp()

    def _mint(state: Any) -> dict[str, Any]:
        if not isinstance(state, dict):
            state = {"version": 1, "tokens": {}}
        tokens = state.get("tokens")
        if not isinstance(tokens, dict):
            tokens = {}
        active_tokens = {}
        for k, v in tokens.items():
            if not isinstance(v, dict):
                continue
            try:
                exp = float(v.get("expires_epoch", 0.0))
            except (TypeError, ValueError):
                continue
            if math.isfinite(exp) and exp > now_epoch:
                active_tokens[k] = v
        active_tokens[approval_id] = stored_record
        return {"version": 1, "tokens": active_tokens}

    locking.update_json_locked(
        approvals_path,
        _mint,
        default_factory=lambda: {"version": 1, "tokens": {}},
    )
    return approval_id, expires_dt


def _consume_approval_token(
    bcb_dir: Path,
    approval_id: str,
    repo_root: Path,
    *,
    proposal_id: str | None = None,
    allowed_actions: AbstractSet[str] | None = None,
    now_dt: datetime,
) -> dict[str, Any] | None:
    """Atomically consume a matching non-expired single-use token from `.bcb/approvals.json`."""
    approvals_path = bcb_dir / "approvals.json"
    if not approvals_path.exists():
        return None
    _assert_inside_dir(approvals_path, bcb_dir, label="approvals.json")

    now_epoch = now_dt.timestamp()
    consumed_holder: dict[str, dict[str, Any] | None] = {"token": None}

    def _consume(state: Any) -> dict[str, Any]:
        if not isinstance(state, dict):
            return {"version": 1, "tokens": {}}
        tokens = state.get("tokens")
        if not isinstance(tokens, dict):
            return {"version": 1, "tokens": {}}

        active_tokens: dict[str, Any] = {}
        for tid, rec in tokens.items():
            if not isinstance(rec, dict):
                continue
            try:
                exp = float(rec.get("expires_epoch", 0.0))
            except (TypeError, ValueError):
                continue
            if not math.isfinite(exp) or exp <= now_epoch:
                continue
            if tid == approval_id and rec.get("repo_path") == str(repo_root):
                if proposal_id is not None and rec.get("proposal_id") != proposal_id:
                    active_tokens[tid] = rec
                    continue
                if allowed_actions is not None and rec.get("action") not in allowed_actions:
                    active_tokens[tid] = rec
                    continue
                consumed_holder["token"] = dict(rec)
                continue
            active_tokens[tid] = rec
        return {"version": 1, "tokens": active_tokens}

    locking.update_json_locked(
        approvals_path,
        _consume,
        default_factory=lambda: {"version": 1, "tokens": {}},
    )
    return consumed_holder["token"]


def _check_spec_history_paths(repo_root: Path, bcb_dir: Path) -> Path:
    history_dir = bcb_dir / "spec-history"
    if history_dir.exists() or history_dir.is_symlink():
        _assert_inside_dir(history_dir, bcb_dir, label=".bcb/spec-history")
    old_dir = history_dir / "old"
    if old_dir.exists() or old_dir.is_symlink():
        _assert_inside_dir(old_dir, bcb_dir, label=".bcb/spec-history/old")
    return old_dir


def _unified_diff(prior_text: str, new_text: str, rel_path: str) -> str:
    diff_lines = list(
        difflib.unified_diff(
            prior_text.splitlines(),
            new_text.splitlines(),
            fromfile=f"a/{rel_path}" if prior_text else "/dev/null",
            tofile=f"b/{rel_path}",
            lineterm="",
        )
    )
    return "\n".join(diff_lines) or "(no changes)"


def _validate_single_line_text(value: Any, *, field_name: str, max_bytes: int = 1024) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ActionError(f"Field '{field_name}' must be a non-empty string.")
    if any(ch in value for ch in ("\x00", "\r", "\n", "\u0085", "\u2028", "\u2029")):
        raise ActionError(f"Field '{field_name}' must be single-line text without control chars.")
    cleaned = value.strip()
    if len(cleaned.encode("utf-8")) > max_bytes:
        raise ActionError(f"Field '{field_name}' exceeds {max_bytes} bytes.")
    return cleaned


def _validate_cmd_argv(raw_cmd: Any, *, field_name: str, allow_empty: bool) -> list[str]:
    if not isinstance(raw_cmd, list):
        raise ActionError(f"Field '{field_name}' must be a list of command argument strings.")
    if not allow_empty and not raw_cmd:
        raise ActionError(f"Field '{field_name}' must be a non-empty list of strings.")
    cleaned: list[str] = []
    for item in raw_cmd:
        if not isinstance(item, str) or not item.strip():
            raise ActionError(f"Each element in '{field_name}' must be a non-empty string.")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in item) or _CMD_SHELL_META_RE.search(item):
            raise ActionError(
                f"Element {item!r} in '{field_name}' contains forbidden control or shell metacharacters."
            )
        cleaned.append(item)
    if cleaned:
        from better_call_bot.spec import is_forbidden_oracle_shell

        if is_forbidden_oracle_shell(cleaned[0]):
            raise ActionError(f"Field '{field_name}' must not invoke shell wrapper '{cleaned[0]}'.")
    return cleaned


def _render_canonical_bot_manifest(
    *,
    name: str,
    role: str,
    department: str | None = None,
    mode: str,
    enabled: bool,
    version: str,
    model_tier: str,
    model_name: str | None = None,
    thinking_effort: str | None = None,
    ephemeral: bool = False,
    ephemeral_sprint_id: str | None = None,
    skills: tuple[str, ...] = (),
    llm_backend: str,
    llm_endpoint: str | None,
    goal: str,
    trigger_type: str,
    cron: str | None,
    watch_globs: tuple[str, ...],
    cooldown_seconds: int,
    allowed_tools: tuple[str, ...],
    forbidden_paths: tuple[str, ...],
    gate_thresholds: GateThresholds,
    resource_limits: ResourceLimits,
    instructions: str,
) -> str:
    trigger_cfg: dict[str, Any] = {
        "type": trigger_type,
        "cooldown_seconds": cooldown_seconds,
    }
    if cron is not None:
        trigger_cfg["cron"] = cron
    if watch_globs:
        trigger_cfg["watch_globs"] = list(watch_globs)

    fm: dict[str, Any] = {
        "name": name,
        "role": role,
        "department": department if (department in VALID_DEPARTMENT_SET) else infer_department(name, role),
        "mode": mode,
        "enabled": enabled,
        "version": version,
        "model_tier": model_tier,
    }
    if model_name is not None:
        fm["model_name"] = model_name
    if thinking_effort is not None:
        fm["thinking_effort"] = thinking_effort
    if ephemeral:
        fm["ephemeral"] = True
    if ephemeral_sprint_id is not None:
        fm["ephemeral_sprint_id"] = ephemeral_sprint_id
    if skills:
        fm["skills"] = list(skills)
    fm["llm_backend"] = llm_backend
    if llm_endpoint is not None:
        fm["llm_endpoint"] = llm_endpoint
    fm["goal"] = goal
    fm["trigger"] = trigger_cfg
    fm["allowed_tools"] = list(allowed_tools)
    fm["forbidden_paths"] = list(forbidden_paths)
    fm["gate_thresholds"] = {
        "min_oracle_score": gate_thresholds.min_oracle_score,
        "max_blast_radius": gate_thresholds.max_blast_radius,
        "delivery": gate_thresholds.delivery,
    }
    fm["resource_limits"] = {
        "max_retries": resource_limits.max_retries,
        "max_turns": resource_limits.max_turns,
        "max_runs_per_day": resource_limits.max_runs_per_day,
        "max_tokens_per_execution": resource_limits.max_tokens_per_execution,
        "hourly_token_cap": resource_limits.hourly_token_cap,
        "max_daily_proposals": resource_limits.max_daily_proposals,
        "cost_cap_usd": resource_limits.cost_cap_usd,
        "watchdog_timeout_seconds": resource_limits.watchdog_timeout_seconds,
    }
    fm_yaml = yaml.safe_dump(fm, sort_keys=False, allow_unicode=True).strip()
    body = instructions.strip() or f"Follow repository safety rules for {name}."
    return f"---\n{fm_yaml}\n---\n\n{body}\n"


def create_specialist_bot(
    repo_root: str | Path,
    *,
    name: str,
    department: str | None = None,
    role: str = "custom",
    mode: str = "semi",
    llm_backend: str | None = None,
    llm_endpoint: str | None = None,
    model_tier: str = "tier_2_balanced",
    model_name: str | None = None,
    thinking_effort: str | None = None,
    ephemeral: bool = False,
    ephemeral_sprint_id: str | None = None,
    skills: Sequence[str] = (),
    goal: str,
    instructions: str = "",
    enabled: bool = True,
    force: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Scaffold and validate a specialist `.bots/<name>.md` manifest under lock (zero-delete archive copy on `--force`)."""
    root = resolve_safe_repo_path(repo_root)
    if not root.is_dir():
        raise ActionError(f"Repository directory '{root}' does not exist.")
    if not isinstance(name, str) or not BOT_NAME_RE.match(name.strip()):
        raise ActionError("Field 'name' must match ^[a-z0-9][a-z0-9-]{0,63}$.")
    clean_name = name.strip()
    if role not in VALID_ROLES:
        raise ActionError(f"Field 'role' must be one of {sorted(VALID_ROLES)}.")
    if mode not in VALID_MODES:
        raise ActionError(f"Field 'mode' must be one of {sorted(VALID_MODES)}.")
    if model_tier not in VALID_TIERS:
        raise ActionError(f"Field 'model_tier' must be one of {sorted(VALID_TIERS)}.")
    if type(ephemeral) is not bool:
        raise ActionError("Field 'ephemeral' must be a boolean.")
    clean_sprint_id: str | None = None
    if ephemeral_sprint_id is not None and str(ephemeral_sprint_id).strip():
        cand_sid = str(ephemeral_sprint_id).strip()
        if not SPRINT_ID_SPEC_RE.match(cand_sid):
            raise ActionError("Field 'ephemeral_sprint_id' must match ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$.")
        clean_sprint_id = cand_sid
    clean_skills: list[str] = []
    for raw_sk in skills:
        if not isinstance(raw_sk, str):
            raise ActionError("Skill entries must be strings.")
        cs = raw_sk.strip()
        if not cs or ".." in cs or "/" in cs or "\\" in cs or not BOT_SKILL_NAME_RE.match(cs):
            raise ActionError(f"Invalid skill name '{raw_sk}'.")
        if cs not in clean_skills:
            clean_skills.append(cs)
    if len(clean_skills) > MAX_SKILLS_PER_BOT:
        raise ActionError(f"Too many skills specified (max {MAX_SKILLS_PER_BOT}).")
    clean_dept = (
        department.strip().lower()
        if isinstance(department, str) and department.strip()
        else infer_department(clean_name, role)
    )
    if clean_dept not in VALID_DEPARTMENT_SET:
        raise ActionError(f"Field 'department' must be one of {list(VALID_DEPARTMENTS)}.")
    if mode == "auto" and clean_dept in ("research", "audit") and role in ("bug_hunter", "security_hunter", "recursive_improver"):
        raise ActionError(
            f"Cannot create mode: auto code-editing role '{role}' inside read-only department '{clean_dept}'; use department 'build' or mode 'semi'."
        )
    clean_backend = llm_backend or ("local_http" if mode == "auto" else "ide")
    if clean_backend not in VALID_BACKENDS:
        raise ActionError(f"Field 'llm_backend' must be one of {sorted(VALID_BACKENDS)}.")
    clean_endpoint = llm_endpoint.strip() if isinstance(llm_endpoint, str) and llm_endpoint.strip() else None
    if clean_backend in ("local_http", "official_api") and not clean_endpoint:
        raise ActionError(f"Field 'llm_endpoint' is required for llm_backend '{clean_backend}'.")
    explicit_model_given = isinstance(model_name, str) and bool(model_name.strip())
    clean_model = (
        validate_model_id(model_name, field_name="model_name")
        if explicit_model_given
        else default_model_for_bot(clean_name, role)
    )
    if thinking_effort is not None and str(thinking_effort).strip():
        try:
            clean_effort: str | None = validate_thinking_effort(thinking_effort, field_name="thinking_effort")
        except BotSpecError as exc:
            raise ActionError(str(exc)) from exc
    elif not explicit_model_given:
        clean_effort = default_thinking_effort_for_bot(clean_name, role)
    else:
        clean_effort = None
    clean_goal = _validate_single_line_text(goal, field_name="goal", max_bytes=1024)
    clean_inst = normalize_line_breaks(instructions) if isinstance(instructions, str) else ""
    if "\x00" in clean_inst:
        raise ActionError("Field 'instructions' must not contain NUL bytes.")
    validate_backend_config(
        clean_backend,
        mode,
        llm_endpoint=clean_endpoint,
        instructions=f"{clean_goal}\n{clean_inst}",
    )

    bots_dir = root / ".bots"
    bcb_dir = root / ".bcb"
    if bots_dir.exists() or bots_dir.is_symlink():
        _assert_inside_dir(bots_dir, root, label=".bots")
    if bcb_dir.exists() or bcb_dir.is_symlink():
        _assert_inside_dir(bcb_dir, root, label=".bcb")
    _check_spec_history_paths(root, bcb_dir)

    tools = list(_DEFAULT_READONLY_TOOLS)
    if mode == "auto" and role != "project_researcher" and clean_dept not in ("research", "audit"):
        tools.append("write_worktree_file")

    rendered = _render_canonical_bot_manifest(
        name=clean_name,
        role=role,
        department=clean_dept,
        mode=mode,
        enabled=bool(enabled),
        version="1.1.0",
        model_tier=model_tier,
        model_name=clean_model,
        thinking_effort=clean_effort,
        ephemeral=bool(ephemeral),
        ephemeral_sprint_id=clean_sprint_id,
        skills=tuple(clean_skills),
        llm_backend=clean_backend,
        llm_endpoint=clean_endpoint,
        goal=clean_goal,
        trigger_type="manual",
        cron=None,
        watch_globs=(),
        cooldown_seconds=300,
        allowed_tools=tuple(tools),
        forbidden_paths=_DEFAULT_FORBIDDEN_PATHS,
        gate_thresholds=GateThresholds(),
        resource_limits=ResourceLimits(),
        instructions=clean_inst or f"Operate cleanly within the {clean_dept} department for {clean_name}.",
    )

    # Validate rendered manifest in a temporary file BEFORE mutating `.bots/`
    with tempfile.TemporaryDirectory(prefix="bcb-bot-validate-") as td:
        tmp_bots = Path(td) / ".bots"
        tmp_bots.mkdir(parents=True, exist_ok=True)
        tmp_md = tmp_bots / f"{clean_name}.md"
        tmp_md.write_text(rendered, encoding="utf-8")
        try:
            validated = load_bot_spec(tmp_md, tmp_bots)
        except BotSpecError as exc:
            raise ActionError(f"Generated bot manifest failed validation: {exc}") from exc

    bcb_dir.mkdir(parents=True, exist_ok=True)
    lock_path = bcb_dir / f".bot-config-{clean_name}"
    archived_path: str | None = None
    with locking.AtomicFileLock(lock_path):
        if bots_dir.exists() or bots_dir.is_symlink():
            _assert_inside_dir(bots_dir, root, label=".bots")
        _check_spec_history_paths(root, bcb_dir)
        target_path = bots_dir / f"{clean_name}.md"
        existing_manifest = _resolve_manifest_by_name(bots_dir, clean_name)
        check_existing_path = existing_manifest if existing_manifest is not None else target_path
        if check_existing_path.exists() or check_existing_path.is_symlink():
            _assert_inside_dir(check_existing_path, bots_dir, label=f".bots/{check_existing_path.name}")
            if ephemeral:
                try:
                    existing_spec = load_bot_spec(check_existing_path, bots_dir)
                except (BotSpecError, OSError):
                    existing_spec = None
                if existing_spec is None or not existing_spec.ephemeral:
                    raise ActionError(
                        f"Cannot overwrite permanent bot '{clean_name}' (.bots/{check_existing_path.name}) with --ephemeral."
                    )
            if not force:
                raise ActionError(
                    f"Bot '{clean_name}' already exists at .bots/{check_existing_path.name} (pass --force to archive & replace)."
                )
            if check_existing_path != target_path:
                target_path = check_existing_path
        bots_dir.mkdir(parents=True, exist_ok=True)
        if target_path.exists():
            archived = _archive_copy_to_old(
                target_path,
                spec_history_old=bcb_dir / "spec-history" / "old",
                repo_root=root,
                now_dt=_utc_now(now),
            )
            archived_path = str(archived)
        bundler._atomic_write_text(target_path, rendered)

    _sync_bot_enabled_ledger(bcb_dir, root, clean_name, bool(validated.enabled))
    return {
        "ok": True,
        "bot_name": validated.name,
        "role": validated.role,
        "department": validated.department,
        "mode": validated.mode,
        "model_name": validated.model_name,
        "thinking_effort": validated.thinking_effort,
        "ephemeral": validated.ephemeral,
        "ephemeral_sprint_id": validated.ephemeral_sprint_id,
        "skills": list(validated.skills),
        "path": str(target_path),
        "manifest_sha256": validated.manifest_sha256,
        "archived_path": archived_path,
    }


def _pending_unapplied_proposals_for_bot(repo_root: Path, bot_name: str, *, sprint_id: str | None = None) -> list[str]:
    p_dir = repo_root / ".bot-proposals"
    if not p_dir.exists() or p_dir.is_symlink() or not p_dir.is_dir():
        return []
    pending: list[str] = []
    for entry in sorted(p_dir.iterdir()):
        if entry.name in _IGNORED_PROPOSAL_DIRS or entry.name.startswith("."):
            continue
        if entry.is_symlink() or not entry.is_dir():
            continue
        pkt_path = entry / "state-packet.v1.json"
        if not pkt_path.is_file() or pkt_path.is_symlink():
            continue
        try:
            raw_pkt = json.loads(_read_contained_text(entry, "state-packet.v1.json"))
        except (ActionError, OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        if not isinstance(raw_pkt, Mapping) or raw_pkt.get("bot_name") != bot_name:
            continue
        if sprint_id is not None:
            pkt_sid = raw_pkt.get("sprint_id")
            if isinstance(pkt_sid, str) and pkt_sid.strip() and pkt_sid.strip() != sprint_id:
                continue
        pending.append(entry.name)
    return pending


def retire_bot(
    repo_root: str | Path,
    name: str,
    *,
    reason: str = "",
    force: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Zero-delete archive `.bots/<name>.md` -> `.bots/retired/<name>-<ts>.md`, settle stage `idle`, and audit."""
    root = resolve_safe_repo_path(repo_root)
    if not root.is_dir():
        raise ActionError(f"Repository directory '{root}' does not exist.")
    if not isinstance(name, str) or not BOT_NAME_RE.match(name.strip()):
        raise ActionError("Field 'name' must match ^[a-z0-9][a-z0-9-]{0,63}$.")
    clean_name = name.strip()
    raw_reason = (
        _validate_single_line_text(reason, field_name="reason", max_bytes=512)
        if reason and reason.strip()
        else "Retired specialist bot"
    )
    clean_reason = redact_secrets(raw_reason)
    bots_dir = root / ".bots"
    bcb_dir = root / ".bcb"
    if not bots_dir.exists() or bots_dir.is_symlink() or not bots_dir.is_dir():
        raise ActionError(f"Bots directory '{bots_dir}' missing or invalid.")
    _assert_inside_dir(bots_dir, root, label=".bots")
    if bcb_dir.exists() or bcb_dir.is_symlink():
        _assert_inside_dir(bcb_dir, root, label=".bcb")
    _check_spec_history_paths(root, bcb_dir)

    target_path = _resolve_manifest_by_name(bots_dir, clean_name)
    if target_path is None:
        raise ActionError(f"Bot manifest not found at .bots/{clean_name}.md.")
    _assert_inside_dir(target_path, bots_dir, label=target_path.name)
    spec = load_bot_spec(target_path, bots_dir)

    pending = _pending_unapplied_proposals_for_bot(root, spec.name)
    if pending and not force:
        raise ActionError(
            f"Cannot retire '{spec.name}' with pending unapplied proposal(s): {', '.join(pending)}. Pass --force to retire anyway."
        )

    retired_dir = bots_dir / "retired"
    if retired_dir.exists() or retired_dir.is_symlink():
        _assert_inside_dir(retired_dir, bots_dir, label=".bots/retired")
        if not retired_dir.is_dir():
            raise ActionError("Invalid .bots/retired: expected a directory.")

    now_dt = _utc_now(now)
    ts_tag = now_dt.strftime("%Y%m%dT%H%M%SZ")
    bcb_dir.mkdir(parents=True, exist_ok=True)
    lock_path = bcb_dir / f".bot-config-{spec.name}"
    with locking.AtomicFileLock(lock_path):
        _assert_inside_dir(bots_dir, root, label=".bots")
        if not target_path.exists() or target_path.is_symlink():
            raise ActionError(f"Bot manifest '.bots/{target_path.name}' disappeared or is a symlink.")
        retired_dir.mkdir(parents=True, exist_ok=True)
        _assert_inside_dir(retired_dir, bots_dir, label=".bots/retired")
        dest_path = retired_dir / f"{spec.name}-{ts_tag}-{secrets.token_hex(2)}.md"
        while dest_path.exists():
            dest_path = retired_dir / f"{spec.name}-{ts_tag}-{secrets.token_hex(4)}.md"
        _assert_inside_dir(dest_path, retired_dir, label=dest_path.name)
        os.replace(str(target_path), str(dest_path))

    _sync_bot_enabled_ledger(bcb_dir, root, spec.name, False)
    ledger_path = bcb_dir / "bot-ledger.json"
    bot_key = f"{root.name}::{spec.name}"
    candidate_keys = [bot_key]
    if ledger_path.exists() and not ledger_path.is_symlink():
        try:
            existing_ledger = locking.read_json_locked(ledger_path, default=lambda: {"version": 1, "bots": {}})
        except (json.JSONDecodeError, locking.LockError, UnicodeDecodeError, OSError):
            existing_ledger = {"version": 1, "bots": {}}
        bot_key = _resolve_ledger_bot_key(root, existing_ledger, spec.name)
        bots_map = existing_ledger.get("bots") if isinstance(existing_ledger, Mapping) else None
        if isinstance(bots_map, Mapping):
            for cand_key in (f"{root.name}::{spec.name}", spec.name):
                if cand_key in bots_map and cand_key not in candidate_keys:
                    candidate_keys.append(cand_key)
    for k in candidate_keys:
        stop_policy.clear_stuck_bot(ledger_path, k, now=now_dt)
    stop_policy.record_bot_stage(
        ledger_path,
        bot_key,
        stage="idle",
        active_task_id=None,
        active_sprint_id=None,
        stage_note=f"Retired: {clean_reason}",
        now=now_dt,
    )
    _append_audit_event(
        root,
        {
            "timestamp": _iso_utc(now_dt),
            "event": "retire_bot",
            "action": "retire_bot",
            "bot_name": spec.name,
            "ephemeral": bool(spec.ephemeral),
            "sprint_id": spec.ephemeral_sprint_id,
            "archived_path": str(dest_path),
            "reason": clean_reason,
            "outcome": "ok",
        },
    )
    return {
        "ok": True,
        "bot_name": spec.name,
        "ephemeral": bool(spec.ephemeral),
        "retired_path": str(dest_path),
        "reason": clean_reason,
        "pending_ignored": pending if force else [],
    }


def retire_sprint_ephemeral_bots(
    repo_root: str | Path,
    sprint_state: Mapping[str, Any],
    *,
    reason: str = "Sprint finished",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Auto-retire matching `ephemeral: true` sprint bots cleanly to `.bots/retired/` without touching permanent bots."""
    root = resolve_safe_repo_path(repo_root)
    bots_dir = root / ".bots"
    if not bots_dir.is_dir() or bots_dir.is_symlink():
        return {"retired": [], "skipped": []}
    sprint_id = str(sprint_state.get("sprint_id") or "").strip() or None
    participants = {str(p).strip() for p in (sprint_state.get("participants") or []) if isinstance(p, str)}
    retired: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    for md in sorted(bots_dir.glob("*.md")):
        if md.is_symlink() or not md.is_file():
            continue
        try:
            cand = load_bot_spec(md, bots_dir)
        except (BotSpecError, OSError):
            continue
        if not cand.ephemeral:
            continue
        if cand.ephemeral_sprint_id and sprint_id and cand.ephemeral_sprint_id != sprint_id:
            continue
        if not cand.ephemeral_sprint_id and cand.name not in participants:
            continue
        pending = _pending_unapplied_proposals_for_bot(root, cand.name, sprint_id=sprint_id)
        if pending:
            skipped.append({"bot": cand.name, "reason": f"pending_proposals:{len(pending)}"})
            continue
        try:
            res = retire_bot(root, cand.name, reason=reason, force=False, now=now)
            retired.append({"bot": cand.name, "retired_path": res["retired_path"]})
        except (ActionError, BotSpecError, locking.LockError, OSError, ValueError) as exc:
            skipped.append({"bot": cand.name, "reason": redact_secrets(str(exc))})
    return {"retired": retired, "skipped": skipped}


def preview_upsert_bot(
    repo_root: Path,
    bcb_dir: Path,
    payload: Mapping[str, Any] | None,
    *,
    note: str = "",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Validate `.bots/<name>.md` upsert payload, check ToS/secrets/symlinks, and mint 300s `approval_id`."""
    if not isinstance(payload, Mapping):
        return {"error": "upsert_bot requires a payload mapping."}
    extra_keys = sorted(set(payload.keys()) - ALLOWED_UPSERT_BOT_KEYS)
    if extra_keys:
        return {"error": f"Unexpected payload keys in upsert_bot: {', '.join(extra_keys)}"}

    raw_name = payload.get("name")
    if not isinstance(raw_name, str) or not BOT_NAME_RE.match(raw_name.strip()):
        return {"error": "Field 'name' must match ^[a-z0-9][a-z0-9-]{0,63}$."}
    name = raw_name.strip()

    raw_create_only = payload.get("create_only", False)
    if type(raw_create_only) is not bool:
        return {"error": "Field 'create_only' must be a boolean."}
    create_only = raw_create_only

    bots_dir = repo_root / ".bots"
    try:
        if bots_dir.exists() or bots_dir.is_symlink():
            _assert_inside_dir(bots_dir, repo_root, label=".bots")
        default_path = bots_dir / f"{name}.md"
        resolved_existing = (
            _resolve_manifest_by_name(bots_dir, name)
            if bots_dir.is_dir() and not bots_dir.is_symlink()
            else None
        )
        target_path = resolved_existing if resolved_existing is not None else default_path
        if target_path.exists() or target_path.is_symlink():
            _assert_inside_dir(target_path, bots_dir, label=f".bots/{target_path.name}")
        _check_spec_history_paths(repo_root, bcb_dir)
    except ActionError as exc:
        return {"error": redact_secrets(str(exc))}

    if create_only and target_path.exists():
        return {"error": f"Bot '{name}' already exists at .bots/{target_path.name} (create_only=True)."}

    existing_spec: BotSpec | None = None
    prior_manifest_sha256: str | None = None
    prior_text = ""
    if target_path.exists():
        try:
            st = target_path.lstat()
            if st.st_size > MAX_NOTE_BYTES:
                return {"error": f"Existing manifest '.bots/{name}.md' exceeds {MAX_NOTE_BYTES} byte limit."}
            prior_bytes = target_path.read_bytes()
            prior_manifest_sha256 = hashlib.sha256(prior_bytes).hexdigest()
            prior_text = normalize_line_breaks(prior_bytes.decode("utf-8"))
            existing_spec = load_bot_spec(target_path, bots_dir)
        except (OSError, UnicodeDecodeError, BotSpecError) as exc:
            return {"error": f"Unable to read existing manifest '.bots/{name}.md': {redact_secrets(str(exc))}"}

    try:
        role = payload["role"] if "role" in payload else (existing_spec.role if existing_spec else None)
        if not isinstance(role, str) or role not in VALID_ROLES:
            raise ActionError(f"Field 'role' must be one of {sorted(VALID_ROLES)}.")

        explicit_dept_in_payload = "department" in payload and payload["department"] is not None
        if explicit_dept_in_payload:
            raw_dept = payload["department"]
            if not isinstance(raw_dept, str) or raw_dept.strip().lower() not in VALID_DEPARTMENT_SET:
                raise ActionError(f"Field 'department' must be one of {list(VALID_DEPARTMENTS)}.")
            department = raw_dept.strip().lower()
        elif existing_spec is not None:
            # Preserve legacy auto-mode write_worktree_file bots (e.g. security-hunter without explicit department)
            if (
                not existing_spec.department_explicit
                and "write_worktree_file" in existing_spec.allowed_tools
                and existing_spec.department in ("research", "audit")
            ):
                department = "build"
            else:
                department = existing_spec.department
        else:
            department = infer_department(name, role)

        mode = payload["mode"] if "mode" in payload else (existing_spec.mode if existing_spec else None)
        if not isinstance(mode, str) or mode not in VALID_MODES:
            raise ActionError(f"Field 'mode' must be one of {sorted(VALID_MODES)}.")

        llm_backend = (
            payload["llm_backend"]
            if "llm_backend" in payload
            else (existing_spec.llm_backend if existing_spec else None)
        )
        if not isinstance(llm_backend, str) or llm_backend not in VALID_BACKENDS:
            raise ActionError(f"Field 'llm_backend' must be one of {sorted(VALID_BACKENDS)}.")

        model_tier = (
            payload.get("model_tier")
            if payload.get("model_tier") is not None
            else (existing_spec.model_tier if existing_spec else "tier_2_balanced")
        )
        if not isinstance(model_tier, str) or model_tier not in VALID_TIERS:
            raise ActionError(f"Field 'model_tier' must be one of {sorted(VALID_TIERS)}.")

        if "model_name" in payload:
            raw_mn = payload["model_name"]
            if raw_mn is None or (isinstance(raw_mn, str) and not raw_mn.strip()):
                model_name: str | None = None
            else:
                model_name = validate_model_id(raw_mn, field_name="model_name")
        elif existing_spec is not None:
            model_name = existing_spec.model_name
        else:
            model_name = None

        if "thinking_effort" in payload:
            raw_te = payload["thinking_effort"]
            if raw_te is None or (isinstance(raw_te, str) and not raw_te.strip()):
                thinking_effort: str | None = None
            else:
                thinking_effort = validate_thinking_effort(raw_te, field_name="thinking_effort")
        elif existing_spec is not None:
            thinking_effort = existing_spec.thinking_effort
        else:
            thinking_effort = None

        if "ephemeral" in payload:
            raw_eph = payload["ephemeral"]
            if type(raw_eph) is not bool:
                raise ActionError("Field 'ephemeral' must be a boolean.")
            ephemeral = raw_eph
        elif existing_spec is not None:
            ephemeral = existing_spec.ephemeral
        else:
            ephemeral = False

        if existing_spec is not None and not existing_spec.ephemeral and ephemeral:
            raise ActionError(
                f"Cannot convert permanent bot '{name}' (.bots/{name}.md) to ephemeral."
            )

        if "ephemeral_sprint_id" in payload:
            raw_sid = payload["ephemeral_sprint_id"]
            if raw_sid is None or (isinstance(raw_sid, str) and not raw_sid.strip()):
                ephemeral_sprint_id: str | None = None
            elif isinstance(raw_sid, str) and SPRINT_ID_SPEC_RE.match(raw_sid.strip()):
                ephemeral_sprint_id = raw_sid.strip()
            else:
                raise ActionError("Field 'ephemeral_sprint_id' must match ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ or null.")
        elif existing_spec is not None:
            ephemeral_sprint_id = existing_spec.ephemeral_sprint_id
        else:
            ephemeral_sprint_id = None

        if "skills" in payload:
            raw_skills = payload["skills"]
            if raw_skills is None:
                skills_tuple: tuple[str, ...] = ()
            elif isinstance(raw_skills, list):
                cleaned_sk: list[str] = []
                for s_item in raw_skills:
                    if not isinstance(s_item, str):
                        raise ActionError("Field 'skills' entries must be strings.")
                    cs = s_item.strip()
                    if not cs or ".." in cs or "/" in cs or "\\" in cs or not BOT_SKILL_NAME_RE.match(cs):
                        raise ActionError(f"Invalid skill name '{s_item}'.")
                    if cs not in cleaned_sk:
                        cleaned_sk.append(cs)
                if len(cleaned_sk) > MAX_SKILLS_PER_BOT:
                    raise ActionError(f"Too many skills specified (max {MAX_SKILLS_PER_BOT}).")
                skills_tuple = tuple(cleaned_sk)
            else:
                raise ActionError("Field 'skills' must be a list of strings or null.")
        elif existing_spec is not None:
            skills_tuple = existing_spec.skills
        else:
            skills_tuple = ()

        raw_goal = payload["goal"] if "goal" in payload else (existing_spec.goal if existing_spec else None)
        goal = _validate_single_line_text(raw_goal, field_name="goal", max_bytes=1024)

        if "instructions" in payload and payload["instructions"] is not None:
            raw_inst = payload["instructions"]
            if not isinstance(raw_inst, str) or "\x00" in raw_inst:
                raise ActionError("Field 'instructions' must be a string without null bytes.")
            instructions = normalize_line_breaks(raw_inst)
        elif existing_spec is not None:
            instructions = existing_spec.instructions
        else:
            instructions = ""

        if "llm_endpoint" in payload:
            raw_ep = payload["llm_endpoint"]
            if isinstance(raw_ep, str) and any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_ep):
                raise ActionError("Field 'llm_endpoint' must not contain control characters or newlines.")
            if raw_ep is None or (isinstance(raw_ep, str) and not raw_ep.strip()):
                llm_endpoint: str | None = None
            elif isinstance(raw_ep, str):
                llm_endpoint = raw_ep.strip()
            else:
                raise ActionError("Field 'llm_endpoint' must be a string or null.")
        elif existing_spec is not None:
            llm_endpoint = existing_spec.llm_endpoint
        else:
            llm_endpoint = None

        if llm_backend in ("local_http", "official_api") and not llm_endpoint:
            raise ActionError(f"Field 'llm_endpoint' is required for llm_backend '{llm_backend}'.")

        validate_backend_config(
            llm_backend,
            mode,
            llm_endpoint=llm_endpoint,
            instructions=f"{goal}\n{instructions}",
        )

        trigger_type = (
            payload.get("trigger_type")
            if payload.get("trigger_type") is not None
            else (existing_spec.trigger.type if existing_spec else "manual")
        )
        if not isinstance(trigger_type, str) or trigger_type not in VALID_TRIGGER_TYPES:
            raise ActionError(f"Field 'trigger_type' must be one of {sorted(VALID_TRIGGER_TYPES)}.")

        if "cron" in payload:
            raw_cron = payload["cron"]
            if raw_cron is None or (isinstance(raw_cron, str) and not raw_cron.strip()):
                cron: str | None = None
            elif isinstance(raw_cron, str):
                cron = " ".join(scheduler.validate_cron_expression(raw_cron))
            else:
                raise ActionError("Field 'cron' must be a 5-field cron string or null.")
        elif existing_spec is not None:
            cron = existing_spec.trigger.cron
            if cron is not None:
                cron = " ".join(scheduler.validate_cron_expression(cron))
        else:
            cron = None

        if trigger_type == "schedule" and not cron:
            raise ActionError("Field 'cron' is required when trigger_type is 'schedule'.")

        if "watch_globs" in payload:
            raw_globs = payload["watch_globs"]
            if raw_globs is None:
                watch_globs: tuple[str, ...] = ()
            elif isinstance(raw_globs, list):
                watch_globs = tuple(validate_watch_glob(g) for g in raw_globs)
            else:
                raise ActionError("Field 'watch_globs' must be a list of glob strings or null.")
        elif existing_spec is not None:
            watch_globs = existing_spec.trigger.watch_globs
        else:
            watch_globs = ()

        if trigger_type == "event" and not watch_globs:
            raise ActionError("Field 'watch_globs' is required when trigger_type is 'event'.")

        if "cooldown_seconds" in payload and payload["cooldown_seconds"] is not None:
            raw_cd = payload["cooldown_seconds"]
            if type(raw_cd) is not int:
                raise ActionError("Field 'cooldown_seconds' must be an integer.")
            if raw_cd < 60:
                raise ActionError(f"Field 'cooldown_seconds' must be >= 60 (got {raw_cd}).")
            cooldown_seconds = raw_cd
        elif existing_spec is not None:
            cooldown_seconds = existing_spec.trigger.cooldown_seconds
        else:
            cooldown_seconds = 300

        if "enabled" in payload and payload["enabled"] is not None:
            raw_enabled = payload["enabled"]
            if type(raw_enabled) is not bool:
                raise ActionError("Field 'enabled' must be a boolean.")
            enabled = raw_enabled
        elif existing_spec is not None:
            enabled = existing_spec.enabled
        else:
            enabled = False

        base_tools = (
            list(existing_spec.allowed_tools)
            if existing_spec is not None
            else list(_DEFAULT_READONLY_TOOLS)
        )
        if (
            mode == "auto"
            and department in ("research", "audit")
            and role in ("bug_hunter", "security_hunter", "recursive_improver")
        ):
            raise ActionError(
                f"Cannot configure mode: auto code-editing role '{role}' in read-only department '{department}'; use department 'build' or mode 'semi'."
            )
        if mode == "semi" or role == "project_researcher" or department in ("research", "audit"):
            base_tools = [t for t in base_tools if t != "write_worktree_file"]
            if not base_tools:
                base_tools = list(_DEFAULT_READONLY_TOOLS)
        elif mode == "auto" and "write_worktree_file" not in base_tools:
            base_tools.append("write_worktree_file")

        rendered_manifest = _render_canonical_bot_manifest(
            name=name,
            role=role,
            department=department,
            mode=mode,
            enabled=enabled,
            version=existing_spec.version if existing_spec else "1.1.0",
            model_tier=model_tier,
            model_name=model_name,
            thinking_effort=thinking_effort,
            ephemeral=ephemeral,
            ephemeral_sprint_id=ephemeral_sprint_id,
            skills=skills_tuple,
            llm_backend=llm_backend,
            llm_endpoint=llm_endpoint,
            goal=goal,
            trigger_type=trigger_type,
            cron=cron,
            watch_globs=watch_globs,
            cooldown_seconds=cooldown_seconds,
            allowed_tools=tuple(base_tools),
            forbidden_paths=existing_spec.forbidden_paths if existing_spec else _DEFAULT_FORBIDDEN_PATHS,
            gate_thresholds=existing_spec.gate_thresholds if existing_spec else GateThresholds(),
            resource_limits=existing_spec.resource_limits if existing_spec else ResourceLimits(),
            instructions=instructions,
        )
        validate_markdown_note(rendered_manifest, check_banned_prose=False, field_name="bot manifest")
        with tempfile.TemporaryDirectory(prefix="bcb-spec-check-") as tmp_dir:
            tmp_root = Path(tmp_dir)
            tmp_md = tmp_root / f"{name}.md"
            tmp_md.write_text(rendered_manifest, encoding="utf-8")
            load_bot_spec(tmp_md, tmp_root)
    except (ActionError, BotSpecError, LintError, ValueError) as exc:
        return {"error": redact_secrets(str(exc))}

    manifest_sha256 = hashlib.sha256(rendered_manifest.encode("utf-8")).hexdigest()
    diff_detail = _unified_diff(prior_text, rendered_manifest, f".bots/{target_path.name}")

    now_dt = _utc_now(now)
    token_record: dict[str, Any] = {
        "proposal_id": "",
        "action": "upsert_bot",
        "repo_path": str(repo_root),
        "note": note,
        "bot_name": name,
        "enabled": enabled,
        "payload": dict(payload),
        "rendered_manifest": rendered_manifest,
        "manifest_sha256": manifest_sha256,
        "prior_manifest_sha256": prior_manifest_sha256,
    }
    try:
        approval_id, expires_dt = _mint_approval_token(bcb_dir, token_record, now_dt)
    except (ActionError, OSError, json.JSONDecodeError, locking.LockError) as exc:
        return {"error": f"Failed to update approval store: {exc}"}

    return {
        "approval_id": approval_id,
        "expires_at": _iso_utc(expires_dt),
        "proposal_id": "",
        "action": "upsert_bot",
        "preview": {
            "merge_ready": True,
            "rebase_status": "CLEAN",
            "dry_run_ok": True,
            "detail": diff_detail,
        },
    }


def preview_update_repo_config(
    repo_root: Path,
    bcb_dir: Path,
    payload: Mapping[str, Any] | None,
    *,
    note: str = "",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Validate `.bcb/config.yaml` update payload, bind `prior_config_sha256`, and mint 300s `approval_id`."""
    if not isinstance(payload, Mapping):
        return {"error": "update_repo_config requires a payload mapping."}
    extra_keys = sorted(set(payload.keys()) - ALLOWED_REPO_CONFIG_KEYS)
    if extra_keys:
        return {"error": f"Unexpected payload keys in update_repo_config: {', '.join(extra_keys)}"}

    cfg_path = bcb_dir / "config.yaml"
    try:
        if cfg_path.exists() or cfg_path.is_symlink():
            _assert_inside_dir(cfg_path, bcb_dir, label="config.yaml")
        _check_spec_history_paths(repo_root, bcb_dir)
    except ActionError as exc:
        return {"error": str(exc)}

    prior_config_sha256: str | None = None
    prior_text = ""
    existing_raw: dict[str, Any] = {}
    if cfg_path.exists():
        try:
            st = cfg_path.lstat()
            if st.st_size > 262_144:
                return {"error": "Existing .bcb/config.yaml exceeds 256 KiB limit."}
            prior_bytes = cfg_path.read_bytes()
            prior_config_sha256 = hashlib.sha256(prior_bytes).hexdigest()
            prior_text = normalize_line_breaks(prior_bytes.decode("utf-8"))
            loaded = yaml.safe_load(prior_text)
            if loaded is not None and not isinstance(loaded, dict):
                return {"error": "Existing .bcb/config.yaml must be a YAML mapping."}
            existing_raw = dict(loaded or {})
            existing_cfg = load_repo_config(cfg_path, repo_root=repo_root)
        except (OSError, UnicodeDecodeError, yaml.YAMLError, BotSpecError) as exc:
            return {"error": f"Unable to load existing .bcb/config.yaml: {redact_secrets(str(exc))}"}
    else:
        existing_cfg = RepoConfig()

    try:
        if "default_mode" in payload:
            dm = payload["default_mode"]
            if dm is not None and (not isinstance(dm, str) or dm not in VALID_MODES):
                raise ActionError("Field 'default_mode' must be 'semi', 'auto', or null.")
        else:
            dm = existing_cfg.default_mode

        if "default_model" in payload:
            raw_dmod = payload["default_model"]
            if raw_dmod is None or (isinstance(raw_dmod, str) and not raw_dmod.strip()):
                dmod: str | None = None
            else:
                dmod = validate_model_id(raw_dmod, field_name="default_model")
        else:
            dmod = existing_cfg.default_model

        if "default_thinking_effort" in payload:
            raw_deff = payload["default_thinking_effort"]
            if raw_deff is None or (isinstance(raw_deff, str) and not raw_deff.strip()):
                deff: str | None = None
            else:
                deff = validate_thinking_effort(raw_deff, field_name="default_thinking_effort")
        else:
            deff = existing_cfg.default_thinking_effort

        if "min_oracle_score" in payload:
            raw_score = payload["min_oracle_score"]
            if isinstance(raw_score, bool) or not isinstance(raw_score, (int, float)):
                raise ActionError("Field 'min_oracle_score' must be a finite number in [0.50, 1.00].")
            score_val = float(raw_score)
            if not math.isfinite(score_val) or not (0.50 <= score_val <= 1.00):
                raise ActionError("Field 'min_oracle_score' must be finite and in [0.50, 1.00].")
        else:
            score_val = existing_cfg.min_oracle_score

        if "test_command" in payload:
            test_cmd = _validate_cmd_argv(
                payload["test_command"], field_name="test_command", allow_empty=False
            )
        else:
            test_cmd = list(existing_cfg.test_command)

        if "lint_command" in payload:
            lint_cmd = _validate_cmd_argv(
                payload["lint_command"], field_name="lint_command", allow_empty=True
            )
        else:
            lint_cmd = list(existing_cfg.lint_command)

        if "model_tier_map" in payload:
            raw_tmap = payload["model_tier_map"]
            if raw_tmap is None:
                tier_map: dict[str, str] = {}
            elif isinstance(raw_tmap, Mapping):
                tier_map = {}
                for tk, tv in raw_tmap.items():
                    if not isinstance(tk, str) or tk not in VALID_TIERS:
                        raise ActionError(f"model_tier_map key '{tk}' must be one of {sorted(VALID_TIERS)}.")
                    if tv is None or (isinstance(tv, str) and not tv.strip()):
                        continue
                    tier_map[tk] = validate_model_id(tv, field_name=f"model_tier_map.{tk}")
            else:
                raise ActionError("Field 'model_tier_map' must be a mapping or null.")
        else:
            tier_map = dict(existing_cfg.model_tier_map)

        updated_cfg = dict(existing_raw)
        updated_cfg["version"] = existing_cfg.version
        updated_cfg["default_mode"] = dm
        if dmod is not None:
            updated_cfg["default_model"] = dmod
        else:
            updated_cfg.pop("default_model", None)
        if deff is not None:
            updated_cfg["default_thinking_effort"] = deff
        else:
            updated_cfg.pop("default_thinking_effort", None)
        if "worker_overrides" not in updated_cfg or updated_cfg["worker_overrides"] is None:
            updated_cfg["worker_overrides"] = dict(existing_cfg.worker_overrides)
        if tier_map:
            updated_cfg["model_tier_map"] = tier_map
        else:
            updated_cfg.pop("model_tier_map", None)

        oracle_sec = (
            dict(updated_cfg["oracle"]) if isinstance(updated_cfg.get("oracle"), dict) else {}
        )
        oracle_sec["test_command"] = test_cmd
        oracle_sec["lint_command"] = lint_cmd
        updated_cfg["oracle"] = oracle_sec

        judge_sec = (
            dict(updated_cfg["judge"]) if isinstance(updated_cfg.get("judge"), dict) else {}
        )
        judge_sec["min_oracle_score"] = round(score_val, 4)
        judge_sec.setdefault("borderline_critique_enabled", existing_cfg.borderline_critique_enabled)
        updated_cfg["judge"] = judge_sec

        if "intelligence" in payload:
            raw_intel = payload["intelligence"]
            if not isinstance(raw_intel, Mapping):
                raise ActionError("Field 'intelligence' must be a mapping.")
            extra_intel = sorted(set(raw_intel.keys()) - ALLOWED_REPO_INTELLIGENCE_KEYS)
            if extra_intel:
                raise ActionError(
                    f"Unexpected keys under intelligence: {', '.join(extra_intel)}"
                )
            for ik, iv in raw_intel.items():
                if type(iv) is not bool:
                    raise ActionError(f"Field 'intelligence.{ik}' must be a boolean.")
            intel_sec = (
                dict(updated_cfg["intelligence"])
                if isinstance(updated_cfg.get("intelligence"), dict)
                else {}
            )
            dec_sec = (
                dict(intel_sec["decision"])
                if isinstance(intel_sec.get("decision"), dict)
                else {}
            )
            mem_sec = (
                dict(intel_sec["memory"])
                if isinstance(intel_sec.get("memory"), dict)
                else {}
            )
            dec_changed = False
            mem_changed = False
            if "decision_enabled" in raw_intel:
                dec_sec["enabled"] = bool(raw_intel["decision_enabled"])
                dec_changed = True
            if "visual_qa_enabled" in raw_intel:
                dec_sec["visual_qa_enabled"] = bool(raw_intel["visual_qa_enabled"])
                dec_changed = True
            if "memory_enabled" in raw_intel:
                mem_sec["enabled"] = bool(raw_intel["memory_enabled"])
                mem_changed = True
            if dec_changed or dec_sec:
                dec_sec.setdefault("model", existing_cfg.intelligence.decision.model)
                dec_sec.setdefault("api_key_env", existing_cfg.intelligence.decision.api_key_env)
                intel_sec["decision"] = dec_sec
            if mem_changed or mem_sec:
                mem_sec.setdefault("model", existing_cfg.intelligence.memory.model)
                mem_sec.setdefault("api_key_env", existing_cfg.intelligence.memory.api_key_env)
                mem_sec.setdefault("dimensions", int(existing_cfg.intelligence.memory.dimensions))
                intel_sec["memory"] = mem_sec
            updated_cfg["intelligence"] = intel_sec

        if "handoff" in payload:
            raw_handoff = payload["handoff"]
            if not isinstance(raw_handoff, Mapping):
                raise ActionError("Field 'handoff' must be a mapping.")
            extra_h = sorted(set(raw_handoff.keys()) - ALLOWED_REPO_HANDOFF_KEYS)
            if extra_h:
                raise ActionError(f"Unexpected keys under handoff: {', '.join(extra_h)}")
            h_sec = dict(updated_cfg["handoff"]) if isinstance(updated_cfg.get("handoff"), dict) else {}
            if "mode" in raw_handoff:
                hm = raw_handoff["mode"]
                if not isinstance(hm, str) or hm.strip().lower() not in {"compact", "balanced", "full_file"}:
                    raise ActionError("Field 'handoff.mode' must be 'compact', 'balanced', or 'full_file'.")
                h_sec["mode"] = hm.strip().lower()
            updated_cfg["handoff"] = h_sec

        if "watchdog" in payload:
            raw_wd = payload["watchdog"]
            if not isinstance(raw_wd, Mapping):
                raise ActionError("Field 'watchdog' must be a mapping.")
            extra_wd = sorted(set(raw_wd.keys()) - ALLOWED_REPO_WATCHDOG_KEYS)
            if extra_wd:
                raise ActionError(f"Unexpected keys under watchdog: {', '.join(extra_wd)}")
            wd_sec = dict(updated_cfg["watchdog"]) if isinstance(updated_cfg.get("watchdog"), dict) else {}
            if "max_diff_loc_per_submit" in raw_wd:
                v_loc = raw_wd["max_diff_loc_per_submit"]
                if (
                    isinstance(v_loc, bool)
                    or not isinstance(v_loc, int)
                    or not (WATCHDOG_MIN_DIFF_LOC <= v_loc <= WATCHDOG_MAX_DIFF_LOC)
                ):
                    raise ActionError(
                        f"Field 'watchdog.max_diff_loc_per_submit' must be an integer in [{WATCHDOG_MIN_DIFF_LOC}, {WATCHDOG_MAX_DIFF_LOC}]."
                    )
                wd_sec["max_diff_loc_per_submit"] = v_loc
            if "max_changed_files_per_submit" in raw_wd:
                v_files = raw_wd["max_changed_files_per_submit"]
                if (
                    isinstance(v_files, bool)
                    or not isinstance(v_files, int)
                    or not (WATCHDOG_MIN_CHANGED_FILES <= v_files <= WATCHDOG_MAX_CHANGED_FILES)
                ):
                    raise ActionError(
                        f"Field 'watchdog.max_changed_files_per_submit' must be an integer in [{WATCHDOG_MIN_CHANGED_FILES}, {WATCHDOG_MAX_CHANGED_FILES}]."
                    )
                wd_sec["max_changed_files_per_submit"] = v_files
            updated_cfg["watchdog"] = wd_sec

        rendered_config = yaml.safe_dump(updated_cfg, sort_keys=False, allow_unicode=True)
        check_no_secrets(rendered_config, field_name="config.yaml")
        with tempfile.TemporaryDirectory(prefix="bcb-cfg-check-") as tmp_dir:
            tmp_cfg = Path(tmp_dir) / "config.yaml"
            tmp_cfg.write_text(rendered_config, encoding="utf-8")
            load_repo_config(tmp_cfg, repo_root=tmp_dir, index_repo_root=repo_root)
    except (ActionError, BotSpecError, LintError, yaml.YAMLError) as exc:
        return {"error": redact_secrets(str(exc))}

    config_sha256 = hashlib.sha256(rendered_config.encode("utf-8")).hexdigest()
    diff_detail = _unified_diff(prior_text, rendered_config, ".bcb/config.yaml")

    now_dt = _utc_now(now)
    token_record: dict[str, Any] = {
        "proposal_id": "",
        "action": "update_repo_config",
        "repo_path": str(repo_root),
        "note": note,
        "payload": dict(payload),
        "rendered_config": rendered_config,
        "config_sha256": config_sha256,
        "prior_config_sha256": prior_config_sha256,
    }
    try:
        approval_id, expires_dt = _mint_approval_token(bcb_dir, token_record, now_dt)
    except (ActionError, OSError, json.JSONDecodeError, locking.LockError) as exc:
        return {"error": f"Failed to update approval store: {exc}"}

    return {
        "approval_id": approval_id,
        "expires_at": _iso_utc(expires_dt),
        "proposal_id": "",
        "action": "update_repo_config",
        "preview": {
            "merge_ready": True,
            "rebase_status": "CLEAN",
            "dry_run_ok": True,
            "detail": diff_detail,
        },
    }


def _is_within_dir(child: Path, parent: Path) -> bool:
    """Return True if resolved `child` is inside or equal to resolved `parent`."""
    try:
        Path(os.path.realpath(child)).relative_to(Path(os.path.realpath(parent)))
        return True
    except ValueError:
        return False


def _resolve_queue_inbox_dir(repo_root: Path, bcb_dir: Path) -> tuple[Path, Path]:
    """Resolve safe `(inbox_dir, container_anchor)` matching `repo_root` without falling back to unrelated repos."""
    adapter = resolve_adapter(repo_root)
    repo_real = os.path.realpath(repo_root)
    targets = adapter.discover_workspaces()
    matched_target = next(
        (t for t in targets if os.path.realpath(t.repo_path) == repo_real),
        None,
    )
    if matched_target is None:
        local_eco_fn = getattr(adapter, "_discover_from_local_ecosystem_json", None)
        if callable(local_eco_fn):
            matched_target = next(
                (t for t in local_eco_fn() if os.path.realpath(t.repo_path) == repo_real),
                None,
            )
    if matched_target is not None:
        inbox_dir = adapter.resolve_inbox_dir(matched_target)
        raw_hub = getattr(matched_target, "hub_dir", None)
        if _is_within_dir(inbox_dir, repo_root):
            anchor = repo_root
        elif raw_hub:
            anchor = Path(raw_hub)
        else:
            anchor = repo_root
    else:
        inbox_dir = bcb_dir / "inbox"
        anchor = repo_root

    cur = inbox_dir
    anchor_real = os.path.realpath(anchor)
    while True:
        if cur.is_symlink():
            raise ActionError(f"Inbox path component must not be a symlink: {cur}")
        if os.path.realpath(cur) == anchor_real or cur.parent == cur:
            break
        cur = cur.parent
    return inbox_dir, anchor


def _build_queue_verdict(spec_obj: BotSpec, repo_cfg: RepoConfig) -> ActionVerdict:
    verdict = evaluate_action_verdict(spec_obj, repo_config=repo_cfg)
    merged_forbidden = tuple(dict.fromkeys([*verdict.forbidden_paths, *dispatcher.ALWAYS_FORBIDDEN_TASK_PATHS]))
    if merged_forbidden == verdict.forbidden_paths:
        return verdict
    from dataclasses import replace

    new_sha = compute_verdict_sha256(
        bot_name=verdict.bot_name,
        role=verdict.role,
        resolved_mode=verdict.resolved_mode,
        mode_source=verdict.mode_source,
        llm_backend=verdict.llm_backend,
        allowed_tools=verdict.allowed_tools,
        forbidden_paths=merged_forbidden,
        requires_pre_approval=verdict.requires_pre_approval,
        delivery=verdict.delivery,
        allow_test_edit=verdict.allow_test_edit,
    )
    new_hmac = _compute_verdict_hmac(
        bot_name=verdict.bot_name,
        role=verdict.role,
        resolved_mode=verdict.resolved_mode,
        mode_source=verdict.mode_source,
        llm_backend=verdict.llm_backend,
        allowed_tools=verdict.allowed_tools,
        forbidden_paths=merged_forbidden,
        requires_pre_approval=verdict.requires_pre_approval,
        delivery=verdict.delivery,
        allow_test_edit=verdict.allow_test_edit,
    )
    return replace(
        verdict,
        forbidden_paths=merged_forbidden,
        verdict_sha256=new_sha,
        verdict_hmac=new_hmac,
    )


def preview_queue_task(
    repo_root: Path,
    bcb_dir: Path,
    payload: Mapping[str, Any] | None,
    *,
    note: str = "",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Validate an on-demand task dispatch payload against verdict & guards and mint a 300s `approval_id`."""
    if not isinstance(payload, Mapping):
        return {"error": "queue_task requires a payload mapping."}
    extra_keys = sorted(set(payload.keys()) - ALLOWED_QUEUE_TASK_KEYS)
    if extra_keys:
        return {"error": f"Unexpected payload keys in queue_task: {', '.join(extra_keys)}"}

    raw_bot = payload.get("bot_name")
    if not isinstance(raw_bot, str) or not BOT_NAME_RE.match(raw_bot.strip()):
        return {"error": "Field 'bot_name' must match ^[a-z0-9][a-z0-9-]{0,63}$."}
    bot_name = raw_bot.strip()

    raw_run_now = payload.get("run_now", True)
    if type(raw_run_now) is not bool:
        return {"error": "Field 'run_now' must be a boolean."}
    run_now = raw_run_now

    bots_dir = repo_root / ".bots"
    try:
        _assert_inside_dir(bots_dir, repo_root, label=".bots")
        spec_path = _resolve_manifest_by_name(bots_dir, bot_name)
        if spec_path is None:
            return {"error": f"Bot manifest not found at .bots/{bot_name}.md."}
        _assert_inside_dir(spec_path, bots_dir, label=f".bots/{spec_path.name}")
        spec = load_bot_spec(spec_path, bots_dir)
        cfg_path = bcb_dir / "config.yaml"
        if cfg_path.exists() or cfg_path.is_symlink():
            _assert_inside_dir(cfg_path, bcb_dir, label="config.yaml")
        repo_cfg = load_repo_config(cfg_path, repo_root=repo_root)
    except (ActionError, BotSpecError, OSError) as exc:
        return {"error": redact_secrets(str(exc))}

    try:
        raw_goal = payload.get("goal")
        goal = _validate_single_line_text(raw_goal, field_name="goal", max_bytes=dispatcher.MAX_TASK_GOAL_BYTES)

        raw_body = payload.get("body", "")
        if raw_body is None:
            raw_body = ""
        if not isinstance(raw_body, str) or "\x00" in raw_body:
            raise ActionError("Field 'body' must be a string without null bytes.")
        body_text = normalize_line_breaks(raw_body).strip() or goal

        raw_files = payload.get("target_files") or []
        if not isinstance(raw_files, list) or not all(isinstance(f, str) for f in raw_files):
            raise ActionError("Field 'target_files' must be a list of relative file path strings.")
        target_files = [f.strip() for f in raw_files if f.strip()]

        verdict = _build_queue_verdict(spec, repo_cfg)

        ledger_path = bcb_dir / "bot-ledger.json"
        if ledger_path.exists() or ledger_path.is_symlink():
            _assert_inside_dir(ledger_path, bcb_dir, label="bot-ledger.json")
        ledger = (
            locking.read_json_locked(ledger_path, default=lambda: {"version": 1, "bots": {}})
            if ledger_path.exists()
            else {"version": 1, "bots": {}}
        )
        bot_key = _resolve_ledger_bot_key(repo_root, ledger, spec.name)
        pre_dec = stop_policy.check_pre_run_guards(bot_key, spec, ledger, now=now)
        if not pre_dec.allowed:
            raise ActionError(f"Bot '{spec.name}' cannot run right now ({pre_dec.status}: {pre_dec.reason}).")

        inbox_dir, _anchor = _resolve_queue_inbox_dir(repo_root, bcb_dir)

        now_dt = _utc_now(now)
        rand_hex = secrets.token_hex(2)
        stamp = now_dt.strftime("%Y%m%d-%H%M")
        filename = f"{bot_name[:58].rstrip('-')}-{rand_hex}-{stamp}.md"
        task_id = f"task-{bot_name[:40].rstrip('-')}-{rand_hex}-{stamp}"

        fm: dict[str, Any] = {
            "task_id": task_id,
            "target_bot": bot_name,
            "status": "approved",
            "goal": goal,
            "signal": "manual_task",
        }
        if target_files:
            fm["target_files"] = target_files
        fm_yaml = yaml.safe_dump(fm, sort_keys=False, allow_unicode=True).strip()
        rendered_task = f"---\n{fm_yaml}\n---\n\n{body_text}\n"
        validate_markdown_note(rendered_task, check_banned_prose=True, field_name="inbox task")

        with tempfile.TemporaryDirectory(prefix="bcb-task-check-") as tmp_dir:
            tmp_root = Path(tmp_dir)
            tmp_task = tmp_root / filename
            tmp_task.write_text(rendered_task, encoding="utf-8")
            parsed = dispatcher.parse_addressed_task(tmp_task, tmp_root)
            if parsed is None:
                raise ActionError(f"Generated task filename '{filename}' is invalid.")
            dispatcher.validate_task_against_verdict(parsed, verdict, repo_root)
    except (ActionError, ActionVerdictError, BotSpecError, dispatcher.TaskValidationError, LintError, ValueError) as exc:
        return {"error": redact_secrets(str(exc))}

    task_sha256 = hashlib.sha256(rendered_task.encode("utf-8")).hexdigest()
    diff_detail = _unified_diff("", rendered_task, f"inbox/{filename}")
    token_record: dict[str, Any] = {
        "proposal_id": "",
        "action": "queue_task",
        "repo_path": str(repo_root),
        "note": note,
        "bot_name": bot_name,
        "inbox_dir": str(inbox_dir),
        "filename": filename,
        "task_id": task_id,
        "rendered_task": rendered_task,
        "task_sha256": task_sha256,
        "manifest_sha256": spec.manifest_sha256,
        "verdict_sha256": verdict.verdict_sha256,
        "run_now": run_now,
    }
    try:
        approval_id, expires_dt = _mint_approval_token(bcb_dir, token_record, now_dt)
    except (ActionError, OSError, json.JSONDecodeError, locking.LockError) as exc:
        return {"error": f"Failed to update approval store: {exc}"}

    return {
        "approval_id": approval_id,
        "expires_at": _iso_utc(expires_dt),
        "proposal_id": "",
        "action": "queue_task",
        "preview": {
            "merge_ready": True,
            "rebase_status": "CLEAN",
            "dry_run_ok": True,
            "detail": diff_detail,
        },
    }


def preview_test_intelligence(
    repo_root: Path,
    bcb_dir: Path,
    payload: Mapping[str, Any] | None,
    *,
    note: str = "",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Run read-only live Decisions + Embeddings connection probe (`0` config writes, `0` key leaks)."""
    if payload is not None and not isinstance(payload, Mapping):
        return {"error": "test_intelligence requires a mapping or null payload."}
    if isinstance(payload, Mapping):
        extra_keys = sorted(set(payload.keys()) - ALLOWED_TEST_INTELLIGENCE_KEYS)
        if extra_keys:
            return {"error": f"Unexpected payload keys in test_intelligence: {', '.join(extra_keys)}"}
    cfg_path = bcb_dir / "config.yaml"
    try:
        if cfg_path.exists() or cfg_path.is_symlink():
            _assert_inside_dir(cfg_path, bcb_dir, label="config.yaml")
        repo_cfg = load_repo_config(cfg_path, repo_root=repo_root) if cfg_path.exists() else RepoConfig()
    except (ActionError, BotSpecError, OSError) as exc:
        return {"error": redact_secrets(str(exc))}

    from better_call_bot.intelligence import probe_intelligence_connection

    probe = probe_intelligence_connection(repo_cfg.intelligence)
    now_dt = _utc_now(now)
    token_record: dict[str, Any] = {
        "proposal_id": "",
        "action": "test_intelligence",
        "repo_path": str(repo_root),
        "note": note,
        "probe": probe,
    }
    try:
        approval_id, expires_dt = _mint_approval_token(bcb_dir, token_record, now_dt)
    except (ActionError, OSError, json.JSONDecodeError, locking.LockError) as exc:
        return {"error": redact_secrets(f"Failed to update approval store: {exc}")}

    return {
        "approval_id": approval_id,
        "expires_at": _iso_utc(expires_dt),
        "proposal_id": "",
        "action": "test_intelligence",
        "probe": probe,
        "preview": {
            "merge_ready": True,
            "rebase_status": "CLEAN",
            "dry_run_ok": bool(probe.get("ok")),
            "detail": redact_secrets(str(probe.get("detail") or "")),
        },
    }


def preview_index_memory(
    repo_root: Path,
    bcb_dir: Path,
    payload: Mapping[str, Any] | None,
    *,
    note: str = "",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Validate project memory indexing parameters and mint a 300s confirmation `approval_id`."""
    raw_payload: Mapping[str, Any] = {}
    if payload is not None:
        if not isinstance(payload, Mapping):
            return {"error": "index_memory requires a mapping or null payload."}
        raw_payload = payload
    extra_keys = sorted(set(raw_payload.keys()) - ALLOWED_INDEX_MEMORY_KEYS)
    if extra_keys:
        return {"error": f"Unexpected payload keys in index_memory: {', '.join(extra_keys)}"}
    all_repos = raw_payload.get("all_repos", False)
    if type(all_repos) is not bool:
        return {"error": "Field 'all_repos' must be a boolean."}

    cfg_path = bcb_dir / "config.yaml"
    try:
        if cfg_path.exists() or cfg_path.is_symlink():
            _assert_inside_dir(cfg_path, bcb_dir, label="config.yaml")
        repo_cfg = load_repo_config(cfg_path, repo_root=repo_root) if cfg_path.exists() else RepoConfig()
    except (ActionError, BotSpecError, OSError) as exc:
        return {"error": redact_secrets(str(exc))}

    mem_cfg = repo_cfg.intelligence.memory
    detail = (
        f"Ready to index workspace '{repo_root.name}' ({'all repos' if all_repos else 'current repo'}) "
        f"using {'live embeddings (' + mem_cfg.model + ')' if mem_cfg.enabled else '$0 local lexical FTS5'}."
    )
    now_dt = _utc_now(now)
    token_record: dict[str, Any] = {
        "proposal_id": "",
        "action": "index_memory",
        "repo_path": str(repo_root),
        "note": note,
        "all_repos": all_repos,
    }
    try:
        approval_id, expires_dt = _mint_approval_token(bcb_dir, token_record, now_dt)
    except (ActionError, OSError, json.JSONDecodeError, locking.LockError) as exc:
        return {"error": redact_secrets(f"Failed to update approval store: {exc}")}

    return {
        "approval_id": approval_id,
        "expires_at": _iso_utc(expires_dt),
        "proposal_id": "",
        "action": "index_memory",
        "preview": {
            "merge_ready": True,
            "rebase_status": "CLEAN",
            "dry_run_ok": True,
            "detail": detail,
        },
    }


def _confirm_test_intelligence(
    repo_root: Path,
    bcb_dir: Path,
    token: Mapping[str, Any],
) -> tuple[str, str | None, str]:
    cfg_path = bcb_dir / "config.yaml"
    if cfg_path.exists() or cfg_path.is_symlink():
        _assert_inside_dir(cfg_path, bcb_dir, label="config.yaml")
    repo_cfg = load_repo_config(cfg_path, repo_root=repo_root) if cfg_path.exists() else RepoConfig()
    from better_call_bot.intelligence import probe_intelligence_connection

    probe = probe_intelligence_connection(repo_cfg.intelligence)
    outcome = "ok" if probe.get("ok") else "error"
    return outcome, None, redact_secrets(str(probe.get("detail") or "Intelligence probe complete."))


def _confirm_index_memory(
    repo_root: Path,
    bcb_dir: Path,
    token: Mapping[str, Any],
) -> tuple[str, str | None, str]:
    cfg_path = bcb_dir / "config.yaml"
    if cfg_path.exists() or cfg_path.is_symlink():
        _assert_inside_dir(cfg_path, bcb_dir, label="config.yaml")
    repo_cfg = load_repo_config(cfg_path, repo_root=repo_root) if cfg_path.exists() else RepoConfig()
    from better_call_bot.intelligence import index_workspace_memory

    roots: list[Path] = [repo_root]
    if token.get("all_repos"):
        try:
            adapter = resolve_adapter(repo_root)
            discovered = [t.repo_path for t in adapter.discover_workspaces()]
            if discovered:
                roots = discovered
        except (ActionError, OSError, ValueError):
            roots = [repo_root]
    res = index_workspace_memory(
        roots,
        config=repo_cfg.intelligence.memory,
    )
    chunks = int(res.get("indexed_count", 0))
    mode = str(res.get("mode") or "lexical_only")
    emb = int(res.get("embedded_count", 0))
    idx_path = str(res.get("index_path") or "") or None
    detail = f"Indexed {chunks} memory chunk(s) (mode={mode}, embedded={emb})."
    return "ok", idx_path, redact_secrets(detail)


def preview_clear_stuck(
    repo_root: Path,
    bcb_dir: Path,
    payload: Mapping[str, Any] | None,
    *,
    note: str = "",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Validate clearing a `STUCK` bot lock in `.bcb/bot-ledger.json` and mint a 300s `approval_id`."""
    if not isinstance(payload, Mapping):
        return {"error": "clear_stuck requires a payload mapping."}
    extra_keys = sorted(set(payload.keys()) - ALLOWED_CLEAR_STUCK_KEYS)
    if extra_keys:
        return {"error": f"Unexpected payload keys in clear_stuck: {', '.join(extra_keys)}"}
    try:
        cleaned_key = _validate_bot_key(payload.get("bot_key"))  # type: ignore[arg-type]
    except ActionError as exc:
        return {"error": str(exc)}

    ledger_path = bcb_dir / "bot-ledger.json"
    if not ledger_path.exists():
        return {"error": f"No bot ledger found at {ledger_path}."}
    try:
        _assert_inside_dir(ledger_path, bcb_dir, label="bot-ledger.json")
        ledger = locking.read_json_locked(ledger_path, default=lambda: {"version": 1, "bots": {}})
    except (ActionError, OSError, json.JSONDecodeError, locking.LockError) as exc:
        return {"error": redact_secrets(str(exc))}

    bots = ledger.get("bots") if isinstance(ledger, Mapping) else None
    entry = bots.get(cleaned_key) if isinstance(bots, Mapping) else None
    if not isinstance(entry, Mapping):
        return {"error": f"Bot '{cleaned_key}' was not found in .bcb/bot-ledger.json."}
    if str(entry.get("status") or "").upper() != "STUCK" and entry.get("stage") != "stuck":
        return {"error": f"Bot '{cleaned_key}' is not currently STUCK."}

    now_dt = _utc_now(now)
    token_record: dict[str, Any] = {
        "proposal_id": "",
        "action": "clear_stuck",
        "repo_path": str(repo_root),
        "note": note,
        "bot_key": cleaned_key,
    }
    try:
        approval_id, expires_dt = _mint_approval_token(bcb_dir, token_record, now_dt)
    except (ActionError, OSError, json.JSONDecodeError, locking.LockError) as exc:
        return {"error": f"Failed to update approval store: {exc}"}

    return {
        "approval_id": approval_id,
        "expires_at": _iso_utc(expires_dt),
        "proposal_id": "",
        "action": "clear_stuck",
        "preview": {
            "merge_ready": True,
            "rebase_status": "CLEAN",
            "dry_run_ok": True,
            "detail": f"Reset STUCK lock and consecutive_failures counter for '{cleaned_key}' to idle.",
        },
    }


def preview_init_repo(
    repo_path: Path,
    bcb_dir: Path,
    payload: Mapping[str, Any] | None,
    *,
    note: str = "",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Dry-run initialization of `.bcb/`, `.bot-proposals/`, and non-existing starter `.bots/*.md` files."""
    if payload is None:
        raw_payload: Mapping[str, Any] = {}
    elif isinstance(payload, Mapping):
        raw_payload = payload
    else:
        return {"error": "init_repo payload must be a mapping or null."}

    extra_keys = sorted(set(raw_payload.keys()) - ALLOWED_INIT_REPO_KEYS)
    if extra_keys:
        return {"error": f"Unexpected payload keys in init_repo: {', '.join(extra_keys)}"}

    if not _is_git_repo(repo_path):
        return {"error": f"Cannot initialize BCB: '{repo_path}' is not a git repository worktree."}

    include_starter = raw_payload.get("include_starter_bots", True)
    if type(include_starter) is not bool:
        return {"error": "Field 'include_starter_bots' must be a boolean."}

    raw_test_cmd = raw_payload.get("test_command")
    try:
        if raw_test_cmd is not None:
            test_cmd = _validate_cmd_argv(raw_test_cmd, field_name="test_command", allow_empty=False)
        else:
            test_cmd = detect_default_test_command(repo_path)

        bots_dir = repo_path / ".bots"
        p_dir = _proposals_dir(repo_path)
        for label, d_path in ((".bcb", bcb_dir), (".bots", bots_dir), (".bot-proposals", p_dir)):
            if d_path.exists() or d_path.is_symlink():
                _assert_inside_dir(d_path, repo_path, label=label)
                if not d_path.is_dir():
                    raise ActionError(f"Invalid {label}: expected a directory.")

        cfg_path = bcb_dir / "config.yaml"
        if cfg_path.exists() or cfg_path.is_symlink():
            _assert_inside_dir(cfg_path, bcb_dir, label="config.yaml")
        ledger_path = bcb_dir / "bot-ledger.json"
        if ledger_path.exists() or ledger_path.is_symlink():
            _assert_inside_dir(ledger_path, bcb_dir, label="bot-ledger.json")

        existing_bot_names: set[str] = set()
        if bots_dir.is_dir():
            for md in sorted(bots_dir.glob("*.md")):
                if md.is_symlink():
                    raise ActionError(f"Invalid bot manifest '{md.name}': symlink is forbidden.")
                try:
                    existing_bot_names.add(load_bot_spec(md, bots_dir).name)
                except (BotSpecError, OSError):
                    existing_bot_names.add(md.stem)

        cfg_obj: dict[str, Any] = {
            "version": 1,
            "default_mode": "semi",
            "worker_overrides": {},
            "oracle": {
                "test_command": test_cmd,
                "lint_command": [],
            },
            "judge": {
                "min_oracle_score": 0.75,
                "borderline_critique_enabled": False,
            },
        }
        rendered_config = yaml.safe_dump(cfg_obj, sort_keys=False, allow_unicode=True)
        check_no_secrets(rendered_config, field_name="config.yaml")

        starter_files: dict[str, str] = {}
        planned_paths: list[str] = []
        if not cfg_path.exists():
            planned_paths.append(f"+ .bcb/config.yaml (test_command={json.dumps(test_cmd)})")
        if not ledger_path.exists():
            planned_paths.append("+ .bcb/bot-ledger.json")
        if not p_dir.exists():
            planned_paths.append("+ .bot-proposals/")

        if include_starter:
            for item in _STARTER_BOT_DEFS:
                b_name = item["name"]
                dest_md = bots_dir / f"{b_name}.md"
                if dest_md.exists() or dest_md.is_symlink() or b_name in existing_bot_names:
                    if dest_md.exists() or dest_md.is_symlink():
                        _assert_inside_dir(dest_md, bots_dir, label=f".bots/{b_name}.md")
                    continue
                rendered_md = _render_canonical_bot_manifest(
                    name=b_name,
                    role=item["role"],
                    department=item.get("department") or infer_department(b_name, item["role"]),
                    mode="semi",
                    enabled=True,
                    version="1.1.0",
                    model_tier=item["model_tier"],
                    model_name=default_model_for_bot(b_name, item["role"]),
                    thinking_effort=default_thinking_effort_for_bot(b_name, item["role"]),
                    llm_backend="ide",
                    llm_endpoint=None,
                    goal=item["goal"],
                    trigger_type="manual",
                    cron=None,
                    watch_globs=(),
                    cooldown_seconds=300,
                    allowed_tools=_DEFAULT_READONLY_TOOLS,
                    forbidden_paths=_DEFAULT_FORBIDDEN_PATHS,
                    gate_thresholds=GateThresholds(),
                    resource_limits=ResourceLimits(),
                    instructions=item["instructions"],
                )
                validate_markdown_note(rendered_md, check_banned_prose=False, field_name="bot manifest")
                starter_files[b_name] = rendered_md
                planned_paths.append(f"+ .bots/{b_name}.md ({item['role']}, semi/ide, enabled)")
    except (ActionError, LintError, ValueError, OSError, yaml.YAMLError) as exc:
        return {"error": redact_secrets(str(exc))}

    if not planned_paths:
        return {"error": "Repository already has .bcb/config.yaml, bot-ledger.json, and all starter bots."}

    now_dt = _utc_now(now)
    spec_payload = {
        "include_starter_bots": include_starter,
        "test_command": test_cmd,
        "rendered_config": rendered_config,
        "starter_files": starter_files,
    }
    init_sha256 = hashlib.sha256(
        json.dumps(spec_payload, sort_keys=True).encode("utf-8")
    ).hexdigest()
    token_record: dict[str, Any] = {
        "proposal_id": "",
        "action": "init_repo",
        "repo_path": str(repo_path),
        "note": note,
        "init_sha256": init_sha256,
        **spec_payload,
    }
    try:
        approval_id, expires_dt = _mint_approval_token(bcb_dir, token_record, now_dt)
    except (ActionError, OSError, json.JSONDecodeError, locking.LockError) as exc:
        return {"error": f"Failed to update approval store: {exc}"}

    detail_lines = [
        f"Initialize BCB workspace in {repo_path}",
        f"Detected test_command: {json.dumps(test_cmd)}",
        "",
        *planned_paths,
    ]
    return {
        "approval_id": approval_id,
        "expires_at": _iso_utc(expires_dt),
        "proposal_id": "",
        "action": "init_repo",
        "preview": {
            "merge_ready": True,
            "rebase_status": "CLEAN",
            "dry_run_ok": True,
            "detail": "\n".join(detail_lines),
        },
    }


def _confirm_init_repo(
    repo_root: Path,
    bcb_dir: Path,
    token: Mapping[str, Any],
) -> tuple[str, str | None, str]:
    if not _is_git_repo(repo_root):
        raise ActionError(f"Cannot initialize BCB: '{repo_root}' is not a git repository worktree.")
    include_starter = bool(token.get("include_starter_bots", True))
    test_cmd = token.get("test_command")
    rendered_config = token.get("rendered_config")
    starter_files = token.get("starter_files")
    expected_sha = token.get("init_sha256")
    if (
        not isinstance(test_cmd, list)
        or not isinstance(rendered_config, str)
        or not isinstance(starter_files, dict)
        or not isinstance(expected_sha, str)
    ):
        raise ActionError("Approval token is missing init_repo payload.")
    actual_sha = hashlib.sha256(
        json.dumps(
            {
                "include_starter_bots": include_starter,
                "test_command": test_cmd,
                "rendered_config": rendered_config,
                "starter_files": starter_files,
            },
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()
    if actual_sha != expected_sha:
        raise ActionError("Approval token init_repo digest mismatch.")

    bots_dir = repo_root / ".bots"
    p_dir = _proposals_dir(repo_root)
    for label, d_path in ((".bcb", bcb_dir), (".bots", bots_dir), (".bot-proposals", p_dir)):
        if d_path.exists() or d_path.is_symlink():
            _assert_inside_dir(d_path, repo_root, label=label)
        d_path.mkdir(parents=True, exist_ok=True)
        _assert_inside_dir(d_path, repo_root, label=label)

    created: list[str] = []
    cfg_path = bcb_dir / "config.yaml"
    with locking.AtomicFileLock(cfg_path):
        if cfg_path.is_symlink():
            raise ActionError("Invalid config.yaml: symlink is forbidden.")
        if not cfg_path.exists():
            check_no_secrets(rendered_config, field_name="config.yaml")
            bundler._atomic_write_text(cfg_path, rendered_config)
            created.append(".bcb/config.yaml")

    ledger_path = bcb_dir / "bot-ledger.json"
    if ledger_path.is_symlink():
        raise ActionError("Invalid bot-ledger.json: symlink is forbidden.")
    if not ledger_path.exists():
        locking.update_json_locked(
            ledger_path,
            lambda st: st if isinstance(st, dict) and isinstance(st.get("bots"), dict) else {"version": 1, "bots": {}},
            default_factory=lambda: {"version": 1, "bots": {}},
        )
        created.append(".bcb/bot-ledger.json")

    if include_starter:
        existing_names_live: set[str] = set()
        for md in sorted(bots_dir.glob("*.md")):
            if md.is_symlink():
                continue
            try:
                existing_names_live.add(load_bot_spec(md, bots_dir).name)
            except (BotSpecError, OSError):
                existing_names_live.add(md.stem)
        for raw_name, raw_md in sorted(starter_files.items()):
            name = str(raw_name).strip()
            if not BOT_NAME_RE.match(name) or not isinstance(raw_md, str):
                raise ActionError(f"Invalid starter bot '{raw_name}' in approval token.")
            dest_md = bots_dir / f"{name}.md"
            with locking.AtomicFileLock(bcb_dir / f".bot-config-{name}"):
                if dest_md.is_symlink():
                    raise ActionError(f"Invalid .bots/{name}.md: symlink is forbidden.")
                if dest_md.exists() or name in existing_names_live:
                    continue
                validate_markdown_note(raw_md, check_banned_prose=False, field_name="bot manifest")
                bundler._atomic_write_text(dest_md, raw_md)
                _sync_bot_enabled_ledger(bcb_dir, repo_root, name, True)
                created.append(f".bots/{name}.md")

    summary = ", ".join(created) if created else "directories ensured (no existing files overwritten)"
    return "ok", str(repo_root), f"Initialized BCB in {repo_root.name}: {summary}."


def preview_clean_orphans(
    repo_root: Path,
    bcb_dir: Path,
    payload: Mapping[str, Any] | None,
    *,
    note: str = "",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Dry-run orphan worktree/cache/run-dir cleanup and mint a single-use 300s `approval_id`."""
    if payload is not None:
        if not isinstance(payload, Mapping):
            return {"error": "clean_orphans requires an empty payload mapping."}
        extra = sorted(set(payload.keys()) - ALLOWED_CLEAN_ORPHANS_KEYS)
        if extra:
            return {"error": f"Unexpected payload keys in clean_orphans: {', '.join(extra)}"}
    try:
        res = worktree.clean_sprint_artifacts(
            repo_root,
            bcb_dir,
            locking.ProcessLeaseRegistry(bcb_dir / "leases.json"),
            dry_run=True,
        )
    except (worktree.WorktreeError, locking.LockError, OSError) as exc:
        code = getattr(exc, "code", None) or "clean_failed"
        return {"error": redact_secrets(str(exc)), "code": str(code)}
    wts = list(res.get("reclaimed_worktrees") or [])
    caches = list(res.get("removed_caches") or [])
    runs = list(res.get("removed_run_dirs") or [])
    detail = (
        f"Will remove {len(wts)} abandoned sandbox(es), {len(caches)} cache dir(s), "
        f"and {len(runs)} run folder(s). Active sprints stay protected."
    )
    now_dt = _utc_now(now)
    token_record: dict[str, Any] = {
        "proposal_id": "",
        "action": "clean_orphans",
        "repo_path": str(repo_root),
        "note": note,
        "worktree_count": len(wts),
        "cache_count": len(caches),
        "run_dir_count": len(runs),
    }
    try:
        approval_id, expires_dt = _mint_approval_token(bcb_dir, token_record, now_dt)
    except (ActionError, OSError, json.JSONDecodeError, locking.LockError) as exc:
        return {"error": redact_secrets(f"Failed to update approval store: {exc}")}
    return {
        "approval_id": approval_id,
        "expires_at": _iso_utc(expires_dt),
        "proposal_id": "",
        "action": "clean_orphans",
        "preview": {
            "merge_ready": True,
            "rebase_status": "CLEAN",
            "dry_run_ok": True,
            "detail": detail,
            "worktree_count": len(wts),
            "cache_count": len(caches),
            "run_dir_count": len(runs),
        },
    }


def _confirm_clean_orphans(
    repo_root: Path,
    bcb_dir: Path,
    token: Mapping[str, Any],
    *,
    extra_out: dict[str, Any] | None = None,
) -> tuple[str, str | None, str]:
    _ = token
    progress: dict[str, list[str]] = {"reclaimed_worktrees": [], "removed_caches": [], "removed_run_dirs": []}
    audit_warning: str | None = None
    try:
        res = worktree.clean_sprint_artifacts(
            repo_root,
            bcb_dir,
            locking.ProcessLeaseRegistry(bcb_dir / "leases.json"),
            dry_run=False,
            progress_out=progress,
        )
    except Exception:
        if extra_out is not None:
            extra_out["reclaimed_worktrees"] = list(progress["reclaimed_worktrees"])
            extra_out["removed_caches"] = list(progress["removed_caches"])
            extra_out["removed_run_dirs"] = list(progress["removed_run_dirs"])
        raise
    finally:
        if progress["reclaimed_worktrees"] or progress["removed_caches"] or progress["removed_run_dirs"]:
            try:
                _append_audit_event(
                    repo_root,
                    {
                        "ts": _iso_utc(_utc_now()),
                        "action": "sprint_clean",
                        "outcome": "cleaned",
                        "reclaimed_worktrees": list(progress["reclaimed_worktrees"]),
                        "removed_caches": list(progress["removed_caches"]),
                        "removed_run_dirs": list(progress["removed_run_dirs"]),
                        "detail": (
                            f"Pruned {len(progress['reclaimed_worktrees'])} sandbox(es), "
                            f"{len(progress['removed_caches'])} cache dir(s), "
                            f"and {len(progress['removed_run_dirs'])} run folder(s)."
                        ),
                    },
                )
            except Exception as audit_exc:
                audit_warning = redact_secrets(str(audit_exc))
                if extra_out is not None:
                    extra_out["audit_warning"] = audit_warning
    wts = list(res.get("reclaimed_worktrees") or [])
    caches = list(res.get("removed_caches") or [])
    runs = list(res.get("removed_run_dirs") or [])
    if extra_out is not None:
        extra_out["reclaimed_worktrees"] = wts
        extra_out["removed_caches"] = caches
        extra_out["removed_run_dirs"] = runs
        if audit_warning:
            extra_out["audit_warning"] = audit_warning
    detail = (
        f"Cleaned {len(wts)} abandoned sandbox(es), {len(caches)} cache dir(s), "
        f"and {len(runs)} run folder(s)."
    )
    if audit_warning:
        detail = f"{detail} (audit warning: {audit_warning})"
    return "ok", None, detail


def preview_action(
    proposal_id: str = "",
    action: str = "apply",
    repo_path: str | Path | None = None,
    note: str = "",
    payload: dict[str, Any] | None = None,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Validate proposal/config action, run dry-run checks, and mint a single-use 300s `approval_id`."""
    try:
        repo_root = resolve_safe_repo_path(repo_path)
    except ActionError as exc:
        return {"error": str(exc)}

    if action not in VALID_ACTIONS:
        return {"error": f"Invalid action '{action}'; expected one of {sorted(VALID_ACTIONS)}."}

    try:
        note_str = _validate_note(note)
    except (ActionError, LintError) as exc:
        return {"error": str(exc)}

    try:
        bcb_dir = _bcb_dir(repo_root)
    except ActionError as exc:
        return {"error": str(exc)}

    non_proposal_previews = {
        "upsert_bot": preview_upsert_bot,
        "update_repo_config": preview_update_repo_config,
        "queue_task": preview_queue_task,
        "clear_stuck": preview_clear_stuck,
        "init_repo": preview_init_repo,
        "test_intelligence": preview_test_intelligence,
        "index_memory": preview_index_memory,
        "clean_orphans": preview_clean_orphans,
    }
    handler = non_proposal_previews.get(action)
    if handler is not None:
        if not isinstance(proposal_id, str) or proposal_id.strip():
            return {"error": f"Action '{action}' requires an empty proposal_id."}
        return handler(repo_root, bcb_dir, payload, note=note_str, now=now)

    try:
        p_dir = _proposals_dir(repo_root)
        _root, bundle_dir = bundler._resolve_contained_bundle_dir(
            p_dir, proposal_id, label="proposal_id", must_exist=True
        )
    except (ActionError, bundler.BundleError, FileNotFoundError) as exc:
        return {"error": str(exc)}

    try:
        packet = _read_contained_json(bundle_dir, "state-packet.v1.json")
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ActionError) as exc:
        if action in ("dismiss", "revise"):
            packet = {}
        else:
            return {"error": redact_secrets(f"Malformed proposal state-packet: {exc}")}

    safe_id = bundle_dir.name
    rebase_status = str(packet.get("rebase_status") or "UNKNOWN")
    merge_ready = False
    dry_run_ok = False
    detail = ""
    bound_patch_sha: str | None = None
    bound_verdict_sha: str | None = None
    bound_branch_name: str | None = None
    bound_summary_sha: str | None = None

    if action in ("apply", "draft_pr"):
        try:
            branch = ""
            with locking.AtomicFileLock(p_dir / ".proposals"):
                verified = _verify_proposal_for_ui(bundle_dir)
                if verified.get("is_digest"):
                    return {
                        "error": (
                            f"Proposal '{safe_id}' is a read-only research digest and cannot be "
                            "applied or promoted to a Draft PR."
                        )
                    }
                verified_packet = verified["state_packet"]
                rebase_status = str(verified_packet.get("rebase_status") or rebase_status)
                bound_patch_sha = str(verified_packet.get("patch_sha256") or "")
                bound_verdict_sha = str(verified_packet.get("verdict_sha256") or "")
                if action == "draft_pr":
                    branch = _validate_draft_pr_branch(str(verified_packet.get("branch_name", "")))
                    bound_branch_name = branch
                    bound_summary_sha = hashlib.sha256(str(verified["summary"]).encode("utf-8")).hexdigest()
                else:
                    patch_path = _assert_inside_dir(
                        Path(verified["patch_path"]), bundle_dir, label="patch.diff"
                    )
                    dry_run_ok, detail = _dry_run_apply(repo_root, patch_path)
                    merge_ready = dry_run_ok and rebase_status == "CLEAN"
            if action == "draft_pr":
                has_gh = shutil.which("gh") is not None
                origin_proc = locking.run_noninteractive_subprocess(
                    ["git", "remote", "get-url", "origin"],
                    cwd=repo_root,
                    timeout=15.0,
                )
                has_origin = origin_proc.returncode == 0
                merge_ready = rebase_status == "CLEAN"
                dry_run_ok = True
                if has_gh and has_origin:
                    detail = f"Verified bundle; will push '{branch}' and run 'gh pr create --draft'."
                else:
                    detail = (
                        f"Verified bundle for '{branch}'; 'gh' or 'origin' unavailable, "
                        "will stage markdown Draft PR artifact in .bcb/pr-drafts/."
                    )
        except (
            bundler.BundleError,
            ActionError,
            OSError,
            UnicodeDecodeError,
            json.JSONDecodeError,
            locking.LockError,
        ) as exc:
            return {"error": redact_secrets(f"Verification failed for '{safe_id}': {exc}")}
    elif action == "revise":
        dry_run_ok = True
        detail = "Will record revision feedback and archive bundle to .bot-proposals/old/."
    else:  # dismiss
        dry_run_ok = True
        detail = "Will archive dismissed bundle to .bot-proposals/old/ (zero deletes)."

    now_dt = _utc_now(now)
    token_record: dict[str, Any] = {
        "proposal_id": bundle_dir.name,
        "action": action,
        "repo_path": str(repo_root),
        "note": note_str,
    }
    if bound_patch_sha is not None:
        token_record["patch_sha256"] = bound_patch_sha
    if bound_verdict_sha is not None:
        token_record["verdict_sha256"] = bound_verdict_sha
    if bound_branch_name is not None:
        token_record["branch_name"] = bound_branch_name
    if bound_summary_sha is not None:
        token_record["summary_sha256"] = bound_summary_sha

    try:
        approval_id, expires_dt = _mint_approval_token(bcb_dir, token_record, now_dt)
    except (ActionError, OSError, json.JSONDecodeError, locking.LockError) as exc:
        return {"error": f"Failed to update approval store: {exc}"}

    return {
        "approval_id": approval_id,
        "expires_at": _iso_utc(expires_dt),
        "proposal_id": bundle_dir.name,
        "action": action,
        "preview": {
            "merge_ready": bool(merge_ready),
            "rebase_status": rebase_status,
            "dry_run_ok": bool(dry_run_ok),
            "detail": detail,
        },
    }


def _settle_ledger_after_proposal_review(
    repo_root: Path,
    p_dir: Path,
    source_bot_name: str | None,
    *,
    action: str,
    proposal_id: str,
    now_dt: datetime | None = None,
) -> None:
    """Transition a finished proposal's source bot from `ready` -> `idle` (or next ready proposal) under lock."""
    if not source_bot_name:
        return
    ts = _utc_now(now_dt)
    bcb_dir = _bcb_dir(repo_root)
    try:
        ledger_path = bcb_dir / "bot-ledger.json"
        if (
            ledger_path.exists()
            and not ledger_path.is_symlink()
            and not bcb_dir.is_symlink()
            and not p_dir.is_symlink()
        ):
            lock_root = Path(os.path.realpath(p_dir)) if p_dir.exists() else p_dir
            with locking.AtomicFileLock(lock_root / ".proposals"):
                remaining_for_bot = [
                    p
                    for p in bundler.list_proposals(p_dir)
                    if isinstance(p, Mapping)
                    and str(p.get("bot_name") or "").strip() == source_bot_name
                    and (action != "draft_pr" or str(p.get("proposal_id") or "").strip() != proposal_id)
                ]
                if not remaining_for_bot:
                    for candidate_key in (f"{repo_root.name}::{source_bot_name}", source_bot_name):
                        stop_policy.transition_bot_stage_if_ready(
                            ledger_path,
                            candidate_key,
                            target_stage="idle",
                            stage_note=f"Returned to Bot Desks ({action})",
                            now=ts,
                        )
                else:
                    next_pid = str(remaining_for_bot[0].get("proposal_id") or "").strip() or None
                    for candidate_key in (f"{repo_root.name}::{source_bot_name}", source_bot_name):
                        stop_policy.transition_bot_stage_if_ready(
                            ledger_path,
                            candidate_key,
                            target_stage="ready",
                            active_task_id=next_pid,
                            stage_note=f"Ready: {next_pid}" if next_pid else "Ready for review",
                            now=ts,
                        )
    except (ActionError, OSError, ValueError, locking.LockError, bundler.BundleError):
        pass


def record_cli_review_resolution(
    repo_root: Path,
    p_dir: Path,
    source_bot_name: str | None,
    *,
    action: str,
    proposal_id: str,
    outcome: str = "ok",
    result_path: str | None = None,
    detail: str = "",
    note: str = "",
    now_dt: datetime | None = None,
) -> None:
    """Shared helper for CLI `bcb review`: settle ledger `ready -> idle` and append `.bcb/audit.jsonl`."""
    ts = _utc_now(now_dt)
    _settle_ledger_after_proposal_review(
        repo_root,
        p_dir,
        source_bot_name,
        action=action,
        proposal_id=proposal_id,
        now_dt=ts,
    )
    try:
        _append_audit_event(
            repo_root,
            {
                "timestamp": _iso_utc(ts),
                "event": "cli_review",
                "action": action,
                "proposal_id": proposal_id,
                "repo_path": str(repo_root),
                "outcome": outcome,
                "path": result_path,
                "detail": redact_secrets(detail),
                "note": redact_secrets(note) if note else "",
            },
        )
    except (ActionError, OSError, locking.LockError):
        pass


def create_draft_pr_or_fallback(
    repo_root: Path,
    proposals_dir: Path,
    proposal_id: str,
    *,
    note: str = "",
    expected_patch_sha256: str | None = None,
    expected_verdict_sha256: str | None = None,
    expected_branch_name: str | None = None,
    expected_summary_sha256: str | None = None,
) -> tuple[str, str, str]:
    """Attempt `git push` + `gh pr create --draft`, falling back cleanly to `.bcb/pr-drafts/<id>.md`."""
    note_str = _validate_note(note)
    p_root_probe, _ = bundler._resolve_contained_bundle_dir(
        proposals_dir, proposal_id, label="proposal_id", must_exist=False
    )
    with locking.AtomicFileLock(p_root_probe / ".proposals"):
        _root, bundle_dir = bundler._resolve_contained_bundle_dir(
            proposals_dir, proposal_id, label="proposal_id", must_exist=True
        )
        verified = _verify_proposal_for_ui(bundle_dir)
        if verified.get("is_digest"):
            raise bundler.BundleIntegrityError(
                f"Proposal '{proposal_id}' is a read-only research digest and cannot be promoted to a draft PR."
            )
        packet = verified["state_packet"]
        judge_data = verified["judge"]
        summary = str(verified["summary"])
        branch = _validate_draft_pr_branch(str(packet.get("branch_name", "")))
        safe_id = bundler._validate_bundle_id(bundle_dir.name, label="proposal_id")
        if expected_patch_sha256 is not None and packet.get("patch_sha256") != expected_patch_sha256:
            raise bundler.BundleIntegrityError(
                f"Bundle '{proposal_id}' patch_sha256 changed since preview (TOCTOU rejected)."
            )
        if expected_verdict_sha256 is not None and packet.get("verdict_sha256") != expected_verdict_sha256:
            raise bundler.BundleIntegrityError(
                f"Bundle '{proposal_id}' verdict_sha256 changed since preview (TOCTOU rejected)."
            )
        if expected_branch_name is not None and branch != expected_branch_name:
            raise bundler.BundleIntegrityError(
                f"Bundle '{proposal_id}' branch_name changed since preview (TOCTOU rejected)."
            )
        if expected_summary_sha256 is not None:
            actual_summary_sha = hashlib.sha256(summary.encode("utf-8")).hexdigest()
            if actual_summary_sha != expected_summary_sha256:
                raise bundler.BundleIntegrityError(
                    f"Bundle '{proposal_id}' summary.md changed since preview (TOCTOU rejected)."
                )

    q_score = _safe_float(judge_data.get("q_score", 0.0), field_name="q_score")
    files_touched = judge_data.get("files_touched") or []
    files_md = "\n".join(f"- `{f}`" for f in files_touched) if files_touched else "- (none recorded)"
    check_no_secrets(summary, field_name="proposal summary.md")
    safe_summary = redact_secrets(summary.strip())
    safe_note = redact_secrets(note_str.strip())
    note_section = f"\n## Operator Note\n\n{safe_note}\n" if safe_note else ""
    draft_md = redact_secrets(
        f"# Draft PR Artifact: {safe_id}\n\n"
        f"- **Branch:** `{branch}`\n"
        f"- **Bot:** `{packet.get('bot_name', '')}` (`{packet.get('role', '')}`)\n"
        f"- **Q Score:** `{q_score:.4f}`\n"
        f"- **Patch SHA-256:** `{packet.get('patch_sha256', '')}`\n\n"
        f"## Files Touched\n\n{files_md}\n"
        f"{note_section}\n"
        f"## Summary\n\n{safe_summary}\n\n"
        f"## Manual Promotion Commands\n\n"
        f"```bash\n"
        f"git push -u origin -- refs/heads/{branch}:refs/heads/{branch}\n"
        f"gh pr create --draft --head {branch} --title \"BCB: {safe_id}\"\n"
        f"```\n"
    )
    validate_markdown_note(draft_md, field_name="draft PR markdown")

    origin_proc = locking.run_noninteractive_subprocess(
        ["git", "remote", "get-url", "origin"],
        cwd=repo_root,
        timeout=15.0,
    )
    gh_bin = shutil.which("gh")
    pushed_branch = False
    gh_err = ""

    if gh_bin and origin_proc.returncode == 0:
        refspec = f"refs/heads/{branch}:refs/heads/{branch}"
        push_proc = locking.run_noninteractive_subprocess(
            ["git", "push", "-u", "origin", "--", refspec],
            cwd=repo_root,
            timeout=60.0,
        )
        if push_proc.returncode == 0:
            pushed_branch = True
            pr_body = (
                f"{safe_summary}\n\n## Operator Note\n\n{safe_note}"
                if safe_note
                else safe_summary
            )
            pr_proc = locking.run_noninteractive_subprocess(
                [
                    gh_bin,
                    "pr",
                    "create",
                    "--draft",
                    "--head",
                    branch,
                    "--title",
                    f"BCB: {safe_id}",
                    "--body",
                    pr_body,
                ],
                cwd=repo_root,
                timeout=60.0,
            )
            if pr_proc.returncode == 0:
                pr_url = pr_proc.stdout.strip() or branch
                return "ok", pr_url, f"Opened Draft PR via gh: {pr_url}"
            gh_err = redact_and_clip((pr_proc.stderr or pr_proc.stdout).strip(), 240)

    # Clean fallback: write lint-validated markdown draft artifact under .bcb/pr-drafts/
    bcb_dir = _bcb_dir(repo_root)
    drafts_dir = bcb_dir / "pr-drafts"
    if drafts_dir.exists() or drafts_dir.is_symlink():
        _assert_inside_dir(drafts_dir, bcb_dir, label="pr-drafts")
    drafts_dir.mkdir(parents=True, exist_ok=True)
    draft_path = drafts_dir / f"{safe_id}.md"
    _assert_inside_dir(draft_path, drafts_dir, label="pr_draft_md")
    bundler._atomic_write_text(draft_path, draft_md)
    extra = f" (pushed '{branch}', gh failed: {gh_err})" if pushed_branch and gh_err else " (gh/origin fallback)"
    return (
        "ok",
        str(draft_path),
        f"Staged local Draft PR artifact at {draft_path}{extra}.",
    )


def _mark_needs_rebase(proposals_dir: Path, bundle_dir: Path) -> None:
    p_real = Path(os.path.realpath(proposals_dir))
    with locking.AtomicFileLock(p_real / ".proposals"):
        packet_path = bundle_dir / "state-packet.v1.json"
        if packet_path.is_file() and not packet_path.is_symlink():
            try:
                packet = json.loads(packet_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                return
            if isinstance(packet, dict):
                packet["rebase_status"] = "NEEDS_REBASE"
                locking.atomic_write_json(packet_path, packet)


def _sync_bot_enabled_ledger(
    bcb_dir: Path,
    repo_root: Path,
    bot_name: str,
    enabled: bool,
) -> None:
    ledger_path = bcb_dir / "bot-ledger.json"
    if ledger_path.exists() or ledger_path.is_symlink():
        _assert_inside_dir(ledger_path, bcb_dir, label="bot-ledger.json")
    scoped_key = f"{repo_root.name}::{bot_name}"

    def _sync(state: Any) -> dict[str, Any]:
        if not isinstance(state, dict):
            state = {"version": 1, "bots": {}}
        bots = state.setdefault("bots", {})
        if not isinstance(bots, dict):
            bots = {}
            state["bots"] = bots
        raw_legacy = bots.pop(bot_name, None) if scoped_key not in bots and bot_name in bots else None
        base_entry = (
            dict(raw_legacy)
            if isinstance(raw_legacy, dict)
            else dict(bots.get(scoped_key) if isinstance(bots.get(scoped_key), dict) else {})
        )
        base_entry.setdefault("status", "idle")
        base_entry.setdefault("runs_today", 0)
        base_entry.setdefault("last_run_at", None)
        base_entry.setdefault("stage", "idle")
        base_entry.setdefault("stage_updated_at", None)
        base_entry.setdefault("active_task_id", None)
        base_entry["enabled"] = bool(enabled)
        bots[scoped_key] = base_entry
        if bot_name in bots and isinstance(bots[bot_name], dict):
            alt_entry = dict(bots[bot_name])
            alt_entry["enabled"] = bool(enabled)
            bots[bot_name] = alt_entry
        state["version"] = 1
        return state

    locking.update_json_locked(
        ledger_path,
        _sync,
        default_factory=lambda: {"version": 1, "bots": {}},
    )


def _archive_copy_to_old(
    target_path: Path,
    *,
    spec_history_old: Path,
    repo_root: Path,
    now_dt: datetime,
) -> Path:
    spec_history_old.mkdir(parents=True, exist_ok=True)
    stage_dir = Path(tempfile.mkdtemp(prefix=".archive-stage-", dir=str(target_path.parent)))
    try:
        staged = stage_dir / target_path.name
        shutil.copy2(target_path, staged)
        return archive_to_old(staged, old_dir=spec_history_old, root_dir=repo_root, now=now_dt)
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)


def _confirm_upsert_bot(
    repo_root: Path,
    bcb_dir: Path,
    token: Mapping[str, Any],
    *,
    now_dt: datetime,
) -> tuple[str, str | None, str]:
    bot_name = str(token.get("bot_name") or "").strip()
    if not BOT_NAME_RE.match(bot_name):
        raise ActionError(f"Invalid bot_name '{bot_name}' in approval token.")
    rendered_manifest = token.get("rendered_manifest")
    expected_manifest_sha = token.get("manifest_sha256")
    expected_prior_sha = token.get("prior_manifest_sha256")
    if not isinstance(rendered_manifest, str) or not isinstance(expected_manifest_sha, str):
        raise ActionError("Approval token is missing rendered manifest payload.")
    if hashlib.sha256(rendered_manifest.encode("utf-8")).hexdigest() != expected_manifest_sha:
        raise ActionError("Approval token manifest digest mismatch.")

    bots_dir = repo_root / ".bots"
    if bots_dir.exists() or bots_dir.is_symlink():
        _assert_inside_dir(bots_dir, repo_root, label=".bots")
    resolved_existing = (
        _resolve_manifest_by_name(bots_dir, bot_name)
        if bots_dir.is_dir() and not bots_dir.is_symlink()
        else None
    )
    target_path = resolved_existing if resolved_existing is not None else (bots_dir / f"{bot_name}.md")
    if target_path.exists() or target_path.is_symlink():
        _assert_inside_dir(target_path, bots_dir, label=f".bots/{target_path.name}")
    spec_history_old = _check_spec_history_paths(repo_root, bcb_dir)

    validate_markdown_note(rendered_manifest, check_banned_prose=False, field_name="bot manifest")
    with tempfile.TemporaryDirectory(prefix="bcb-spec-confirm-") as tmp_dir:
        tmp_root = Path(tmp_dir)
        tmp_md = tmp_root / f"{bot_name}.md"
        tmp_md.write_text(rendered_manifest, encoding="utf-8")
        validated_spec = load_bot_spec(tmp_md, tmp_root)

    lock_base = bcb_dir / f".bot-config-{bot_name}"
    with locking.AtomicFileLock(lock_base):
        if bots_dir.is_symlink():
            raise ActionError("Invalid .bots directory: symlink is forbidden.")
        bots_dir.mkdir(parents=True, exist_ok=True)
        _assert_inside_dir(bots_dir, repo_root, label=".bots")
        locked_existing = _resolve_manifest_by_name(bots_dir, bot_name)
        target_path = locked_existing if locked_existing is not None else (bots_dir / f"{bot_name}.md")
        if target_path.exists() or target_path.is_symlink():
            _assert_inside_dir(target_path, bots_dir, label=f".bots/{target_path.name}")
        if target_path.exists():
            actual_prior_sha = hashlib.sha256(target_path.read_bytes()).hexdigest()
            if expected_prior_sha != actual_prior_sha:
                raise ActionError(
                    f"Manifest '.bots/{target_path.name}' changed since preview (TOCTOU rejected)."
                )
            _archive_copy_to_old(
                target_path,
                spec_history_old=spec_history_old,
                repo_root=repo_root,
                now_dt=now_dt,
            )
        elif expected_prior_sha is not None:
            raise ActionError(
                f"Manifest '.bots/{target_path.name}' disappeared since preview (TOCTOU rejected)."
            )
        bundler._atomic_write_text(target_path, rendered_manifest)

    _sync_bot_enabled_ledger(bcb_dir, repo_root, bot_name, validated_spec.enabled)
    return (
        "ok",
        str(target_path),
        f"Saved bot manifest '.bots/{target_path.name}' (enabled={validated_spec.enabled}).",
    )


def _confirm_update_repo_config(
    repo_root: Path,
    bcb_dir: Path,
    token: Mapping[str, Any],
    *,
    now_dt: datetime,
) -> tuple[str, str | None, str]:
    rendered_config = token.get("rendered_config")
    expected_cfg_sha = token.get("config_sha256")
    expected_prior_sha = token.get("prior_config_sha256")
    if not isinstance(rendered_config, str) or not isinstance(expected_cfg_sha, str):
        raise ActionError("Approval token is missing rendered config payload.")
    if hashlib.sha256(rendered_config.encode("utf-8")).hexdigest() != expected_cfg_sha:
        raise ActionError("Approval token config digest mismatch.")

    cfg_path = bcb_dir / "config.yaml"
    if cfg_path.exists() or cfg_path.is_symlink():
        _assert_inside_dir(cfg_path, bcb_dir, label="config.yaml")
    spec_history_old = _check_spec_history_paths(repo_root, bcb_dir)

    check_no_secrets(rendered_config, field_name="config.yaml")
    with tempfile.TemporaryDirectory(prefix="bcb-cfg-confirm-") as tmp_dir:
        tmp_cfg = Path(tmp_dir) / "config.yaml"
        tmp_cfg.write_text(rendered_config, encoding="utf-8")
        load_repo_config(tmp_cfg, repo_root=tmp_dir, index_repo_root=repo_root)

    with locking.AtomicFileLock(cfg_path):
        if bcb_dir.is_symlink():
            raise ActionError("Invalid .bcb directory: symlink is forbidden.")
        bcb_dir.mkdir(parents=True, exist_ok=True)
        _assert_inside_dir(bcb_dir, repo_root, label=".bcb")
        if cfg_path.exists() or cfg_path.is_symlink():
            _assert_inside_dir(cfg_path, bcb_dir, label="config.yaml")
        if cfg_path.exists():
            if cfg_path.lstat().st_size > 262_144:
                raise ActionError("Repo config '.bcb/config.yaml' exceeds 256 KiB limit.")
            actual_prior_sha = hashlib.sha256(cfg_path.read_bytes()).hexdigest()
            if expected_prior_sha != actual_prior_sha:
                raise ActionError("Repo config '.bcb/config.yaml' changed since preview (TOCTOU rejected).")
            _archive_copy_to_old(
                cfg_path,
                spec_history_old=spec_history_old,
                repo_root=repo_root,
                now_dt=now_dt,
            )
        elif expected_prior_sha is not None:
            raise ActionError("Repo config '.bcb/config.yaml' disappeared since preview (TOCTOU rejected).")
        bundler._atomic_write_text(cfg_path, rendered_config)

    return "ok", str(cfg_path), "Updated workspace configuration at .bcb/config.yaml."


def _resolve_manifest_by_name(bots_dir: Path, bot_name: str) -> Path | None:
    direct = bots_dir / f"{bot_name}.md"
    if direct.exists() and not direct.is_symlink() and direct.is_file():
        return direct
    if not bots_dir.is_dir() or bots_dir.is_symlink():
        return None
    for md in sorted(bots_dir.glob("*.md")):
        if md.is_symlink() or not md.is_file():
            continue
        try:
            spec_obj = load_bot_spec(md, bots_dir)
        except (BotSpecError, OSError):
            continue
        if spec_obj.name == bot_name:
            return md
    return None


def _resolve_ledger_bot_key(repo_root: Path, ledger: Mapping[str, Any], bot_name: str) -> str:
    scoped = f"{repo_root.name}::{bot_name}"
    bots_map = ledger.get("bots") if isinstance(ledger, Mapping) else None
    if isinstance(bots_map, Mapping):
        if scoped in bots_map:
            return scoped
        if bot_name in bots_map:
            return bot_name
    return scoped


def _spawn_detached_inbox_worker(repo_root: Path, bot_name: str) -> None:
    """Spawn non-interactive `bcb run <bot> --from-inbox` detached with `-P` / `PYTHONSAFEPATH=1`."""
    child_env = dict(os.environ)
    child_env["PYTHONSAFEPATH"] = "1"
    proc = subprocess.Popen(
        [sys.executable, "-P", "-m", "better_call_bot.cli", "run", bot_name, "--from-inbox", "--repo", str(repo_root)],
        cwd=str(repo_root),
        env=child_env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        shell=False,
    )
    threading.Thread(target=proc.wait, daemon=True).start()


def _confirm_queue_task(
    repo_root: Path,
    bcb_dir: Path,
    token: Mapping[str, Any],
    *,
    now_dt: datetime | None = None,
) -> tuple[str, str | None, str]:
    bot_name = str(token.get("bot_name") or "").strip()
    if not BOT_NAME_RE.match(bot_name):
        raise ActionError(f"Invalid bot_name '{bot_name}' in approval token.")
    rendered_task = token.get("rendered_task")
    expected_task_sha = token.get("task_sha256")
    expected_manifest_sha = token.get("manifest_sha256")
    expected_verdict_sha = token.get("verdict_sha256")
    inbox_dir_raw = token.get("inbox_dir")
    filename = token.get("filename")
    task_id = str(token.get("task_id") or "")
    run_now = bool(token.get("run_now", False))
    if (
        not isinstance(rendered_task, str)
        or not isinstance(expected_task_sha, str)
        or not isinstance(expected_manifest_sha, str)
        or not isinstance(expected_verdict_sha, str)
        or not isinstance(inbox_dir_raw, str)
        or not isinstance(filename, str)
    ):
        raise ActionError("Approval token is missing queue_task fields.")
    if hashlib.sha256(rendered_task.encode("utf-8")).hexdigest() != expected_task_sha:
        raise ActionError("Approval token task digest mismatch.")
    if not dispatcher.TASK_FILENAME_RE.match(filename):
        raise ActionError(f"Invalid task filename '{filename}' in approval token.")

    bots_dir = repo_root / ".bots"
    _assert_inside_dir(bots_dir, repo_root, label=".bots")
    spec_path = _resolve_manifest_by_name(bots_dir, bot_name)
    if spec_path is None or spec_path.is_symlink():
        raise ActionError(f"Bot manifest '.bots/{bot_name}.md' missing or invalid (TOCTOU rejected).")
    _assert_inside_dir(spec_path, bots_dir, label=f".bots/{spec_path.name}")
    if not spec_path.is_file():
        raise ActionError(f"Bot manifest '.bots/{bot_name}.md' missing since preview (TOCTOU rejected).")
    spec_obj = load_bot_spec(spec_path, bots_dir)
    if spec_obj.manifest_sha256 != expected_manifest_sha:
        raise ActionError(f"Bot manifest '.bots/{bot_name}.md' changed since preview (TOCTOU rejected).")

    cfg_path = bcb_dir / "config.yaml"
    if cfg_path.exists() or cfg_path.is_symlink():
        _assert_inside_dir(cfg_path, bcb_dir, label="config.yaml")
    repo_cfg = load_repo_config(cfg_path, repo_root=repo_root)
    verdict = _build_queue_verdict(spec_obj, repo_cfg)
    if verdict.verdict_sha256 != expected_verdict_sha:
        raise ActionError("Workspace config or ActionVerdict changed since preview (TOCTOU rejected).")

    ledger_path = bcb_dir / "bot-ledger.json"
    if ledger_path.exists() or ledger_path.is_symlink():
        _assert_inside_dir(ledger_path, bcb_dir, label="bot-ledger.json")
    ledger = (
        locking.read_json_locked(ledger_path, default=lambda: {"version": 1, "bots": {}})
        if ledger_path.exists()
        else {"version": 1, "bots": {}}
    )
    bot_key = _resolve_ledger_bot_key(repo_root, ledger, spec_obj.name)
    pre_dec = stop_policy.check_pre_run_guards(bot_key, spec_obj, ledger, now=now_dt)
    if not pre_dec.allowed:
        raise ActionError(f"Bot '{spec_obj.name}' cannot run right now ({pre_dec.status}: {pre_dec.reason}).")

    inbox_dir, anchor = _resolve_queue_inbox_dir(repo_root, bcb_dir)
    if os.path.realpath(inbox_dir) != os.path.realpath(inbox_dir_raw) or str(inbox_dir) != inbox_dir_raw:
        raise ActionError("Inbox path changed since preview (TOCTOU rejected).")
    validate_markdown_note(rendered_task, check_banned_prose=True, field_name="inbox task")

    inbox_dir.mkdir(parents=True, exist_ok=True)
    _assert_inside_dir(inbox_dir, anchor, label="inbox")
    target_path = inbox_dir / filename
    if target_path.exists() or target_path.is_symlink():
        raise ActionError(f"Task file already exists or is a symlink: {target_path}")
    _assert_inside_dir(target_path, inbox_dir, label=f"inbox/{filename}")
    bundler._atomic_write_text(target_path, rendered_task)

    spawned = False
    if run_now and _is_git_repo(repo_root):
        try:
            _spawn_detached_inbox_worker(repo_root, bot_name)
            spawned = True
        except OSError:
            spawned = False

    suffix = " and started background worker" if spawned else ""
    return "ok", str(target_path), f"Queued inbox task '{task_id}' for '{bot_name}'{suffix}."


def _confirm_clear_stuck(
    repo_root: Path,
    bcb_dir: Path,
    token: Mapping[str, Any],
    *,
    now_dt: datetime,
) -> tuple[str, str | None, str]:
    bot_key = _validate_bot_key(token.get("bot_key"))  # type: ignore[arg-type]
    ledger_path = bcb_dir / "bot-ledger.json"
    if not ledger_path.exists():
        raise ActionError(f"No bot ledger found at {ledger_path}.")
    _assert_inside_dir(ledger_path, bcb_dir, label="bot-ledger.json")
    _, cleared = stop_policy.clear_stuck_bot(ledger_path, bot_key, now=now_dt)
    if not cleared:
        raise ActionError(f"Bot '{bot_key}' is not STUCK in ledger.")
    return "ok", str(ledger_path), f"Cleared STUCK lock for '{bot_key}'."


def confirm_action(
    approval_id: str,
    repo_path: str | Path | None = None,
    *,
    proposal_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Atomically consume single-use 300s `approval_id`, execute bound action, and append `audit.jsonl`."""
    if not isinstance(approval_id, str) or not approval_id.strip() or any(c.isspace() for c in approval_id):
        return {"error": "invalid_or_expired_approval_id"}

    try:
        repo_root = resolve_safe_repo_path(repo_path)
        bcb_dir = _bcb_dir(repo_root)
        p_dir = _proposals_dir(repo_root)
    except ActionError:
        return {"error": "invalid_or_expired_approval_id"}

    now_dt = _utc_now(now)
    try:
        token = _consume_approval_token(
            bcb_dir,
            approval_id,
            repo_root,
            proposal_id=proposal_id,
            allowed_actions=VALID_ACTIONS,
            now_dt=now_dt,
        )
    except (ActionError, OSError, json.JSONDecodeError, locking.LockError):
        return {"error": "invalid_or_expired_approval_id"}

    if token is None:
        return {"error": "invalid_or_expired_approval_id"}

    proposal_id = str(token.get("proposal_id") or "")
    action = str(token.get("action") or "")
    note = str(token.get("note") or "")

    outcome = "error"
    result_path: str | None = None
    detail = ""
    extra_out: dict[str, Any] = {}

    try:
        note = _validate_note(note)
        if action == "upsert_bot":
            outcome, result_path, detail = _confirm_upsert_bot(repo_root, bcb_dir, token, now_dt=now_dt)
        elif action == "update_repo_config":
            outcome, result_path, detail = _confirm_update_repo_config(
                repo_root, bcb_dir, token, now_dt=now_dt
            )
        elif action == "queue_task":
            outcome, result_path, detail = _confirm_queue_task(repo_root, bcb_dir, token, now_dt=now_dt)
        elif action == "clear_stuck":
            outcome, result_path, detail = _confirm_clear_stuck(repo_root, bcb_dir, token, now_dt=now_dt)
        elif action == "init_repo":
            outcome, result_path, detail = _confirm_init_repo(repo_root, bcb_dir, token)
        elif action == "test_intelligence":
            outcome, result_path, detail = _confirm_test_intelligence(repo_root, bcb_dir, token)
        elif action == "index_memory":
            outcome, result_path, detail = _confirm_index_memory(repo_root, bcb_dir, token)
        elif action == "clean_orphans":
            outcome, result_path, detail = _confirm_clean_orphans(
                repo_root, bcb_dir, token, extra_out=extra_out
            )
        else:
            source_bot_name: str | None = None
            try:
                _, b_dir_pre = bundler._resolve_contained_bundle_dir(
                    p_dir, proposal_id, label="proposal_id", must_exist=True
                )
                pkt_pre = b_dir_pre / "state-packet.v1.json"
                if pkt_pre.is_file() and not pkt_pre.is_symlink():
                    raw_pkt = json.loads(pkt_pre.read_bytes().decode("utf-8"))
                    if isinstance(raw_pkt, Mapping):
                        raw_bn = raw_pkt.get("bot_name")
                        if isinstance(raw_bn, str) and raw_bn.strip():
                            source_bot_name = raw_bn.strip()
            except (bundler.BundleError, OSError, UnicodeDecodeError, json.JSONDecodeError):
                source_bot_name = None

            expected_patch_sha: str | None = None
            expected_verdict_sha: str | None = None
            expected_branch_name: str | None = None
            expected_summary_sha: str | None = None
            if action in ("apply", "draft_pr"):
                expected_patch_sha_raw = token.get("patch_sha256")
                expected_verdict_sha_raw = token.get("verdict_sha256")
                if not isinstance(expected_patch_sha_raw, str) or not expected_patch_sha_raw:
                    raise bundler.BundleIntegrityError(
                        f"Bundle '{proposal_id}' patch_sha256 changed since preview (TOCTOU rejected)."
                    )
                if not isinstance(expected_verdict_sha_raw, str) or not expected_verdict_sha_raw:
                    raise bundler.BundleIntegrityError(
                        f"Bundle '{proposal_id}' verdict_sha256 changed since preview (TOCTOU rejected)."
                    )
                expected_patch_sha = expected_patch_sha_raw
                expected_verdict_sha = expected_verdict_sha_raw
                if action == "draft_pr":
                    expected_branch_raw = token.get("branch_name")
                    expected_summary_raw = token.get("summary_sha256")
                    if not isinstance(expected_branch_raw, str) or not expected_branch_raw:
                        raise bundler.BundleIntegrityError(
                            f"Bundle '{proposal_id}' branch_name changed since preview (TOCTOU rejected)."
                        )
                    if not isinstance(expected_summary_raw, str) or not expected_summary_raw:
                        raise bundler.BundleIntegrityError(
                            f"Bundle '{proposal_id}' summary.md changed since preview (TOCTOU rejected)."
                        )
                    expected_branch_name = expected_branch_raw
                    expected_summary_sha = expected_summary_raw
            if action == "apply":
                try:
                    dest = bundler.apply_proposal_bundle(
                        repo_root,
                        p_dir,
                        proposal_id,
                        expected_patch_sha256=expected_patch_sha,
                        expected_verdict_sha256=expected_verdict_sha,
                    )
                    head_proc = locking.run_noninteractive_subprocess(
                        ["git", "rev-parse", "--short", "HEAD"],
                        cwd=repo_root,
                        timeout=10.0,
                    )
                    short_sha = head_proc.stdout.strip() if head_proc.returncode == 0 else ""
                    outcome = "ok"
                    result_path = str(dest)
                    if short_sha:
                        detail = f"Applied '{proposal_id}' as commit {short_sha} (undo: git reset --hard HEAD~1) and archived to {dest}."
                    else:
                        detail = f"Applied '{proposal_id}' via git am --3way and archived to {dest}."
                except bundler.BundleApplyError as exc:
                    _root_b, bundle_dir = bundler._resolve_contained_bundle_dir(
                        p_dir, proposal_id, label="proposal_id", must_exist=True
                    )
                    _mark_needs_rebase(p_dir, bundle_dir)
                    outcome = "error"
                    result_path = None
                    detail = str(exc)
            elif action == "draft_pr":
                outcome, result_path, detail = create_draft_pr_or_fallback(
                    repo_root,
                    p_dir,
                    proposal_id,
                    note=note,
                    expected_patch_sha256=expected_patch_sha,
                    expected_verdict_sha256=expected_verdict_sha,
                    expected_branch_name=expected_branch_name,
                    expected_summary_sha256=expected_summary_sha,
                )
            elif action == "revise":
                dest = bundler.dismiss_proposal_bundle(
                    p_dir,
                    proposal_id,
                    reason="revision_requested",
                    revision_note=note or "Please revise per desk feedback.",
                )
                outcome = "ok"
                result_path = str(dest)
                detail = f"Revision requested for '{proposal_id}'; archived to {dest}."
            elif action == "dismiss":
                dest = bundler.dismiss_proposal_bundle(
                    p_dir,
                    proposal_id,
                    reason=note or "dismissed",
                )
                outcome = "ok"
                result_path = str(dest)
                detail = f"Dismissed '{proposal_id}'; archived to {dest}."
            else:
                outcome = "error"
                detail = f"Unsupported action '{action}'."

            if outcome == "ok" and action in ("apply", "draft_pr", "revise", "dismiss") and source_bot_name:
                _settle_ledger_after_proposal_review(
                    repo_root,
                    p_dir,
                    source_bot_name,
                    action=action,
                    proposal_id=proposal_id,
                    now_dt=now_dt,
                )
    except (
        bundler.BundleError,
        BotSpecError,
        LintError,
        ActionError,
        ValueError,
        sqlite3.Error,
        FileNotFoundError,
        OSError,
        UnicodeDecodeError,
        json.JSONDecodeError,
        locking.LockError,
        worktree.WorktreeError,
    ) as exc:
        outcome = "error"
        result_path = None
        detail = redact_secrets(str(exc))

    detail = redact_secrets(detail)

    audit_record: dict[str, Any] = {
        "timestamp": _iso_utc(now_dt),
        "event": "confirm_action",
        "action": action,
        "proposal_id": proposal_id,
        "approval_id": approval_id,
        "repo_path": str(repo_root),
        "outcome": outcome,
        "path": result_path,
        "detail": detail,
        "note": note,
    }
    if action in ("upsert_bot", "queue_task") and token.get("bot_name"):
        audit_record["bot_name"] = str(token["bot_name"])
    if action == "clear_stuck" and token.get("bot_key"):
        audit_record["bot_key"] = str(token["bot_key"])
    try:
        _append_audit_event(repo_root, audit_record)
    except (ActionError, OSError, locking.LockError):
        pass

    resp: dict[str, Any] = {
        "outcome": outcome,
        "action": action,
        "proposal_id": proposal_id,
        "path": result_path,
        "detail": detail,
    }
    if extra_out:
        resp.update(extra_out)
    return resp


def toggle_bot(
    bot_key: str,
    enabled: bool,
    repo_path: str | Path | None = None,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Atomically enable/disable a bot in `.bcb/bot-ledger.json` and log to `.bcb/audit.jsonl`."""
    try:
        repo_root = resolve_safe_repo_path(repo_path)
        cleaned_key = _validate_bot_key(bot_key)
        bcb_dir = _bcb_dir(repo_root)
    except ActionError as exc:
        return {"error": str(exc)}

    ledger_path = bcb_dir / "bot-ledger.json"
    if ledger_path.exists() or ledger_path.is_symlink():
        try:
            _assert_inside_dir(ledger_path, bcb_dir, label="bot-ledger.json")
        except ActionError as exc:
            return {"error": str(exc)}

    flag = bool(enabled)
    if flag:
        bot_name = cleaned_key.rsplit("::", 1)[-1]
        bots_dir = repo_root / ".bots"
        if bots_dir.is_symlink():
            return {"error": "Invalid .bots directory: symlink is forbidden."}
        if BOT_NAME_RE.match(bot_name):
            manifest_path: Path | None = bots_dir / f"{bot_name}.md"
            if not (manifest_path.exists() or manifest_path.is_symlink()):
                manifest_path = None
                if bots_dir.is_dir():
                    for md in sorted(bots_dir.glob("*.md")):
                        if md.is_symlink():
                            continue
                        try:
                            cand_spec = load_bot_spec(md, bots_dir)
                        except (BotSpecError, OSError):
                            continue
                        if cand_spec.name == bot_name:
                            manifest_path = md
                            break
            if manifest_path is not None:
                try:
                    spec = load_bot_spec(manifest_path, bots_dir)
                except (BotSpecError, OSError) as exc:
                    return {
                        "error": f"Cannot enable '{bot_name}': invalid manifest {manifest_path.name} ({exc})."
                    }
                if not spec.enabled:
                    return {
                        "error": (
                            f"Bot '{bot_name}' has enabled: false in {manifest_path.name}; "
                            "use Configure (upsert_bot) to enable it."
                        )
                    }

    def _toggle(state: Any) -> dict[str, Any]:
        if not isinstance(state, dict):
            state = {"version": 1, "bots": {}}
        bots = state.setdefault("bots", {})
        if not isinstance(bots, dict):
            bots = {}
            state["bots"] = bots
        entry = dict(bots.get(cleaned_key) or {})
        entry.setdefault("status", "idle")
        entry.setdefault("runs_today", 0)
        entry.setdefault("last_run_at", None)
        entry["enabled"] = flag
        bots[cleaned_key] = entry
        if "::" not in cleaned_key:
            scoped = f"{repo_root.name}::{cleaned_key}"
            scoped_entry = dict(bots.get(scoped) or {})
            scoped_entry.setdefault("status", "idle")
            scoped_entry.setdefault("runs_today", 0)
            scoped_entry.setdefault("last_run_at", None)
            scoped_entry["enabled"] = flag
            bots[scoped] = scoped_entry
        state["version"] = 1
        return state

    try:
        locking.update_json_locked(
            ledger_path,
            _toggle,
            default_factory=lambda: {"version": 1, "bots": {}},
        )
    except (OSError, json.JSONDecodeError, locking.LockError) as exc:
        return {"error": f"Failed to update bot-ledger.json: {exc}"}

    try:
        _append_audit_event(
            repo_root,
            {
                "timestamp": _iso_utc(_utc_now(now)),
                "event": "toggle_bot",
                "action": "toggle_bot",
                "bot_key": cleaned_key,
                "enabled": flag,
                "repo_path": str(repo_root),
                "outcome": "ok",
                "detail": f"Set bot '{cleaned_key}' enabled={flag}.",
            },
        )
    except (ActionError, OSError, locking.LockError):
        pass

    return {"bot_key": cleaned_key, "enabled": flag}


def get_audit_log(
    limit: int = 50,
    repo_path: str | Path | None = None,
) -> dict[str, Any]:
    """Return up to `limit` (clamped to `1..200`) newest-first audit entries from `.bcb/audit.jsonl`."""
    repo_root = resolve_safe_repo_path(repo_path)
    clamped = max(1, min(200, int(limit)))
    bcb_dir = _bcb_dir(repo_root)
    audit_path = bcb_dir / "audit.jsonl"
    if audit_path.is_symlink():
        raise ActionError("Invalid .bcb/audit.jsonl: symlink is forbidden.")
    if not audit_path.exists():
        return {"entries": []}
    _assert_inside_dir(audit_path, bcb_dir, label="audit.jsonl")

    entries: deque[dict[str, Any]] = deque(maxlen=clamped)
    with locking.AtomicFileLock(audit_path):
        if audit_path.is_symlink():
            raise ActionError("Invalid .bcb/audit.jsonl: symlink is forbidden.")
        if audit_path.is_file():
            fd = os.open(audit_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            with os.fdopen(fd, "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    stripped = line.strip()
                    if not stripped:
                        continue
                    try:
                        item = json.loads(stripped)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(item, dict):
                        entries.append(item)

    return {"entries": list(reversed(entries))}


def _select_workspace_target(
    adapter: Any,
    repo_root: Path,
    target_slug: str | None = None,
) -> Any | None:
    targets = adapter.discover_workspaces()
    if target_slug is not None:
        for t in targets:
            if t.slug == target_slug:
                return t
        return None
    for t in targets:
        if Path(os.path.realpath(t.repo_path)) == repo_root:
            return t
    return None


def preview_notebook_stage(
    title: str,
    markdown: str,
    repo_path: str | Path | None = None,
    *,
    adapter_mode: Literal["auto", "standalone", "ecosystem"] = "auto",
    registry_path: Path | None = None,
    target_slug: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Validate notebook source markdown and mint a single-use 300s `approval_id`."""
    from better_call_bot.adapters.base import resolve_adapter, validate_draft_title

    try:
        repo_root = resolve_safe_repo_path(repo_path)
        bcb_dir = _bcb_dir(repo_root)
    except ActionError as exc:
        return {"error": str(exc)}

    try:
        safe_title = validate_draft_title(title)
        validate_markdown_note(
            safe_title,
            max_bytes=1024,
            check_banned_prose=True,
            field_name="title",
        )
        validate_markdown_note(
            markdown,
            max_bytes=204_800,
            check_banned_prose=True,
            field_name="notebook_source",
        )
    except LintError as exc:
        return {"error": str(exc)}

    try:
        adapter = resolve_adapter(repo_root, mode=adapter_mode, registry_path=registry_path)
    except (ValueError, LintError) as exc:
        return {"error": str(exc)}

    target = _select_workspace_target(adapter, repo_root, target_slug=target_slug)
    notebook_id = target.notebook_id if target is not None else None
    resolved_slug = target.slug if target is not None else target_slug
    dry_run_ok = adapter.name == "ecosystem" and bool(notebook_id)
    if adapter.name != "ecosystem":
        detail = "Standalone mode active: notebook staging is unavailable."
    elif target is None:
        detail = "No matching workspace target discovered in projects registry."
    elif not notebook_id:
        detail = f"Workspace '{resolved_slug}' has no notebook_id configured."
    else:
        detail = f"Ready to stage '{safe_title}' into notebook '{notebook_id}' via notebook-mcp-proxy."

    now_dt = _utc_now(now)
    markdown_sha = hashlib.sha256(markdown.encode("utf-8")).hexdigest()
    token_record: dict[str, Any] = {
        "action": "stage_notebook_source",
        "repo_path": str(repo_root),
        "adapter_mode": adapter.name,
        "target_slug": resolved_slug,
        "notebook_id": notebook_id,
        "title": safe_title,
        "markdown": markdown,
        "markdown_sha256": markdown_sha,
    }
    try:
        approval_id, expires_dt = _mint_approval_token(bcb_dir, token_record, now_dt)
    except (ActionError, OSError, json.JSONDecodeError, locking.LockError) as exc:
        return {"error": f"Failed to update approval store: {exc}"}

    return {
        "approval_id": approval_id,
        "expires_at": _iso_utc(expires_dt),
        "action": "stage_notebook_source",
        "title": safe_title,
        "notebook_id": notebook_id,
        "preview": {
            "dry_run_ok": dry_run_ok,
            "adapter": adapter.name,
            "detail": detail,
        },
    }


def confirm_notebook_stage(
    approval_id: str,
    repo_path: str | Path | None = None,
    *,
    markdown: str | None = None,
    proxy_command: Sequence[str] | None = None,
    registry_path: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Consume single-use 300s `approval_id`, stage notebook source, and record audit entry."""
    from better_call_bot.adapters.base import resolve_adapter, validate_draft_title

    if not isinstance(approval_id, str) or not approval_id.strip() or any(c.isspace() for c in approval_id):
        return {"error": "invalid_or_expired_approval_id"}

    try:
        repo_root = resolve_safe_repo_path(repo_path)
        bcb_dir = _bcb_dir(repo_root)
    except ActionError:
        return {"error": "invalid_or_expired_approval_id"}

    now_dt = _utc_now(now)
    try:
        token = _consume_approval_token(
            bcb_dir,
            approval_id,
            repo_root,
            allowed_actions={"stage_notebook_source"},
            now_dt=now_dt,
        )
    except (ActionError, OSError, json.JSONDecodeError, locking.LockError):
        return {"error": "invalid_or_expired_approval_id"}

    if token is None:
        return {"error": "invalid_or_expired_approval_id"}

    title = str(token.get("title") or "")
    staged_md = token.get("markdown") if markdown is None else markdown
    expected_sha = str(token.get("markdown_sha256") or "")
    expected_notebook_id = token.get("notebook_id")
    expected_slug = token.get("target_slug")

    outcome = "error"
    detail = ""
    stage_res: dict[str, Any] = {}

    try:
        safe_title = validate_draft_title(title)
        validate_markdown_note(
            safe_title,
            max_bytes=1024,
            check_banned_prose=True,
            field_name="title",
        )
        if not isinstance(staged_md, str):
            raise ActionError("Approved notebook markdown payload missing.")
        actual_sha = hashlib.sha256(staged_md.encode("utf-8")).hexdigest()
        if actual_sha != expected_sha:
            raise ActionError("Notebook markdown changed since preview (TOCTOU rejected).")

        validate_markdown_note(
            staged_md,
            max_bytes=204_800,
            check_banned_prose=True,
            field_name="notebook_source",
        )
        mode_raw = token.get("adapter_mode")
        mode: Literal["auto", "standalone", "ecosystem"] = (
            mode_raw if mode_raw in ("auto", "standalone", "ecosystem") else "auto"
        )
        adapter = resolve_adapter(repo_root, mode=mode, registry_path=registry_path)
        target = _select_workspace_target(
            adapter,
            repo_root,
            target_slug=str(expected_slug) if isinstance(expected_slug, str) else None,
        )
        if target is None:
            raise ActionError("Target workspace no longer available during confirmation.")
        if isinstance(expected_slug, str) and target.slug != expected_slug:
            raise ActionError("Target workspace slug changed since preview (TOCTOU rejected).")
        if (
            not isinstance(expected_notebook_id, str)
            or not expected_notebook_id.strip()
            or target.notebook_id != expected_notebook_id
        ):
            raise ActionError("Notebook ID changed since preview (TOCTOU rejected).")

        if adapter.name == "ecosystem":
            stage_res = adapter.stage_notebook_source(
                target,
                safe_title,
                staged_md,
                confirmed=True,
                proxy_command=proxy_command,
            )
        else:
            stage_res = adapter.stage_notebook_source(
                target,
                safe_title,
                staged_md,
                confirmed=True,
            )
        if stage_res.get("staged") is True:
            outcome = "ok"
            dedup = " (deduplicated)" if stage_res.get("deduplicated") else ""
            detail = f"Staged notebook source '{safe_title}'{dedup} into notebook '{target.notebook_id}'."
        else:
            outcome = "error"
            detail = str(stage_res.get("error") or "Notebook staging failed.")
    except (ActionError, LintError, ValueError, OSError) as exc:
        outcome = "error"
        detail = str(exc)
        stage_res = {"staged": False, "error": detail}

    try:
        _append_audit_event(
            repo_root,
            {
                "timestamp": _iso_utc(now_dt),
                "event": "confirm_notebook_stage",
                "action": "stage_notebook_source",
                "approval_id": approval_id,
                "title": title,
                "notebook_id": token.get("notebook_id"),
                "repo_path": str(repo_root),
                "outcome": outcome,
                "detail": detail,
            },
        )
    except (ActionError, OSError, locking.LockError):
        pass

    return {
        "outcome": outcome,
        "action": "stage_notebook_source",
        "approval_id": approval_id,
        "title": title,
        "result": stage_res,
        "detail": detail,
    }
