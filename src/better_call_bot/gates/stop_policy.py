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
from better_call_bot.linter import redact_secrets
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
_UNSET: Any = object()

_WORKTREE_SUFFIX_RE = re.compile(r"\.bcb/worktrees/[^/\s'\";:]+/?")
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


def _strip_worktree_paths_linear(text: str) -> str:
    """Linear-time worktree path replacement supporting spaces in parent repo paths without ReDoS or eating prior text."""
    if ".bcb/worktrees/" not in text:
        return text
    out: list[str] = []
    pos = 0
    for m in _WORKTREE_SUFFIX_RE.finditer(text):
        prefix = text[pos : m.start()]
        # Find the rightmost hard delimiter before the path.
        best_delim = -1
        for delim in ("\n", "\r", "'", '"', ";"):
            idx = prefix.rfind(delim)
            if idx > best_delim:
                best_delim = idx
        segment = prefix[best_delim + 1 :]
        # Locate the start of the absolute path leading into `.bcb/worktrees/`:
        # walk backward from the end of `segment` to the rightmost root-path start
        # (a `/` at index 0, or preceded by whitespace / `:`, or Windows `X:/`).
        path_start_in_seg: int | None = None
        if segment.endswith("/"):
            # Scan candidate starts from right to left; prefer the leftmost `/` within the contiguous path
            # after the rightmost ` /`, `\t/`, `:/`, or Windows `X:/`.
            cand_positions: list[int] = []
            for i, ch in enumerate(segment):
                if ch == "/":
                    if i == 0:
                        cand_positions.append(0)
                    elif i >= 2 and segment[i - 1] == ":" and segment[i - 2].isalpha() and (
                        i == 2 or segment[i - 3].isspace() or segment[i - 3] in "([={"
                    ):
                        cand_positions.append(i - 2)
                    elif segment[i - 1].isspace() or segment[i - 1] in ":=([{,":
                        cand_positions.append(i)
            if cand_positions:
                path_start_in_seg = cand_positions[-1]
        if path_start_in_seg is not None:
            out.append(prefix[: best_delim + 1 + path_start_in_seg])
        else:
            out.append(prefix)
        out.append("<WORKTREE>/")
        pos = m.end()
    out.append(text[pos:])
    return "".join(out)


def normalize_failure_output(stderr_or_traceback: str) -> str:
    """Strip transient worktree paths, `/tmp`/`$TMPDIR` dirs, hex pointers, timestamps, and durations."""
    text = stderr_or_traceback.strip()
    text = _strip_worktree_paths_linear(text)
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

    if str(entry.get("status") or "").strip().upper() == "STUCK" or str(entry.get("stage") or "").strip().lower() == "stuck":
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
    rescue_attempted: bool | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Atomically record a run into `.bcb/bot-ledger.json`."""
    if not isinstance(bot_key, str) or not bot_key.strip() or "\x00" in bot_key:
        raise ValueError("bot_key must be a non-empty string.")
    cleaned_key = bot_key.strip()
    target_path = Path(ledger_path)
    if target_path.is_symlink() or target_path.parent.is_symlink():
        raise ValueError(f"Ledger path '{target_path}' (or parent dir) must not be a symlink.")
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
        raw_prev = bots.get(cleaned_key)
        prev = dict(raw_prev) if isinstance(raw_prev, Mapping) else {}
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
        prev_runs_today = _safe_nonneg_int(prev.get("runs_today", 0)) if same_day else 0
        runs_today = prev_runs_today if status == "skipped_guard" else (prev_runs_today + 1)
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
        prev_status = str(prev.get("status") or "idle")
        prev_stuck = prev_status.upper() == "STUCK" or str(prev.get("stage") or "").strip().lower() == "stuck"
        final_status = status
        if status == "ok":
            consecutive_failures = 0
            final_failure_sig: str | None = None
        elif status == "skipped_guard":
            # Never clear STUCK, consume daily run quota, or starve cooldown on a guard skip.
            final_status = "STUCK" if prev_stuck else status
            final_failure_sig = (
                redact_secrets(" ".join(str(prev_sig).splitlines()).strip())[:128]
                if prev_sig is not None and str(prev_sig).strip()
                else None
            )
        else:
            consecutive_failures += 1
            if status == "STUCK" or (
                failure_sig is not None and prev_sig == failure_sig and consecutive_failures >= 2
            ):
                final_status = "STUCK"
            raw_sig_out = failure_sig if failure_sig is not None else prev_sig
            final_failure_sig = (
                redact_secrets(" ".join(str(raw_sig_out).splitlines()).strip())[:128]
                if raw_sig_out is not None and str(raw_sig_out).strip()
                else None
            )

        # Only freeze last_trigger_hash on terminal outcomes ("ok" or "STUCK") so transient
        # failures/retries do not poison Gate 1 into skipping future runs on the same commit.
        if final_status in ("ok", "STUCK") and trigger_hash is not None:
            next_trigger_hash = trigger_hash
        else:
            next_trigger_hash = prev.get("last_trigger_hash")

        next_last_run_at = prev.get("last_run_at") if status == "skipped_guard" else iso_now
        if rescue_attempted is not None:
            next_rescue_attempted = bool(rescue_attempted)
        elif status == "ok":
            next_rescue_attempted = False
        else:
            next_rescue_attempted = bool(prev.get("rescue_attempted", False))
        next_entry: dict[str, Any] = {
            "enabled": bool(prev.get("enabled", True)),
            "status": final_status,
            "last_run_at": next_last_run_at,
            "last_trigger_hash": next_trigger_hash,
            "last_proposal_id": last_proposal_id if last_proposal_id is not None else prev.get("last_proposal_id"),
            "runs_today": runs_today,
            "proposals_today": proposals_today,
            "runs_date": today_str if (same_day or status != "skipped_guard") else prev.get("runs_date", today_str),
            "consecutive_failures": consecutive_failures,
            "last_failure_sig": final_failure_sig,
            "rescue_attempted": next_rescue_attempted,
            "tokens_window": pruned_window,
        }
        if isinstance(prev.get("blocked_reason"), str) and prev["blocked_reason"].strip() and final_status == "STUCK":
            next_entry["blocked_reason"] = redact_secrets(" ".join(prev["blocked_reason"].splitlines()).strip())[:140]
        for stage_key in ("stage", "stage_updated_at"):
            if stage_key in prev:
                next_entry[stage_key] = prev[stage_key]
        if isinstance(prev.get("active_task_id"), str) and prev["active_task_id"].strip():
            next_entry["active_task_id"] = redact_secrets(" ".join(prev["active_task_id"].splitlines()).strip())[:128]
        elif "active_task_id" in prev:
            next_entry["active_task_id"] = None
        if isinstance(prev.get("stage_note"), str) and prev["stage_note"].strip():
            red_sn = redact_secrets(" ".join(prev["stage_note"].splitlines()).strip())
            next_entry["stage_note"] = (red_sn[:137].rstrip() + "...") if len(red_sn) > 140 else red_sn
        elif "stage_note" in prev:
            next_entry["stage_note"] = None
        if "stage_log" in prev:
            next_entry["stage_log"] = sanitize_stage_log(prev.get("stage_log"))
        if final_status == "STUCK" and status != "skipped_guard":
            next_entry["stage"] = "stuck"
            next_entry["stage_updated_at"] = iso_now
            _append_stage_log_entry(
                next_entry,
                ts=iso_now,
                stage="stuck",
                note="2-strike failure lock (STUCK)",
                task_id=next_entry.get("active_task_id"),
            )
        bots[cleaned_key] = next_entry
        state["version"] = 1
        return state

    return update_json_locked(target_path, _updater, default_factory=lambda: {"version": 1, "bots": {}})


MAX_STAGE_LOG_ENTRIES = 25


def sanitize_stage_log(raw_log: Any) -> list[dict[str, Any]]:
    """Return a clean, bounded list of redacted `stage_log` entries (heals malformed data to `[]`)."""
    if not isinstance(raw_log, list):
        return []
    cleaned: list[dict[str, Any]] = []
    for item in raw_log[-MAX_STAGE_LOG_ENTRIES:]:
        if not isinstance(item, dict):
            continue
        ts_val = item.get("ts")
        stage_val = item.get("stage")
        if not isinstance(ts_val, str) or not ts_val.strip():
            continue
        ts_clean = redact_secrets(" ".join(ts_val.replace("\x00", "").splitlines()).strip())[:40]
        if not ts_clean:
            continue
        if not isinstance(stage_val, str) or stage_val not in VALID_BOT_STAGES:
            continue
        raw_note = item.get("note")
        note_clean: str | None = None
        if isinstance(raw_note, str) and raw_note.strip():
            single = " ".join(raw_note.replace("\x00", "").splitlines()).strip()
            redacted = redact_secrets(single)
            note_clean = (redacted[:137].rstrip() + "...") if len(redacted) > 140 else redacted
        raw_tid = item.get("task_id")
        tid_clean: str | None = None
        if isinstance(raw_tid, str) and raw_tid.strip():
            single_tid = " ".join(raw_tid.replace("\x00", "").splitlines()).strip()
            red_tid = redact_secrets(single_tid)
            tid_clean = red_tid[:128] if red_tid else None
        cleaned.append(
            {
                "ts": ts_clean,
                "stage": stage_val,
                "note": note_clean,
                "task_id": tid_clean,
            }
        )
    return cleaned[-MAX_STAGE_LOG_ENTRIES:]


def _append_stage_log_entry(
    entry: dict[str, Any],
    *,
    ts: str,
    stage: str,
    note: str | None,
    task_id: str | None,
) -> None:
    log_list = sanitize_stage_log(entry.get("stage_log"))
    note_clean: str | None = None
    if isinstance(note, str) and note.strip():
        single = " ".join(note.splitlines()).strip()
        redacted = redact_secrets(single)
        note_clean = (redacted[:137].rstrip() + "...") if len(redacted) > 140 else redacted
    tid_clean: str | None = None
    if isinstance(task_id, str) and task_id.strip():
        single_tid = " ".join(task_id.splitlines()).strip()
        red_tid = redact_secrets(single_tid)
        tid_clean = red_tid[:128] if red_tid else None
    if log_list and log_list[-1].get("stage") == stage and (
        log_list[-1].get("note") == note_clean or stage == "stuck"
    ):
        if stage == "stuck" and (log_list[-1].get("note") != note_clean or log_list[-1].get("task_id") != tid_clean):
            log_list[-1] = {
                "ts": ts,
                "stage": stage,
                "note": note_clean,
                "task_id": tid_clean,
            }
        entry["stage_log"] = log_list
        return
    log_list.append(
        {
            "ts": ts,
            "stage": stage,
            "note": note_clean,
            "task_id": tid_clean,
        }
    )
    entry["stage_log"] = log_list[-MAX_STAGE_LOG_ENTRIES:]


def record_bot_stage(
    ledger_path: str | Path,
    bot_key: str,
    *,
    stage: str,
    active_task_id: str | None = None,
    active_sprint_id: Any = _UNSET,
    stage_note: str | None = None,
    preserve_task_id: bool = False,
    rescue_attempted: bool | None = None,
    failure_sig: str | None = None,
    blocked_reason: str | None = None,
    outcome_out: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Atomically record bot lifecycle `stage`, `stage_updated_at`, `active_task_id`, `stage_note`, and `stage_log`."""
    if not isinstance(stage, str) or stage not in VALID_BOT_STAGES:
        raise ValueError(f"Invalid bot stage '{stage}'; expected one of {VALID_BOT_STAGES}.")
    if not isinstance(bot_key, str) or not bot_key.strip() or "\x00" in bot_key:
        raise ValueError("bot_key must be a non-empty string.")
    cleaned_key = bot_key.strip()

    target_path = Path(ledger_path)
    if target_path.is_symlink() or target_path.parent.is_symlink():
        raise ValueError(f"Ledger path '{target_path}' (or parent dir) must not be a symlink.")

    clean_task_id: str | None = None
    if active_task_id is not None:
        if not isinstance(active_task_id, str) or any(
            ch in active_task_id for ch in ("\x00", "\r", "\n", "\u2028", "\u2029")
        ):
            raise ValueError("active_task_id must be a single-line string or None.")
        tid_text = redact_secrets(active_task_id.strip())
        clean_task_id = tid_text[:128] if tid_text else None

    clean_note: str | None = None
    if stage_note is not None:
        if not isinstance(stage_note, str) or any(
            ch in stage_note for ch in ("\x00", "\r", "\n", "\u2028", "\u2029")
        ):
            raise ValueError("stage_note must be a single-line string or None.")
        note_text = redact_secrets(stage_note.strip())
        if len(note_text) > 140:
            note_text = note_text[:137].rstrip() + "..."
        clean_note = note_text or None

    iso_now = _utc_now(now).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _updater(state: Any) -> dict[str, Any]:
        if not isinstance(state, dict):
            state = {"version": 1, "bots": {}}
        bots = state.setdefault("bots", {})
        if not isinstance(bots, dict):
            bots = {}
            state["bots"] = bots
        raw_entry = bots.get(cleaned_key)
        if isinstance(raw_entry, Mapping):
            cur_status = str(raw_entry.get("status") or "").strip().upper()
            cur_stage = str(raw_entry.get("stage") or "").strip().lower()
            is_stuck_locked = cur_status == "STUCK" or (cur_stage == "stuck" and cur_status != "OK")
            if is_stuck_locked and stage != "stuck":
                if outcome_out is not None:
                    outcome_out["applied"] = False
                    outcome_out["skipped_reason"] = "stuck_locked"
                return state
        entry = dict(raw_entry) if isinstance(raw_entry, Mapping) else {}
        entry.setdefault("enabled", True)
        entry.setdefault("status", "idle")
        entry.setdefault("runs_today", 0)
        entry.setdefault("last_run_at", None)
        prev_stage = str(entry.get("stage") or "").strip().lower()
        entry["stage"] = stage
        if stage == "stuck":
            entry["status"] = "STUCK"
            if failure_sig is not None:
                clean_sig = redact_secrets(" ".join(str(failure_sig).replace("\x00", "").splitlines()).strip())[:128]
                entry["last_failure_sig"] = clean_sig or None
            if blocked_reason is not None:
                clean_br = redact_secrets(" ".join(str(blocked_reason).replace("\x00", "").splitlines()).strip())
                entry["blocked_reason"] = (clean_br[:137].rstrip() + "...") if len(clean_br) > 140 else (clean_br or None)
            elif clean_note is not None:
                entry["blocked_reason"] = clean_note
        if rescue_attempted is not None:
            entry["rescue_attempted"] = bool(rescue_attempted)
        else:
            entry.setdefault("rescue_attempted", False)
        entry["stage_updated_at"] = iso_now
        if stage == "idle":
            entry["active_task_id"] = None
            entry["active_sprint_id"] = None
        else:
            if clean_task_id is not None:
                entry["active_task_id"] = clean_task_id
                if active_sprint_id is _UNSET and prev_stage not in ACTIVE_BOT_STAGES:
                    cur_sid = entry.get("active_sprint_id")
                    if isinstance(cur_sid, str) and cur_sid != clean_task_id:
                        entry["active_sprint_id"] = None
            elif preserve_task_id and prev_stage in ACTIVE_BOT_STAGES:
                raw_prev_tid = entry.get("active_task_id")
                if isinstance(raw_prev_tid, str) and not any(
                    ch in raw_prev_tid for ch in ("\x00", "\r", "\n", "\u2028", "\u2029")
                ):
                    san_tid = redact_secrets(raw_prev_tid.strip())[:128] or None
                else:
                    san_tid = None
                entry["active_task_id"] = san_tid
            else:
                entry["active_task_id"] = None
                if active_sprint_id is _UNSET and prev_stage not in ACTIVE_BOT_STAGES:
                    entry["active_sprint_id"] = None
            if active_sprint_id is not _UNSET:
                entry["active_sprint_id"] = active_sprint_id
        effective_task_id = entry.get("active_task_id") if isinstance(entry.get("active_task_id"), str) else clean_task_id
        if stage_note is not None:
            entry["stage_note"] = clean_note
        elif stage == "idle":
            entry["stage_note"] = None
        _append_stage_log_entry(
            entry,
            ts=iso_now,
            stage=stage,
            note=clean_note if stage_note is not None else None,
            task_id=effective_task_id if stage != "idle" else None,
        )
        bots[cleaned_key] = entry
        state["version"] = 1
        if outcome_out is not None:
            outcome_out["applied"] = True
            outcome_out["skipped_reason"] = None
        return state

    return update_json_locked(target_path, _updater, default_factory=lambda: {"version": 1, "bots": {}})


def transition_bot_stage_if_ready(
    ledger_path: str | Path,
    bot_key: str,
    *,
    target_stage: str = "idle",
    active_task_id: str | None = None,
    stage_note: str | None = None,
    now: datetime | None = None,
) -> tuple[dict[str, Any], bool]:
    """Atomically transition a bot currently in `ready` to `target_stage` without clobbering active runs."""
    if not isinstance(target_stage, str) or target_stage not in VALID_BOT_STAGES:
        raise ValueError(f"Invalid target_stage '{target_stage}'.")
    if not isinstance(bot_key, str) or not bot_key.strip() or "\x00" in bot_key:
        raise ValueError("bot_key must be a non-empty string.")
    cleaned_key = bot_key.strip()
    target_path = Path(ledger_path)
    if target_path.is_symlink() or target_path.parent.is_symlink():
        raise ValueError(f"Ledger path '{target_path}' (or parent dir) must not be a symlink.")

    log_note: str | None = None
    if stage_note is not None:
        if not isinstance(stage_note, str) or "\x00" in stage_note:
            raise ValueError("stage_note must be a printable string without NUL bytes.")
        single = " ".join(stage_note.splitlines()).strip()
        redacted = redact_secrets(single)
        log_note = (redacted[:137].rstrip() + "...") if len(redacted) > 140 else (redacted or None)

    clean_task_id: str | None = None
    if active_task_id is not None:
        if not isinstance(active_task_id, str) or "\x00" in active_task_id:
            raise ValueError("active_task_id must be a printable string without NUL bytes.")
        single_tid = " ".join(active_task_id.splitlines()).strip()
        red_tid = redact_secrets(single_tid)
        clean_task_id = red_tid[:128] if red_tid else None

    iso_now = _utc_now(now).strftime("%Y-%m-%dT%H:%M:%SZ")
    box = {"changed": False}

    def _updater(state: Any) -> dict[str, Any]:
        if not isinstance(state, dict):
            return {"version": 1, "bots": {}}
        bots = state.get("bots")
        if not isinstance(bots, dict):
            return state
        entry = bots.get(cleaned_key)
        if not isinstance(entry, dict) or entry.get("stage") != "ready":
            return state
        entry = dict(entry)
        entry["stage"] = target_stage
        entry["stage_updated_at"] = iso_now
        entry["active_task_id"] = clean_task_id if target_stage != "idle" else None
        if target_stage == "idle":
            entry["active_sprint_id"] = None
        entry["stage_note"] = log_note if target_stage != "idle" else None
        _append_stage_log_entry(
            entry,
            ts=iso_now,
            stage=target_stage,
            note=log_note or "Returned to Bot Desks",
            task_id=entry["active_task_id"],
        )
        bots[cleaned_key] = entry
        state["version"] = 1
        box["changed"] = True
        return state

    updated = update_json_locked(target_path, _updater, default_factory=lambda: {"version": 1, "bots": {}})
    return updated, bool(box["changed"])


def transition_bot_stage_if_active(
    ledger_path: str | Path,
    bot_key: str,
    *,
    target_stage: str = "ready",
    active_task_id: str | None = None,
    stage_note: str | None = None,
    now: datetime | None = None,
) -> tuple[dict[str, Any], bool]:
    """Atomically transition a bot in an active work stage to `target_stage` without touching `STUCK`/`ERROR`/`idle`."""
    if not isinstance(target_stage, str) or target_stage not in VALID_BOT_STAGES:
        raise ValueError(f"Invalid target_stage '{target_stage}'.")
    if not isinstance(bot_key, str) or not bot_key.strip() or "\x00" in bot_key:
        raise ValueError("bot_key must be a non-empty string.")
    cleaned_key = bot_key.strip()
    target_path = Path(ledger_path)
    if target_path.is_symlink() or target_path.parent.is_symlink():
        raise ValueError(f"Ledger path '{target_path}' (or parent dir) must not be a symlink.")

    log_note: str | None = None
    if stage_note is not None:
        if not isinstance(stage_note, str) or "\x00" in stage_note:
            raise ValueError("stage_note must be a printable string without NUL bytes.")
        single = " ".join(stage_note.splitlines()).strip()
        redacted = redact_secrets(single)
        log_note = (redacted[:137].rstrip() + "...") if len(redacted) > 140 else (redacted or None)

    clean_task_id: str | None = None
    if active_task_id is not None:
        if not isinstance(active_task_id, str) or "\x00" in active_task_id:
            raise ValueError("active_task_id must be a printable string without NUL bytes.")
        single_tid = " ".join(active_task_id.splitlines()).strip()
        red_tid = redact_secrets(single_tid)
        clean_task_id = red_tid[:128] if red_tid else None

    iso_now = _utc_now(now).strftime("%Y-%m-%dT%H:%M:%SZ")
    box = {"changed": False}

    def _updater(state: Any) -> dict[str, Any]:
        if not isinstance(state, dict):
            return {"version": 1, "bots": {}}
        bots = state.get("bots")
        if not isinstance(bots, dict):
            return state
        entry = bots.get(cleaned_key)
        if not isinstance(entry, dict):
            return state
        cur_stage = str(entry.get("stage") or "").strip().lower()
        cur_status = str(entry.get("status") or "").strip().upper()
        if cur_stage not in ACTIVE_BOT_STAGES or cur_status in ("STUCK", "ERROR"):
            return state
        entry = dict(entry)
        entry["stage"] = target_stage
        entry["stage_updated_at"] = iso_now
        entry["active_task_id"] = clean_task_id if target_stage != "idle" else None
        if target_stage == "idle":
            entry["active_sprint_id"] = None
        entry["stage_note"] = log_note if target_stage != "idle" else None
        _append_stage_log_entry(
            entry,
            ts=iso_now,
            stage=target_stage,
            note=log_note or f"Sprint transition -> {target_stage}",
            task_id=entry["active_task_id"],
        )
        bots[cleaned_key] = entry
        state["version"] = 1
        box["changed"] = True
        return state

    updated = update_json_locked(target_path, _updater, default_factory=lambda: {"version": 1, "bots": {}})
    return updated, bool(box["changed"])


def record_bot_stage_if_not_stuck(
    ledger_path: str | Path,
    bot_key: str,
    *,
    stage: str,
    active_task_id: str | None = None,
    active_sprint_id: Any = _UNSET,
    stage_note: str | None = None,
    now: datetime | None = None,
) -> tuple[dict[str, Any], bool]:
    """Atomically record a bot's live stage only if the bot is NOT currently `STUCK` or `ERROR`."""
    if not isinstance(stage, str) or stage not in VALID_BOT_STAGES:
        raise ValueError(f"Invalid stage '{stage}'.")
    if not isinstance(bot_key, str) or not bot_key.strip() or "\x00" in bot_key:
        raise ValueError("bot_key must be a non-empty string.")
    cleaned_key = bot_key.strip()
    target_path = Path(ledger_path)
    if target_path.is_symlink() or target_path.parent.is_symlink():
        raise ValueError(f"Ledger path '{target_path}' (or parent dir) must not be a symlink.")

    log_note: str | None = None
    if stage_note is not None:
        if not isinstance(stage_note, str) or "\x00" in stage_note:
            raise ValueError("stage_note must be a printable string without NUL bytes.")
        single = " ".join(stage_note.splitlines()).strip()
        redacted = redact_secrets(single)
        log_note = (redacted[:137].rstrip() + "...") if len(redacted) > 140 else (redacted or None)

    clean_task_id: str | None = None
    if active_task_id is not None:
        if not isinstance(active_task_id, str) or "\x00" in active_task_id:
            raise ValueError("active_task_id must be a printable string without NUL bytes.")
        single_tid = " ".join(active_task_id.splitlines()).strip()
        red_tid = redact_secrets(single_tid)
        clean_task_id = red_tid[:128] if red_tid else None

    iso_now = _utc_now(now).strftime("%Y-%m-%dT%H:%M:%SZ")
    box = {"changed": False}

    def _updater(state: Any) -> dict[str, Any]:
        if not isinstance(state, dict):
            state = {"version": 1, "bots": {}}
        bots = state.setdefault("bots", {})
        if not isinstance(bots, dict):
            bots = {}
            state["bots"] = bots
        existing = bots.get(cleaned_key)
        if isinstance(existing, dict):
            cur_stage = str(existing.get("stage") or "").strip().lower()
            cur_status = str(existing.get("status") or "").strip().upper()
            if cur_stage == "stuck" or cur_status in ("STUCK", "ERROR"):
                return state
            entry = dict(existing)
        else:
            entry = {
                "enabled": True,
                "status": "idle",
                "runs_today": 0,
                "last_run_at": None,
            }
        entry["stage"] = stage
        entry["stage_updated_at"] = iso_now
        entry["active_task_id"] = clean_task_id if stage != "idle" else None
        if stage == "idle":
            entry["active_sprint_id"] = None
        elif active_sprint_id is not _UNSET:
            entry["active_sprint_id"] = active_sprint_id
        entry["stage_note"] = log_note if stage != "idle" else None
        _append_stage_log_entry(
            entry,
            ts=iso_now,
            stage=stage,
            note=log_note or f"Stage: {stage}",
            task_id=entry["active_task_id"],
        )
        bots[cleaned_key] = entry
        state["version"] = 1
        box["changed"] = True
        return state

    updated = update_json_locked(target_path, _updater, default_factory=lambda: {"version": 1, "bots": {}})
    return updated, bool(box["changed"])


def settle_bot_to_idle_if_not_stuck(
    ledger_path: str | Path,
    bot_key: str,
    *,
    expected_task_id: str | None = None,
    expected_sprint_id: str | None = None,
    stage_note: str | None = None,
    now: datetime | None = None,
) -> tuple[dict[str, Any], bool]:
    """Atomically settle a non-STUCK/non-ERROR bot (active or `ready`) back to `idle` if not bound to another task."""
    if not isinstance(bot_key, str) or not bot_key.strip() or "\x00" in bot_key:
        raise ValueError("bot_key must be a non-empty string.")
    cleaned_key = bot_key.strip()
    target_path = Path(ledger_path)
    if target_path.is_symlink() or target_path.parent.is_symlink():
        raise ValueError(f"Ledger path '{target_path}' (or parent dir) must not be a symlink.")

    log_note: str | None = None
    if stage_note is not None:
        if not isinstance(stage_note, str) or "\x00" in stage_note:
            raise ValueError("stage_note must be a printable string without NUL bytes.")
        single = " ".join(stage_note.splitlines()).strip()
        redacted = redact_secrets(single)
        log_note = (redacted[:137].rstrip() + "...") if len(redacted) > 140 else (redacted or None)

    iso_now = _utc_now(now).strftime("%Y-%m-%dT%H:%M:%SZ")
    box = {"changed": False}

    def _updater(state: Any) -> dict[str, Any]:
        if not isinstance(state, dict):
            return {"version": 1, "bots": {}}
        bots = state.get("bots")
        if not isinstance(bots, dict):
            return state
        existing = bots.get(cleaned_key)
        if not isinstance(existing, dict):
            return state
        cur_stage = str(existing.get("stage") or "").strip().lower()
        cur_status = str(existing.get("status") or "").strip().upper()
        if cur_stage in ("", "idle", "stuck") or cur_status in ("STUCK", "ERROR"):
            return state
        cur_tid = existing.get("active_task_id")
        cur_sid = existing.get("active_sprint_id")
        if expected_task_id is not None and isinstance(cur_tid, str) and cur_tid.strip() and cur_tid.strip() != expected_task_id:
            if not (expected_sprint_id is not None and isinstance(cur_sid, str) and cur_sid.strip() == expected_sprint_id):
                return state
        entry = dict(existing)
        entry["stage"] = "idle"
        entry["stage_updated_at"] = iso_now
        entry["active_task_id"] = None
        entry["active_sprint_id"] = None
        entry["stage_note"] = None
        _append_stage_log_entry(
            entry,
            ts=iso_now,
            stage="idle",
            note=log_note or "Returned to Bot Desks",
            task_id=None,
        )
        bots[cleaned_key] = entry
        state["version"] = 1
        box["changed"] = True
        return state

    updated = update_json_locked(target_path, _updater, default_factory=lambda: {"version": 1, "bots": {}})
    return updated, bool(box["changed"])


def clear_stuck_bot(
    ledger_path: str | Path,
    bot_key: str,
    *,
    now: datetime | None = None,
) -> tuple[dict[str, Any], bool]:
    """Atomically clear a `STUCK` bot lock in `.bcb/bot-ledger.json`. Returns `(ledger, cleared)`."""
    if not isinstance(bot_key, str) or not bot_key.strip() or "\x00" in bot_key:
        raise ValueError("bot_key must be a non-empty string.")
    cleaned_key = bot_key.strip()
    target_path = Path(ledger_path)
    if target_path.is_symlink() or target_path.parent.is_symlink():
        raise ValueError(f"Ledger path '{target_path}' (or parent dir) must not be a symlink.")
    iso_now = _utc_now(now).strftime("%Y-%m-%dT%H:%M:%SZ")
    state_box = {"cleared": False}

    def _updater(state: Any) -> dict[str, Any]:
        if not isinstance(state, dict):
            return {"version": 1, "bots": {}}
        bots = state.get("bots")
        if not isinstance(bots, dict):
            return state
        entry = bots.get(cleaned_key)
        if not isinstance(entry, dict):
            return state
        was_stuck = (
            str(entry.get("status") or "").strip().upper() == "STUCK"
            or str(entry.get("stage") or "").strip().lower() == "stuck"
        )
        if not was_stuck:
            state_box["cleared"] = False
            return state
        entry = dict(entry)
        entry["status"] = "idle"
        entry["consecutive_failures"] = 0
        entry["last_failure_sig"] = None
        entry["rescue_attempted"] = False
        entry["blocked_reason"] = None
        entry["active_task_id"] = None
        entry["active_sprint_id"] = None
        entry["stage"] = "idle"
        entry["stage_updated_at"] = iso_now
        entry["stage_note"] = None
        _append_stage_log_entry(
            entry,
            ts=iso_now,
            stage="idle",
            note="Cleared STUCK lock",
            task_id=None,
        )
        bots[cleaned_key] = entry
        state["version"] = 1
        state_box["cleared"] = True
        return state

    updated = update_json_locked(target_path, _updater, default_factory=lambda: {"version": 1, "bots": {}})
    return updated, bool(state_box["cleared"])


def mark_bot_stuck(
    ledger_path: str | Path,
    bot_key: str,
    *,
    blocked_reason: str,
    failure_sig: str | None = None,
    rescue_attempted: bool = False,
    active_task_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Atomically mark a bot `STUCK` with redacted `blocked_reason`, `last_failure_sig`, and `rescue_attempted`."""
    single_reason = " ".join(str(blocked_reason or "Bot marked STUCK").replace("\x00", "").splitlines()).strip()
    redacted_reason = redact_secrets(single_reason) or "Bot marked STUCK"
    if len(redacted_reason) > 140:
        redacted_reason = redacted_reason[:137].rstrip() + "..."
    clean_sig = (
        redact_secrets(" ".join(str(failure_sig).replace("\x00", "").splitlines()).strip())[:128]
        if failure_sig is not None
        else None
    )
    return record_bot_stage(
        ledger_path,
        bot_key,
        stage="stuck",
        active_task_id=active_task_id,
        stage_note=redacted_reason,
        rescue_attempted=bool(rescue_attempted),
        failure_sig=clean_sig,
        blocked_reason=redacted_reason,
        now=now,
    )
