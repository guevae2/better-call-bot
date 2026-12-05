"""Disposable locked `git worktree` sandboxes, cache/port isolation, and 3-way conflict tagging."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import tempfile
from typing import Any

from better_call_bot.gates.judge import ROLE_CRITICALITY
from better_call_bot.storage.bundler import RESERVED_PROPOSAL_DIRS
from better_call_bot.storage.locking import (
    AtomicFileLock,
    ProcessLeaseRegistry,
    atomic_write_json,
    run_noninteractive_subprocess,
)

_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")


class WorktreeError(RuntimeError):
    """Raised when git worktree provisioning, teardown, or conflict probing fails."""


@dataclass(frozen=True)
class WorktreeHandle:
    task_id: str
    path: Path
    branch_name: str
    base_sha: str
    cache_dir: Path
    port: int
    env: dict[str, str]


def _validate_segment(value: str, label: str) -> str:
    cleaned = value.strip()
    if not cleaned or "/" in cleaned or "\\" in cleaned or ".." in cleaned or not _SAFE_SEGMENT_RE.match(cleaned):
        raise WorktreeError(f"Invalid {label} '{value}': must be a safe single path segment.")
    return cleaned


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-")
    return slug[:40] or "task"


def _run_git(repo_root: Path, args: Sequence[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    proc = run_noninteractive_subprocess(["git", *args], cwd=repo_root, timeout=30.0)
    if check and proc.returncode != 0:
        raise WorktreeError(
            f"git {' '.join(args)} failed (exit {proc.returncode}): {(proc.stderr or proc.stdout).strip()}"
        )
    return proc


def derive_ephemeral_port(
    task_id: str,
    *,
    probe_bind: bool = True,
    used_ports: set[int] | None = None,
) -> int:
    """Derive deterministic cross-process port in `3100..3199` via SHA-256 with bind-probe fallback."""
    digest = hashlib.sha256(task_id.encode("utf-8")).hexdigest()
    base_offset = int(digest[:8], 16) % 100
    blocked = used_ports or set()

    for step in range(100):
        candidate = 3100 + ((base_offset + step) % 100)
        if candidate in blocked:
            continue
        if not probe_bind:
            return candidate
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", candidate))
            return candidate
        except OSError:
            continue
        finally:
            sock.close()
    raise WorktreeError("Unable to reserve an available ephemeral port in 3100..3199.")


def _validate_git_ref(ref: str, label: str = "git_ref") -> str:
    cleaned = ref.strip()
    if (
        not cleaned
        or cleaned.startswith("-")
        or any(c.isspace() or c == "\x00" for c in cleaned)
        or ".." in cleaned
    ):
        raise WorktreeError(f"Invalid {label} '{ref}'.")
    return cleaned


def _assert_inside(target: Path, parent: Path) -> Path:
    parent_real = Path(os.path.realpath(parent))
    target_real = Path(os.path.realpath(target))
    try:
        rel = target_real.relative_to(parent_real)
    except ValueError as exc:
        raise WorktreeError(f"Path '{target}' escapes containment root '{parent}'.") from exc
    if target_real == parent_real or not rel.parts:
        raise WorktreeError(f"Path '{target}' must be strictly inside containment root '{parent}'.")
    return target_real


def provision_worktree(
    repo_root: str | Path,
    state_dir: str | Path,
    task_id: str,
    role: str,
    slug: str,
    base_ref: str = "HEAD",
    *,
    now: datetime | None = None,
    probe_bind: bool = True,
    used_ports: set[int] | None = None,
) -> WorktreeHandle:
    """Provision and lock an isolated `.bcb/worktrees/<task-id>` sandbox with cache & port isolation."""
    root = Path(os.path.realpath(repo_root))
    state = Path(os.path.realpath(state_dir))
    safe_task_id = _validate_segment(task_id, "task_id")
    safe_base_ref = _validate_git_ref(base_ref, "base_ref")

    worktrees_root = state / "worktrees"
    worktrees_root.mkdir(parents=True, exist_ok=True)
    wt_path = worktrees_root / safe_task_id
    _assert_inside(wt_path, worktrees_root)
    if wt_path.exists() or wt_path.is_symlink():
        raise WorktreeError(f"Worktree path already exists for task '{safe_task_id}': {wt_path}")

    base_sha = _run_git(
        root, ["rev-parse", "--verify", "--end-of-options", f"{safe_base_ref}^{{commit}}"]
    ).stdout.strip()
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%d-%H%M")
    role_slug = _slugify(role)
    task_slug = _slugify(slug)
    branch_base = f"bot/{role_slug}/{task_slug}-{stamp}"
    short_hash = hashlib.sha256(safe_task_id.encode("utf-8")).hexdigest()[:6]

    candidate_branches = [branch_base, f"{branch_base}-{short_hash}"] + [
        f"{branch_base}-{short_hash}-{i}" for i in range(1, 10)
    ]
    branch_name = ""
    last_err: WorktreeError | None = None
    for cand in candidate_branches:
        proc = _run_git(
            root,
            ["worktree", "add", "-b", cand, "--", str(wt_path), base_sha],
            check=False,
        )
        if proc.returncode == 0:
            branch_name = cand
            break
        err_text = (proc.stderr or proc.stdout).strip()
        if "already exists" in err_text.lower():
            last_err = WorktreeError(f"git worktree add failed: {err_text}")
            continue
        raise WorktreeError(f"git worktree add failed (exit {proc.returncode}): {err_text}")
    if not branch_name:
        raise last_err or WorktreeError("Unable to allocate unique worktree branch name.")

    try:
        _run_git(root, ["worktree", "lock", "--reason", f"BCB_WORKER_ACTIVE: {safe_task_id}", "--", str(wt_path)])
        cache_dir = state / "caches" / safe_task_id
        for sub in ("tmp", "pytest", "ruff", "cargo", "node_cov"):
            (cache_dir / sub).mkdir(parents=True, exist_ok=True)
        port = derive_ephemeral_port(safe_task_id, probe_bind=probe_bind, used_ports=used_ports)
    except Exception:
        teardown_worktree(root, wt_path, state_dir=state, branch_name=branch_name, keep_branch=False)
        raise
    env = dict(os.environ)
    env.update(
        {
            "TMPDIR": str(cache_dir / "tmp"),
            "TEMP": str(cache_dir / "tmp"),
            "TMP": str(cache_dir / "tmp"),
            "PYTEST_CACHE_DIR": str(cache_dir / "pytest"),
            "RUFF_CACHE_DIR": str(cache_dir / "ruff"),
            "CARGO_TARGET_DIR": str(cache_dir / "cargo"),
            "NODE_V8_COVERAGE": str(cache_dir / "node_cov"),
            "BCB_EPHEMERAL_PORT": str(port),
            "PORT": str(port),
        }
    )

    return WorktreeHandle(
        task_id=safe_task_id,
        path=wt_path,
        branch_name=branch_name,
        base_sha=base_sha,
        cache_dir=cache_dir,
        port=port,
        env=env,
    )


def teardown_worktree(
    repo_root: str | Path,
    worktree_path: str | Path,
    *,
    state_dir: str | Path | None = None,
    branch_name: str | None = None,
    keep_branch: bool = False,
) -> None:
    """Unlock, remove, and prune a temporary worktree safely."""
    root = Path(os.path.realpath(repo_root))
    wt = Path(os.path.realpath(worktree_path))
    if state_dir is not None:
        wt_root = Path(os.path.realpath(state_dir)) / "worktrees"
        _assert_inside(wt, wt_root)

    _run_git(root, ["worktree", "unlock", "--", str(wt)], check=False)
    _run_git(root, ["worktree", "remove", "--force", "--", str(wt)], check=False)
    _run_git(root, ["worktree", "prune"], check=False)

    rmtree_exc: OSError | None = None
    try:
        if wt.exists() and state_dir is not None:
            wt_root = Path(os.path.realpath(state_dir)) / "worktrees"
            _assert_inside(wt, wt_root)
            shutil.rmtree(wt, ignore_errors=False)
    except OSError as exc:
        rmtree_exc = exc
    finally:
        if state_dir is not None:
            cache_root = Path(os.path.realpath(state_dir)) / "caches"
            task_cache = cache_root / wt.name
            if task_cache.exists():
                _assert_inside(task_cache, cache_root)
                shutil.rmtree(task_cache, ignore_errors=True)

        if branch_name and not keep_branch:
            safe_branch = _validate_git_ref(branch_name, "branch_name")
            _run_git(root, ["branch", "-D", "--", safe_branch], check=False)
    if rmtree_exc is not None:
        raise rmtree_exc


@contextmanager
def managed_worktree(
    repo_root: str | Path,
    state_dir: str | Path,
    task_id: str,
    role: str,
    slug: str,
    base_ref: str = "HEAD",
    *,
    lease_registry: ProcessLeaseRegistry | None = None,
    now: datetime | None = None,
    probe_bind: bool = True,
    used_ports: set[int] | None = None,
) -> Iterator[tuple[WorktreeHandle, dict[str, bool]]]:
    """Acquire a live PID lease, provision an isolated worktree, and clean up on exit."""
    state = Path(os.path.realpath(state_dir))
    safe_task_id = _validate_segment(task_id, "task_id")
    registry = lease_registry or ProcessLeaseRegistry(state / "leases.json")
    lease = registry.acquire(safe_task_id, metadata={"role": role, "slug": slug})
    teardown_opts: dict[str, bool] = {"keep_branch": False}
    handle: WorktreeHandle | None = None
    try:
        handle = provision_worktree(
            repo_root,
            state,
            safe_task_id,
            role,
            slug,
            base_ref=base_ref,
            now=now,
            probe_bind=probe_bind,
            used_ports=used_ports,
        )
        try:
            yield handle, teardown_opts
        finally:
            if handle is not None:
                teardown_worktree(
                    repo_root,
                    handle.path,
                    state_dir=state,
                    branch_name=handle.branch_name,
                    keep_branch=bool(teardown_opts.get("keep_branch", False)),
                )
    finally:
        registry.release(
            safe_task_id,
            owner_pid=lease.pid,
            owner_start_time=lease.process_start_time,
        )


def reconcile_worktrees(
    repo_root: str | Path,
    state_dir: str | Path,
    lease_registry: ProcessLeaseRegistry,
    *,
    now: float | None = None,
) -> list[str]:
    """Reclaim dead-PID leases and prune orphan `.bcb/worktrees/*` while preserving `.bot-proposals/`."""
    root = Path(os.path.realpath(repo_root))
    state = Path(os.path.realpath(state_dir))
    reclaimed: list[str] = []
    worktrees_root = state / "worktrees"

    try:
        with lease_registry.locked():
            lease_registry.reclaim_stale(now=now)
            active_ids = {rec.lease_id for rec in lease_registry.list_active()}

            if worktrees_root.is_dir() and not worktrees_root.is_symlink():
                for entry in sorted(worktrees_root.iterdir()):
                    if entry.is_symlink() or not entry.is_dir():
                        continue
                    try:
                        _assert_inside(entry, worktrees_root)
                    except WorktreeError:
                        continue
                    task_id = entry.name
                    if task_id in active_ids:
                        continue
                    # Detect branch name from worktree HEAD before removal so orphan bot/* branch cleans up too.
                    branch_proc = run_noninteractive_subprocess(
                        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
                        cwd=entry,
                        timeout=15.0,
                    )
                    branch = branch_proc.stdout.strip() if branch_proc.returncode == 0 else None
                    if branch == "HEAD" or not (branch and branch.startswith("bot/")):
                        branch = None
                    try:
                        teardown_worktree(root, entry, state_dir=state, branch_name=branch, keep_branch=False)
                        reclaimed.append(task_id)
                    except (OSError, WorktreeError):
                        continue
    finally:
        _run_git(root, ["worktree", "prune"], check=False)
    return reclaimed


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_rebase_status_locked(p_dir: Path, bundle_dir: Path, status: str) -> bool:
    """Persist `rebase_status` ONLY if `bundle_dir` and `state-packet.v1.json` still exist under lock."""
    with AtomicFileLock(p_dir / ".proposals"):
        packet_path = bundle_dir / "state-packet.v1.json"
        if not bundle_dir.is_dir() or not packet_path.is_file() or packet_path.is_symlink():
            return False
        try:
            fresh = _load_json(packet_path)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return False
        if not isinstance(fresh, dict):
            return False
        fresh["rebase_status"] = status
        atomic_write_json(packet_path, fresh)
        return True


def tag_proposal_conflicts(
    repo_root: str | Path,
    proposals_dir: str | Path,
) -> dict[str, str]:
    """Non-destructively tag pending proposals `CLEAN` or `NEEDS_REBASE` in upstream-first order.

    Uses a temporary detached check worktree (`git apply --check --3way`) without mutating
    primary branches or rewriting verified overnight commits.
    """
    root = Path(os.path.realpath(repo_root))
    raw_p_dir = Path(proposals_dir)
    if raw_p_dir.is_symlink():
        return {}
    p_dir = Path(os.path.realpath(raw_p_dir))
    if not p_dir.is_dir():
        return {}

    candidates: list[tuple[tuple[Any, ...], Path, dict[str, Any], Path]] = []

    with AtomicFileLock(p_dir / ".proposals"):
        for bundle_dir in sorted(p_dir.iterdir()):
            if (
                bundle_dir.is_symlink()
                or not bundle_dir.is_dir()
                or bundle_dir.name.startswith(".")
                or bundle_dir.name in RESERVED_PROPOSAL_DIRS
            ):
                continue
            try:
                _assert_inside(bundle_dir, p_dir)
            except WorktreeError:
                continue
            packet_path = bundle_dir / "state-packet.v1.json"
            patch_path = bundle_dir / "patch.diff"
            judge_path = bundle_dir / "judge.json"
            if packet_path.is_symlink() or judge_path.is_symlink():
                continue
            if not (packet_path.is_file() and patch_path.is_file()):
                continue
            try:
                packet = _load_json(packet_path)
                judge_data = _load_json(judge_path) if judge_path.is_file() else {}
                if not isinstance(packet, dict) or not isinstance(judge_data, dict):
                    continue
                sort_key = (
                    -float(judge_data.get("q_score", 0.0)),
                    ROLE_CRITICALITY.get(str(packet.get("role", "custom")), 99),
                    int(judge_data.get("upstream_dep_order", 0)),
                    float(judge_data.get("s_blast", 0.0)),
                    str(packet.get("proposal_id", bundle_dir.name)),
                )
            except (OSError, UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError):
                continue
            candidates.append((sort_key, bundle_dir, packet, patch_path))

    if not candidates:
        return {}

    candidates.sort(key=lambda item: item[0])
    head_sha = _run_git(root, ["rev-parse", "--verify", "--end-of-options", "HEAD^{commit}"]).stdout.strip()

    statuses: dict[str, str] = {}
    with tempfile.TemporaryDirectory(prefix="bcb-rebase-probe-") as tmp_root:
        probe_wt = Path(tmp_root) / "wt"
        _run_git(root, ["worktree", "add", "--detach", "--", str(probe_wt), head_sha])
        try:
            for _sort_key, bundle_dir, packet, patch_path in candidates:
                proposal_id = str(packet.get("proposal_id", bundle_dir.name))
                if not bundle_dir.is_dir() or not patch_path.is_file():
                    continue
                if patch_path.is_symlink():
                    status = "NEEDS_REBASE"
                    if _write_rebase_status_locked(p_dir, bundle_dir, status):
                        statuses[proposal_id] = status
                    continue
                # Check against HEAD + cumulative higher-priority CLEAN patches in temp probe worktree.
                check_proc = run_noninteractive_subprocess(
                    ["git", "-c", "core.hooksPath=/dev/null", "apply", "--check", "--3way", "--", str(patch_path)],
                    cwd=probe_wt,
                    timeout=30.0,
                )
                has_conflict = "with conflicts" in check_proc.stderr.lower()
                if check_proc.returncode == 0 and not has_conflict:
                    # Commit cumulative CLEAN patches to probe HEAD so a later failed apply
                    # resets only the failing patch and preserves earlier CLEAN patches.
                    apply_proc = run_noninteractive_subprocess(
                        ["git", "-c", "core.hooksPath=/dev/null", "apply", "--index", "--3way", "--", str(patch_path)],
                        cwd=probe_wt,
                        timeout=30.0,
                    )
                    if apply_proc.returncode == 0 and "with conflicts" not in apply_proc.stderr.lower():
                        commit_proc = run_noninteractive_subprocess(
                            [
                                "git",
                                "-c",
                                "core.hooksPath=/dev/null",
                                "-c",
                                "user.name=BCB Probe",
                                "-c",
                                "user.email=probe@local",
                                "commit",
                                "--no-verify",
                                "--no-gpg-sign",
                                "--allow-empty",
                                "-m",
                                f"probe:{proposal_id}",
                            ],
                            cwd=probe_wt,
                            timeout=30.0,
                        )
                        if commit_proc.returncode == 0:
                            status = "CLEAN"
                        else:
                            status = "NEEDS_REBASE"
                            run_noninteractive_subprocess(
                                ["git", "-c", "core.hooksPath=/dev/null", "reset", "--hard", "HEAD"],
                                cwd=probe_wt,
                                timeout=15.0,
                            )
                    else:
                        status = "NEEDS_REBASE"
                        run_noninteractive_subprocess(
                            ["git", "-c", "core.hooksPath=/dev/null", "reset", "--hard", "HEAD"],
                            cwd=probe_wt,
                            timeout=15.0,
                        )
                else:
                    status = "NEEDS_REBASE"

                if _write_rebase_status_locked(p_dir, bundle_dir, status):
                    statuses[proposal_id] = status
        finally:
            teardown_worktree(root, probe_wt, keep_branch=False)

    return statuses
