"""`recursive_improver` worker: cosmetic diff drop, Chesterton's Fence `git blame`, and >=15% perf gate."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
import math
from pathlib import Path
import re
import time
import uuid

from better_call_bot.action_gate import ActionVerdict, verify_verdict_alignment
from better_call_bot.gates import judge, oracle
from better_call_bot.linter import redact_secrets
from better_call_bot.spec import BotSpec
from better_call_bot.storage import bundler, worktree
from better_call_bot.storage.locking import run_noninteractive_subprocess
from better_call_bot.workers.base import (
    WorkerRunResult,
    assert_tree_unchanged,
    capture_tree_fingerprint,
    commit_worktree_changes,
    extract_worktree_changed_files,
    write_semi_draft,
)
from better_call_bot.workers.bug_hunter import _count_patch_loc, _strip_git_ab_prefix, _unquote_git_path

_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,\d+)? \+\d+(?:,\d+)? @@")


def extract_deleted_lines_from_patch(patch_text: str) -> dict[str, list[int]]:
    """Extract 1-based pre-patch line numbers of deleted lines per file from a unified diff."""
    deleted: dict[str, list[int]] = defaultdict(list)
    current_file: str | None = None
    old_line = 0
    in_hunk = False

    for line in patch_text.splitlines():
        if line.startswith("--- "):
            raw_target = _unquote_git_path(line[4:])
            if raw_target == "/dev/null":
                current_file = None
            else:
                current_file = _strip_git_ab_prefix(raw_target, "a/")
            in_hunk = False
            continue
        m = _HUNK_HEADER_RE.match(line)
        if m:
            old_line = int(m.group(1))
            in_hunk = True
            continue
        if not in_hunk or current_file is None:
            continue
        if line.startswith("+++ "):
            continue
        if line.startswith("-"):
            deleted[current_file].append(old_line)
            old_line += 1
        elif line.startswith(" "):
            old_line += 1
    return dict(deleted)


def check_chesterton_fence(
    repo_root: str | Path,
    file_rel: str,
    deleted_line_numbers: Sequence[int],
    *,
    rev: str = "HEAD",
    now: datetime | None = None,
    window_days: int = 14,
    linked_issue: bool = False,
) -> bool:
    """Return True if any deleted line in `file_rel` at `rev` was modified within `window_days` without issue link."""
    if linked_issue or not deleted_line_numbers:
        return False
    safe_rev = rev.strip()
    if not safe_rev or safe_rev.startswith("-") or any(c.isspace() or c == "\x00" for c in safe_rev):
        return True
    proc = run_noninteractive_subprocess(
        ["git", "blame", "--line-porcelain", safe_rev, "--", file_rel],
        cwd=Path(repo_root),
        timeout=30.0,
    )
    if proc.returncode != 0:
        return True

    current_ts = int((now or datetime.now(timezone.utc)).timestamp())
    cutoff = current_ts - (window_days * 86400)
    target_lines = set(int(ln) for ln in deleted_line_numbers)

    current_line_num: int | None = None
    for raw in proc.stdout.splitlines():
        parts = raw.split()
        if len(parts) >= 3 and len(parts[0]) == 40 and parts[2].isdigit():
            current_line_num = int(parts[2])
        elif raw.startswith("committer-time ") and current_line_num in target_lines:
            try:
                commit_ts = int(raw.split()[1])
                if commit_ts >= cutoff:
                    return True
            except ValueError:
                pass
    return False


def check_perf_speedup(
    baseline_ms: float,
    patched_ms: float,
    *,
    min_speedup_pct: float = 15.0,
) -> tuple[bool, float]:
    """Require `>= 15.0%` verified latency reduction on finite positive latencies."""
    if (
        not isinstance(baseline_ms, (int, float))
        or isinstance(baseline_ms, bool)
        or not isinstance(patched_ms, (int, float))
        or isinstance(patched_ms, bool)
        or not math.isfinite(baseline_ms)
        or not math.isfinite(patched_ms)
        or baseline_ms <= 0.0
        or patched_ms <= 0.0
    ):
        return False, 0.0
    raw_pct = ((float(baseline_ms) - float(patched_ms)) / float(baseline_ms)) * 100.0
    return raw_pct >= min_speedup_pct, round(raw_pct, 2)


def run_recursive_improver(
    repo_root: str | Path,
    state_dir: str | Path,
    proposals_dir: str | Path,
    spec: BotSpec,
    verdict: ActionVerdict,
    *,
    task_id: str | None = None,
    slug: str = "polish",
    candidate_fn: Callable[[worktree.WorktreeHandle], str] | None = None,
    test_command: Sequence[str] = ("pytest", "-q"),
    lint_command: Sequence[str] | None = None,
    deleted_lines_by_file: dict[str, Sequence[int]] | None = None,
    linked_issue: bool = False,
    perf_baseline_ms: float | None = None,
    perf_patched_ms: float | None = None,
    base_ref: str = "HEAD",
    execution_id: str | None = None,
) -> WorkerRunResult:
    """Execute `recursive_improver` with cosmetic auto-drop, Chesterton's Fence, and perf gating."""
    verify_verdict_alignment(verdict, mode=verdict.resolved_mode)
    root = Path(repo_root)
    state = Path(state_dir)
    p_dir = Path(proposals_dir)
    exec_id = execution_id or str(uuid.uuid4())
    t_id = task_id or f"imp-{uuid.uuid4().hex[:8]}"

    if verdict.resolved_mode == "semi":
        before_fp = capture_tree_fingerprint(root)
        draft_path = write_semi_draft(
            state,
            task_id=t_id,
            verdict=verdict,
            title=f"Improver Draft: {slug}",
            body_markdown=f"Goal: {spec.goal}\n\nPlanned single-concern improvement for `{slug}`.",
            execution_id=exec_id,
        )
        assert_tree_unchanged(root, before_fp)
        return WorkerRunResult(
            status="draft_staged",
            role="recursive_improver",
            mode="semi",
            proposal_id=t_id,
            draft_path=draft_path,
            detail="Staged recursive_improver semi draft.",
        )

    verify_verdict_alignment(verdict, requested_tools=["write_worktree_file"])
    if candidate_fn is None:
        raise ValueError("mode: auto requires candidate_fn.")

    if (perf_baseline_ms is None) != (perf_patched_ms is None):
        raise ValueError("perf_baseline_ms and perf_patched_ms must either both be provided or both be None.")

    with worktree.managed_worktree(root, state, t_id, "recursive_improver", slug, base_ref=base_ref) as (
        handle,
        teardown_opts,
    ):
        summary_note = candidate_fn(handle) or f"Improved {slug}."
        committed = commit_worktree_changes(handle.path, f"refactor({slug}): bounded polish")
        files_touched = extract_worktree_changed_files(handle.path, handle.base_sha)
        verify_verdict_alignment(verdict, target_paths=files_touched, repo_root=handle.path)
        patch_text = bundler.export_worktree_patch(handle.path, handle.base_sha) if committed else ""

        if perf_baseline_ms is not None and perf_patched_ms is not None:
            perf_ok, pct = check_perf_speedup(perf_baseline_ms, perf_patched_ms)
            if not perf_ok:
                return WorkerRunResult(
                    status="quarantined",
                    role="recursive_improver",
                    mode="auto",
                    proposal_id=t_id,
                    detail=f"perf_speedup_below_15pct:{pct:.2f}%",
                )
            speedup_pct = pct
        else:
            speedup_pct = 0.0

        if not committed or not patch_text.strip():
            return WorkerRunResult(
                status="error",
                role="recursive_improver",
                mode="auto",
                proposal_id=t_id,
                detail="EmptyPatch: no changes committed by recursive_improver.",
            )

        if judge.is_cosmetic_only_diff(patch_text):
            return WorkerRunResult(
                status="dropped_cosmetic",
                role="recursive_improver",
                mode="auto",
                proposal_id=t_id,
                detail="Auto-dropped cosmetic/whitespace-only diff (0 Judge tokens).",
            )

        deleted_map = (
            deleted_lines_by_file
            if deleted_lines_by_file is not None
            else extract_deleted_lines_from_patch(patch_text)
        )
        chesterton_violation = False
        for rel_file, line_nums in deleted_map.items():
            if check_chesterton_fence(
                root, rel_file, line_nums, rev=handle.base_sha, linked_issue=linked_issue
            ):
                chesterton_violation = True
                break

        last_oracle = oracle.run_oracle(
            handle.path,
            test_command,
            patch_text=patch_text,
            summary_text=summary_note,
            lint_command=lint_command,
            base_sha=handle.base_sha,
            base_root_for_immutability=root,
            allow_test_edit=verdict.allow_test_edit,
            env=handle.env,
        )

        loc_changed = _count_patch_loc(patch_text)
        j_res = judge.score_proposal(
            proposal_id=t_id,
            role="recursive_improver",
            s_test=last_oracle.s_test,
            patch_text=patch_text,
            blast_radius_loc=loc_changed,
            files_touched=files_touched,
            recent_blame_deleted=chesterton_violation,
            severity_kind="refactor_or_digest",
            perf_speedup_pct=speedup_pct,
            full_suite_passed=last_oracle.s_test == 1,
            min_oracle_score=spec.gate_thresholds.min_oracle_score,
            verified_timestamp=time.time(),
        )
        if j_res.promoted:
            bundle_dir = bundler.write_proposal_bundle(
                p_dir,
                proposal_id=t_id,
                verdict=verdict,
                base_sha=handle.base_sha,
                branch_name=handle.branch_name,
                patch_text=patch_text,
                oracle_result=last_oracle,
                judge_result=j_res,
                summary_md=f"# Improvement Proposal: {slug}\n\n{summary_note}\n",
                bot_execution_id=exec_id,
            )
            teardown_opts["keep_branch"] = verdict.delivery in ("draft_pr", "both")
            return WorkerRunResult(
                status="bundled",
                role="recursive_improver",
                mode="auto",
                proposal_id=t_id,
                proposal_dir=bundle_dir,
                oracle_result=last_oracle,
                judge_result=j_res,
                detail=j_res.rationale,
            )

        safe_quarantine_patch = patch_text if last_oracle.secret_scan_clean else redact_secrets(patch_text)
        bundler.write_quarantine_bundle(
            state / "quarantine",
            task_id=t_id,
            patch_text=safe_quarantine_patch,
            oracle_result=last_oracle,
            judge_result=j_res,
            reason=j_res.rationale,
        )
        return WorkerRunResult(
            status="quarantined",
            role="recursive_improver",
            mode="auto",
            proposal_id=t_id,
            oracle_result=last_oracle,
            judge_result=j_res,
            detail=j_res.rationale,
        )
