"""`bug_hunter` worker: `mode: semi` draft staging + `mode: auto` R2G worktree fixes with G4 lock."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
import time
import uuid

from better_call_bot.action_gate import ActionVerdict, verify_verdict_alignment
from better_call_bot.gates import judge, oracle, stop_policy
from better_call_bot.spec import BotSpec
from better_call_bot.storage import bundler, worktree
from better_call_bot.workers.base import (
    WorkerRunResult,
    assert_tree_unchanged,
    capture_tree_fingerprint,
    commit_worktree_changes,
    write_semi_draft,
)


def run_bug_hunter(
    repo_root: str | Path,
    state_dir: str | Path,
    proposals_dir: str | Path,
    spec: BotSpec,
    verdict: ActionVerdict,
    *,
    task_id: str | None = None,
    slug: str = "bug-fix",
    candidate_fn: Callable[[worktree.WorktreeHandle, int], str] | None = None,
    test_command: Sequence[str] = ("pytest", "-q"),
    lint_command: Sequence[str] | None = None,
    regression_tests: Sequence[str] = (),
    base_ref: str = "HEAD",
    execution_id: str | None = None,
) -> WorkerRunResult:
    """Execute `bug_hunter` respecting `ActionVerdict`, G4 test immutability, and R2G proof."""
    verify_verdict_alignment(verdict, mode=verdict.resolved_mode)
    root = Path(repo_root)
    state = Path(state_dir)
    p_dir = Path(proposals_dir)
    exec_id = execution_id or str(uuid.uuid4())
    t_id = task_id or f"bug-{uuid.uuid4().hex[:8]}"

    if verdict.resolved_mode == "semi":
        before_fp = capture_tree_fingerprint(root)
        draft_body = (
            f"Target role: `{verdict.role}` (`{verdict.mode_source}`)\n\n"
            f"Goal: {spec.goal}\n\n"
            "Pre-execution checkpoint: ready for developer review before modifying code."
        )
        assert_tree_unchanged(root, before_fp)
        draft_path = write_semi_draft(
            state,
            task_id=t_id,
            verdict=verdict,
            title=f"Bug Hunter Draft: {slug}",
            body_markdown=draft_body,
            execution_id=exec_id,
        )
        assert_tree_unchanged(root, before_fp)
        return WorkerRunResult(
            status="draft_staged",
            role="bug_hunter",
            mode="semi",
            proposal_id=t_id,
            draft_path=draft_path,
            detail="Staged bug_hunter semi draft cleanly.",
        )

    verify_verdict_alignment(verdict, requested_tools=["write_worktree_file"])
    if candidate_fn is None:
        raise ValueError("mode: auto requires a candidate_fn to generate worktree edits.")

    tracker = stop_policy.FailureTracker()
    last_oracle: oracle.OracleResult | None = None
    last_patch = ""

    with worktree.managed_worktree(root, state, t_id, "bug_hunter", slug, base_ref=base_ref) as (
        handle,
        teardown_opts,
    ):
        for attempt in range(spec.resource_limits.max_retries + 1):
            summary_note = candidate_fn(handle, attempt) or f"Fixed {slug} with regression coverage."
            committed = commit_worktree_changes(handle.path, f"fix({slug}): attempt {attempt + 1}")
            last_patch = bundler.export_worktree_patch(handle.path, handle.base_sha) if committed else ""

            last_oracle = oracle.run_oracle(
                handle.path,
                test_command,
                patch_text=last_patch,
                summary_text=summary_note,
                lint_command=lint_command,
                base_sha=handle.base_sha,
                base_worktree_for_r2g=root,
                regression_tests=regression_tests,
                base_root_for_immutability=root,
                allow_test_edit=verdict.allow_test_edit,
            )

            # Enforce non-empty regression_tests & R2G proof in bug_hunter mode: auto.
            if last_oracle.s_test == 1 and (not regression_tests or not last_oracle.red_to_green_verified):
                last_oracle = replace(
                    last_oracle,
                    s_test=0,
                    passed=False,
                    red_to_green_verified=False,
                    failed_step=last_oracle.failed_step or "red_to_green",
                    error_class=last_oracle.error_class or "RedToGreenRequired",
                    failure_reasons=(*last_oracle.failure_reasons, "regression_tests_required_for_bug_hunter"),
                )
            elif last_oracle.s_test == 1 and not committed:
                last_oracle = replace(
                    last_oracle,
                    s_test=0,
                    passed=False,
                    failed_step="no_changes",
                    error_class="EmptyPatch",
                    failure_reasons=(*last_oracle.failure_reasons, "no_changes_committed"),
                )

            if last_oracle.s_test == 1:
                files_touched = _extract_patch_files(last_patch)
                verify_verdict_alignment(verdict, target_paths=files_touched, repo_root=handle.path)
                loc_changed = _count_patch_loc(last_patch)
                j_res = judge.score_proposal(
                    proposal_id=t_id,
                    role="bug_hunter",
                    s_test=last_oracle.s_test,
                    patch_text=last_patch,
                    blast_radius_loc=loc_changed,
                    files_touched=files_touched,
                    severity_kind="failing_test",
                    red_to_green_verified=last_oracle.red_to_green_verified,
                    full_suite_passed=True,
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
                        patch_text=last_patch,
                        oracle_result=last_oracle,
                        judge_result=j_res,
                        summary_md=f"# Bug Fix Proposal: {slug}\n\n{summary_note}\n",
                        bot_execution_id=exec_id,
                    )
                    teardown_opts["keep_branch"] = verdict.delivery in ("draft_pr", "both")
                    return WorkerRunResult(
                        status="bundled",
                        role="bug_hunter",
                        mode="auto",
                        proposal_id=t_id,
                        proposal_dir=bundle_dir,
                        oracle_result=last_oracle,
                        judge_result=j_res,
                        detail=j_res.rationale,
                    )

                bundler.write_quarantine_bundle(
                    state / "quarantine",
                    task_id=t_id,
                    patch_text=last_patch,
                    oracle_result=last_oracle,
                    judge_result=j_res,
                    reason=j_res.rationale,
                )
                return WorkerRunResult(
                    status="quarantined",
                    role="bug_hunter",
                    mode="auto",
                    proposal_id=t_id,
                    oracle_result=last_oracle,
                    judge_result=j_res,
                    detail=j_res.rationale,
                )

            stop_dec = tracker.record_failure(
                last_oracle.stderr_excerpt or "|".join(last_oracle.failure_reasons),
                max_retries=spec.resource_limits.max_retries,
            )
            if not stop_dec.allowed:
                return WorkerRunResult(
                    status="STUCK",
                    role="bug_hunter",
                    mode="auto",
                    proposal_id=t_id,
                    oracle_result=last_oracle,
                    detail=stop_dec.reason,
                )
        return WorkerRunResult(
            status="STUCK",
            role="bug_hunter",
            mode="auto",
            proposal_id=t_id,
            oracle_result=last_oracle,
            detail="max_retries_exhausted",
        )


def _extract_patch_files(patch_text: str) -> tuple[str, ...]:
    files: list[str] = []
    for line in patch_text.splitlines():
        if line.startswith("+++ b/"):
            rel = line[6:].strip()
            if rel not in files:
                files.append(rel)
    return tuple(files)


def _count_patch_loc(patch_text: str) -> int:
    count = 0
    for line in patch_text.splitlines():
        if line.startswith(("+++", "---", "@@ ")):
            continue
        if line.startswith(("+", "-")):
            count += 1
    return count
