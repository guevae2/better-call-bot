"""Gate 1: Deterministic `<100ms` TriggerHash skip, regex/AST classifier, loop drop, and tier router."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import hashlib
from pathlib import PurePosixPath
import time
from typing import Any, Literal

SignalClass = Literal["IGNORE", "DETERMINISTIC_FIX", "WORKER_DISPATCH"]

_IGNORE_SIGNALS = frozenset({"idle", "cosmetic_only", "whitespace_only", "bot_commit", "external_bot"})
_DETERMINISTIC_SIGNALS = frozenset({"formatter_fix", "lockfile_sync", "lint_autofix"})
_IGNORE_LABELS = frozenset({"cosmetic", "whitespace", "skip-bot", "bot-generated"})
_BOT_AUTHORS = frozenset({"dependabot[bot]", "renovate[bot]", "github-actions[bot]", "better-call-bot"})
_LOCKFILE_BASENAMES = frozenset(
    {
        "uv.lock",
        "package-lock.json",
        "poetry.lock",
        "Cargo.lock",
        "pnpm-lock.yaml",
        "yarn.lock",
    }
)


@dataclass(frozen=True)
class Gate1Decision:
    should_wake: bool
    classification: SignalClass
    reason: str
    trigger_hash: str
    model_tier: str
    elapsed_ms: float


def is_bot_originated_event(headers_or_meta: Mapping[str, Any] | None) -> bool:
    """Return True if an event carries `X-Bot-Execution-ID` or `bot_execution_id`."""
    if not headers_or_meta:
        return False
    for key, val in headers_or_meta.items():
        if not isinstance(key, str):
            continue
        norm = key.strip().lower().replace("_", "-")
        if norm in ("x-bot-execution-id", "bot-execution-id") and val not in (None, "", False):
            return True
    return False


def compute_trigger_hash(
    target_branch: str,
    commit_sha: str,
    event_payload: str,
    bot_manifest_hash: str,
) -> str:
    """Compute canonical `TriggerHash = SHA256(TargetBranch || CommitSHA || EventPayload || BotManifestHash)`."""
    h = hashlib.sha256()
    for part in (target_branch.strip(), commit_sha.strip(), event_payload, bot_manifest_hash.strip()):
        h.update(part.encode("utf-8", errors="replace"))
        h.update(b"\x00")
    return h.hexdigest()


def classify_signal(
    signal_type: str,
    changed_files: Sequence[str] = (),
    labels: Sequence[str] = (),
    *,
    author: str = "",
) -> SignalClass:
    """Classify trigger deterministically into `IGNORE`, `DETERMINISTIC_FIX`, or `WORKER_DISPATCH`."""
    norm_sig = signal_type.strip().lower()
    norm_labels = {lbl.strip().lower() for lbl in labels if isinstance(lbl, str)}
    norm_author = author.strip().lower()

    if norm_sig in _IGNORE_SIGNALS or (norm_labels & _IGNORE_LABELS) or norm_author in _BOT_AUTHORS:
        return "IGNORE"

    if norm_sig in _DETERMINISTIC_SIGNALS:
        return "DETERMINISTIC_FIX"

    if changed_files and all(
        PurePosixPath(f.strip().replace("\\", "/")).name in _LOCKFILE_BASENAMES for f in changed_files
    ):
        if norm_sig in ("dependency_watch", "lockfile_update", "scheduled"):
            return "DETERMINISTIC_FIX"

    return "WORKER_DISPATCH"


def select_model_tier(
    *,
    role: str,
    signal_type: str,
    files_count: int = 1,
    touches_security_path: bool = False,
    multi_module: bool = False,
    is_concurrency_or_schema: bool = False,
    default_tier: str = "tier_2_balanced",
) -> str:
    """Route awakened tasks to `tier_1_local`, `tier_2_balanced`, or `tier_3_deep`."""
    norm_signal = signal_type.strip().lower()
    if (
        touches_security_path
        or multi_module
        or is_concurrency_or_schema
        or role == "security_hunter"
        or norm_signal in ("security_advisory", "leaked_secret")
    ):
        return "tier_3_deep"
    if (
        not touches_security_path
        and files_count <= 2
        and norm_signal in ("docs_watch", "dead_code_scan", "polish_scan", "low_risk_fix")
    ):
        return "tier_1_local"
    if files_count <= 5 and role in ("bug_hunter", "project_researcher", "recursive_improver"):
        return "tier_2_balanced"
    if default_tier in ("tier_1_local", "tier_2_balanced", "tier_3_deep"):
        return default_tier
    return "tier_2_balanced"


def evaluate_gate1(
    *,
    bot_key: str,
    role: str,
    ledger: Mapping[str, Any],
    trigger_hash: str,
    signal_type: str,
    changed_files: Sequence[str] = (),
    labels: Sequence[str] = (),
    author: str = "",
    event_headers: Mapping[str, Any] | None = None,
    unreviewed_trigger_hashes: Sequence[str] = (),
    files_count: int | None = None,
    touches_security_path: bool = False,
    multi_module: bool = False,
    is_concurrency_or_schema: bool = False,
    default_tier: str = "tier_2_balanced",
) -> Gate1Decision:
    """Evaluate Gate 1 cascade drop, `TriggerHash` skip, signal class, and model tier."""
    t0 = time.perf_counter()
    count = len(changed_files) if files_count is None else files_count
    classification = classify_signal(signal_type, changed_files=changed_files, labels=labels, author=author)
    tier = select_model_tier(
        role=role,
        signal_type=signal_type,
        files_count=max(1, count),
        touches_security_path=touches_security_path,
        multi_module=multi_module,
        is_concurrency_or_schema=is_concurrency_or_schema,
        default_tier=default_tier,
    )

    if is_bot_originated_event(event_headers):
        return Gate1Decision(
            should_wake=False,
            classification="IGNORE",
            reason="dropped_x_bot_execution_id",
            trigger_hash=trigger_hash,
            model_tier=tier,
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )

    bots = ledger.get("bots") if isinstance(ledger, Mapping) else None
    bot_entry = bots.get(bot_key) if isinstance(bots, Mapping) else None
    last_hash = bot_entry.get("last_trigger_hash") if isinstance(bot_entry, Mapping) else None
    last_status = bot_entry.get("status") if isinstance(bot_entry, Mapping) else None

    if last_hash and last_hash == trigger_hash and last_status in (None, "ok", "STUCK"):
        return Gate1Decision(
            should_wake=False,
            classification=classification,
            reason="unchanged_trigger_hash",
            trigger_hash=trigger_hash,
            model_tier=tier,
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )

    if trigger_hash in set(unreviewed_trigger_hashes):
        return Gate1Decision(
            should_wake=False,
            classification=classification,
            reason="unreviewed_proposal_covers_state",
            trigger_hash=trigger_hash,
            model_tier=tier,
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )

    if classification == "IGNORE":
        return Gate1Decision(
            should_wake=False,
            classification="IGNORE",
            reason="signal_ignored",
            trigger_hash=trigger_hash,
            model_tier=tier,
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )

    if classification == "DETERMINISTIC_FIX":
        return Gate1Decision(
            should_wake=True,
            classification="DETERMINISTIC_FIX",
            reason="deterministic_fix_zero_tokens",
            trigger_hash=trigger_hash,
            model_tier=tier,
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )

    return Gate1Decision(
        should_wake=True,
        classification="WORKER_DISPATCH",
        reason="wake_worker_dispatch",
        trigger_hash=trigger_hash,
        model_tier=tier,
        elapsed_ms=(time.perf_counter() - t0) * 1000.0,
    )
