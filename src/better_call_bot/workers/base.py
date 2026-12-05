"""Shared worker result contracts, clean-tree invariants, and draft staging helpers."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import subprocess
from typing import Any

from better_call_bot.action_gate import ActionVerdict
from better_call_bot.gates.judge import JudgeResult
from better_call_bot.gates.oracle import OracleResult
from better_call_bot.linter import validate_artifact
from better_call_bot.storage.bundler import _atomic_write_text, _resolve_contained_bundle_dir, _validate_bundle_id
from better_call_bot.storage.locking import run_noninteractive_subprocess
from better_call_bot.workers.llm_bridge import SecurityError


@dataclass(frozen=True)
class WorkerRunResult:
    status: str  # "bundled" | "quarantined" | "draft_staged" | "dropped_cosmetic" | "STUCK" | "error"
    role: str
    mode: str
    proposal_id: str | None = None
    proposal_dir: Path | None = None
    draft_path: Path | None = None
    oracle_result: OracleResult | None = None
    judge_result: JudgeResult | None = None
    exceptions: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    detail: str = ""


def _is_bcb_relpath(rel_path: str) -> bool:
    cleaned = rel_path.strip().strip('"')
    return (
        cleaned in (".bcb", ".bot-proposals")
        or cleaned.startswith(".bcb/")
        or cleaned.startswith(".bot-proposals/")
    )


def _is_bcb_internal_porcelain_line(line: str) -> bool:
    raw_path = line[3:].strip() if len(line) > 3 else ""
    if " -> " in raw_path:
        old_p, new_p = raw_path.split(" -> ", 1)
        return _is_bcb_relpath(old_p) and _is_bcb_relpath(new_p)
    return _is_bcb_relpath(raw_path)


def git_status_porcelain(repo_root: str | Path, *, ignore_bcb_dirs: bool = False) -> str:
    """Capture `git status --porcelain` shell-free."""
    proc = run_noninteractive_subprocess(
        ["git", "status", "--porcelain", "--untracked-files=all"],
        cwd=Path(repo_root),
        timeout=30.0,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git status failed: {proc.stderr.strip()}")
    if not ignore_bcb_dirs:
        return proc.stdout
    kept: list[str] = []
    for line in proc.stdout.splitlines():
        if _is_bcb_internal_porcelain_line(line):
            continue
        kept.append(line)
    return "\n".join(kept) + ("\n" if kept else "")


def capture_tree_fingerprint(repo_root: str | Path) -> str:
    """Capture status + diff + untracked content digest to catch re-edits to pre-dirty files."""
    root = Path(repo_root)
    status = git_status_porcelain(root, ignore_bcb_dirs=True)
    diff_proc = run_noninteractive_subprocess(
        ["git", "diff", "HEAD"],
        cwd=root,
        timeout=30.0,
    )
    h = hashlib.sha256()
    h.update(status.encode("utf-8", errors="replace"))
    h.update(b"\x00")
    h.update((diff_proc.stdout or "").encode("utf-8", errors="surrogateescape"))
    for line in status.splitlines():
        if line.startswith("?? "):
            rel = line[3:].strip().strip('"')
            target = root / rel
            if target.is_file() and not target.is_symlink():
                h.update(rel.encode("utf-8", errors="replace"))
                h.update(target.read_bytes())
    return h.hexdigest()


def assert_tree_unchanged(repo_root: str | Path, before_fingerprint: str) -> None:
    """Raise `SecurityError` if working tree status, diffs, or untracked files changed."""
    if capture_tree_fingerprint(repo_root) != before_fingerprint:
        raise SecurityError(
            "Working tree mutated during read-only worker execution (security_abort)."
        )


def assert_clean_tree_invariant(repo_root: str | Path, before_status: str) -> None:
    """Raise `SecurityError` if a read-only (`semi` or `project_researcher`) run dirtied the repo."""
    # Filter BCB's own state/proposal folders in repos whose .gitignore does not list them yet.
    before_clean = "\n".join(
        ln for ln in before_status.splitlines() if not _is_bcb_internal_porcelain_line(ln)
    )
    after_clean = git_status_porcelain(repo_root, ignore_bcb_dirs=True).rstrip("\n")
    if after_clean != before_clean:
        raise SecurityError(
            "Working tree mutated during read-only worker execution (security_abort)."
        )


def write_semi_draft(
    state_dir: str | Path,
    *,
    task_id: str,
    verdict: ActionVerdict,
    title: str,
    body_markdown: str,
    execution_id: str,
    now: datetime | None = None,
) -> Path:
    """Validate and stage a `status: draft` plan under `.bcb/approval-queue/`."""
    safe_task_id = _validate_bundle_id(task_id, label="task_id")
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d %H:%M UTC")
    content = (
        "---\n"
        f"task_id: {safe_task_id}\n"
        f"bot_name: {verdict.bot_name}\n"
        f"role: {verdict.role}\n"
        f"resolved_mode: {verdict.resolved_mode}\n"
        f"verdict_sha256: {verdict.verdict_sha256}\n"
        f"bot_execution_id: {execution_id}\n"
        "status: draft\n"
        f"updated: {stamp}\n"
        "---\n\n"
        f"# {title}\n\n"
        f"{body_markdown.strip()}\n"
    )
    validate_artifact("inbox", content)
    state_real = Path(os.path.realpath(state_dir))
    raw_queue_dir = Path(state_dir) / "approval-queue"
    if raw_queue_dir.is_symlink():
        raise SecurityError(f"Approval queue directory '{raw_queue_dir}' must not be a symlink.")
    queue_dir = state_real / "approval-queue"
    if queue_dir.is_symlink():
        raise SecurityError(f"Approval queue directory '{queue_dir}' must not be a symlink.")
    queue_dir.mkdir(parents=True, exist_ok=True)
    if Path(os.path.realpath(queue_dir)) != queue_dir:
        raise SecurityError(f"Approval queue directory '{queue_dir}' escapes '{state_real}'.")
    draft_path = queue_dir / f"{safe_task_id}.md"
    if draft_path.is_symlink():
        raise SecurityError(f"Draft path '{draft_path}' must not be a symlink.")
    _resolve_contained_bundle_dir(queue_dir, f"{safe_task_id}.md", label="draft_filename")
    return _atomic_write_text(draft_path, content)


def extract_worktree_changed_files(worktree_path: str | Path, base_sha: str) -> tuple[str, ...]:
    """Authoritatively list all committed or uncommitted touched paths in `worktree_path` vs `base_sha`."""
    wt = Path(worktree_path)
    files: list[str] = []
    seen: set[str] = set()

    def _add(rel: str) -> None:
        cleaned = rel.strip("\x00")
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            files.append(cleaned)

    diff_proc = run_noninteractive_subprocess(
        ["git", "diff", "--name-only", "-z", base_sha, "HEAD", "--"],
        cwd=wt,
        timeout=30.0,
    )
    if diff_proc.returncode != 0:
        raise RuntimeError(f"git diff --name-only failed: {diff_proc.stderr.strip()}")
    if diff_proc.stdout:
        for chunk in diff_proc.stdout.split("\x00"):
            if chunk:
                _add(chunk)

    status_proc = run_noninteractive_subprocess(
        ["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"],
        cwd=wt,
        timeout=30.0,
    )
    if status_proc.returncode != 0:
        raise RuntimeError(f"git status --porcelain failed: {status_proc.stderr.strip()}")
    if status_proc.stdout:
        parts = status_proc.stdout.split("\x00")
        idx = 0
        while idx < len(parts):
            entry = parts[idx]
            idx += 1
            if not entry or len(entry) < 4:
                continue
            status_code = entry[:2]
            rel_path = entry[3:]
            _add(rel_path)
            if status_code[:1] in ("R", "C") and idx < len(parts):
                extra = parts[idx]
                idx += 1
                if extra:
                    _add(extra)

    return tuple(files)


def reset_worktree_to_base(worktree_path: str | Path, base_sha: str) -> None:
    """Reset worktree HEAD and untracked files back to `base_sha` before a retry attempt."""
    wt = Path(worktree_path)
    reset_proc = run_noninteractive_subprocess(["git", "reset", "--hard", base_sha], cwd=wt, timeout=30.0)
    if reset_proc.returncode != 0:
        raise RuntimeError(f"git reset --hard failed: {reset_proc.stderr.strip()}")
    clean_proc = run_noninteractive_subprocess(["git", "clean", "-fdx"], cwd=wt, timeout=30.0)
    if clean_proc.returncode != 0:
        raise RuntimeError(f"git clean -fdx failed: {clean_proc.stderr.strip()}")


def commit_worktree_changes(worktree_path: str | Path, message: str) -> bool:
    """Stage and commit worktree changes inside the isolated `bot/*` branch. Returns True if committed."""
    wt = Path(worktree_path)
    status = git_status_porcelain(wt)
    if not status.strip():
        return False
    add_proc = run_noninteractive_subprocess(["git", "add", "-A"], cwd=wt, timeout=30.0)
    if add_proc.returncode != 0:
        return False
    staged = run_noninteractive_subprocess(["git", "diff", "--cached", "--quiet"], cwd=wt, timeout=30.0)
    if staged.returncode == 0:
        return False
    proc = run_noninteractive_subprocess(
        ["git", "commit", "--no-gpg-sign", "-m", message],
        cwd=wt,
        timeout=30.0,
    )
    if proc.returncode != 0:
        proc = run_noninteractive_subprocess(
            [
                "git",
                "-c",
                "user.name=BCB Worker",
                "-c",
                "user.email=bcb@local",
                "commit",
                "--no-gpg-sign",
                "-m",
                message,
            ],
            cwd=wt,
            timeout=30.0,
        )
    return proc.returncode == 0
