"""Atomic shared-worktree sprint pipeline state (`.bcb/sprint.json`) with parallel department squads & bounded audit loops."""

from __future__ import annotations

from datetime import datetime, timezone
import fnmatch
import json
import os
from pathlib import Path
import re
from typing import Any

from better_call_bot.adapters.base import derive_repo_slug
from better_call_bot.gates import stop_policy
from better_call_bot.linter import redact_secrets
from better_call_bot.spec import BOT_NAME_RE, VALID_DEPARTMENTS, VALID_DEPARTMENT_SET, infer_department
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
TERMINAL_SPRINT_PHASES: tuple[str, ...] = ("COMPLETE", "ABORT")
_HISTORY_PHASES: frozenset[str] = frozenset(VALID_SPRINT_PHASES) | frozenset(TERMINAL_SPRINT_PHASES)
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
PHASE_DEFAULT_DEPARTMENT: dict[str, str] = {
    "INIT": "command",
    "RESEARCH": "research",
    "PLAN": "command",
    "VALIDATE": "audit",
    "BUILD": "build",
    "AUDIT": "audit",
    "TEST": "audit",
    "SUBMIT": "build",
}
VALID_SPRINT_STATUSES: tuple[str, ...] = ("active", "completed", "aborted")
MAX_SPRINT_HISTORY = 50
MAX_SPRINT_GOAL_CHARS = 4000
MIN_AUDIT_LOOPS = 1
MAX_AUDIT_LOOPS_LIMIT = 5
DEFAULT_MAX_AUDIT_LOOPS = 3
DEFAULT_MAX_PARALLEL = 3
MAX_PARALLEL_LIMIT = 6
MAX_OWN_PATTERN_LEN = 200
_WILDCARD_CHARS = frozenset("*?[")
_READONLY_DEPARTMENTS = frozenset({"command", "research", "audit"})


class SprintError(ValueError):
    """Raised when a sprint pipeline operation violates state, loop-cap, ownership, or containment rules."""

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


_ANSI_CSI_RE = re.compile(r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]")


def _normalize_single_line_for_redaction(raw: str, *, max_scan_chars: int = 16384) -> str:
    """Bound input, replace ANSI CSI and control/line-separator chars with spaces so word boundaries survive."""
    bounded = raw[:max_scan_chars]
    bounded = _ANSI_CSI_RE.sub(" ", bounded)
    normalized = "".join(
        " " if (ord(ch) < 32 or ord(ch) == 127 or ch in ("\u2028", "\u2029")) else ch
        for ch in bounded
    )
    return " ".join(normalized.split()).strip()


def _clean_single_line(raw: str | None, *, max_len: int = 140, field: str = "note") -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str) or any(ch in raw for ch in ("\x00", "\r", "\n", "\u2028", "\u2029")):
        raise SprintError(f"{field} must be a single-line string.", code="invalid_input")
    normalized = _normalize_single_line_for_redaction(raw, max_scan_chars=max(max_len * 4, 16384))
    cleaned = redact_secrets(normalized)
    if not cleaned:
        return None
    if len(cleaned) > max_len:
        if max_len <= 3:
            return _clip_safe_text(cleaned, max(0, max_len))
        cleaned = _clip_safe_text(cleaned, max_len - 3) + "..."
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


def _validate_department(department: str) -> str:
    if not isinstance(department, str) or department.strip().lower() not in VALID_DEPARTMENT_SET:
        raise SprintError(
            f"Invalid department '{department}'; expected one of {VALID_DEPARTMENTS}.",
            code="invalid_department",
        )
    return department.strip().lower()


def _advance_audit_cycle(cur: dict[str, Any], clean_phase: str) -> tuple[int, bool, bool]:
    """Compute `(next_audit_loop, audit_seen_in_cycle, audit_loop_counted_since_build)` cleanly."""
    prev_phase = cur["phase"]
    next_loop = int(cur["audit_loop"])
    audit_seen = bool(cur.get("audit_seen_in_cycle")) or prev_phase in ("AUDIT", "TEST")
    loop_counted = bool(cur.get("audit_loop_counted_since_build"))

    if clean_phase in _PRE_AUDIT_PHASES:
        was_audit_or_post = audit_seen or (_PHASE_ORDER.get(prev_phase, 0) > _PHASE_ORDER["BUILD"])
        if was_audit_or_post and not loop_counted:
            next_loop += 1
        next_audit_seen = False
        next_loop_counted = False
    elif clean_phase == "AUDIT":
        next_audit_seen = True
        if prev_phase == "AUDIT":
            next_loop_counted = loop_counted
        elif _PHASE_ORDER.get(prev_phase, 0) > _PHASE_ORDER["AUDIT"]:
            if not loop_counted:
                next_loop += 1
            next_loop_counted = True
        else:
            next_loop_counted = False
    else:
        next_audit_seen = True
        if prev_phase == clean_phase:
            next_loop_counted = loop_counted
        elif _PHASE_ORDER.get(prev_phase, 0) > _PHASE_ORDER.get(clean_phase, 0):
            if not loop_counted:
                next_loop += 1
            next_loop_counted = True
        else:
            next_loop_counted = False

    if next_loop > int(cur["max_audit_loops"]):
        raise SprintError(
            f"Sprint '{cur['sprint_id']}' exceeded max_audit_loops ({cur['max_audit_loops']}).",
            code="max_audit_loops_exceeded",
        )
    return next_loop, next_audit_seen, next_loop_counted


def _pm_manifest_or_ledger_exists(root: Path, ledger_path: Path) -> bool:
    """Return True if `.bots/project-manager.md` exists (or PM already has a ledger entry)."""
    bots_dir = root / ".bots"
    direct = bots_dir / "project-manager.md"
    if direct.is_file() and not direct.is_symlink():
        return True
    if bots_dir.is_dir() and not bots_dir.is_symlink():
        for md in sorted(bots_dir.glob("*.md")):
            if md.is_symlink() or not md.is_file():
                continue
            try:
                head = md.read_bytes()[:4096].decode("utf-8", errors="ignore")
            except OSError:
                continue
            if re.search(r"(?m)^name:\s*['\"]?project-manager['\"]?\s*$", head):
                return True
    if ledger_path.is_file() and not ledger_path.is_symlink():
        try:
            raw = locking.read_json_locked(ledger_path, default=lambda: {"version": 1, "bots": {}})
        except (json.JSONDecodeError, locking.LockError, UnicodeDecodeError, OSError):
            return False
        bots = raw.get("bots") if isinstance(raw, dict) else None
        if isinstance(bots, dict):
            return f"{root.name}::project-manager" in bots or "project-manager" in bots
    return False


def _validate_own_pattern(raw: str) -> str:
    if not isinstance(raw, str) or any(ord(ch) < 32 or ch in "\x7f\u2028\u2029\\" for ch in raw):
        raise SprintError("Ownership pattern must be a clean POSIX relative path or glob.", code="invalid_ownership")
    cleaned = raw.strip()
    if not cleaned or len(cleaned) > MAX_OWN_PATTERN_LEN:
        raise SprintError("Ownership pattern must be 1..200 characters.", code="invalid_ownership")
    if cleaned.startswith("/"):
        raise SprintError(
            f"Ownership pattern '{raw}' must be a repo-relative POSIX path without leading '/'.",
            code="invalid_ownership",
        )
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    trailing_dir = cleaned.endswith("/")
    if trailing_dir:
        cleaned = cleaned[:-1]
    if not cleaned:
        raise SprintError(f"Ownership pattern '{raw}' must not be empty.", code="invalid_ownership")
    segments = cleaned.split("/")
    if any(seg in ("", ".", "..") for seg in segments):
        raise SprintError(
            f"Ownership pattern '{raw}' must not contain empty ('//'), '.', or '..' path segments.",
            code="invalid_ownership",
        )
    if trailing_dir:
        cleaned = f"{cleaned}/**"
    return cleaned


def _single_segment_may_intersect(seg_a: str, seg_b: str) -> bool:
    """Fail-closed intersection check between two single-path-segment glob tokens (lowercased)."""
    if seg_a == seg_b:
        return True
    wa = any(ch in _WILDCARD_CHARS for ch in seg_a)
    wb = any(ch in _WILDCARD_CHARS for ch in seg_b)
    if not wa and not wb:
        return seg_a == seg_b
    if not wa and wb:
        return fnmatch.fnmatchcase(seg_a, seg_b)
    if wa and not wb:
        return fnmatch.fnmatchcase(seg_b, seg_a)

    # Both contain wildcards: check literal prefixes and terminal extensions for provable disjointness.
    def _lit_prefix(s: str) -> str:
        out: list[str] = []
        for ch in s:
            if ch in _WILDCARD_CHARS:
                break
            out.append(ch)
        return "".join(out)

    def _lit_suffix(s: str) -> str:
        out: list[str] = []
        for ch in reversed(s):
            if ch in _WILDCARD_CHARS or ch == "]":
                break
            out.append(ch)
        return "".join(reversed(out))

    pa, pb = _lit_prefix(seg_a), _lit_prefix(seg_b)
    if pa and pb and not (pa.startswith(pb) or pb.startswith(pa)):
        return False
    sa, sb = _lit_suffix(seg_a), _lit_suffix(seg_b)
    if sa and sb and not (sa.endswith(sb) or sb.endswith(sa)):
        return False
    return True


def _glob_segments_may_intersect(segs_a: tuple[str, ...], segs_b: tuple[str, ...]) -> bool:
    """Memoized fail-closed glob intersection over normalized POSIX segments (`**` matches 0+ segments)."""
    memo: dict[tuple[int, int], bool] = {}

    def _dp(i: int, j: int) -> bool:
        key = (i, j)
        if key in memo:
            return memo[key]
        na, nb = len(segs_a), len(segs_b)
        if i == na and j == nb:
            memo[key] = True
            return True
        if i < na and segs_a[i] == "**":
            res = _dp(i + 1, j) or (j < nb and _dp(i, j + 1))
            memo[key] = res
            return res
        if j < nb and segs_b[j] == "**":
            res = _dp(i, j + 1) or (i < na and _dp(i + 1, j))
            memo[key] = res
            return res
        if i == na or j == nb:
            memo[key] = False
            return False
        res = _single_segment_may_intersect(segs_a[i], segs_b[j]) and _dp(i + 1, j + 1)
        memo[key] = res
        return res

    return _dp(0, 0)


def _expand_pattern_variants(pattern: str) -> tuple[tuple[str, ...], ...]:
    segs = tuple(pattern.lower().split("/"))
    has_wc = any(ch in _WILDCARD_CHARS for ch in pattern)
    # A static path (e.g. `src` or `src/dir`) can match either a file OR any file beneath that directory.
    if not has_wc:
        return (segs, (*segs, "**"))
    return (segs,)


def _patterns_may_overlap(p1: str, p2: str) -> bool:
    """Fail-closed cross-platform POSIX glob/path overlap detector for concurrent BUILD ownership locks."""
    for v1 in _expand_pattern_variants(p1):
        for v2 in _expand_pattern_variants(p2):
            if _glob_segments_may_intersect(v1, v2):
                return True
    return False


def check_ownership_disjoint(bot_owns: dict[str, tuple[str, ...]]) -> None:
    """Validate that concurrent BUILD bots own strictly non-overlapping repo-relative file patterns."""
    normalized: dict[str, tuple[str, ...]] = {}
    for bot, patterns in bot_owns.items():
        clean_bot = _validate_bot_name(bot)
        clean_pats = tuple(_validate_own_pattern(p) for p in patterns)
        if not clean_pats:
            raise SprintError(
                f"Concurrent BUILD bot '{clean_bot}' must declare at least one owned path/glob.",
                code="ownership_conflict",
            )
        normalized[clean_bot] = clean_pats

    items = list(normalized.items())
    for i in range(len(items)):
        bot_a, pats_a = items[i]
        for j in range(i + 1, len(items)):
            bot_b, pats_b = items[j]
            for pa in pats_a:
                for pb in pats_b:
                    if _patterns_may_overlap(pa, pb):
                        raise SprintError(
                            f"Concurrent BUILD ownership conflict between '{bot_a}' ('{pa}') and '{bot_b}' ('{pb}').",
                            code="ownership_conflict",
                        )


def _sprint_path(repo_root: str | Path) -> Path:
    root = Path(repo_root).resolve()
    bcb_dir = root / ".bcb"
    if bcb_dir.is_symlink():
        raise SprintError(f"State directory '{bcb_dir}' must not be a symlink.", code="symlink_rejected")
    path = bcb_dir / "sprint.json"
    if path.is_symlink():
        raise SprintError(f"Sprint state path '{path}' must not be a symlink.", code="symlink_rejected")
    return path


def _sanitize_active_bots(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    cleaned: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw[:MAX_PARALLEL_LIMIT]:
        if not isinstance(item, dict):
            continue
        raw_bot = item.get("bot")
        if not isinstance(raw_bot, str) or not BOT_NAME_RE.match(raw_bot.strip()):
            continue
        bot_name = raw_bot.strip()
        if bot_name in seen:
            continue
        seen.add(bot_name)
        raw_dept = str(item.get("department") or "").strip().lower()
        dept = raw_dept if raw_dept in VALID_DEPARTMENT_SET else infer_department(bot_name)
        raw_phase = str(item.get("phase") or "INIT").strip().upper()
        phase = raw_phase if raw_phase in VALID_SPRINT_PHASES else "INIT"
        raw_stage = str(item.get("stage") or "").strip().lower()
        if raw_stage not in {"idle", "pulling_inbox", "worktree", "running_tests", "scoring", "ready", "stuck"}:
            raw_stage = PHASE_STAGE_MAP.get(phase, "scoring")
        owns_raw = item.get("owns")
        owns: list[str] = []
        if isinstance(owns_raw, list):
            for pat in owns_raw[:16]:
                if isinstance(pat, str) and pat.strip():
                    try:
                        owns.append(_validate_own_pattern(pat))
                    except SprintError:
                        continue
        started_at = _clip_safe_text(
            redact_secrets(_normalize_single_line_for_redaction(str(item.get("started_at") or ""), max_scan_chars=512)),
            40,
        )
        cleaned.append(
            {
                "bot": bot_name,
                "department": dept,
                "phase": phase,
                "stage": raw_stage,
                "owns": owns,
                "started_at": started_at,
            }
        )
    return cleaned


def _sanitize_sprint_owned_globs(raw: Any) -> dict[str, list[str]]:
    if not isinstance(raw, dict):
        return {}
    cleaned: dict[str, list[str]] = {}
    for raw_bot, raw_pats in raw.items():
        if len(cleaned) >= 32:
            break
        if not isinstance(raw_bot, str) or not BOT_NAME_RE.match(raw_bot.strip()):
            continue
        bot_name = raw_bot.strip()
        if not isinstance(raw_pats, (list, tuple)):
            continue
        pats: list[str] = []
        seen: set[str] = set()
        for pat in raw_pats[:32]:
            if isinstance(pat, str) and pat.strip():
                try:
                    norm = _validate_own_pattern(pat)
                except SprintError:
                    continue
                if norm not in seen:
                    seen.add(norm)
                    pats.append(norm)
        if pats:
            cleaned[bot_name] = pats
    return cleaned


def _merge_participants(existing: list[str], *more: str | None) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for candidate in [*existing, *more]:
        if isinstance(candidate, str) and BOT_NAME_RE.match(candidate.strip()):
            clean = candidate.strip()
            if clean not in seen:
                seen.add(clean)
                result.append(clean)
    return result[:32]


def _clip_safe_text(text: str, max_len: int) -> str:
    if max_len <= 0:
        return ""
    if len(text) <= max_len:
        return text
    clipped = text[:max_len].rstrip()
    # Avoid slicing anywhere inside `[REDACTED...]` (including partial `[RED` prefixes).
    m = re.search(r"\[(?:R(?:E(?:D(?:A(?:C(?:T(?:E(?:D(?::[^\]]*)?)?)?)?)?)?)?)?)?$", clipped)
    if m:
        clipped = clipped[: m.start()].rstrip()
    return clipped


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
    raw_dept = raw.get("active_department")
    active_dept = (
        raw_dept.strip().lower()
        if isinstance(raw_dept, str) and raw_dept.strip().lower() in VALID_DEPARTMENT_SET
        else PHASE_DEFAULT_DEPARTMENT.get(phase, "command")
    )
    raw_max_par = raw.get("max_parallel", DEFAULT_MAX_PARALLEL)
    if isinstance(raw_max_par, bool) or not isinstance(raw_max_par, int):
        max_parallel = DEFAULT_MAX_PARALLEL
    else:
        max_parallel = max(1, min(MAX_PARALLEL_LIMIT, raw_max_par))
    active_bots = _sanitize_active_bots(raw.get("active_bots"))
    goal_norm = _normalize_single_line_for_redaction(
        str(raw.get("goal") or ""),
        max_scan_chars=max(MAX_SPRINT_GOAL_CHARS * 4, 16384),
    )
    goal = _clip_safe_text(redact_secrets(goal_norm), MAX_SPRINT_GOAL_CHARS)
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
    hist_bots: list[str] = []
    if isinstance(raw_hist, list):
        for item in raw_hist[-MAX_SPRINT_HISTORY:]:
            if not isinstance(item, dict):
                continue
            h_ts = _clip_safe_text(
                redact_secrets(_normalize_single_line_for_redaction(str(item.get("ts") or ""), max_scan_chars=512)),
                40,
            )
            h_phase = str(item.get("phase") or "").strip().upper()
            if h_phase not in _HISTORY_PHASES:
                h_phase = "INIT"
            h_bot_raw = item.get("bot")
            h_bot = (
                h_bot_raw.strip()
                if isinstance(h_bot_raw, str) and BOT_NAME_RE.match(h_bot_raw.strip())
                else None
            )
            if h_bot:
                hist_bots.append(h_bot)
            h_note_raw = item.get("note")
            h_note_norm = (
                _normalize_single_line_for_redaction(h_note_raw, max_scan_chars=2048)
                if isinstance(h_note_raw, str) and h_note_raw.strip()
                else ""
            )
            h_note = _clip_safe_text(redact_secrets(h_note_norm), 140) if h_note_norm else None
            history.append({"ts": h_ts, "phase": h_phase, "bot": h_bot, "note": h_note})

    raw_parts = raw.get("participants")
    part_seed = [p for p in raw_parts if isinstance(p, str)] if isinstance(raw_parts, list) else []
    participants = _merge_participants(
        part_seed,
        current_bot,
        *(slot["bot"] for slot in active_bots),
        *hist_bots,
    )

    started_at = _clip_safe_text(
        redact_secrets(_normalize_single_line_for_redaction(str(raw.get("started_at") or ""), max_scan_chars=512)),
        40,
    )
    updated_at = _clip_safe_text(
        redact_secrets(_normalize_single_line_for_redaction(str(raw.get("updated_at") or ""), max_scan_chars=512)),
        40,
    )
    sprint_owned_globs = _sanitize_sprint_owned_globs(raw.get("sprint_owned_globs"))
    for slot in active_bots:
        if slot.get("phase") == "BUILD" and slot.get("owns"):
            bucket = list(sprint_owned_globs.get(slot["bot"], []))
            for pat in slot["owns"]:
                if pat not in bucket:
                    bucket.append(pat)
            if bucket:
                sprint_owned_globs[slot["bot"]] = bucket[:32]
    raw_pid = raw.get("proposal_id")
    proposal_id: str | None = None
    if isinstance(raw_pid, str) and raw_pid.strip():
        try:
            proposal_id = bundler._validate_bundle_id(raw_pid.strip(), label="proposal_id")
        except bundler.BundleError:
            proposal_id = None
    return {
        "version": 2,
        "sprint_id": sprint_id,
        "status": status,
        "goal": goal,
        "phase": phase,
        "current_bot": current_bot,
        "active_department": active_dept,
        "max_parallel": max_parallel,
        "active_bots": active_bots,
        "sprint_owned_globs": sprint_owned_globs,
        "participants": participants,
        "shared_worktree": shared_wt,
        "shared_branch": shared_branch,
        "proposal_id": proposal_id,
        "audit_loop": audit_loop,
        "max_audit_loops": max_loops,
        "audit_seen_in_cycle": bool(raw.get("audit_seen_in_cycle", phase in ("AUDIT", "TEST"))),
        "audit_loop_counted_since_build": bool(raw.get("audit_loop_counted_since_build", False)),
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
    max_parallel: int = DEFAULT_MAX_PARALLEL,
    force_abort_existing: bool = False,
    now: datetime | None = None,
    prev_bot_out: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Initialize a new active sprint in `.bcb/sprint.json` (fails closed if another sprint is active)."""
    clean_id = _validate_sprint_id(sprint_id)
    clean_owner = _validate_bot_name(owner)
    clean_goal = _clean_single_line(goal, max_len=MAX_SPRINT_GOAL_CHARS, field="goal")
    if not clean_goal:
        raise SprintError("Sprint goal must be non-empty.", code="invalid_goal")
    if isinstance(max_audit_loops, bool) or not isinstance(max_audit_loops, int) or not (
        MIN_AUDIT_LOOPS <= max_audit_loops <= MAX_AUDIT_LOOPS_LIMIT
    ):
        raise SprintError(
            f"max_audit_loops must be an integer in {MIN_AUDIT_LOOPS}..{MAX_AUDIT_LOOPS_LIMIT}.",
            code="invalid_loop_cap",
        )
    if isinstance(max_parallel, bool) or not isinstance(max_parallel, int) or not (1 <= max_parallel <= MAX_PARALLEL_LIMIT):
        raise SprintError(
            f"max_parallel must be an integer in 1..{MAX_PARALLEL_LIMIT}.",
            code="invalid_parallel_cap",
        )
    path = _sprint_path(repo_root)
    iso_now = _iso_utc(now)
    owner_dept = infer_department(clean_owner)

    def _updater(existing: Any) -> dict[str, Any]:
        cur = _sanitize_sprint_record(existing)
        if cur is not None and cur["status"] == "active" and not force_abort_existing:
            raise SprintError(
                f"Active sprint '{cur['sprint_id']}' already exists; complete or abort it first.",
                code="sprint_already_active",
            )
        if prev_bot_out is not None:
            if cur is not None and cur["status"] == "active":
                prev_bot_out["prev_bot"] = cur.get("current_bot")
                prev_bot_out["prev_bots"] = list(
                    dict.fromkeys(
                        [
                            b
                            for b in [
                                cur.get("current_bot"),
                                *(s["bot"] for s in cur.get("active_bots") or []),
                                *(cur.get("participants") or []),
                            ]
                            if b
                        ]
                    )
                )
                prev_bot_out["aborted_sprint_id"] = cur.get("sprint_id")
            else:
                prev_bot_out["prev_bot"] = None
                prev_bot_out["prev_bots"] = []
                prev_bot_out["aborted_sprint_id"] = None
        return {
            "version": 2,
            "sprint_id": clean_id,
            "status": "active",
            "goal": clean_goal,
            "phase": "INIT",
            "current_bot": clean_owner,
            "active_department": owner_dept,
            "max_parallel": max_parallel,
            "active_bots": [
                {
                    "bot": clean_owner,
                    "department": owner_dept,
                    "phase": "INIT",
                    "stage": PHASE_STAGE_MAP["INIT"],
                    "owns": [],
                    "started_at": iso_now,
                }
            ],
            "sprint_owned_globs": {},
            "participants": [clean_owner],
            "shared_worktree": None,
            "shared_branch": None,
            "proposal_id": None,
            "audit_loop": 0,
            "max_audit_loops": max_audit_loops,
            "audit_seen_in_cycle": False,
            "audit_loop_counted_since_build": False,
            "started_at": iso_now,
            "updated_at": iso_now,
            "history": [
                {
                    "ts": iso_now,
                    "phase": "INIT",
                    "bot": clean_owner,
                    "note": f"Initialized sprint: {_clip_safe_text(clean_goal, 110)}",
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
    prev_bot_out: dict[str, Any] | None = None,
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
        prev_active = [s["bot"] for s in (cur.get("active_bots") or [])]
        if prev_bot_out is not None:
            prev_bot_out["prev_bot"] = prev_bot
            prev_bot_out["prev_bots"] = list(dict.fromkeys([b for b in [prev_bot, *prev_active] if b]))
        was_audit_or_post_build = bool(cur.get("audit_seen_in_cycle")) or (
            _PHASE_ORDER.get(prev_phase, 0) > _PHASE_ORDER["BUILD"]
        )
        next_loop, next_seen, next_counted = _advance_audit_cycle(cur, "BUILD")
        cur["shared_worktree"] = rel_wt
        cur["shared_branch"] = branch_name
        cur["current_bot"] = clean_owner
        cur["phase"] = "BUILD"
        cur["active_department"] = "build"
        cur["active_bots"] = [
            {
                "bot": clean_owner,
                "department": "build",
                "phase": "BUILD",
                "stage": PHASE_STAGE_MAP["BUILD"],
                "owns": [],
                "started_at": iso_now,
            }
        ]
        cur["participants"] = _merge_participants(cur.get("participants") or [], clean_owner)
        cur["audit_loop"] = next_loop
        cur["audit_seen_in_cycle"] = next_seen
        cur["audit_loop_counted_since_build"] = next_counted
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
    prev_bot_out: dict[str, Any] | None = None,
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
        prev_active = [s["bot"] for s in (cur.get("active_bots") or [])]
        if prev_bot_out is not None:
            prev_bot_out["prev_bot"] = prev_bot
            prev_bot_out["prev_bots"] = list(dict.fromkeys([b for b in [prev_bot, *prev_active] if b]))
        is_coalesce = (
            (prev_phase == clean_phase)
            and (prev_bot == clean_bot)
            and (not (bool(cur.get("audit_seen_in_cycle")) or prev_phase in ("AUDIT", "TEST")))
        )
        next_loop, audit_seen, loop_counted = _advance_audit_cycle(cur, clean_phase)
        dept = PHASE_DEFAULT_DEPARTMENT.get(clean_phase, infer_department(clean_bot))
        cur["phase"] = clean_phase
        cur["current_bot"] = clean_bot
        cur["active_department"] = dept
        cur["active_bots"] = [
            {
                "bot": clean_bot,
                "department": dept,
                "phase": clean_phase,
                "stage": PHASE_STAGE_MAP.get(clean_phase, "scoring"),
                "owns": [],
                "started_at": iso_now,
            }
        ]
        cur["participants"] = _merge_participants(cur.get("participants") or [], clean_bot)
        cur["audit_loop"] = next_loop
        cur["audit_seen_in_cycle"] = audit_seen
        cur["audit_loop_counted_since_build"] = loop_counted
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


def fanout_sprint(
    repo_root: str | Path,
    sprint_id: str,
    *,
    phase: str,
    department: str | None = None,
    bots: list[str] | tuple[str, ...],
    bot_owns: dict[str, list[str] | tuple[str, ...]] | None = None,
    note: str | None = None,
    now: datetime | None = None,
    prev_bots_out: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Dispatch a parallel department squad (`1..max_parallel` bots) inside an active sprint."""
    clean_id = _validate_sprint_id(sprint_id)
    clean_phase = str(phase or "").strip().upper()
    if clean_phase not in VALID_SPRINT_PHASES:
        raise SprintError(f"Invalid sprint phase '{phase}'; expected one of {VALID_SPRINT_PHASES}.", code="invalid_phase")
    clean_dept = _validate_department(department or PHASE_DEFAULT_DEPARTMENT.get(clean_phase, "build"))
    if not isinstance(bots, (list, tuple)) or not bots:
        raise SprintError("fanout requires at least one bot.", code="invalid_bot")

    clean_bots: list[str] = []
    seen_bots: set[str] = set()
    for raw_b in bots:
        cb = _validate_bot_name(raw_b)
        if cb not in seen_bots:
            seen_bots.add(cb)
            clean_bots.append(cb)

    normalized_owns: dict[str, tuple[str, ...]] = {}
    if bot_owns:
        for b_name, pats in bot_owns.items():
            cb = _validate_bot_name(b_name)
            if cb not in seen_bots:
                raise SprintError(
                    f"bot_owns contains bot '{cb}' which is not in the fanout bots list.",
                    code="invalid_ownership",
                )
            normalized_owns[cb] = tuple(_validate_own_pattern(p) for p in pats)

    # Concurrent BUILD bots MUST own strictly disjoint paths to prevent worktree write races.
    if clean_phase == "BUILD" and len(clean_bots) > 1:
        build_owns = {b: normalized_owns.get(b, ()) for b in clean_bots}
        check_ownership_disjoint(build_owns)

    clean_note = _clean_single_line(note, max_len=140, field="note")
    path = _sprint_path(repo_root)
    iso_now = _iso_utc(now)

    def _updater(existing: Any) -> dict[str, Any]:
        cur = _sanitize_sprint_record(existing)
        if cur is None or cur["status"] != "active" or cur["sprint_id"] != clean_id:
            raise SprintError(f"Active sprint '{clean_id}' not found.", code="sprint_not_active")
        cap = int(cur.get("max_parallel", DEFAULT_MAX_PARALLEL))
        if len(clean_bots) > cap:
            raise SprintError(
                f"Requested {len(clean_bots)} concurrent bots, exceeding sprint max_parallel ({cap}).",
                code="parallel_cap_exceeded",
            )
        prev_phase = cur["phase"]
        prev_bot = cur.get("current_bot")
        prev_active = [s["bot"] for s in (cur.get("active_bots") or [])]
        if prev_bots_out is not None:
            prev_bots_out["prev_bots"] = list(dict.fromkeys([b for b in [prev_bot, *prev_active] if b]))
            prev_bots_out["prev_department"] = cur.get("active_department")
        next_loop, audit_seen, loop_counted = _advance_audit_cycle(cur, clean_phase)

        stage_for_phase = PHASE_STAGE_MAP.get(clean_phase, "scoring")
        cur["phase"] = clean_phase
        cur["current_bot"] = clean_bots[0]
        cur["active_department"] = clean_dept
        cur["active_bots"] = [
            {
                "bot": b,
                "department": clean_dept,
                "phase": clean_phase,
                "stage": stage_for_phase,
                "owns": list(normalized_owns.get(b, ())),
                "started_at": iso_now,
            }
            for b in clean_bots
        ]
        owned_globs = _sanitize_sprint_owned_globs(cur.get("sprint_owned_globs"))
        if clean_phase == "BUILD" and normalized_owns:
            for b_name in clean_bots:
                pats = normalized_owns.get(b_name, ())
                if not pats:
                    continue
                bucket = list(owned_globs.get(b_name, []))
                for pat in pats:
                    if pat not in bucket:
                        bucket.append(pat)
                owned_globs[b_name] = bucket[:32]
        cur["sprint_owned_globs"] = owned_globs
        cur["participants"] = _merge_participants(cur.get("participants") or [], *clean_bots)
        cur["audit_loop"] = next_loop
        cur["audit_seen_in_cycle"] = audit_seen
        cur["audit_loop_counted_since_build"] = loop_counted
        cur["updated_at"] = iso_now
        hist = list(cur.get("history") or [])
        hist.append(
            {
                "ts": iso_now,
                "phase": clean_phase,
                "bot": clean_bots[0],
                "note": clean_note or f"Fanout {clean_dept} squad ({len(clean_bots)}): {', '.join(clean_bots)}",
            }
        )
        cur["history"] = hist[-MAX_SPRINT_HISTORY:]
        return cur

    return locking.update_json_locked(path, _updater, default_factory=lambda: None)


def checkin_sprint(
    repo_root: str | Path,
    sprint_id: str,
    *,
    bot: str,
    note: str | None = None,
    now: datetime | None = None,
    checked_in_out: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Mark one active squad bot finished and remove it from `active_bots[]`."""
    clean_id = _validate_sprint_id(sprint_id)
    clean_bot = _validate_bot_name(bot)
    clean_note = _clean_single_line(note, max_len=140, field="note")
    path = _sprint_path(repo_root)
    iso_now = _iso_utc(now)

    def _updater(existing: Any) -> dict[str, Any]:
        cur = _sanitize_sprint_record(existing)
        if cur is None or cur["status"] != "active" or cur["sprint_id"] != clean_id:
            raise SprintError(f"Active sprint '{clean_id}' not found.", code="sprint_not_active")
        active = list(cur.get("active_bots") or [])
        matched = next((s for s in active if s["bot"] == clean_bot), None)
        if matched is None and cur.get("current_bot") != clean_bot:
            raise SprintError(
                f"Bot '{clean_bot}' is not currently active in sprint '{clean_id}'.",
                code="bot_not_active",
            )
        remaining = [s for s in active if s["bot"] != clean_bot]
        bot_dept = matched["department"] if matched else (cur.get("active_department") or infer_department(clean_bot))
        if checked_in_out is not None:
            checked_in_out["department"] = bot_dept
            checked_in_out["phase"] = matched["phase"] if matched else cur["phase"]
        cur["active_bots"] = remaining
        cur["current_bot"] = remaining[0]["bot"] if remaining else None
        cur["updated_at"] = iso_now
        hist = list(cur.get("history") or [])
        hist.append(
            {
                "ts": iso_now,
                "phase": cur["phase"],
                "bot": clean_bot,
                "note": clean_note or f"Checked in {clean_bot} ({bot_dept})",
            }
        )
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
    participants_out: dict[str, Any] | None = None,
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
    terminal_phase = "COMPLETE" if status == "completed" else "ABORT"

    def _updater(existing: Any) -> dict[str, Any]:
        cur = _sanitize_sprint_record(existing)
        if cur is None or cur["status"] != "active" or cur["sprint_id"] != clean_id:
            raise SprintError(f"Active sprint '{clean_id}' not found.", code="sprint_not_active")
        parts = _merge_participants(
            cur.get("participants") or [],
            cur.get("current_bot"),
            *(s["bot"] for s in (cur.get("active_bots") or [])),
        )
        if participants_out is not None:
            participants_out["participants"] = parts
            participants_out["current_bot"] = cur.get("current_bot")
        cur["status"] = status
        cur["active_bots"] = []
        cur["participants"] = parts
        if clean_pid is not None:
            cur["proposal_id"] = clean_pid
        cur["updated_at"] = iso_now
        hist = list(cur.get("history") or [])
        hist.append(
            {
                "ts": iso_now,
                "phase": terminal_phase,
                "bot": cur["current_bot"],
                "note": clean_note or (f"Sprint completed ({clean_pid})" if clean_pid else f"Sprint {status}"),
            }
        )
        cur["history"] = hist[-MAX_SPRINT_HISTORY:]
        return cur

    return locking.update_json_locked(path, _updater, default_factory=lambda: None)


def _pending_proposal_bots(repo_root: Path) -> set[str]:
    """Return bot names that currently own at least one pending bundle under `.bot-proposals/`."""
    owners: set[str] = set()
    p_dir = repo_root / ".bot-proposals"
    if not p_dir.is_dir() or p_dir.is_symlink():
        return owners
    for child in p_dir.iterdir():
        if child.name.startswith(".") or child.name in bundler.RESERVED_PROPOSAL_DIRS or child.is_symlink() or not child.is_dir():
            continue
        packet = child / "state-packet.v1.json"
        if packet.is_file() and not packet.is_symlink():
            try:
                data = json.loads(packet.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    raw_bot = data.get("bot_name") or data.get("bot")
                    if isinstance(raw_bot, str) and raw_bot.strip():
                        owners.add(raw_bot.strip().split("::")[-1])
                        continue
            except (json.JSONDecodeError, OSError, UnicodeDecodeError):
                pass
        if "-" in child.name:
            prefix = child.name.rsplit("-", 1)[0]
            if BOT_NAME_RE.match(prefix):
                owners.add(prefix)
    return owners


def _resolve_matching_sprint_bot_keys(repo_root: Path, ledger_path: Path, bot_name: str) -> list[str]:
    scoped_key = f"{repo_root.name}::{bot_name}"
    slug_key = f"{derive_repo_slug(repo_root.name)}::{bot_name}"
    candidates = list(dict.fromkeys([scoped_key, bot_name, slug_key]))
    if ledger_path.exists() and not ledger_path.is_symlink():
        try:
            ledger = locking.read_json_locked(ledger_path, default=lambda: {"version": 1, "bots": {}})
            bots = ledger.get("bots") if isinstance(ledger, dict) else None
            if isinstance(bots, dict):
                matched = [k for k in candidates if k in bots]
                if matched:
                    return matched
        except (json.JSONDecodeError, locking.LockError, OSError):
            pass
    return [scoped_key]


def _resolve_sprint_bot_key(repo_root: Path, ledger_path: Path, bot_name: str) -> str:
    return _resolve_matching_sprint_bot_keys(repo_root, ledger_path, bot_name)[0]


def auto_stage_sprint_transition(
    repo_root: str | Path,
    *,
    sprint_id: str,
    phase: str,
    prev_bot: str | None = None,
    next_bot: str | None = None,
    outgoing_bots: list[str] | None = None,
    incoming_bots: list[str] | None = None,
    settle_participants: list[str] | None = None,
    terminal_status: str | None = None,
    outgoing_stage: str = "ready",
    outgoing_expected_task_id: str | None = None,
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
    staged: dict[str, Any] = {"outgoing": None, "incoming": None, "settled_idle": [], "incoming_squad": []}

    if terminal_status in ("completed", "aborted"):
        proposal_owners = _pending_proposal_bots(root) if terminal_status == "completed" else set()
        lead_bot = prev_bot or next_bot
        all_parts = list(dict.fromkeys([b for b in [*(settle_participants or []), lead_bot] if b and BOT_NAME_RE.match(b)]))

        for part in all_parts:
            keys = _resolve_matching_sprint_bot_keys(root, ledger_path, part)
            if terminal_status == "completed" and part in proposal_owners:
                for bot_key in keys:
                    _, changed = stop_policy.transition_bot_stage_if_active(
                        ledger_path,
                        bot_key,
                        target_stage="ready",
                        active_task_id=sprint_id,
                        stage_note=clean_note or f"Sprint {sprint_id} completed",
                        now=now,
                    )
                    if changed and part == lead_bot and staged["outgoing"] is None:
                        staged["outgoing"] = {"bot": part, "bot_key": bot_key, "stage": "ready"}
            else:
                for bot_key in keys:
                    _, changed = stop_policy.settle_bot_to_idle_if_not_stuck(
                        ledger_path,
                        bot_key,
                        expected_task_id=sprint_id,
                        expected_sprint_id=sprint_id,
                        stage_note=clean_note or f"Sprint {sprint_id} {terminal_status} -> Bot Desks",
                        now=now,
                    )
                    if changed:
                        staged["settled_idle"].append({"bot": part, "bot_key": bot_key, "stage": "idle"})
                        if part == lead_bot and staged["outgoing"] is None:
                            staged["outgoing"] = {"bot": part, "bot_key": bot_key, "stage": "idle"}
        return staged

    in_list = list(dict.fromkeys([b for b in [*(incoming_bots or []), next_bot] if b and BOT_NAME_RE.match(b)]))
    in_set = set(in_list)
    out_list = list(dict.fromkeys([b for b in [*(outgoing_bots or []), prev_bot] if b and BOT_NAME_RE.match(b) and b not in in_set]))

    out_expected_tid = outgoing_expected_task_id if outgoing_expected_task_id is not None else sprint_id
    for out_b in out_list:
        for out_key in _resolve_matching_sprint_bot_keys(root, ledger_path, out_b):
            if outgoing_stage == "idle":
                _, changed = stop_policy.settle_bot_to_idle_if_not_stuck(
                    ledger_path,
                    out_key,
                    expected_task_id=out_expected_tid,
                    expected_sprint_id=sprint_id,
                    stage_note=clean_note or f"Sprint {sprint_id} -> idle",
                    now=now,
                )
            else:
                _, changed = stop_policy.transition_bot_stage_if_active(
                    ledger_path,
                    out_key,
                    target_stage=outgoing_stage,
                    active_task_id=sprint_id,
                    stage_note=clean_note or f"Handed off {sprint_id} -> {', '.join(in_list) if in_list else phase}",
                    now=now,
                )
            if changed:
                rec = {"bot": out_b, "bot_key": out_key, "stage": outgoing_stage}
                if staged["outgoing"] is None:
                    staged["outgoing"] = rec
                if outgoing_stage == "idle":
                    staged["settled_idle"].append(rec)

    next_stage = PHASE_STAGE_MAP.get(phase, "scoring")
    for in_b in in_list:
        if in_b == "project-manager" and not _pm_manifest_or_ledger_exists(root, ledger_path):
            continue
        in_key = _resolve_sprint_bot_key(root, ledger_path, in_b)
        _, changed = stop_policy.record_bot_stage_if_not_stuck(
            ledger_path,
            in_key,
            stage=next_stage,
            active_task_id=sprint_id,
            active_sprint_id=sprint_id,
            stage_note=clean_note or f"Sprint {sprint_id} ({phase})",
            now=now,
        )
        if changed:
            rec = {"bot": in_b, "bot_key": in_key, "stage": next_stage}
            staged["incoming_squad"].append(rec)
            if staged["incoming"] is None:
                staged["incoming"] = rec

    return staged
