"""Phase 3 backend actions: Morning Review state, 2-step approval tokens, and audit log."""

from __future__ import annotations

from collections.abc import Sequence, Set as AbstractSet
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
from typing import Any, Literal

from better_call_bot.gates.judge import ROLE_CRITICALITY
from better_call_bot.linter import (
    LintError,
    check_no_banned_prose,
    check_no_secrets,
    redact_secrets,
    validate_markdown_note,
)
from better_call_bot.spec import BotSpecError, load_bot_spec
from better_call_bot.storage import bundler, locking, worktree

APPROVAL_TTL_SECONDS = 300
MAX_NOTE_BYTES = 8192
VALID_ACTIONS = frozenset({"apply", "draft_pr", "revise", "dismiss"})
VALID_TABS = frozenset({"morning_review", "fleet", "history"})

_SAFE_BOT_KEY_RE = re.compile(r"^[A-Za-z0-9._:-]{1,160}$")
_SAFE_BOT_BRANCH_RE = re.compile(r"^bot/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_IGNORED_PROPOSAL_DIRS = frozenset({"applied", "old", "quarantine", "pr-drafts"})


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
    return float(value)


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
    proc = subprocess.run(
        ["git", "rev-parse", "--is-inside-work-tree"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    return proc.returncode == 0 and proc.stdout.strip().lower() == "true"


def _has_git_head(repo_root: Path) -> bool:
    proc = subprocess.run(
        ["git", "rev-parse", "--verify", "--end-of-options", "HEAD^{commit}"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    return proc.returncode == 0


def _verify_proposal_for_ui(bundle_dir: Path) -> dict[str, Any]:
    """Verify bundle integrity including observed oracle, Judge promotion, and ActionVerdict SHA."""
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
    return {
        "selected_repo": selected_repo,
        "active_tab": active_tab,
        "expanded_id": expanded_id,
        "filter_role": filter_role,
    }


def save_ui_state(
    active_tab: str,
    selected_repo: str | None = None,
    expanded_id: str | None = None,
    filter_role: str = "all",
    *,
    ui_state_path: str | Path | None = None,
) -> dict[str, Any]:
    """Atomically persist UI preferences to `~/.config/better-call-bot/ui_state.json` (or override)."""
    if not isinstance(active_tab, str) or active_tab not in VALID_TABS:
        raise ActionError(f"Invalid active_tab '{active_tab}'; expected one of {sorted(VALID_TABS)}.")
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
        if entry.name in _IGNORED_PROPOSAL_DIRS:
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
        except (OSError, json.JSONDecodeError, ActionError) as exc:
            exceptions.append({"kind": "integrity", "source": entry.name, "detail": str(exc)})
            continue

        if not packet and not patch_diff:
            continue

        proposal_id = entry.name
        integrity_error: str | None = None
        try:
            _verify_proposal_for_ui(entry)
        except (bundler.BundleError, OSError, json.JSONDecodeError) as exc:
            integrity_error = str(exc)
            exceptions.append(
                {
                    "kind": "integrity",
                    "source": proposal_id,
                    "detail": integrity_error,
                }
            )

        rebase_status = str(packet.get("rebase_status") or "UNKNOWN")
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


def _scan_bots_and_exceptions(
    repo_root: Path,
    bcb_dir: Path,
    exceptions: list[dict[str, str]],
) -> list[dict[str, Any]]:
    bots_by_key: dict[str, dict[str, Any]] = {}
    ledger_path = bcb_dir / "bot-ledger.json"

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
                    bots_by_key[str(key)] = {
                        "bot_key": str(key),
                        "enabled": enabled,
                        "status": status,
                        "runs_today": runs_today,
                        "last_run_at": str(last_run) if isinstance(last_run, str) else None,
                    }
                    if status == "STUCK":
                        sig = entry.get("last_failure_sig")
                        exceptions.append(
                            {
                                "kind": "STUCK",
                                "source": str(key),
                                "detail": f"Bot '{key}' is locked STUCK (last_failure_sig={sig}).",
                            }
                        )
        except (OSError, json.JSONDecodeError, locking.LockError, ActionError) as exc:
            exceptions.append(
                {
                    "kind": "source_unavailable",
                    "source": "bot-ledger.json",
                    "detail": str(exc),
                }
            )

    bots_dir = repo_root / ".bots"
    if bots_dir.is_dir() and not bots_dir.is_symlink():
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
            if scoped_key not in bots_by_key and spec.name not in bots_by_key:
                bots_by_key[scoped_key] = {
                    "bot_key": scoped_key,
                    "enabled": bool(spec.enabled),
                    "status": "idle",
                    "runs_today": 0,
                    "last_run_at": None,
                }

    return [bots_by_key[k] for k in sorted(bots_by_key)]


def get_dashboard_state(
    repo_path: str | Path | None = None,
    *,
    run_conflict_tagger: bool = True,
    ui_state_path: str | Path | None = None,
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
        }

    bcb_dir = _bcb_dir(repo_root)
    p_dir = _proposals_dir(repo_root)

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
            except (worktree.WorktreeError, OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
                exceptions.append(
                    {
                        "kind": "source_unavailable",
                        "source": "conflict_tagger",
                        "detail": str(exc),
                    }
                )

    proposals = _scan_proposals(repo_root, p_dir, exceptions)
    bots = _scan_bots_and_exceptions(repo_root, bcb_dir, exceptions)

    return {
        "repo_path": str(repo_root),
        "proposals": proposals,
        "exceptions": exceptions,
        "bots": bots,
        "ui_state": ui_state,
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
    proc = subprocess.run(
        ["git", "apply", "--check", "--3way", "--", str(patch_path)],
        cwd=repo_root,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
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
            if exp > now_epoch:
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
            if exp <= now_epoch:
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


def preview_action(
    proposal_id: str,
    action: str,
    repo_path: str | Path | None = None,
    note: str = "",
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Validate proposal/action, run dry-run checks, and mint a single-use 300s `approval_id`."""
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
        p_dir = _proposals_dir(repo_root)
        _root, bundle_dir = bundler._resolve_contained_bundle_dir(
            p_dir, proposal_id, label="proposal_id", must_exist=True
        )
    except (ActionError, bundler.BundleError, FileNotFoundError) as exc:
        return {"error": str(exc)}

    try:
        packet = _read_contained_json(bundle_dir, "state-packet.v1.json")
    except (OSError, json.JSONDecodeError, ActionError) as exc:
        return {"error": f"Malformed proposal state-packet: {exc}"}

    safe_id = bundle_dir.name
    rebase_status = str(packet.get("rebase_status") or "UNKNOWN")
    merge_ready = False
    dry_run_ok = False
    detail = ""
    bound_patch_sha: str | None = None
    bound_verdict_sha: str | None = None

    if action in ("apply", "draft_pr"):
        try:
            verified = _verify_proposal_for_ui(bundle_dir)
            verified_packet = verified["state_packet"]
            bound_patch_sha = str(verified_packet.get("patch_sha256") or "")
            bound_verdict_sha = str(verified_packet.get("verdict_sha256") or "")
            if action == "draft_pr":
                branch = _validate_draft_pr_branch(str(verified_packet.get("branch_name", "")))
                has_gh = shutil.which("gh") is not None
                origin_proc = subprocess.run(
                    ["git", "remote", "get-url", "origin"],
                    cwd=repo_root,
                    capture_output=True,
                    text=True,
                    shell=False,
                    check=False,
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
            else:
                patch_path = _assert_inside_dir(
                    Path(verified["patch_path"]), bundle_dir, label="patch.diff"
                )
                dry_run_ok, detail = _dry_run_apply(repo_root, patch_path)
                merge_ready = dry_run_ok and rebase_status == "CLEAN"
        except (bundler.BundleError, ActionError, OSError, json.JSONDecodeError) as exc:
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
) -> tuple[str, str, str]:
    """Attempt `git push` + `gh pr create --draft`, falling back cleanly to `.bcb/pr-drafts/<id>.md`."""
    note_str = _validate_note(note)
    _root, bundle_dir = bundler._resolve_contained_bundle_dir(
        proposals_dir, proposal_id, label="proposal_id", must_exist=True
    )
    verified = _verify_proposal_for_ui(bundle_dir)
    packet = verified["state_packet"]
    judge_data = verified["judge"]
    summary = verified["summary"]
    branch = _validate_draft_pr_branch(str(packet.get("branch_name", "")))
    safe_id = bundler._validate_bundle_id(bundle_dir.name, label="proposal_id")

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

    origin_proc = subprocess.run(
        ["git", "remote", "get-url", "origin"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    gh_bin = shutil.which("gh")

    if gh_bin and origin_proc.returncode == 0:
        refspec = f"refs/heads/{branch}:refs/heads/{branch}"
        push_proc = subprocess.run(
            ["git", "push", "-u", "origin", "--", refspec],
            cwd=repo_root,
            capture_output=True,
            text=True,
            shell=False,
            check=False,
        )
        if push_proc.returncode == 0:
            pr_body = (
                f"{summary.strip()}\n\n## Operator Note\n\n{note_str.strip()}"
                if note_str.strip()
                else summary
            )
            pr_proc = subprocess.run(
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
                capture_output=True,
                text=True,
                shell=False,
                check=False,
            )
            if pr_proc.returncode == 0:
                pr_url = pr_proc.stdout.strip() or branch
                return "ok", pr_url, f"Opened Draft PR via gh: {pr_url}"

    # Clean fallback: write lint-validated markdown draft artifact under .bcb/pr-drafts/
    bcb_dir = _bcb_dir(repo_root)
    drafts_dir = bcb_dir / "pr-drafts"
    if drafts_dir.exists() or drafts_dir.is_symlink():
        _assert_inside_dir(drafts_dir, bcb_dir, label="pr-drafts")
    drafts_dir.mkdir(parents=True, exist_ok=True)
    draft_path = drafts_dir / f"{safe_id}.md"
    _assert_inside_dir(draft_path, drafts_dir, label="pr_draft_md")
    bundler._atomic_write_text(draft_path, draft_md)
    return (
        "ok",
        str(draft_path),
        f"Staged local Draft PR artifact at {draft_path} (gh/origin fallback).",
    )


def _mark_needs_rebase(bundle_dir: Path) -> None:
    packet_path = bundle_dir / "state-packet.v1.json"
    if packet_path.is_file() and not packet_path.is_symlink():
        packet = json.loads(packet_path.read_text(encoding="utf-8"))
        if isinstance(packet, dict):
            packet["rebase_status"] = "NEEDS_REBASE"
            locking.atomic_write_json(packet_path, packet)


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
        _root, bundle_dir = bundler._resolve_contained_bundle_dir(
            p_dir, proposal_id, label="proposal_id", must_exist=True
        )
        if action in ("apply", "draft_pr"):
            verified = _verify_proposal_for_ui(bundle_dir)
            verified_packet = verified["state_packet"]
            expected_patch_sha = token.get("patch_sha256")
            expected_verdict_sha = token.get("verdict_sha256")
            if (
                not isinstance(expected_patch_sha, str)
                or verified_packet.get("patch_sha256") != expected_patch_sha
            ):
                raise bundler.BundleIntegrityError(
                    f"Bundle '{proposal_id}' patch_sha256 changed since preview (TOCTOU rejected)."
                )
            if (
                not isinstance(expected_verdict_sha, str)
                or verified_packet.get("verdict_sha256") != expected_verdict_sha
            ):
                raise bundler.BundleIntegrityError(
                    f"Bundle '{proposal_id}' verdict_sha256 changed since preview (TOCTOU rejected)."
                )
        if action == "apply":
            try:
                dest = bundler.apply_proposal_bundle(repo_root, p_dir, proposal_id)
                outcome = "ok"
                result_path = str(dest)
                detail = f"Applied '{proposal_id}' via git am --3way and archived to {dest}."
            except bundler.BundleApplyError as exc:
                _mark_needs_rebase(bundle_dir)
                outcome = "error"
                result_path = None
                detail = str(exc)
        elif action == "draft_pr":
            outcome, result_path, detail = create_draft_pr_or_fallback(
                repo_root, p_dir, proposal_id, note=note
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
    except (bundler.BundleError, LintError, ActionError, FileNotFoundError, OSError, json.JSONDecodeError) as exc:
        outcome = "error"
        result_path = None
        detail = str(exc)

    _append_audit_event(
        repo_root,
        {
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
        },
    )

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
    return targets[0] if targets else None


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

    return {
        "outcome": outcome,
        "action": "stage_notebook_source",
        "approval_id": approval_id,
        "title": title,
        "result": stage_res,
        "detail": detail,
    }
