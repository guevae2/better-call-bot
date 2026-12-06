"""Atomic shared-worktree sprint pipeline state (`.bcb/sprint.json`) with bounded audit loops."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from typing import Any

from better_call_bot.adapters.base import derive_repo_slug
from better_call_bot.gates import stop_policy
from better_call_bot.linter import redact_secrets
from better_call_bot.spec import BOT_NAME_RE
from better_call_bot.storage import bundler, locking, worktree

SPRINT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SAFE_SPRINT_BRANCH_RE = re.compile(r"^bot/[a-z0-9_-]+/[A-Za-z0-9._-]+$")
_SAFE_SPRINT_WORKTREE_RE = re.compile(r"^\.bcb/worktrees/[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_PRE_AUDIT_PHASES: frozenset[str] = frozenset({"INIT", "RESEARCH", "PLAN", "VALIDATE", "BUILD"})
VALID_SPRINT_PHASES: tuple[str, ...] = (
    "INIT",
    "RESEARCH",
    "PLAN",
    "VALIDATE",
    "BUILD",
    "AUDIT",
    "TEST",
    "SUBMIT",
)
_PHASE_ORDER: dict[str, int] = {phase: idx for idx, phase in enumerate(VALID_SPRINT_PHASES)}
PHASE_STAGE_MAP: dict[str, str] = {
    "INIT": "pulling_inbox",
    "RESEARCH": "pulling_inbox",
    "PLAN": "scoring",
    "VALIDATE": "scoring",
    "BUILD": "worktree",
    "AUDIT": "scoring",
    "TEST": "running_tests",
    "SUBMIT": "scoring",
}
VALID_SPRINT_STATUSES: tuple[str, ...] = ("active", "completed", "aborted")
MAX_SPRINT_HISTORY = 50
MIN_AUDIT_LOOPS = 1
MAX_AUDIT_LOOPS_LIMIT = 5
DEFAULT_MAX_AUDIT_LOOPS = 3


class SprintError(ValueError):
    """Raised when a sprint pipeline operation violates state, loop-cap, or containment rules."""

    def __init__(self, message: str, *, code: str = "sprint_error") -> None:
        super().__init__(message)
        self.code = code


def _utc_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _iso_utc(now: datetime | None = None) -> str:
    return _utc_now(now).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean_single_line(raw: str | None, *, max_len: int = 140, field: str = "note") -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str) or any(ch in raw for ch in ("\x00", "\r", "\n", "\u2028", "\u2029")):
        raise SprintError(f"{field} must be a single-line string.", code="invalid_input")
    cleaned = redact_secrets(raw.strip())
    if not cleaned:
        return None
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 3].rstrip() + "..."
    return cleaned


def _validate_sprint_id(sprint_id: str) -> str:
    if not isinstance(sprint_id, str) or not SPRINT_ID_RE.match(sprint_id.strip()):
        raise SprintError(
            f"Invalid sprint_id '{sprint_id}'; expected ^[A-Za-z0-9][A-Za-z0-9._-]{{0,63}}$.",
            code="invalid_sprint_id",
        )
    return sprint_id.strip()


def _validate_bot_name(bot_name: str) -> str:
    if not isinstance(bot_name, str) or not BOT_NAME_RE.match(bot_name.strip()):
        raise SprintError(f"Invalid bot name '{bot_name}'.", code="invalid_bot")
    return bot_name.strip()


def _sprint_path(repo_root: str | Path) -> Path:
    root = Path(repo_root).resolve()
    bcb_dir = root / ".bcb"
    if bcb_dir.is_symlink():
        raise SprintError(f"State directory '{bcb_dir}' must not be a symlink.", code="symlink_rejected")
    path = bcb_dir / "sprint.json"
    if path.is_symlink():
        raise SprintError(f"Sprint state path '{path}' must not be a symlink.", code="symlink_rejected")
    return path


def _sanitize_sprint_record(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    sprint_id = raw.get("sprint_id")
    status = raw.get("status")
    if not isinstance(sprint_id, str) or not SPRINT_ID_RE.match(sprint_id):
        return None
    if not isinstance(status, str) or status not in VALID_SPRINT_STATUSES:
        return None
    phase = raw.get("phase") if isinstance(raw.get("phase"), str) and raw.get("phase") in VALID_SPRINT_PHASES else "INIT"
    raw_bot = raw.get("current_bot")
    current_bot = raw_bot.strip() if isinstance(raw_bot, str) and BOT_NAME_RE.match(raw_bot.strip()) else None
    goal = redact_secrets(" ".join(str(raw.get("goal") or "").replace("\x00", "").splitlines()).strip())[:240]
    raw_wt = raw.get("shared_worktree")
    shared_wt = raw_wt.strip() if isinstance(raw_wt, str) and _SAFE_SPRINT_WORKTREE_RE.match(raw_wt.strip()) else None
    raw_br = raw.get("shared_branch")
    shared_branch = raw_br.strip() if isinstance(raw_br, str) and _SAFE_SPRINT_BRANCH_RE.match(raw_br.strip()) else None
    raw_loop = raw.get("audit_loop", 0)
    if isinstance(raw_loop, bool) or not isinstance(raw_loop, int) or raw_loop < 0:
        return None
    audit_loop = raw_loop
    raw_max = raw.get("max_audit_loops", DEFAULT_MAX_AUDIT_LOOPS)
    if isinstance(raw_max, bool) or not isinstance(raw_max, int):
        return None
    max_loops = max(MIN_AUDIT_LOOPS, min(MAX_AUDIT_LOOPS_LIMIT, raw_max))

    raw_hist = raw.get("history")
    history: list[dict[str, Any]] = []
    if isinstance(raw_hist, list):
        for item in raw_hist[-MAX_SPRINT_HISTORY:]:
            if not isinstance(item, dict):
                continue
            h_ts = redact_secrets(" ".join(str(item.get("ts") or "").replace("\x00", "").splitlines()).strip())[:40]
            h_phase = str(item.get("phase") or "").strip().upper()
            if h_phase not in VALID_SPRINT_PHASES:
                h_phase = "INIT"
            h_bot_raw = item.get("bot")
            h_bot = (
                h_bot_raw.strip()
                if isinstance(h_bot_raw, str) and BOT_NAME_RE.match(h_bot_raw.strip())
                else None
            )
            h_note_raw = item.get("note")
            h_note = (
                redact_secrets(" ".join(str(h_note_raw).replace("\x00", "").splitlines()).strip())[:140]
                if isinstance(h_note_raw, str) and h_note_raw.strip()
                else None
            )
            history.append({"ts": h_ts, "phase": h_phase, "bot": h_bot, "note": h_note})
    started_at = redact_secrets(" ".join(str(raw.get("started_at") or "").replace("\x00", "").splitlines()).strip())[:40]
    updated_at = redact_secrets(" ".join(str(raw.get("updated_at") or "").replace("\x00", "").splitlines()).strip())[:40]
    raw_pid = raw.get("proposal_id")
    proposal_id: str | None = None
    if isinstance(raw_pid, str) and raw_pid.strip():
        try:
            proposal_id = bundler._validate_bundle_id(raw_pid.strip(), label="proposal_id")
        except bundler.BundleError:
            proposal_id = None
    return {
        "version": 1,
        "sprint_id": sprint_id,
        "status": status,
        "goal": goal,
        "phase": phase,
        "current_bot": current_bot,
        "shared_worktree": shared_wt,
        "shared_branch": shared_branch,
        "proposal_id": proposal_id,
        "audit_loop": audit_loop,
        "max_audit_loops": max_loops,
        "audit_seen_in_cycle": bool(raw.get("audit_seen_in_cycle", phase in ("AUDIT", "TEST"))),
        "started_at": started_at,
        "updated_at": updated_at,
        "history": history,
    }


def load_sprint_state(repo_root: str | Path) -> dict[str, Any] | None:
    """Read `.bcb/sprint.json` safely, returning None when absent or raising SprintError on symlink/corruption."""
    path = _sprint_path(repo_root)
    if not path.exists():
        return None
    try:
        raw = locking.read_json_locked(path, default=lambda: None)
    except (json.JSONDecodeError, locking.LockError, UnicodeDecodeError) as exc:
        raise SprintError(f"Malformed or unreadable sprint state in '{path}': {exc}", code="malformed_sprint") from exc
    if raw is None:
        return None
    sanitized = _sanitize_sprint_record(raw)
    if sanitized is None:
        raise SprintError(f"Malformed sprint state in '{path}'.", code="malformed_sprint")
    return sanitized


def _validate_contained_worktree(repo_root: Path, worktree_path: str | Path) -> tuple[str, str | None]:
    bcb_dir = repo_root / ".bcb"
    if bcb_dir.is_symlink():
        raise SprintError(f"State directory '{bcb_dir}' must not be a symlink.", code="symlink_rejected")
    cand_wt = Path(worktree_path)
    raw_wt = cand_wt if cand_wt.is_absolute() else (repo_root / cand_wt)
    if raw_wt.is_symlink():
        raise SprintError(f"Worktree '{worktree_path}' must not be a symlink.", code="symlink_rejected")
    if not raw_wt.is_dir():
        raise SprintError(f"Worktree '{worktree_path}' must be an existing non-symlink directory.", code="invalid_worktree")
    wt_root_dir = bcb_dir / "worktrees"
    if wt_root_dir.is_symlink():
        raise SprintError(f"Worktree root '{wt_root_dir}' must not be a symlink.", code="symlink_rejected")
    if not wt_root_dir.is_dir():
        raise SprintError(f"Worktree root '{wt_root_dir}' does not exist.", code="invalid_worktree")
    wt_root = Path(os.path.realpath(wt_root_dir))
    wt_real = Path(os.path.realpath(raw_wt))
    try:
        rel = wt_real.relative_to(wt_root)
    except ValueError as exc:
        raise SprintError(f"Worktree '{raw_wt}' must live strictly inside '{wt_root}'.", code="worktree_escape") from exc
    if wt_real == wt_root or len(rel.parts) != 1:
        raise SprintError(f"Worktree '{raw_wt}' must be an immediate child directory of '{wt_root}'.", code="worktree_depth")
    git_pointer = wt_real / ".git"
    if git_pointer.is_symlink() or not git_pointer.is_file():
        raise SprintError(
            f"Worktree '{raw_wt}' is not a valid git worktree (missing non-symlink .git file).",
            code="invalid_worktree",
        )
    common_real = worktree.resolve_git_common_dir(wt_real)
    repo_common_real = worktree.resolve_git_common_dir(repo_root)
    if common_real is None or repo_common_real is None:
        raise SprintError(f"Worktree '{raw_wt}' failed git ownership verification.", code="invalid_worktree")
    if common_real != repo_common_real:
        raise SprintError(
            f"Worktree '{raw_wt}' belongs to an external git repository.",
            code="worktree_escape",
        )
    branch_proc = locking.run_noninteractive_subprocess(
        ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=wt_real,
        timeout=15.0,
    )
    branch_name = branch_proc.stdout.strip() if branch_proc.returncode == 0 and branch_proc.stdout.strip() else ""
    if not _SAFE_SPRINT_BRANCH_RE.match(branch_name):
        raise SprintError(
            f"Worktree branch '{branch_name}' must match bot/<role>/<slug>.",
            code="invalid_worktree",
        )
    rel_from_repo = f".bcb/worktrees/{rel.parts[0]}"
    return rel_from_repo, branch_name


def init_sprint(
    repo_root: str | Path,
    sprint_id: str,
    *,
    goal: str,
    owner: str = "project-manager",
    max_audit_loops: int = DEFAULT_MAX_AUDIT_LOOPS,
    force_abort_existing: bool = False,
    now: datetime | None = None,
    prev_bot_out: dict[str, str | None] | None = None,
) -> dict[str, Any]:
    """Initialize a new active sprint in `.bcb/sprint.json` (fails closed if another sprint is active)."""
    clean_id = _validate_sprint_id(sprint_id)
    clean_owner = _validate_bot_name(owner)
    clean_goal = _clean_single_line(goal, max_len=240, field="goal")
    if not clean_goal:
        raise SprintError("Sprint goal must be non-empty.", code="invalid_goal")
    if isinstance(max_audit_loops, bool) or not isinstance(max_audit_loops, int) or not (
        MIN_AUDIT_LOOPS <= max_audit_loops <= MAX_AUDIT_LOOPS_LIMIT
    ):
        raise SprintError(
            f"max_audit_loops must be an integer in {MIN_AUDIT_LOOPS}..{MAX_AUDIT_LOOPS_LIMIT}.",
            code="invalid_loop_cap",
        )
    path = _sprint_path(repo_root)
    iso_now = _iso_utc(now)

    def _updater(existing: Any) -> dict[str, Any]:
        cur = _sanitize_sprint_record(existing)
        if cur is not None and cur["status"] == "active" and not force_abort_existing:
            raise SprintError(
                f"Active sprint '{cur['sprint_id']}' already exists; complete or abort it first.",
                code="sprint_already_active",
            )
        if prev_bot_out is not None:
            prev_bot_out["prev_bot"] = cur.get("current_bot") if (cur is not None and cur["status"] == "active") else None
            prev_bot_out["aborted_sprint_id"] = cur.get("sprint_id") if (cur is not None and cur["status"] == "active") else None
        return {
            "version": 1,
            "sprint_id": clean_id,
            "status": "active",
            "goal": clean_goal,
            "phase": "INIT",
            "current_bot": clean_owner,
            "shared_worktree": None,
            "shared_branch": None,
            "proposal_id": None,
            "audit_loop": 0,
            "max_audit_loops": max_audit_loops,
            "audit_seen_in_cycle": False,
            "started_at": iso_now,
            "updated_at": iso_now,
            "history": [
                {
                    "ts": iso_now,
                    "phase": "INIT",
                    "bot": clean_owner,
                    "note": f"Initialized sprint: {clean_goal[:110]}",
                }
            ],
        }

    return locking.update_json_locked(path, _updater, default_factory=lambda: None)


def attach_sprint_worktree(
    repo_root: str | Path,
    sprint_id: str,
    worktree_path: str | Path,
    *,
    owner: str = "builder",
    note: str | None = None,
    now: datetime | None = None,
    prev_bot_out: dict[str, str | None] | None = None,
) -> dict[str, Any]:
    """Attach a validated `.bcb/worktrees/<slug>` directory as the shared sprint worktree."""
    root = Path(repo_root).resolve()
    clean_id = _validate_sprint_id(sprint_id)
    clean_owner = _validate_bot_name(owner)
    clean_note = _clean_single_line(note, max_len=140, field="note")
    path = _sprint_path(root)
    rel_wt, branch_name = _validate_contained_worktree(root, worktree_path)
    iso_now = _iso_utc(now)

    def _updater(existing: Any) -> dict[str, Any]:
        cur = _sanitize_sprint_record(existing)
        if cur is None or cur["status"] != "active" or cur["sprint_id"] != clean_id:
            raise SprintError(f"Active sprint '{clean_id}' not found.", code="sprint_not_active")
        prev_phase = cur["phase"]
        prev_bot = cur.get("current_bot")
        if prev_bot_out is not None:
            prev_bot_out["prev_bot"] = prev_bot
        next_loop = int(cur["audit_loop"])
        was_audit_or_post_build = bool(cur.get("audit_seen_in_cycle")) or (
            _PHASE_ORDER.get(prev_phase, 0) > _PHASE_ORDER["BUILD"]
        )
        if was_audit_or_post_build:
            next_loop += 1
            if next_loop > int(cur["max_audit_loops"]):
                raise SprintError(
                    f"Sprint '{clean_id}' exceeded max_audit_loops ({cur['max_audit_loops']}).",
                    code="max_audit_loops_exceeded",
                )
        cur["shared_worktree"] = rel_wt
        cur["shared_branch"] = branch_name
        cur["current_bot"] = clean_owner
        cur["phase"] = "BUILD"
        cur["audit_loop"] = next_loop
        cur["audit_seen_in_cycle"] = False
        cur["updated_at"] = iso_now
        hist = list(cur.get("history") or [])
        entry = {
            "ts": iso_now,
            "phase": "BUILD",
            "bot": clean_owner,
            "note": clean_note or f"Attached shared worktree {Path(rel_wt).name}",
        }
        if (
            not was_audit_or_post_build
            and prev_phase == "BUILD"
            and prev_bot == clean_owner
            and hist
            and hist[-1].get("phase") == "BUILD"
            and hist[-1].get("bot") == clean_owner
        ):
            hist[-1] = entry
        else:
            hist.append(entry)
        cur["history"] = hist[-MAX_SPRINT_HISTORY:]
        return cur

    return locking.update_json_locked(path, _updater, default_factory=lambda: None)


def handoff_sprint(
    repo_root: str | Path,
    sprint_id: str,
    *,
    phase: str,
    to_bot: str,
    note: str | None = None,
    now: datetime | None = None,
    prev_bot_out: dict[str, str | None] | None = None,
) -> dict[str, Any]:
    """Advance/loop sprint phase ownership; increments `audit_loop` on `AUDIT|TEST -> BUILD` and enforces cap."""
    clean_id = _validate_sprint_id(sprint_id)
    clean_phase = str(phase or "").strip().upper()
    if clean_phase not in VALID_SPRINT_PHASES:
        raise SprintError(f"Invalid sprint phase '{phase}'; expected one of {VALID_SPRINT_PHASES}.", code="invalid_phase")
    clean_bot = _validate_bot_name(to_bot)
    clean_note = _clean_single_line(note, max_len=140, field="note")
    path = _sprint_path(repo_root)
    iso_now = _iso_utc(now)

    def _updater(existing: Any) -> dict[str, Any]:
        cur = _sanitize_sprint_record(existing)
        if cur is None or cur["status"] != "active" or cur["sprint_id"] != clean_id:
            raise SprintError(f"Active sprint '{clean_id}' not found.", code="sprint_not_active")
        prev_phase = cur["phase"]
        prev_bot = cur.get("current_bot")
        if prev_bot_out is not None:
            prev_bot_out["prev_bot"] = prev_bot
        next_loop = int(cur["audit_loop"])
        audit_seen = bool(cur.get("audit_seen_in_cycle")) or prev_phase in ("AUDIT", "TEST")
        prev_idx = _PHASE_ORDER.get(prev_phase, 0)
        next_idx = _PHASE_ORDER.get(clean_phase, 0)
        is_coalesce = (prev_phase == clean_phase) and (prev_bot == clean_bot) and (not audit_seen)
        is_backward_or_cycle = (not is_coalesce) and (
            (next_idx < prev_idx)
            or (audit_seen and (clean_phase in _PRE_AUDIT_PHASES or next_idx <= prev_idx))
        )
        if is_backward_or_cycle:
            next_loop += 1
            if next_loop > int(cur["max_audit_loops"]):
                raise SprintError(
                    f"Sprint '{clean_id}' exceeded max_audit_loops ({cur['max_audit_loops']}).",
                    code="max_audit_loops_exceeded",
                )
            audit_seen = clean_phase in ("AUDIT", "TEST")
        elif clean_phase in ("AUDIT", "TEST"):
            audit_seen = True
        cur["phase"] = clean_phase
        cur["current_bot"] = clean_bot
        cur["audit_loop"] = next_loop
        cur["audit_seen_in_cycle"] = audit_seen
        cur["updated_at"] = iso_now
        hist = list(cur.get("history") or [])
        entry = {
            "ts": iso_now,
            "phase": clean_phase,
            "bot": clean_bot,
            "note": clean_note or f"Handoff to {clean_bot} ({clean_phase})",
        }
        if is_coalesce and hist and hist[-1].get("phase") == clean_phase and hist[-1].get("bot") == clean_bot:
            hist[-1] = entry
        else:
            hist.append(entry)
        cur["history"] = hist[-MAX_SPRINT_HISTORY:]
        return cur

    return locking.update_json_locked(path, _updater, default_factory=lambda: None)


def _validate_sprint_proposal_id(repo_root: Path, proposal_id: str) -> str:
    try:
        clean_pid = bundler._validate_bundle_id(proposal_id.strip(), label="proposal_id")
    except bundler.BundleError as exc:
        raise SprintError(f"Invalid proposal_id '{proposal_id}': {exc}", code="invalid_proposal_id") from exc
    p_dir = repo_root / ".bot-proposals"
    if p_dir.is_symlink():
        raise SprintError(f"Proposals directory '{p_dir}' must not be a symlink.", code="symlink_rejected")
    pending = p_dir / clean_pid
    applied_root = p_dir / "applied"
    applied = applied_root / clean_pid
    if pending.is_symlink() or applied_root.is_symlink() or applied.is_symlink():
        raise SprintError(f"Proposal path for '{clean_pid}' must not be a symlink.", code="symlink_rejected")
    if not (pending.is_dir() or applied.is_dir()):
        raise SprintError(
            f"Proposal '{clean_pid}' not found under '.bot-proposals/' or '.bot-proposals/applied/'.",
            code="invalid_proposal_id",
        )
    return clean_pid


def finish_sprint(
    repo_root: str | Path,
    sprint_id: str,
    *,
    status: str,
    proposal_id: str | None = None,
    note: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Mark an active sprint `completed` or `aborted`, optionally linking a verified `proposal_id`."""
    if status not in ("completed", "aborted"):
        raise SprintError(f"Invalid terminal status '{status}'.", code="invalid_status")
    root = Path(repo_root).resolve()
    clean_id = _validate_sprint_id(sprint_id)
    clean_note = _clean_single_line(note, max_len=140, field="note")
    clean_pid: str | None = None
    if proposal_id is not None:
        if not isinstance(proposal_id, str) or not proposal_id.strip():
            raise SprintError("proposal_id must be a non-empty bundle identifier.", code="invalid_proposal_id")
        if status != "completed":
            raise SprintError("proposal_id is only allowed when completing a sprint.", code="invalid_proposal_id")
        clean_pid = _validate_sprint_proposal_id(root, proposal_id)
    path = _sprint_path(root)
    iso_now = _iso_utc(now)

    def _updater(existing: Any) -> dict[str, Any]:
        cur = _sanitize_sprint_record(existing)
        if cur is None or cur["status"] != "active" or cur["sprint_id"] != clean_id:
            raise SprintError(f"Active sprint '{clean_id}' not found.", code="sprint_not_active")
        cur["status"] = status
        if clean_pid is not None:
            cur["proposal_id"] = clean_pid
        cur["updated_at"] = iso_now
        hist = list(cur.get("history") or [])
        hist.append(
            {
                "ts": iso_now,
                "phase": cur["phase"],
                "bot": cur["current_bot"],
                "note": clean_note or (f"Sprint completed ({clean_pid})" if clean_pid else f"Sprint {status}"),
            }
        )
        cur["history"] = hist[-MAX_SPRINT_HISTORY:]
        return cur

    return locking.update_json_locked(path, _updater, default_factory=lambda: None)


def _resolve_sprint_bot_key(repo_root: Path, ledger_path: Path, bot_name: str) -> str:
    scoped_key = f"{repo_root.name}::{bot_name}"
    slug_key = f"{derive_repo_slug(repo_root.name)}::{bot_name}"
    if ledger_path.exists() and not ledger_path.is_symlink():
        try:
            ledger = locking.read_json_locked(ledger_path, default=lambda: {"version": 1, "bots": {}})
            bots = ledger.get("bots") if isinstance(ledger, dict) else None
            if isinstance(bots, dict):
                if scoped_key in bots:
                    return scoped_key
                if bot_name in bots:
                    return bot_name
                if slug_key in bots:
                    return slug_key
        except (json.JSONDecodeError, locking.LockError, OSError):
            pass
    return scoped_key


def auto_stage_sprint_transition(
    repo_root: str | Path,
    *,
    sprint_id: str,
    phase: str,
    prev_bot: str | None = None,
    next_bot: str | None = None,
    terminal_status: str | None = None,
    outgoing_stage: str = "ready",
    note: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Update `.bcb/bot-ledger.json` stages after a sprint transition (called outside `sprint.json` lock)."""
    root = Path(repo_root).resolve()
    bcb_dir = root / ".bcb"
    if bcb_dir.is_symlink():
        raise SprintError(f"State directory '{bcb_dir}' must not be a symlink.", code="symlink_rejected")
    ledger_path = bcb_dir / "bot-ledger.json"
    if ledger_path.is_symlink():
        raise SprintError(f"Ledger path '{ledger_path}' must not be a symlink.", code="symlink_rejected")

    clean_note = _clean_single_line(note, max_len=140, field="note")
    staged: dict[str, Any] = {"outgoing": None, "incoming": None}

    if terminal_status in ("completed", "aborted"):
        target_bot = prev_bot or next_bot
        if target_bot and BOT_NAME_RE.match(target_bot):
            bot_key = _resolve_sprint_bot_key(root, ledger_path, target_bot)
            t_stage = "ready" if terminal_status == "completed" else "idle"
            _, changed = stop_policy.transition_bot_stage_if_active(
                ledger_path,
                bot_key,
                target_stage=t_stage,
                active_task_id=sprint_id if t_stage != "idle" else None,
                stage_note=clean_note or f"Sprint {sprint_id} {terminal_status}",
                now=now,
            )
            if changed:
                staged["outgoing"] = {"bot": target_bot, "bot_key": bot_key, "stage": t_stage}
        return staged

    if prev_bot and prev_bot != next_bot and BOT_NAME_RE.match(prev_bot):
        prev_key = _resolve_sprint_bot_key(root, ledger_path, prev_bot)
        _, changed = stop_policy.transition_bot_stage_if_active(
            ledger_path,
            prev_key,
            target_stage=outgoing_stage,
            active_task_id=sprint_id if outgoing_stage != "idle" else None,
            stage_note=f"Sprint {sprint_id} -> {outgoing_stage}" if outgoing_stage == "idle" else f"Handed off {sprint_id} -> {next_bot or phase}",
            now=now,
        )
        if changed:
            staged["outgoing"] = {"bot": prev_bot, "bot_key": prev_key, "stage": outgoing_stage}

    if next_bot and BOT_NAME_RE.match(next_bot):
        next_stage = PHASE_STAGE_MAP.get(phase, "scoring")
        next_key = _resolve_sprint_bot_key(root, ledger_path, next_bot)
        _, changed = stop_policy.record_bot_stage_if_not_stuck(
            ledger_path,
            next_key,
            stage=next_stage,
            active_task_id=sprint_id,
            stage_note=clean_note or f"Sprint {sprint_id} ({phase})",
            now=now,
        )
        if changed:
            staged["incoming"] = {"bot": next_bot, "bot_key": next_key, "stage": next_stage}

    return staged
