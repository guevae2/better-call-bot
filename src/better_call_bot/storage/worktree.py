"""Disposable locked `git worktree` sandboxes, cache/port isolation, and 3-way conflict tagging."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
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
    LockError,
    ProcessLeaseRegistry,
    atomic_write_json,
    read_regular_json_strict,
    run_noninteractive_subprocess,
)

_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
_PROTECTED_LEDGER_STAGES: frozenset[str] = frozenset(
    {"pulling_inbox", "worktree", "running_tests", "scoring", "stuck"}
)


class WorktreeError(RuntimeError):
    """Raised when git worktree provisioning, teardown, or conflict probing fails."""

    def __init__(self, message: str, *, code: str = "worktree_error") -> None:
        super().__init__(message)
        self.code = code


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
    raw_state = Path(state_dir)
    if raw_state.is_symlink():
        raise WorktreeError(f"Invalid state directory '{raw_state}': symlink is forbidden.")
    root = Path(os.path.realpath(repo_root))
    state = Path(os.path.realpath(raw_state))
    safe_task_id = _validate_segment(task_id, "task_id")
    safe_base_ref = _validate_git_ref(base_ref, "base_ref")

    worktrees_root = state / "worktrees"
    if worktrees_root.is_symlink():
        raise WorktreeError(f"Invalid worktrees directory '{worktrees_root}': symlink is forbidden.")
    caches_root = state / "caches"
    if caches_root.is_symlink():
        raise WorktreeError(f"Invalid caches directory '{caches_root}': symlink is forbidden.")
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
        cache_dir = caches_root / safe_task_id
        if cache_dir.is_symlink():
            raise WorktreeError(f"Invalid cache directory '{cache_dir}': symlink is forbidden.")
        for sub in ("tmp", "pytest", "ruff", "cargo", "node_cov"):
            (cache_dir / sub).mkdir(parents=True, exist_ok=True)
        port = derive_ephemeral_port(safe_task_id, probe_bind=probe_bind, used_ports=used_ports)
    except BaseException:
        try:
            teardown_worktree(root, wt_path, state_dir=state, branch_name=branch_name, keep_branch=False)
        except Exception:
            pass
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
    remove_cache: bool = True,
) -> None:
    """Unlock, remove, and prune a temporary worktree safely."""
    raw_wt = Path(worktree_path)
    if raw_wt.is_symlink():
        raise WorktreeError(f"Refusing to remove symlinked worktree '{raw_wt}'.")
    root = Path(os.path.realpath(repo_root))
    wt = Path(os.path.realpath(raw_wt))
    state_real: Path | None = None
    if state_dir is not None:
        raw_state = Path(state_dir)
        if raw_state.is_symlink():
            raise WorktreeError(f"Refusing to operate on symlinked state_dir '{raw_state}'.")
        state_real = Path(os.path.realpath(raw_state))
        wt_root = state_real / "worktrees"
        if wt_root.is_symlink():
            raise WorktreeError(f"Refusing to operate on symlinked worktrees root '{wt_root}'.")
        _assert_inside(wt, wt_root)

    _run_git(root, ["worktree", "unlock", "--", str(wt)], check=False)
    _run_git(root, ["worktree", "remove", "--force", "--", str(wt)], check=False)
    _run_git(root, ["worktree", "prune"], check=False)

    rmtree_exc: OSError | None = None
    try:
        if wt.exists() and not wt.is_symlink() and state_real is not None:
            wt_root = state_real / "worktrees"
            _assert_inside(wt, wt_root)
            shutil.rmtree(wt, ignore_errors=False)
    except OSError as exc:
        rmtree_exc = exc
    if rmtree_exc is not None:
        raise rmtree_exc
    if not wt.exists():
        if remove_cache and state_real is not None:
            cache_root = state_real / "caches"
            if not cache_root.is_symlink():
                task_cache = cache_root / wt.name
                if task_cache.exists() and not task_cache.is_symlink():
                    _assert_inside(task_cache, cache_root)
                    shutil.rmtree(task_cache, ignore_errors=True)
        if branch_name and not keep_branch:
            safe_branch = _validate_git_ref(branch_name, "branch_name")
            _run_git(root, ["branch", "-D", "--", safe_branch], check=False)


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


def _read_regular_json_strict(
    path: Path,
    *,
    label: str,
    symlink_code: str = "symlink_rejected",
    corrupt_code: str,
) -> dict[str, Any] | None:
    """Delegate strict regular-file JSON loading to `locking.read_regular_json_strict`."""
    try:
        return read_regular_json_strict(path, label, corrupt_code=corrupt_code)
    except LockError as exc:
        raise WorktreeError(
            str(exc),
            code=symlink_code if exc.code == "symlink_rejected" else corrupt_code,
        ) from exc


def _active_sprint_id(state_dir: Path, *, fail_closed: bool = False) -> str | None:
    sprint_path = state_dir / "sprint.json"
    try:
        data = _read_regular_json_strict(
            sprint_path,
            label="sprint state",
            corrupt_code="sprint_state_corrupt",
        )
    except WorktreeError:
        if fail_closed:
            raise
        return None
    if data is None:
        return None
    raw_status = data.get("status")
    if not isinstance(raw_status, str):
        if fail_closed:
            raise WorktreeError(
                f"Refusing to clean while sprint state '{sprint_path}' is missing a string 'status'.",
                code="sprint_state_corrupt",
            )
        return None
    if raw_status.strip().lower() != "active":
        return None
    sid = data.get("sprint_id")
    if not isinstance(sid, str) or not sid.strip():
        if fail_closed:
            raise WorktreeError(
                f"Refusing to clean while active sprint state '{sprint_path}' is missing a valid 'sprint_id'.",
                code="sprint_state_corrupt",
            )
        return None
    return sid.strip()


def _list_orphan_run_dirs(state: Path, active_sprint_id: str | None) -> list[str]:
    runs_root = state / "runs"
    if runs_root.is_symlink():
        raise WorktreeError(f"Invalid .bcb/runs directory '{runs_root}': symlink is forbidden.", code="symlink_rejected")
    if not runs_root.exists():
        return []
    if not runs_root.is_dir():
        raise WorktreeError(f"Invalid .bcb/runs path '{runs_root}': not a directory.", code="sprint_state_corrupt")
    orphans: list[str] = []
    for entry in sorted(runs_root.iterdir()):
        if entry.is_symlink() or not entry.is_dir():
            continue
        try:
            _assert_inside(entry, runs_root)
        except WorktreeError:
            continue
        if active_sprint_id and entry.name == active_sprint_id:
            continue
        orphans.append(entry.name)
    return orphans


def _active_sprint_worktree_name(state_dir: Path, *, fail_closed: bool = False) -> str | None:
    sprint_path = state_dir / "sprint.json"
    try:
        data = _read_regular_json_strict(
            sprint_path,
            label="sprint state",
            corrupt_code="sprint_state_corrupt",
        )
    except WorktreeError:
        if fail_closed:
            raise
        return None
    if data is None:
        return None
    raw_status = data.get("status")
    if not isinstance(raw_status, str):
        if fail_closed:
            raise WorktreeError(
                f"Refusing to clean while sprint state '{sprint_path}' is missing a string 'status'.",
                code="sprint_state_corrupt",
            )
        return None
    if raw_status.strip().lower() != "active":
        return None
    shared = data.get("shared_worktree")
    if shared is not None and not isinstance(shared, str):
        if fail_closed:
            raise WorktreeError(
                f"Refusing to clean while sprint state '{sprint_path}' has non-string 'shared_worktree'.",
                code="sprint_state_corrupt",
            )
        return None
    if isinstance(shared, str) and shared.strip():
        return Path(shared.strip().replace("\\", "/")).name
    return None


def _active_ledger_worktree_ids(state_dir: Path, *, fail_closed: bool = False) -> set[str]:
    ledger_path = state_dir / "bot-ledger.json"
    try:
        data = _read_regular_json_strict(
            ledger_path,
            label="bot-ledger.json",
            corrupt_code="ledger_corrupt",
        )
    except WorktreeError:
        if fail_closed:
            raise
        return set()
    if data is None:
        return set()
    bots = data.get("bots")
    if not isinstance(bots, dict):
        if fail_closed:
            raise WorktreeError(
                f"Refusing to clean while bot-ledger.json '{ledger_path}' 'bots' is not a JSON object.",
                code="ledger_corrupt",
            )
        return set()
    protected: set[str] = set()
    for b_rec in bots.values():
        if not isinstance(b_rec, Mapping):
            if fail_closed:
                raise WorktreeError(
                    f"Refusing to clean while bot-ledger.json '{ledger_path}' contains a non-object bot entry.",
                    code="ledger_corrupt",
                )
            continue
        raw_stage = b_rec.get("stage")
        raw_status = b_rec.get("status")
        raw_tid = b_rec.get("active_task_id")
        if fail_closed:
            if (
                (raw_stage is not None and not isinstance(raw_stage, str))
                or (raw_status is not None and not isinstance(raw_status, str))
                or (raw_tid is not None and not isinstance(raw_tid, str))
            ):
                raise WorktreeError(
                    f"Refusing to clean while bot-ledger.json '{ledger_path}' has non-string ledger field.",
                    code="ledger_corrupt",
                )
        stage = raw_stage.strip().lower() if isinstance(raw_stage, str) else ""
        status = raw_status.strip().upper() if isinstance(raw_status, str) else ""
        if stage in _PROTECTED_LEDGER_STAGES or status == "STUCK":
            if isinstance(raw_tid, str) and raw_tid.strip():
                protected.add(raw_tid.strip())
    return protected


@contextmanager
def _strict_lease_lock(lease_registry: ProcessLeaseRegistry) -> Iterator[ProcessLeaseRegistry]:
    try:
        with lease_registry.locked():
            yield lease_registry
    except LockError as exc:
        code = (
            exc.code
            if exc.code in ("symlink_rejected", "lock_timeout", "lock_io_error", "lease_state_corrupt")
            else "lease_state_corrupt"
        )
        raise WorktreeError(str(exc), code=code) from exc


@contextmanager
def _strict_sprint_lock(sprint_lock_target: Path) -> Iterator[None]:
    try:
        with AtomicFileLock(sprint_lock_target, timeout_seconds=5.0):
            yield
    except LockError as exc:
        code = (
            exc.code
            if exc.code in ("symlink_rejected", "lock_timeout", "lock_io_error")
            else "sprint_state_corrupt"
        )
        raise WorktreeError(str(exc), code=code) from exc


def _read_live_lease_ids_strict(lease_registry: ProcessLeaseRegistry, *, acquire_lock: bool) -> set[str]:
    try:
        recs = lease_registry.list_active_strict(acquire_lock=acquire_lock)
    except LockError as exc:
        code = (
            exc.code
            if exc.code in ("symlink_rejected", "lock_timeout", "lock_io_error", "lease_state_corrupt")
            else "lease_state_corrupt"
        )
        raise WorktreeError(str(exc), code=code) from exc
    return {
        rec.lease_id
        for rec in recs
        if lease_registry._is_alive(rec.pid, rec.process_start_time)
    }


def _snapshot_clean_state(
    state: Path,
    lease_registry: ProcessLeaseRegistry,
    *,
    acquire_lock: bool,
    extra_protected: set[str] | frozenset[str] | None = None,
) -> tuple[str | None, set[str], set[str], list[str], list[str]]:
    if state.is_symlink():
        raise WorktreeError(f"Invalid .bcb directory '{state}': symlink is forbidden.", code="symlink_rejected")
    if state.exists() and not state.is_dir():
        raise WorktreeError(f"Invalid .bcb path '{state}': not a directory.", code="sprint_state_corrupt")
    wt_root = state / "worktrees"
    cache_root = state / "caches"
    if wt_root.is_symlink():
        raise WorktreeError(f"Invalid .bcb/worktrees directory '{wt_root}': symlink is forbidden.", code="symlink_rejected")
    if cache_root.is_symlink():
        raise WorktreeError(f"Invalid .bcb/caches directory '{cache_root}': symlink is forbidden.", code="symlink_rejected")
    if wt_root.exists() and not wt_root.is_dir():
        raise WorktreeError(f"Invalid .bcb/worktrees path '{wt_root}': not a directory.", code="sprint_state_corrupt")
    if cache_root.exists() and not cache_root.is_dir():
        raise WorktreeError(f"Invalid .bcb/caches path '{cache_root}': not a directory.", code="sprint_state_corrupt")

    live_lease_ids = _read_live_lease_ids_strict(lease_registry, acquire_lock=acquire_lock)
    active_sw = _active_sprint_worktree_name(state, fail_closed=True)
    ledger_ids = _active_ledger_worktree_ids(state, fail_closed=True)
    protected = live_lease_ids | ledger_ids
    if active_sw:
        protected.add(active_sw)
    if extra_protected:
        protected |= set(extra_protected)

    live_wt_names: set[str] = set()
    if wt_root.is_dir():
        for entry in sorted(wt_root.iterdir()):
            if entry.is_symlink() or not entry.is_dir():
                continue
            try:
                _assert_inside(entry, wt_root)
            except WorktreeError:
                continue
            live_wt_names.add(entry.name)
    orphan_wt_names = [n for n in sorted(live_wt_names) if n not in protected]
    orphan_wt_set = set(orphan_wt_names)

    orphan_cache_names: list[str] = []
    if cache_root.is_dir():
        for entry in sorted(cache_root.iterdir()):
            if entry.is_symlink() or not entry.is_dir():
                continue
            if entry.name not in protected and (entry.name in orphan_wt_set or entry.name not in live_wt_names):
                orphan_cache_names.append(entry.name)

    return active_sw, protected, live_wt_names, orphan_wt_names, orphan_cache_names


def _resolve_bot_branch(repo_root: Path, entry: Path) -> str | None:
    if not _is_repo_worktree(repo_root, entry):
        return None
    branch_proc = run_noninteractive_subprocess(
        ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=entry,
        timeout=15.0,
    )
    cand_branch = branch_proc.stdout.strip() if branch_proc.returncode == 0 else None
    if cand_branch and cand_branch != "HEAD" and cand_branch.startswith("bot/"):
        return cand_branch
    return None


def clean_sprint_artifacts(
    repo_root: str | Path,
    state_dir: str | Path,
    lease_registry: ProcessLeaseRegistry,
    *,
    dry_run: bool = False,
    progress_out: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """Fail-closed prune of orphaned `.bcb/worktrees/*`, `.bcb/caches/*`, and `.bcb/runs/*` with zero writes on `dry_run`."""
    raw_state = Path(state_dir)
    if raw_state.is_symlink():
        raise WorktreeError(f"Invalid .bcb directory '{raw_state}': symlink is forbidden.", code="symlink_rejected")
    if not raw_state.exists():
        return {
            "active_sprint_worktree": None,
            "reclaimed_worktrees": [],
            "removed_caches": [],
            "removed_run_dirs": [],
        }
    if not raw_state.is_dir():
        raise WorktreeError(f"Invalid .bcb path '{raw_state}': not a directory.", code="sprint_state_corrupt")

    root = Path(os.path.realpath(repo_root))
    state = Path(os.path.realpath(raw_state))
    wt_root = state / "worktrees"
    cache_root = state / "caches"
    runs_root = state / "runs"

    if dry_run:
        active_sw, _, _, orphan_wts, orphan_caches = _snapshot_clean_state(
            state,
            lease_registry,
            acquire_lock=False,
        )
        active_sid = _active_sprint_id(state, fail_closed=True)
        orphan_runs = _list_orphan_run_dirs(state, active_sid)
        return {
            "active_sprint_worktree": active_sw,
            "reclaimed_worktrees": orphan_wts,
            "removed_caches": orphan_caches,
            "removed_run_dirs": orphan_runs,
        }

    reclaimed_wts: list[str] = []
    removed_caches: list[str] = []
    removed_runs: list[str] = []
    did_wt_op = False

    # Preflight strictly under lock BEFORE any disk mutation.
    with _strict_lease_lock(lease_registry):
        _, _, _, orphan_wts, _ = _snapshot_clean_state(state, lease_registry, acquire_lock=False)
        _list_orphan_run_dirs(state, _active_sprint_id(state, fail_closed=True))

    # Re-check all guards (leases, sprint.json, bot-ledger.json) while holding lock across teardown.
    for wt_name in orphan_wts:
        with _strict_lease_lock(lease_registry):
            _, protected, _, _, _ = _snapshot_clean_state(state, lease_registry, acquire_lock=False)
            if wt_name in protected:
                continue
            entry = wt_root / wt_name
            if entry.is_symlink() or not entry.is_dir():
                continue
            try:
                _assert_inside(entry, wt_root)
            except WorktreeError:
                continue
            branch = _resolve_bot_branch(root, entry)
            try:
                teardown_worktree(
                    root,
                    entry,
                    state_dir=state,
                    branch_name=branch,
                    keep_branch=False,
                    remove_cache=False,
                )
                did_wt_op = True
                reclaimed_wts.append(wt_name)
                if progress_out is not None:
                    progress_out["reclaimed_worktrees"].append(wt_name)
            except (OSError, WorktreeError):
                continue

    if did_wt_op:
        _run_git(root, ["worktree", "prune"], check=False)

    with _strict_lease_lock(lease_registry):
        with _strict_sprint_lock(state / "sprint.json"):
            post_sw, post_protected, post_live_wts, _, _ = _snapshot_clean_state(
                state,
                lease_registry,
                acquire_lock=False,
            )
            if cache_root.is_dir():
                expected_cache_real = Path(os.path.realpath(state)) / "caches"
                cache_real = Path(os.path.realpath(cache_root))
                if cache_real != expected_cache_real:
                    raise WorktreeError(f"Invalid .bcb/caches realpath '{cache_root}'.", code="symlink_rejected")
                for entry in sorted(cache_root.iterdir()):
                    if entry.is_symlink() or not entry.is_dir():
                        continue
                    if entry.name in post_protected or entry.name in post_live_wts:
                        continue
                    try:
                        Path(os.path.realpath(entry)).relative_to(cache_real)
                    except (OSError, ValueError):
                        continue
                    shutil.rmtree(entry, ignore_errors=False)
                    removed_caches.append(entry.name)
                    if progress_out is not None:
                        progress_out["removed_caches"].append(entry.name)
            post_sid = _active_sprint_id(state, fail_closed=True)
            orphan_runs = _list_orphan_run_dirs(state, post_sid)
            if orphan_runs and runs_root.is_dir():
                expected_runs_real = Path(os.path.realpath(state)) / "runs"
                runs_real = Path(os.path.realpath(runs_root))
                if runs_real != expected_runs_real:
                    raise WorktreeError(f"Invalid .bcb/runs realpath '{runs_root}'.", code="symlink_rejected")
                for rname in orphan_runs:
                    entry = runs_root / rname
                    if entry.is_symlink() or not entry.is_dir():
                        continue
                    try:
                        Path(os.path.realpath(entry)).relative_to(runs_real)
                    except (OSError, ValueError):
                        continue
                    shutil.rmtree(entry, ignore_errors=False)
                    removed_runs.append(rname)
                    if progress_out is not None:
                        progress_out.setdefault("removed_run_dirs", []).append(rname)

    return {
        "active_sprint_worktree": post_sw,
        "reclaimed_worktrees": reclaimed_wts,
        "removed_caches": removed_caches,
        "removed_run_dirs": removed_runs,
    }


def resolve_git_common_dir(repo_or_wt: Path) -> Path | None:
    """Resolve canonical `--git-common-dir` safely (works for both standard repos and linked worktrees)."""
    common_proc = run_noninteractive_subprocess(
        ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "rev-parse", "--git-common-dir"],
        cwd=repo_or_wt,
        timeout=15.0,
    )
    if common_proc.returncode != 0 or not common_proc.stdout.strip():
        return None
    raw_common = Path(common_proc.stdout.strip())
    return Path(os.path.realpath(raw_common if raw_common.is_absolute() else (repo_or_wt / raw_common)))


def _is_repo_worktree(repo_root: Path, candidate: Path) -> bool:
    if candidate.is_symlink() or not candidate.is_dir():
        return False
    git_ptr = candidate / ".git"
    if git_ptr.is_symlink() or not git_ptr.is_file():
        return False
    common_real = resolve_git_common_dir(candidate)
    repo_common_real = resolve_git_common_dir(repo_root)
    return common_real is not None and repo_common_real is not None and common_real == repo_common_real


def reconcile_worktrees(
    repo_root: str | Path,
    state_dir: str | Path,
    lease_registry: ProcessLeaseRegistry,
    *,
    now: float | None = None,
    protect_live_pids: bool = False,
    protected_ids: set[str] | frozenset[str] | None = None,
) -> list[str]:
    """Reclaim dead-PID leases and prune orphan `.bcb/worktrees/*` while preserving `.bot-proposals/` & active sprints."""
    raw_state = Path(state_dir)
    if raw_state.is_symlink():
        raise WorktreeError(f"Refusing to reconcile symlinked state_dir '{raw_state}'.", code="symlink_rejected")
    root = Path(os.path.realpath(repo_root))
    state = Path(os.path.realpath(raw_state))
    reclaimed: list[str] = []
    worktrees_root = state / "worktrees"

    if protect_live_pids:
        if not raw_state.exists():
            return []
        if not raw_state.is_dir():
            raise WorktreeError(f"Invalid .bcb path '{raw_state}': not a directory.", code="sprint_state_corrupt")
        if worktrees_root.is_symlink():
            raise WorktreeError(f"Refusing to reconcile symlinked worktrees root '{worktrees_root}'.", code="symlink_rejected")
        with _strict_lease_lock(lease_registry):
            _, _, _, orphan_names, _ = _snapshot_clean_state(
                state,
                lease_registry,
                acquire_lock=False,
                extra_protected=protected_ids,
            )
        did_wt_op = False
        for task_id in orphan_names:
            with _strict_lease_lock(lease_registry):
                _, fresh_protected, _, _, _ = _snapshot_clean_state(
                    state,
                    lease_registry,
                    acquire_lock=False,
                    extra_protected=protected_ids,
                )
                if task_id in fresh_protected:
                    continue
                entry = worktrees_root / task_id
                if entry.is_symlink() or not entry.is_dir():
                    continue
                try:
                    _assert_inside(entry, worktrees_root)
                except WorktreeError:
                    continue
                branch = _resolve_bot_branch(root, entry)
                try:
                    teardown_worktree(root, entry, state_dir=state, branch_name=branch, keep_branch=False)
                    did_wt_op = True
                    reclaimed.append(task_id)
                except (OSError, WorktreeError):
                    continue
        if did_wt_op:
            _run_git(root, ["worktree", "prune"], check=False)
        return reclaimed

    # Legacy mode: reclaim stale leases, then prune orphans.
    orphan_entries: list[Path] = []
    try:
        with lease_registry.locked():
            lease_registry.reclaim_stale(now=now)
            active_ids = {rec.lease_id for rec in lease_registry.list_active()}
            active_ids |= _active_ledger_worktree_ids(state, fail_closed=False)
            if protected_ids:
                active_ids |= set(protected_ids)
            sprint_wt_name = _active_sprint_worktree_name(state, fail_closed=False)
            if worktrees_root.is_dir() and not worktrees_root.is_symlink():
                for entry in sorted(worktrees_root.iterdir()):
                    if entry.is_symlink() or not entry.is_dir():
                        continue
                    try:
                        _assert_inside(entry, worktrees_root)
                    except WorktreeError:
                        continue
                    task_id = entry.name
                    if task_id in active_ids or (sprint_wt_name and task_id == sprint_wt_name):
                        continue
                    orphan_entries.append(entry)

        for entry in orphan_entries:
            task_id = entry.name
            branch = _resolve_bot_branch(root, entry)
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
        if (
            bundle_dir.is_symlink()
            or not bundle_dir.is_dir()
            or not packet_path.is_file()
            or packet_path.is_symlink()
        ):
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
                q_raw = float(judge_data.get("q_score", 0.0))
                s_raw = float(judge_data.get("s_blast", 0.0))
                if not (math.isfinite(q_raw) and math.isfinite(s_raw)):
                    continue
                sort_key = (
                    -q_raw,
                    ROLE_CRITICALITY.get(str(packet.get("role", "custom")), 99),
                    int(judge_data.get("upstream_dep_order", 0)),
                    s_raw,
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
                if bundle_dir.is_symlink() or not bundle_dir.is_dir() or not patch_path.is_file():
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
                            run_noninteractive_subprocess(
                                ["git", "-c", "core.hooksPath=/dev/null", "clean", "-fd"],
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
                        run_noninteractive_subprocess(
                            ["git", "-c", "core.hooksPath=/dev/null", "clean", "-fd"],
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
