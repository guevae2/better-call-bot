"""Phase 3 backend actions: Morning Review state, 2-step approval tokens, and audit log."""

from __future__ import annotations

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
import subprocess
import tempfile
from typing import Any, Literal
import yaml

from better_call_bot import scheduler
from better_call_bot.gates import stop_policy
from better_call_bot.gates.judge import ROLE_CRITICALITY
from better_call_bot.linter import (
    LintError,
    archive_to_old,
    check_no_banned_prose,
    check_no_secrets,
    normalize_line_breaks,
    redact_secrets,
    validate_markdown_note,
)
from better_call_bot.spec import (
    BOT_NAME_RE,
    VALID_BACKENDS,
    VALID_MODES,
    VALID_ROLES,
    VALID_TIERS,
    VALID_TRIGGER_TYPES,
    BotSpec,
    BotSpecError,
    GateThresholds,
    RepoConfig,
    ResourceLimits,
    load_bot_spec,
    load_repo_config,
    validate_backend_config,
)
from better_call_bot.storage import bundler, locking, worktree

APPROVAL_TTL_SECONDS = 300
MAX_NOTE_BYTES = 8192
VALID_ACTIONS = frozenset(
    {"apply", "draft_pr", "revise", "dismiss", "upsert_bot", "update_repo_config"}
)
VALID_TABS = frozenset({"morning_review", "fleet", "workshop", "history"})
VALID_WORKSHOP_THEMES = frozenset({"studio", "skyship", "island", "cyber"})
ALLOWED_UPSERT_BOT_KEYS = frozenset(
    {
        "name",
        "role",
        "mode",
        "llm_backend",
        "llm_endpoint",
        "model_tier",
        "goal",
        "instructions",
        "trigger_type",
        "cron",
        "cooldown_seconds",
        "enabled",
        "create_only",
    }
)
ALLOWED_REPO_CONFIG_KEYS = frozenset(
    {"default_mode", "min_oracle_score", "test_command", "lint_command"}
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
        "active_tab": "morning_review",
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
        active_tab = "morning_review"
    selected_repo = raw.get("selected_repo")
    if selected_repo is not None and (not isinstance(selected_repo, str) or not selected_repo.strip()):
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
    if selected_repo is not None:
        if not isinstance(selected_repo, str) or not selected_repo.strip():
            raise ActionError("Invalid selected_repo: must be a non-empty path or None.")
        resolve_safe_repo_path(selected_repo)
    if expanded_id is not None:
        if not isinstance(expanded_id, str) or not expanded_id.strip():
            raise ActionError("Invalid expanded_id: must be a non-empty proposal_id or None.")
        expanded_id = bundler._validate_bundle_id(expanded_id, label="expanded_id")

    cleaned_role = (filter_role or "all").strip() or "all"
    path = _get_ui_state_path(ui_state_path)
    if path.is_symlink():
        raise ActionError(f"Invalid ui_state_path '{path}': symlink is forbidden.")
    payload = {
        "selected_repo": selected_repo,
        "active_tab": active_tab,
        "expanded_id": expanded_id,
        "filter_role": cleaned_role,
        "workshop_theme": workshop_theme,
    }
    with locking.AtomicFileLock(path):
        locking.atomic_write_json(path, payload)
    return {"saved": True}


def _read_contained_text(bundle_dir: Path, filename: str) -> str:
    path = bundle_dir / filename
    _assert_inside_dir(path, bundle_dir, label=filename)
    if not path.is_file():
        return ""
    return path.read_text(encoding="utf-8", errors="replace")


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
            exceptions.append({"kind": "integrity", "source": entry.name, "detail": str(exc)})
            continue

        if not packet and not patch_diff:
            continue

        proposal_id = entry.name
        integrity_error: str | None = None
        try:
            _verify_proposal_for_ui(entry)
        except (bundler.BundleError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            integrity_error = str(exc)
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
                integrity_error = f"Malformed judge.json in '{proposal_id}': {exc}"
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
                "summary": summary,
                "patch_diff": patch_diff,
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
) -> list[dict[str, Any]]:
    bots_by_key: dict[str, dict[str, Any]] = {}
    failure_sig_by_key: dict[str, str | None] = {}
    spec_mtime_by_key: dict[str, datetime] = {}
    ledger_path = bcb_dir / "bot-ledger.json"
    now_dt = _utc_now(now)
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

                    if stage in stop_policy.ACTIVE_BOT_STAGES:
                        stale_by_age = True
                        if stage_updated_at is not None:
                            try:
                                updated_dt = stop_policy._parse_iso(stage_updated_at)
                                stale_by_age = (now_dt - updated_dt).total_seconds() > 120.0
                            except ValueError:
                                stale_by_age = True
                        if not _has_active_live_lease() and stale_by_age:
                            stage = "stuck" if status == "STUCK" else "idle"
                            active_task_id = None

                    bots_by_key[str(key)] = {
                        "bot_key": str(key),
                        "enabled": enabled,
                        "status": status,
                        "runs_today": runs_today,
                        "last_run_at": str(last_run) if isinstance(last_run, str) else None,
                        "stage": stage,
                        "stage_updated_at": stage_updated_at,
                        "active_task_id": active_task_id,
                    }
                    raw_sig = entry.get("last_failure_sig")
                    failure_sig_by_key[str(key)] = (
                        str(raw_sig).strip()
                        if raw_sig is not None and str(raw_sig).strip()
                        else None
                    )
                    if status == "STUCK":
                        sig = entry.get("last_failure_sig")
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
                    "status": "idle",
                    "runs_today": 0,
                    "last_run_at": None,
                    "stage": "idle",
                    "stage_updated_at": None,
                    "active_task_id": None,
                }
            bots_by_key[target_key].update(
                {
                    "enabled": bool(bots_by_key[target_key]["enabled"] and spec.enabled),
                    "name": spec.name,
                    "role": spec.role,
                    "mode": spec.mode,
                    "llm_backend": spec.llm_backend,
                    "llm_endpoint": spec.llm_endpoint,
                    "model_tier": spec.model_tier,
                    "goal": spec.goal,
                    "instructions": spec.instructions,
                    "trigger_type": spec.trigger.type,
                    "cron": spec.trigger.cron,
                    "cooldown_seconds": spec.trigger.cooldown_seconds,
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
            exc_detail = stuck_detail_by_source.get(key) or (
                stuck_detail_by_source.get(bot_name) if bot_name else None
            )
            if sig and (not exc_detail or len(exc_detail) > 140):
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
        result.append(bot)
    return result


def _repo_config_summary(cfg: RepoConfig) -> dict[str, Any]:
    return {
        "default_mode": cfg.default_mode,
        "min_oracle_score": cfg.min_oracle_score,
        "test_command": list(cfg.test_command),
        "lint_command": list(cfg.lint_command),
    }


def get_dashboard_state(
    repo_path: str | Path | None = None,
    *,
    run_conflict_tagger: bool = True,
    ui_state_path: str | Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Return full Morning Review dashboard state matching the locked backend/UI JSON contract."""
    repo_root = resolve_safe_repo_path(repo_path)
    ui_state = load_ui_state(ui_state_path=ui_state_path)
    exceptions: list[dict[str, str]] = []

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
        }

    bcb_dir = _bcb_dir(repo_root)
    p_dir = _proposals_dir(repo_root)

    cfg_path = bcb_dir / "config.yaml"
    if cfg_path.is_symlink():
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
    elif run_conflict_tagger and p_dir.is_dir() and _has_git_head(repo_root):
        has_symlink_entry = any(entry.is_symlink() for entry in p_dir.iterdir())
        if not has_symlink_entry:
            try:
                worktree.tag_proposal_conflicts(repo_root, p_dir)
            except (worktree.WorktreeError, OSError, UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError) as exc:
                exceptions.append(
                    {
                        "kind": "source_unavailable",
                        "source": "conflict_tagger",
                        "detail": str(exc),
                    }
                )

    proposals = _scan_proposals(repo_root, p_dir, exceptions)
    bots = _scan_bots_and_exceptions(
        repo_root, bcb_dir, exceptions, proposals=proposals, now=now
    )

    return {
        "repo_path": str(repo_root),
        "proposals": proposals,
        "exceptions": exceptions,
        "bots": bots,
        "ui_state": ui_state,
        "repo_config": _repo_config_summary(repo_cfg),
    }


def _append_audit_event(repo_root: Path, record: dict[str, Any]) -> None:
    bcb_dir = _bcb_dir(repo_root)
    audit_path = bcb_dir / "audit.jsonl"
    if audit_path.exists() or audit_path.is_symlink():
        _assert_inside_dir(audit_path, bcb_dir, label="audit.jsonl")
    sanitized = dict(record)
    for field in ("note", "detail"):
        val = sanitized.get(field)
        if isinstance(val, str) and val:
            sanitized[field] = redact_secrets(val)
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
    return False, f"Dry-run apply check failed: {detail}"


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
    return cleaned


def _render_canonical_bot_manifest(
    *,
    name: str,
    role: str,
    mode: str,
    enabled: bool,
    version: str,
    model_tier: str,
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
        "mode": mode,
        "enabled": enabled,
        "version": version,
        "model_tier": model_tier,
        "llm_backend": llm_backend,
    }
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
        target_path = bots_dir / f"{name}.md"
        if target_path.exists() or target_path.is_symlink():
            _assert_inside_dir(target_path, bots_dir, label=f".bots/{name}.md")
        _check_spec_history_paths(repo_root, bcb_dir)
    except ActionError as exc:
        return {"error": str(exc)}

    if create_only and target_path.exists():
        return {"error": f"Bot '{name}' already exists at .bots/{name}.md (create_only=True)."}

    existing_spec: BotSpec | None = None
    prior_manifest_sha256: str | None = None
    prior_text = ""
    if target_path.exists():
        try:
            prior_bytes = target_path.read_bytes()
            prior_manifest_sha256 = hashlib.sha256(prior_bytes).hexdigest()
            prior_text = normalize_line_breaks(prior_bytes.decode("utf-8"))
            existing_spec = load_bot_spec(target_path, bots_dir)
        except (OSError, UnicodeDecodeError, BotSpecError) as exc:
            return {"error": f"Unable to read existing manifest '.bots/{name}.md': {exc}"}

    try:
        role = payload["role"] if "role" in payload else (existing_spec.role if existing_spec else None)
        if not isinstance(role, str) or role not in VALID_ROLES:
            raise ActionError(f"Field 'role' must be one of {sorted(VALID_ROLES)}.")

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
        if mode == "semi" or role == "project_researcher":
            base_tools = [t for t in base_tools if t != "write_worktree_file"]
            if not base_tools:
                base_tools = list(_DEFAULT_READONLY_TOOLS)
        elif mode == "auto" and "write_worktree_file" not in base_tools:
            base_tools.append("write_worktree_file")

        rendered_manifest = _render_canonical_bot_manifest(
            name=name,
            role=role,
            mode=mode,
            enabled=enabled,
            version=existing_spec.version if existing_spec else "1.1.0",
            model_tier=model_tier,
            llm_backend=llm_backend,
            llm_endpoint=llm_endpoint,
            goal=goal,
            trigger_type=trigger_type,
            cron=cron,
            watch_globs=existing_spec.trigger.watch_globs if existing_spec else (),
            cooldown_seconds=cooldown_seconds,
            allowed_tools=tuple(base_tools),
            forbidden_paths=existing_spec.forbidden_paths if existing_spec else _DEFAULT_FORBIDDEN_PATHS,
            gate_thresholds=existing_spec.gate_thresholds if existing_spec else GateThresholds(),
            resource_limits=existing_spec.resource_limits if existing_spec else ResourceLimits(),
            instructions=instructions,
        )
        validate_markdown_note(rendered_manifest, check_banned_prose=True, field_name="bot manifest")
        with tempfile.TemporaryDirectory(prefix="bcb-spec-check-") as tmp_dir:
            tmp_root = Path(tmp_dir)
            tmp_md = tmp_root / f"{name}.md"
            tmp_md.write_text(rendered_manifest, encoding="utf-8")
            load_bot_spec(tmp_md, tmp_root)
    except (ActionError, BotSpecError, LintError, ValueError) as exc:
        return {"error": str(exc)}

    manifest_sha256 = hashlib.sha256(rendered_manifest.encode("utf-8")).hexdigest()
    diff_detail = _unified_diff(prior_text, rendered_manifest, f".bots/{name}.md")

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
            prior_bytes = cfg_path.read_bytes()
            prior_config_sha256 = hashlib.sha256(prior_bytes).hexdigest()
            prior_text = normalize_line_breaks(prior_bytes.decode("utf-8"))
            loaded = yaml.safe_load(prior_text)
            if loaded is not None and not isinstance(loaded, dict):
                return {"error": "Existing .bcb/config.yaml must be a YAML mapping."}
            existing_raw = dict(loaded or {})
            existing_cfg = load_repo_config(cfg_path, repo_root=repo_root)
        except (OSError, UnicodeDecodeError, yaml.YAMLError, BotSpecError) as exc:
            return {"error": f"Unable to load existing .bcb/config.yaml: {exc}"}
    else:
        existing_cfg = RepoConfig()

    try:
        if "default_mode" in payload:
            dm = payload["default_mode"]
            if dm is not None and (not isinstance(dm, str) or dm not in VALID_MODES):
                raise ActionError("Field 'default_mode' must be 'semi', 'auto', or null.")
        else:
            dm = existing_cfg.default_mode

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

        updated_cfg = dict(existing_raw)
        updated_cfg["version"] = existing_cfg.version
        updated_cfg["default_mode"] = dm
        if "worker_overrides" not in updated_cfg or updated_cfg["worker_overrides"] is None:
            updated_cfg["worker_overrides"] = dict(existing_cfg.worker_overrides)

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

        rendered_config = yaml.safe_dump(updated_cfg, sort_keys=False, allow_unicode=True)
        check_no_secrets(rendered_config, field_name="config.yaml")
        with tempfile.TemporaryDirectory(prefix="bcb-cfg-check-") as tmp_dir:
            tmp_cfg = Path(tmp_dir) / "config.yaml"
            tmp_cfg.write_text(rendered_config, encoding="utf-8")
            load_repo_config(tmp_cfg, repo_root=tmp_dir)
    except (ActionError, BotSpecError, LintError, yaml.YAMLError) as exc:
        return {"error": str(exc)}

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

    if action in ("upsert_bot", "update_repo_config"):
        if not isinstance(proposal_id, str) or proposal_id.strip():
            return {"error": f"Action '{action}' requires an empty proposal_id."}
        if action == "upsert_bot":
            return preview_upsert_bot(repo_root, bcb_dir, payload, note=note_str, now=now)
        return preview_update_repo_config(repo_root, bcb_dir, payload, note=note_str, now=now)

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
            return {"error": f"Malformed proposal state-packet: {exc}"}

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
            return {"error": f"Verification failed for '{safe_id}': {exc}"}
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
    note_section = f"\n## Operator Note\n\n{note_str.strip()}\n" if note_str.strip() else ""
    draft_md = (
        f"# Draft PR Artifact: {safe_id}\n\n"
        f"- **Branch:** `{branch}`\n"
        f"- **Bot:** `{packet.get('bot_name', '')}` (`{packet.get('role', '')}`)\n"
        f"- **Q Score:** `{q_score:.4f}`\n"
        f"- **Patch SHA-256:** `{packet.get('patch_sha256', '')}`\n\n"
        f"## Files Touched\n\n{files_md}\n"
        f"{note_section}\n"
        f"## Summary\n\n{summary.strip()}\n\n"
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
                f"{summary.strip()}\n\n## Operator Note\n\n{note_str.strip()}"
                if note_str.strip()
                else summary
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
            gh_err = redact_secrets((pr_proc.stderr or pr_proc.stdout).strip())[:240]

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
) -> None:
    spec_history_old.mkdir(parents=True, exist_ok=True)
    stage_dir = Path(tempfile.mkdtemp(prefix=".archive-stage-", dir=str(target_path.parent)))
    try:
        staged = stage_dir / target_path.name
        shutil.copy2(target_path, staged)
        archive_to_old(staged, old_dir=spec_history_old, root_dir=repo_root, now=now_dt)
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
    target_path = bots_dir / f"{bot_name}.md"
    if target_path.exists() or target_path.is_symlink():
        _assert_inside_dir(target_path, bots_dir, label=f".bots/{bot_name}.md")
    spec_history_old = _check_spec_history_paths(repo_root, bcb_dir)

    validate_markdown_note(rendered_manifest, check_banned_prose=True, field_name="bot manifest")
    with tempfile.TemporaryDirectory(prefix="bcb-spec-confirm-") as tmp_dir:
        tmp_root = Path(tmp_dir)
        tmp_md = tmp_root / f"{bot_name}.md"
        tmp_md.write_text(rendered_manifest, encoding="utf-8")
        validated_spec = load_bot_spec(tmp_md, tmp_root)

    bots_dir.mkdir(parents=True, exist_ok=True)
    lock_base = bcb_dir / f".bot-config-{bot_name}"
    with locking.AtomicFileLock(lock_base):
        if bots_dir.is_symlink():
            raise ActionError("Invalid .bots directory: symlink is forbidden.")
        _assert_inside_dir(bots_dir, repo_root, label=".bots")
        if target_path.exists() or target_path.is_symlink():
            _assert_inside_dir(target_path, bots_dir, label=f".bots/{bot_name}.md")
        if target_path.exists():
            actual_prior_sha = hashlib.sha256(target_path.read_bytes()).hexdigest()
            if expected_prior_sha != actual_prior_sha:
                raise ActionError(
                    f"Manifest '.bots/{bot_name}.md' changed since preview (TOCTOU rejected)."
                )
            _archive_copy_to_old(
                target_path,
                spec_history_old=spec_history_old,
                repo_root=repo_root,
                now_dt=now_dt,
            )
        elif expected_prior_sha is not None:
            raise ActionError(
                f"Manifest '.bots/{bot_name}.md' disappeared since preview (TOCTOU rejected)."
            )
        bundler._atomic_write_text(target_path, rendered_manifest)

    _sync_bot_enabled_ledger(bcb_dir, repo_root, bot_name, validated_spec.enabled)
    return (
        "ok",
        str(target_path),
        f"Saved bot manifest '.bots/{bot_name}.md' (enabled={validated_spec.enabled}).",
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
        load_repo_config(tmp_cfg, repo_root=tmp_dir)

    bcb_dir.mkdir(parents=True, exist_ok=True)
    with locking.AtomicFileLock(cfg_path):
        if cfg_path.exists() or cfg_path.is_symlink():
            _assert_inside_dir(cfg_path, bcb_dir, label="config.yaml")
        if cfg_path.exists():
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

    try:
        note = _validate_note(note)
        if action == "upsert_bot":
            outcome, result_path, detail = _confirm_upsert_bot(repo_root, bcb_dir, token, now_dt=now_dt)
        elif action == "update_repo_config":
            outcome, result_path, detail = _confirm_update_repo_config(
                repo_root, bcb_dir, token, now_dt=now_dt
            )
        else:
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
                    outcome = "ok"
                    result_path = str(dest)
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
    except (
        bundler.BundleError,
        BotSpecError,
        LintError,
        ActionError,
        FileNotFoundError,
        OSError,
        UnicodeDecodeError,
        json.JSONDecodeError,
        locking.LockError,
    ) as exc:
        outcome = "error"
        result_path = None
        detail = str(exc)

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
    if action == "upsert_bot" and token.get("bot_name"):
        audit_record["bot_name"] = str(token["bot_name"])
    try:
        _append_audit_event(repo_root, audit_record)
    except (ActionError, OSError, locking.LockError):
        pass

    return {
        "outcome": outcome,
        "action": action,
        "proposal_id": proposal_id,
        "path": result_path,
        "detail": detail,
    }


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
    if not audit_path.exists():
        return {"entries": []}
    _assert_inside_dir(audit_path, bcb_dir, label="audit.jsonl")

    entries: list[dict[str, Any]] = []
    with locking.AtomicFileLock(audit_path):
        if audit_path.is_file():
            for line in audit_path.read_text(encoding="utf-8", errors="replace").splitlines():
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    item = json.loads(stripped)
                except json.JSONDecodeError:
                    continue
                if isinstance(item, dict):
                    entries.append(item)

    return {"entries": list(reversed(entries[-clamped:]))}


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
