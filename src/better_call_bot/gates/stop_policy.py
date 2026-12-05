"""Gate 3: Anti-thrashing stop policy, normalized `Sig_failure` 2-strike `STUCK` lock, and caps."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import math
import os
from pathlib import Path
import re
import tempfile
from typing import Any

from better_call_bot.gates.dispatch import is_bot_originated_event
from better_call_bot.spec import BotSpec, ResourceLimits
from better_call_bot.storage.locking import update_json_locked

VALID_BOT_STAGES: tuple[str, ...] = (
    "idle",
    "pulling_inbox",
    "worktree",
    "running_tests",
    "scoring",
    "ready",
    "stuck",
)
ACTIVE_BOT_STAGES: frozenset[str] = frozenset(
    {"pulling_inbox", "worktree", "running_tests", "scoring"}
)

_WORKTREE_PATH_RE = re.compile(r"(?:[A-Za-z]:)?(?:/[^\n'\";:]*?)?\.bcb/worktrees/[^/\s'\";:]+/?")
_TMP_PATH_RE = re.compile(r"(?:/private)?(?:/tmp|/var/folders/[^\s/'\";:]+/[^\s/'\";:]+/T)/[^/\s'\";:]+/?")
_TMP_BARE_RE = re.compile(r"(?:/private)?/tmp/")
_HEX_ADDR_RE = re.compile(r"0x[0-9a-fA-F]+")
_ISO_TS_RE = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?")
_DURATION_RE = re.compile(r"\bin\s+\d+(?:\.\d+)?s\b", re.I)


@dataclass(frozen=True)
class StopDecision:
    allowed: bool
    status: str  # "ok" | "skipped_guard" | "cap_exceeded" | "STUCK"
    reason: str
    failure_sig: str | None = None


def _utc_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _parse_iso(ts: str) -> datetime:
    cleaned = ts.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def normalize_failure_output(stderr_or_traceback: str) -> str:
    """Strip transient worktree paths, `/tmp`/`$TMPDIR` dirs, hex pointers, timestamps, and durations."""
    text = stderr_or_traceback.strip()
    text = _WORKTREE_PATH_RE.sub("<WORKTREE>/", text)
    for env_tmp in (os.environ.get("TMPDIR"), tempfile.gettempdir()):
        if env_tmp:
            base_tmp = env_tmp.rstrip("/")
            if base_tmp and base_tmp not in ("/tmp", "/private/tmp"):
                text = re.sub(
                    re.escape(base_tmp) + r"/[^/\s'\";:]+/?",
                    "<TMP>/",
                    text,
                )
                text = text.replace(base_tmp + "/", "<TMP>/")
    text = _TMP_PATH_RE.sub("<TMP>/", text)
    text = _TMP_BARE_RE.sub("<TMP>/", text)
    text = _HEX_ADDR_RE.sub("<ADDR>", text)
    text = _ISO_TS_RE.sub("<TS>", text)
    text = _DURATION_RE.sub("in <DUR>", text)
    text = re.sub(r"\s+", " ", text).strip().lower()
    return text


def compute_failure_signature(stderr_or_traceback: str) -> str:
    """Compute canonical `Sig_failure = SHA256(Normalize(Stderr || Traceback))`."""
    normalized = normalize_failure_output(stderr_or_traceback)
    return hashlib.sha256(normalized.encode("utf-8", errors="replace")).hexdigest()


def check_pre_run_guards(
    bot_key: str,
    spec: BotSpec,
    ledger: Mapping[str, Any],
    *,
    now: datetime | None = None,
    event_headers: Mapping[str, Any] | None = None,
) -> StopDecision:
    """Verify `X-Bot-Execution-ID`, `enabled`, `STUCK`, cooldown, daily runs/proposals, and hourly tokens."""
    if is_bot_originated_event(event_headers):
        return StopDecision(False, "skipped_guard", "recursive_x_bot_execution_id")

    if not spec.enabled:
        return StopDecision(False, "skipped_guard", "bot_disabled")

    bots = ledger.get("bots") if isinstance(ledger, Mapping) else None
    entry = bots.get(bot_key) if isinstance(bots, Mapping) else None
    if not isinstance(entry, Mapping):
        return StopDecision(True, "ok", "ready")

    if entry.get("status") == "STUCK":
        return StopDecision(False, "STUCK", "task_marked_stuck")

    if entry.get("enabled") is False:
        return StopDecision(False, "skipped_guard", "bot_disabled_in_ledger")

    current_dt = _utc_now(now)

    last_run_at = entry.get("last_run_at")
    if isinstance(last_run_at, str) and last_run_at.strip():
        try:
            elapsed = (current_dt - _parse_iso(last_run_at)).total_seconds()
        except (ValueError, TypeError):
            elapsed = float(spec.trigger.cooldown_seconds)
        if elapsed < spec.trigger.cooldown_seconds:
            return StopDecision(
                False,
                "skipped_guard",
                f"cooldown_active:{int(elapsed)}s<{spec.trigger.cooldown_seconds}s",
            )

    def _safe_nonneg_int(val: object) -> int:
        if isinstance(val, bool):
            return 0
        if isinstance(val, int):
            return val if val >= 0 else 0
        if isinstance(val, float):
            return int(val) if math.isfinite(val) and val >= 0 else 0
        if isinstance(val, str):
            try:
                parsed = int(val.strip())
                return parsed if parsed >= 0 else 0
            except ValueError:
                return 0
        return 0

    today_str = current_dt.strftime("%Y-%m-%d")
    same_day = entry.get("runs_date") == today_str
    runs_today = _safe_nonneg_int(entry.get("runs_today", 0)) if same_day else 0
    if runs_today >= spec.resource_limits.max_runs_per_day:
        return StopDecision(
            False,
            "skipped_guard",
            f"max_runs_per_day_reached:{runs_today}>={spec.resource_limits.max_runs_per_day}",
        )

    proposals_today = _safe_nonneg_int(entry.get("proposals_today", 0)) if same_day else 0
    if proposals_today >= spec.resource_limits.max_daily_proposals:
        return StopDecision(
            False,
            "skipped_guard",
            f"max_daily_proposals_reached:{proposals_today}>={spec.resource_limits.max_daily_proposals}",
        )

    tokens_window = entry.get("tokens_window")
    if isinstance(tokens_window, list):
        tokens_last_hour = 0
        for item in tokens_window:
            if not isinstance(item, Mapping):
                continue
            ts_val = item.get("ts")
            tok_val = _safe_nonneg_int(item.get("tokens", 0))
            if isinstance(ts_val, str):
                try:
                    age = (current_dt - _parse_iso(ts_val)).total_seconds()
                except (ValueError, TypeError):
                    continue
                if age <= 3600.0:
                    tokens_last_hour += tok_val
        if tokens_last_hour >= spec.resource_limits.hourly_token_cap:
            return StopDecision(
                False,
                "skipped_guard",
                f"hourly_token_cap_reached:{tokens_last_hour}>={spec.resource_limits.hourly_token_cap}",
            )

    return StopDecision(True, "ok", "ready")


def check_in_run_guards(
    *,
    retry_count: int = 0,
    turn_count: int,
    tokens_used: int,
    cost_usd: float,
    elapsed_seconds: float,
    limits: ResourceLimits,
) -> StopDecision:
    """Enforce retries, turns, per-execution tokens, USD spend, and watchdog caps."""
    for field_name, val in (
        ("retry_count", retry_count),
        ("turn_count", turn_count),
        ("tokens_used", tokens_used),
        ("cost_usd", cost_usd),
        ("elapsed_seconds", elapsed_seconds),
    ):
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)) or float(val) < 0:
            return StopDecision(False, "cap_exceeded", f"invalid_metric:{field_name}")
    if retry_count > limits.max_retries:
        return StopDecision(False, "cap_exceeded", f"max_retries_exceeded:{retry_count}>{limits.max_retries}")
    if turn_count > limits.max_turns:
        return StopDecision(False, "cap_exceeded", f"max_turns_exceeded:{turn_count}>{limits.max_turns}")
    if tokens_used > limits.max_tokens_per_execution:
        return StopDecision(
            False,
            "cap_exceeded",
            f"max_tokens_per_execution_exceeded:{tokens_used}>{limits.max_tokens_per_execution}",
        )
    if cost_usd > limits.cost_cap_usd:
        return StopDecision(
            False,
            "cap_exceeded",
            f"cost_cap_usd_exceeded:{cost_usd:.4f}>{limits.cost_cap_usd:.4f}",
        )
    if elapsed_seconds > limits.watchdog_timeout_seconds:
        return StopDecision(
            False,
            "cap_exceeded",
            f"watchdog_timeout_exceeded:{elapsed_seconds:.1f}s>{limits.watchdog_timeout_seconds}s",
        )
    return StopDecision(True, "ok", "within_limits")


class FailureTracker:
    """Tracks consecutive normalized failure signatures and trips `STUCK` on 2 strikes."""

    def __init__(self) -> None:
        self.history: list[str] = []

    def record_failure(self, stderr_or_traceback: str, *, max_retries: int = 2) -> StopDecision:
        sig = compute_failure_signature(stderr_or_traceback)
        if self.history and self.history[-1] == sig:
            self.history.append(sig)
            return StopDecision(
                allowed=False,
                status="STUCK",
                reason="2_strike_identical_failure_signature",
                failure_sig=sig,
            )
        self.history.append(sig)
        if len(self.history) > max_retries:
            return StopDecision(
                allowed=False,
                status="STUCK",
                reason="max_retries_exhausted",
                failure_sig=sig,
            )
        return StopDecision(
            allowed=True,
            status="retry_allowed",
            reason="failure_recorded_retry_permitted",
            failure_sig=sig,
        )


def record_ledger_run(
    ledger_path: str | Path,
    bot_key: str,
    *,
    trigger_hash: str | None,
    tokens_used: int,
    status: str,
    proposal_created: bool = False,
    last_proposal_id: str | None = None,
    failure_sig: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Atomically record a run into `.bcb/bot-ledger.json`."""
    current_dt = _utc_now(now)
    iso_now = current_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    today_str = current_dt.strftime("%Y-%m-%d")

    def _updater(state: Any) -> dict[str, Any]:
        if not isinstance(state, dict):
            state = {"version": 1, "bots": {}}
        bots = state.setdefault("bots", {})
        if not isinstance(bots, dict):
            bots = {}
            state["bots"] = bots
        prev = dict(bots.get(bot_key) or {})
        def _safe_nonneg_int(val: object) -> int:
            if isinstance(val, bool):
                return 0
            if isinstance(val, int):
                return val if val >= 0 else 0
            if isinstance(val, float):
                return int(val) if math.isfinite(val) and val >= 0 else 0
            if isinstance(val, str):
                try:
                    parsed = int(val.strip())
                    return parsed if parsed >= 0 else 0
                except ValueError:
                    return 0
            return 0

        same_day = prev.get("runs_date") == today_str
        runs_today = (_safe_nonneg_int(prev.get("runs_today", 0)) if same_day else 0) + 1
        proposals_today = (_safe_nonneg_int(prev.get("proposals_today", 0)) if same_day else 0) + (
            1 if proposal_created else 0
        )

        raw_window = prev.get("tokens_window")
        pruned_window: list[dict[str, Any]] = []
        if isinstance(raw_window, list):
            for item in raw_window:
                if not isinstance(item, Mapping):
                    continue
                ts_val = item.get("ts")
                if isinstance(ts_val, str):
                    try:
                        age = (current_dt - _parse_iso(ts_val)).total_seconds()
                    except (ValueError, TypeError):
                        continue
                    if age <= 3600.0:
                        pruned_window.append({"ts": ts_val, "tokens": _safe_nonneg_int(item.get("tokens", 0))})
        safe_tokens = _safe_nonneg_int(tokens_used)
        if safe_tokens > 0:
            pruned_window.append({"ts": iso_now, "tokens": safe_tokens})

        consecutive_failures = _safe_nonneg_int(prev.get("consecutive_failures", 0))
        prev_sig = prev.get("last_failure_sig")
        final_status = status
        if status == "ok":
            consecutive_failures = 0
            final_failure_sig: str | None = None
        elif status == "skipped_guard":
            final_failure_sig = prev_sig
        else:
            consecutive_failures += 1
            if status == "STUCK" or (
                failure_sig is not None and prev_sig == failure_sig and consecutive_failures >= 2
            ):
                final_status = "STUCK"
            final_failure_sig = failure_sig if failure_sig is not None else prev_sig

        # Only freeze last_trigger_hash on terminal outcomes ("ok" or "STUCK") so transient
        # failures/retries do not poison Gate 1 into skipping future runs on the same commit.
        if final_status in ("ok", "STUCK") and trigger_hash is not None:
            next_trigger_hash = trigger_hash
        else:
            next_trigger_hash = prev.get("last_trigger_hash")

        next_entry: dict[str, Any] = {
            "enabled": bool(prev.get("enabled", True)),
            "status": final_status,
            "last_run_at": iso_now,
            "last_trigger_hash": next_trigger_hash,
            "last_proposal_id": last_proposal_id if last_proposal_id is not None else prev.get("last_proposal_id"),
            "runs_today": runs_today,
            "proposals_today": proposals_today,
            "runs_date": today_str,
            "consecutive_failures": consecutive_failures,
            "last_failure_sig": final_failure_sig,
            "tokens_window": pruned_window,
        }
        for stage_key in ("stage", "stage_updated_at", "active_task_id"):
            if stage_key in prev:
                next_entry[stage_key] = prev[stage_key]
        bots[bot_key] = next_entry
        state["version"] = 1
        return state

    return update_json_locked(ledger_path, _updater, default_factory=lambda: {"version": 1, "bots": {}})


def record_bot_stage(
    ledger_path: str | Path,
    bot_key: str,
    *,
    stage: str,
    active_task_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Atomically record bot lifecycle `stage`, `stage_updated_at`, and `active_task_id` in `.bcb/bot-ledger.json`."""
    if not isinstance(stage, str) or stage not in VALID_BOT_STAGES:
        raise ValueError(f"Invalid bot stage '{stage}'; expected one of {VALID_BOT_STAGES}.")
    if not isinstance(bot_key, str) or not bot_key.strip() or "\x00" in bot_key:
        raise ValueError("bot_key must be a non-empty string.")
    cleaned_key = bot_key.strip()

    target_path = Path(ledger_path)
    if target_path.is_symlink():
        raise ValueError(f"Ledger path '{target_path}' must not be a symlink.")

    clean_task_id: str | None = None
    if active_task_id is not None:
        if not isinstance(active_task_id, str) or any(
            ch in active_task_id for ch in ("\x00", "\r", "\n", "\u2028", "\u2029")
        ):
            raise ValueError("active_task_id must be a single-line string or None.")
        clean_task_id = active_task_id.strip() or None

    iso_now = _utc_now(now).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _updater(state: Any) -> dict[str, Any]:
        if not isinstance(state, dict):
            state = {"version": 1, "bots": {}}
        bots = state.setdefault("bots", {})
        if not isinstance(bots, dict):
            bots = {}
            state["bots"] = bots
        entry = dict(bots.get(cleaned_key) or {})
        entry.setdefault("enabled", True)
        entry.setdefault("status", "idle")
        entry.setdefault("runs_today", 0)
        entry.setdefault("last_run_at", None)
        entry["stage"] = stage
        entry["stage_updated_at"] = iso_now
        entry["active_task_id"] = clean_task_id
        bots[cleaned_key] = entry
        state["version"] = 1
        return state

    return update_json_locked(target_path, _updater, default_factory=lambda: {"version": 1, "bots": {}})
