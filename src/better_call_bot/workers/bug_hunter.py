"""`bug_hunter` worker: `mode: semi` draft staging + `mode: auto` R2G worktree fixes with G4 lock."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path, PurePosixPath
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
    extract_worktree_changed_files,
    reset_worktree_to_base,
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
            if attempt > 0:
                reset_worktree_to_base(handle.path, handle.base_sha)
            summary_note = candidate_fn(handle, attempt) or f"Fixed {slug} with regression coverage."
            committed = commit_worktree_changes(handle.path, f"fix({slug}): attempt {attempt + 1}")
            files_touched = extract_worktree_changed_files(handle.path, handle.base_sha)
            verify_verdict_alignment(verdict, target_paths=files_touched, repo_root=handle.path)
            last_patch = bundler.export_worktree_patch(handle.path, handle.base_sha) if committed else ""

            effective_reg_tests = tuple(regression_tests) or tuple(
                p for p in files_touched if oracle._is_named_test_file(PurePosixPath(p.replace("\\", "/")))
            )

            last_oracle = oracle.run_oracle(
                handle.path,
                test_command,
                patch_text=last_patch,
                summary_text=summary_note,
                lint_command=lint_command,
                base_sha=handle.base_sha,
                base_worktree_for_r2g=root,
                regression_tests=effective_reg_tests,
                base_root_for_immutability=root,
                allow_test_edit=verdict.allow_test_edit,
                env=handle.env,
            )

            # Enforce non-empty regression_tests & R2G proof in bug_hunter mode: auto.
            if last_oracle.s_test == 1 and (not effective_reg_tests or not last_oracle.red_to_green_verified):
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


_GIT_C_ESCAPES: dict[str, int] = {
    "a": 7,
    "b": 8,
    "t": 9,
    "n": 10,
    "v": 11,
    "f": 12,
    "r": 13,
    '"': 34,
    "\\": 92,
}


def _unquote_git_path(raw: str) -> str:
    s = raw.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        inner = s[1:-1]
        buf = bytearray()
        i = 0
        while i < len(inner):
            ch = inner[i]
            if ch == "\\" and i + 1 < len(inner):
                nxt = inner[i + 1]
                if nxt in "01234567":
                    j = i + 1
                    while j < len(inner) and j < i + 4 and inner[j] in "01234567":
                        j += 1
                    buf.append(int(inner[i + 1 : j], 8) & 0xFF)
                    i = j
                    continue
                if nxt in _GIT_C_ESCAPES:
                    buf.append(_GIT_C_ESCAPES[nxt])
                    i += 2
                    continue
                buf.extend(nxt.encode("utf-8", errors="surrogateescape"))
                i += 2
                continue
            buf.extend(ch.encode("utf-8", errors="surrogateescape"))
            i += 1
        return buf.decode("utf-8", errors="surrogateescape")
    return s


def _strip_git_ab_prefix(path: str, prefix: str) -> str:
    if path == "/dev/null":
        return ""
    if path.startswith(prefix):
        return path[len(prefix) :]
    return path


def _parse_diff_git_header(line: str) -> tuple[str, ...]:
    rest = line[len("diff --git ") :].strip()
    if not rest:
        return ()
    tokens: list[str] = []
    i = 0
    while i < len(rest):
        while i < len(rest) and rest[i] == " ":
            i += 1
        if i >= len(rest):
            break
        if rest[i] == '"':
            j = i + 1
            while j < len(rest):
                if rest[j] == "\\" and j + 1 < len(rest):
                    j += 2
                elif rest[j] == '"':
                    j += 1
                    break
                else:
                    j += 1
            tokens.append(rest[i:j])
            i = j
        else:
            j = i
            while j < len(rest) and rest[j] != " ":
                j += 1
            tokens.append(rest[i:j])
            i = j
    if len(tokens) == 2:
        a_path = _strip_git_ab_prefix(_unquote_git_path(tokens[0]), "a/")
        b_path = _strip_git_ab_prefix(_unquote_git_path(tokens[1]), "b/")
        return tuple(p for p in (a_path, b_path) if p)
    return ()


def _extract_patch_files(patch_text: str) -> tuple[str, ...]:
    files: list[str] = []

    def _add(rel: str) -> None:
        if rel and rel not in files:
            files.append(rel)

    for line in patch_text.splitlines():
        if line.startswith("diff --git "):
            for rel in _parse_diff_git_header(line):
                _add(rel)
        elif line.startswith("--- "):
            raw = line[4:].split("\t", 1)[0]
            _add(_strip_git_ab_prefix(_unquote_git_path(raw), "a/"))
        elif line.startswith("+++ "):
            raw = line[4:].split("\t", 1)[0]
            _add(_strip_git_ab_prefix(_unquote_git_path(raw), "b/"))
        elif line.startswith(("rename from ", "rename to ", "copy from ", "copy to ")):
            raw = line.split(" ", 2)[2]
            _add(_unquote_git_path(raw))
    return tuple(files)


def _count_patch_loc(patch_text: str) -> int:
    count = 0
    for line in patch_text.splitlines():
        if line.startswith(("+++", "---", "@@ ")):
            continue
        if line.startswith(("+", "-")):
            count += 1
    return count
