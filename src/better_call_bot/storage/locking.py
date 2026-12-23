"""Cross-platform atomic file locking, JSON state updates, and PID lease registry."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
import errno
import importlib
import json
import math
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any


class LockError(OSError):
    """Base error for file locking and lease registry operations."""

    def __init__(self, *args: Any, code: str = "lock_error") -> None:
        super().__init__(*args)
        self.code = code


class LockTimeoutError(LockError):
    """Raised when an atomic file lock cannot be acquired within timeout."""

    def __init__(self, *args: Any, code: str = "lock_timeout") -> None:
        super().__init__(*args, code=code)


class LeaseConflictError(LockError):
    """Raised when a lease is already held by another live process."""


def _get_msvcrt() -> Any:
    """Import Windows `msvcrt` lazily so tests can mock it cleanly on POSIX."""
    return importlib.import_module("msvcrt")


def _get_fcntl() -> Any:
    """Import POSIX `fcntl` lazily."""
    return importlib.import_module("fcntl")


class AtomicFileLock:
    """Cross-platform advisory file lock using `fcntl.flock` (POSIX) or `msvcrt.locking` (Windows).

    Guards `<target_path>.lock`. On Windows (`win32`), always seeks to byte offset `0`
    immediately before locking and unlocking so lock-byte offsets never drift.
    """

    def __init__(
        self,
        target_path: str | Path,
        *,
        timeout_seconds: float = 10.0,
        poll_interval: float = 0.02,
        blocking_windows: bool = True,
    ) -> None:
        self.target_path = Path(target_path)
        self.lock_path = Path(f"{self.target_path}.lock")
        self.timeout_seconds = max(0.0, float(timeout_seconds))
        self.poll_interval = max(0.001, float(poll_interval))
        self.blocking_windows = blocking_windows
        self._fd: int | None = None
        self._depth: int = 0
        self._thread_lock = threading.RLock()
        self._owner_thread: int | None = None

    def acquire(self) -> None:
        """Acquire the lock, blocking/polling until `timeout_seconds` elapses."""
        tid = threading.get_ident()
        if self._owner_thread == tid and self._fd is not None:
            self._thread_lock.acquire()
            self._depth += 1
            return
        if not self._thread_lock.acquire(timeout=self.timeout_seconds):
            raise LockTimeoutError(
                f"Timed out after {self.timeout_seconds:.2f}s waiting for thread lock {self.lock_path}"
            )
        try:
            if self.lock_path.parent.is_symlink():
                raise LockError(
                    f"Refusing to create lock inside symlinked directory '{self.lock_path.parent}'.",
                    code="symlink_rejected",
                )
            self.lock_path.parent.mkdir(parents=True, exist_ok=True)
            flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
            try:
                fd = os.open(self.lock_path, flags, 0o600)
            except OSError as exc:
                if exc.errno == errno.ELOOP:
                    raise LockError(
                        f"Refusing to follow symlink lock file '{self.lock_path}'.",
                        code="symlink_rejected",
                    ) from exc
                raise LockError(
                    f"Failed to open lock file '{self.lock_path}': {exc}",
                    code="lock_io_error",
                ) from exc
            try:
                if sys.platform == "win32":
                    self._acquire_windows(fd)
                else:
                    self._acquire_posix(fd)
            except BaseException:
                os.close(fd)
                raise
            self._fd = fd
            self._depth = 1
            self._owner_thread = tid
        except BaseException:
            self._thread_lock.release()
            raise

    def _acquire_posix(self, fd: int) -> None:
        fcntl_mod = _get_fcntl()
        deadline = time.monotonic() + self.timeout_seconds
        while True:
            try:
                fcntl_mod.flock(fd, fcntl_mod.LOCK_EX | fcntl_mod.LOCK_NB)
                return
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
                    raise LockError(f"Failed to lock {self.lock_path}: {exc}", code="lock_io_error") from exc
                if time.monotonic() >= deadline:
                    raise LockTimeoutError(
                        f"Timed out after {self.timeout_seconds:.2f}s waiting for lock {self.lock_path}"
                    ) from exc
                time.sleep(self.poll_interval)

    def _acquire_windows(self, fd: int) -> None:
        msvcrt_mod = _get_msvcrt()
        try:
            # msvcrt.locking requires at least 1 byte at offset 0 to lock reliably.
            if os.fstat(fd).st_size == 0:
                os.lseek(fd, 0, os.SEEK_SET)
                os.write(fd, b"\0")
        except OSError as exc:
            if isinstance(exc, PermissionError) or exc.errno in (
                errno.EACCES,
                errno.EAGAIN,
                errno.EWOULDBLOCK,
                errno.EDEADLK,
            ):
                raise LockTimeoutError(
                    f"Windows lock init contended for {self.lock_path}: {exc}"
                ) from exc
            raise LockError(
                f"Windows lock init failed for {self.lock_path}: {exc}",
                code="lock_io_error",
            ) from exc

        if self.blocking_windows:
            os.lseek(fd, 0, os.SEEK_SET)
            try:
                msvcrt_mod.locking(fd, msvcrt_mod.LK_LOCK, 1)
                return
            except OSError as exc:
                if isinstance(exc, PermissionError) or exc.errno in (
                    errno.EACCES,
                    errno.EAGAIN,
                    errno.EWOULDBLOCK,
                    errno.EDEADLK,
                ):
                    raise LockTimeoutError(
                        f"Windows LK_LOCK timed out for {self.lock_path}: {exc}"
                    ) from exc
                raise LockError(
                    f"Windows LK_LOCK failed for {self.lock_path}: {exc}",
                    code="lock_io_error",
                ) from exc

        deadline = time.monotonic() + self.timeout_seconds
        while True:
            os.lseek(fd, 0, os.SEEK_SET)
            try:
                msvcrt_mod.locking(fd, msvcrt_mod.LK_NBLCK, 1)
                return
            except OSError as exc:
                if not isinstance(exc, PermissionError) and exc.errno not in (
                    errno.EACCES,
                    errno.EAGAIN,
                    errno.EWOULDBLOCK,
                    errno.EDEADLK,
                ):
                    raise LockError(f"Failed to lock {self.lock_path}: {exc}", code="lock_io_error") from exc
                if time.monotonic() >= deadline:
                    raise LockTimeoutError(
                        f"Timed out after {self.timeout_seconds:.2f}s waiting for lock {self.lock_path}"
                    ) from exc
                time.sleep(self.poll_interval)

    def release(self) -> None:
        """Release the lock and close the underlying file descriptor."""
        tid = threading.get_ident()
        fd = self._fd
        if fd is None or self._owner_thread != tid:
            return
        if self._depth > 1:
            self._depth -= 1
            self._thread_lock.release()
            return
        self._depth = 0
        self._fd = None
        self._owner_thread = None
        try:
            if sys.platform == "win32":
                msvcrt_mod = _get_msvcrt()
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt_mod.locking(fd, msvcrt_mod.LK_UNLCK, 1)
            else:
                fcntl_mod = _get_fcntl()
                fcntl_mod.flock(fd, fcntl_mod.LOCK_UN)
        finally:
            try:
                os.close(fd)
            finally:
                self._thread_lock.release()

    def __enter__(self) -> AtomicFileLock:
        self.acquire()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.release()


def atomic_write_json(path: str | Path, data: Any) -> Path:
    """Serialize `data` as UTF-8 JSON via temp file + `os.fsync` + `os.replace`."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".tmp",
        dir=str(target.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise
    return target


def read_json_locked(
    path: str | Path,
    default: Any = None,
    *,
    timeout_seconds: float = 10.0,
) -> Any:
    """Read JSON from `path` under `AtomicFileLock`, returning `default` if missing."""
    target = Path(path)
    with AtomicFileLock(target, timeout_seconds=timeout_seconds):
        if target.is_symlink() or target.parent.is_symlink():
            raise LockError(f"Refusing to follow symlink JSON path '{target}'.")
        if not target.exists():
            return default() if callable(default) else default
        try:
            text = target.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            raise LockError(f"Invalid UTF-8 JSON file '{target}': {exc}") from exc
        if not text.strip():
            return default() if callable(default) else default
        return json.loads(text)


def update_json_locked(
    path: str | Path,
    updater: Callable[[Any], Any],
    *,
    default_factory: Callable[[], Any] = dict,
    timeout_seconds: float = 10.0,
) -> Any:
    """Atomically read-modify-write JSON state at `path` under `AtomicFileLock`."""
    target = Path(path)
    with AtomicFileLock(target, timeout_seconds=timeout_seconds):
        if target.is_symlink() or target.parent.is_symlink():
            raise LockError(f"Refusing to follow symlink JSON path '{target}'.")
        if target.exists():
            try:
                raw = target.read_text(encoding="utf-8")
            except UnicodeDecodeError as exc:
                raise LockError(f"Invalid UTF-8 JSON file '{target}': {exc}") from exc
            current = json.loads(raw) if raw.strip() else default_factory()
        else:
            current = default_factory()
        updated = updater(current)
        atomic_write_json(target, updated)
        return updated


def append_jsonl_locked(
    path: str | Path,
    record: Mapping[str, Any],
    *,
    timeout_seconds: float = 10.0,
) -> None:
    """Append one compact JSON line atomically under `AtomicFileLock`."""
    target = Path(path)
    line = (json.dumps(dict(record), separators=(",", ":"), sort_keys=True) + "\n").encode("utf-8")
    with AtomicFileLock(target, timeout_seconds=timeout_seconds):
        target.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(target, flags, 0o600)
        try:
            view = memoryview(line)
            written = 0
            while written < len(line):
                written += os.write(fd, view[written:])
            os.fsync(fd)
        finally:
            os.close(fd)


def _read_linux_proc_stat(pid: int) -> tuple[str, float] | None:
    """Return `(state, start_time_ticks)` from Linux `/proc/<pid>/stat`, or `None`."""
    if pid <= 0 or not sys.platform.startswith("linux"):
        return None
    stat_path = Path(f"/proc/{pid}/stat")
    try:
        raw = stat_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    rparen = raw.rfind(")")
    if rparen == -1:
        return None
    rest = raw[rparen + 2 :].split()
    # Field 3 is state (rest[0]); field 22 is starttime (rest[19]).
    if len(rest) <= 19:
        return None
    try:
        return rest[0], float(rest[19])
    except ValueError:
        return None


def get_process_start_time(pid: int) -> float | None:
    """Return process start time (clock ticks on Linux `/proc`, else `None`)."""
    parsed = _read_linux_proc_stat(pid)
    if parsed is None:
        return None
    state, start_time = parsed
    if state.upper() in ("Z", "X"):
        return None
    return start_time


def is_pid_alive(pid: int, expected_start_time: float | None = None) -> bool:
    """Return True iff `pid` exists, is not a zombie/dead process, and matches `expected_start_time`."""
    if pid <= 0 or pid > 0x7FFFFFFF:
        return False
    if sys.platform == "win32":
        # Basic existence check via os.kill(pid, 0) on Windows Python 3.12+
        try:
            os.kill(pid, 0)
        except (OSError, OverflowError):
            return False
    else:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            # Process exists but belongs to another user.
            pass
        except (OSError, OverflowError):
            return False

    if sys.platform.startswith("linux"):
        parsed = _read_linux_proc_stat(pid)
        if parsed is not None:
            state, actual_start = parsed
            if state.upper() in ("Z", "X"):
                return False
            if expected_start_time is not None and abs(actual_start - float(expected_start_time)) > 1e-6:
                return False
            return True

    if expected_start_time is not None:
        actual_start = get_process_start_time(pid)
        if actual_start is None:
            return False
        if abs(actual_start - float(expected_start_time)) > 1e-6:
            return False
    return True


@dataclass(frozen=True)
class LeaseRecord:
    """Persistent execution lease record bound to `(pid, process_start_time)`."""

    lease_id: str
    pid: int
    process_start_time: float | None
    acquired_at: float
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "lease_id": self.lease_id,
            "pid": self.pid,
            "process_start_time": self.process_start_time,
            "acquired_at": self.acquired_at,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, lease_id: str, payload: Mapping[str, Any]) -> LeaseRecord:
        raw_start = payload.get("process_start_time")
        raw_pid = payload["pid"]
        if isinstance(raw_pid, bool) or not isinstance(raw_pid, int):
            raise ValueError("pid must be an integer")
        if raw_pid <= 0 or raw_pid > 0x7FFFFFFF:
            raise ValueError("pid out of valid positive 32-bit integer range")
        raw_acq = payload["acquired_at"]
        if isinstance(raw_acq, bool) or not isinstance(raw_acq, (int, float)):
            raise ValueError("acquired_at must be a finite number")
        try:
            acquired_at = float(raw_acq)
        except OverflowError as exc:
            raise ValueError("acquired_at overflow") from exc
        if not math.isfinite(acquired_at):
            raise ValueError("acquired_at must be finite")
        if raw_start is not None:
            if isinstance(raw_start, bool) or not isinstance(raw_start, (int, float)):
                raise ValueError("process_start_time must be a finite number")
            try:
                start_time: float | None = float(raw_start)
            except OverflowError as exc:
                raise ValueError("process_start_time overflow") from exc
            if not math.isfinite(start_time):
                raise ValueError("process_start_time must be finite")
        else:
            start_time = None
        raw_meta = payload.get("metadata")
        meta = dict(raw_meta) if isinstance(raw_meta, Mapping) else {}
        return cls(
            lease_id=str(lease_id),
            pid=raw_pid,
            process_start_time=start_time,
            acquired_at=acquired_at,
            metadata=meta,
        )


def _read_regular_file_strict(path: Path, label: str, *, corrupt_code: str = "lease_state_corrupt") -> str:
    """Read a UTF-8 regular file strictly without following symlinks or blocking on FIFOs/devices."""
    try:
        st = os.lstat(path)
    except OSError as exc:
        raise LockError(f"Failed to stat {label} '{path}': {exc}", code=corrupt_code) from exc
    if stat.S_ISLNK(st.st_mode):
        raise LockError(f"Refusing to follow symlink {label} '{path}'.", code="symlink_rejected")
    if not stat.S_ISREG(st.st_mode):
        raise LockError(f"Refusing to read non-regular {label} '{path}'.", code=corrupt_code)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise LockError(f"Refusing to follow symlink {label} '{path}'.", code="symlink_rejected") from exc
        raise LockError(f"Failed to open {label} '{path}': {exc}", code=corrupt_code) from exc
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            raise LockError(f"Refusing to read non-regular {label} '{path}'.", code=corrupt_code)
        chunks: list[bytes] = []
        while True:
            buf = os.read(fd, 65536)
            if not buf:
                break
            chunks.append(buf)
    except OSError as exc:
        raise LockError(f"Failed to read {label} '{path}': {exc}", code=corrupt_code) from exc
    finally:
        os.close(fd)
    try:
        return b"".join(chunks).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise LockError(f"Invalid UTF-8 {label} '{path}': {exc}", code=corrupt_code) from exc


def _reject_json_constant(tok: str) -> Any:
    raise ValueError(f"Non-standard JSON constant: {tok}")


def read_regular_json_strict(
    path: Path,
    label: str,
    *,
    corrupt_code: str = "state_corrupt",
) -> dict[str, Any] | None:
    """Read a JSON object strictly from a regular non-symlink file; return None if absent."""
    if path.parent.is_symlink():
        raise LockError(
            f"Refusing to follow symlink parent directory for {label} '{path.parent}'.",
            code="symlink_rejected",
        )
    try:
        os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise LockError(f"Failed to stat {label} '{path}': {exc}", code=corrupt_code) from exc
    raw = _read_regular_file_strict(path, label, corrupt_code=corrupt_code)
    if not raw.strip():
        raise LockError(f"Corrupt empty {label} '{path}'.", code=corrupt_code)
    try:
        data = json.loads(raw, parse_constant=_reject_json_constant)
    except (json.JSONDecodeError, ValueError, RecursionError) as exc:
        raise LockError(f"Corrupt JSON {label} '{path}': {exc}", code=corrupt_code) from exc
    if not isinstance(data, dict):
        raise LockError(f"Corrupt {label} '{path}': root is not a JSON object.", code=corrupt_code)
    return data


class ProcessLeaseRegistry:
    """Lock-protected lease registry with PID + start-time reuse protection."""

    def __init__(
        self,
        leases_path: str | Path,
        *,
        ttl_seconds: float = 3600.0,
        is_alive_fn: Callable[[int, float | None], bool] | None = None,
        get_start_time_fn: Callable[[int], float | None] | None = None,
    ) -> None:
        self.leases_path = Path(leases_path)
        self.ttl_seconds = float(ttl_seconds)
        self._is_alive = is_alive_fn or is_pid_alive
        self._get_start_time = get_start_time_fn or get_process_start_time
        self._lock = AtomicFileLock(self.leases_path)

    @contextmanager
    def locked(self) -> Iterator[ProcessLeaseRegistry]:
        """Hold the reentrant registry `AtomicFileLock` across compound lease/worktree checks."""
        with self._lock:
            yield self

    def _load_unlocked(self) -> dict[str, Any]:
        if self.leases_path.is_symlink():
            raise LockError(f"Refusing to follow symlink lease registry '{self.leases_path}'.")
        if not self.leases_path.exists():
            return {"version": 1, "leases": {}}
        try:
            raw = self.leases_path.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            raise LockError(f"Invalid UTF-8 lease registry '{self.leases_path}': {exc}") from exc
        if not raw.strip():
            return {"version": 1, "leases": {}}
        data = json.loads(raw)
        if not isinstance(data, dict):
            return {"version": 1, "leases": {}}
        leases = data.get("leases")
        if not isinstance(leases, dict):
            leases = {}
        return {"version": 1, "leases": leases}

    def _is_stale(self, record: LeaseRecord, now_ts: float) -> bool:
        if (now_ts - record.acquired_at) > self.ttl_seconds:
            return True
        return not self._is_alive(record.pid, record.process_start_time)

    def acquire(
        self,
        lease_id: str,
        *,
        pid: int | None = None,
        metadata: Mapping[str, Any] | None = None,
        now: float | None = None,
    ) -> LeaseRecord:
        """Acquire `lease_id`, reclaiming any stale lease first or raising `LeaseConflictError`."""
        if pid is None:
            owner_pid = os.getpid()
        else:
            if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0 or pid > 0x7FFFFFFF:
                raise ValueError("pid must be a positive 32-bit integer.")
            owner_pid = pid
        start_time = self._get_start_time(owner_pid)
        with self._lock:
            now_ts = time.time() if now is None else float(now)
            record = LeaseRecord(
                lease_id=lease_id,
                pid=owner_pid,
                process_start_time=start_time,
                acquired_at=now_ts,
                metadata=dict(metadata or {}),
            )
            state = self._load_unlocked()
            leases: dict[str, Any] = state["leases"]
            existing_raw = leases.get(lease_id)
            if isinstance(existing_raw, Mapping):
                try:
                    existing = LeaseRecord.from_dict(lease_id, existing_raw)
                except (KeyError, TypeError, ValueError):
                    existing = None
                if existing is not None and not self._is_stale(existing, now_ts):
                    raise LeaseConflictError(
                        f"Lease '{lease_id}' is currently held by live PID {existing.pid}."
                    )
            leases[lease_id] = record.to_dict()
            atomic_write_json(self.leases_path, state)
        return record

    def release(
        self,
        lease_id: str,
        *,
        owner_pid: int | None = None,
        owner_start_time: str | None = None,
    ) -> bool:
        """Release `lease_id` if present (and owned by caller when fenced). Returns True if removed."""
        with self._lock:
            state = self._load_unlocked()
            leases: dict[str, Any] = state["leases"]
            if lease_id not in leases:
                return False
            existing = leases[lease_id]
            if owner_pid is not None and isinstance(existing, Mapping):
                if existing.get("pid") != owner_pid:
                    return False
                if owner_start_time is not None and existing.get("process_start_time") != owner_start_time:
                    return False
            del leases[lease_id]
            atomic_write_json(self.leases_path, state)
            return True

    def reclaim_stale(self, *, now: float | None = None) -> list[LeaseRecord]:
        """Remove and return all expired or dead-PID leases."""
        reclaimed: list[LeaseRecord] = []
        with self._lock:
            now_ts = time.time() if now is None else float(now)
            state = self._load_unlocked()
            leases: dict[str, Any] = state["leases"]
            changed = False
            for lease_id in list(leases.keys()):
                raw = leases[lease_id]
                if not isinstance(raw, Mapping):
                    del leases[lease_id]
                    changed = True
                    continue
                try:
                    rec = LeaseRecord.from_dict(lease_id, raw)
                except (KeyError, TypeError, ValueError):
                    del leases[lease_id]
                    changed = True
                    continue
                if self._is_stale(rec, now_ts):
                    reclaimed.append(rec)
                    del leases[lease_id]
                    changed = True
            if changed or not self.leases_path.exists():
                atomic_write_json(self.leases_path, state)
        return reclaimed

    def _load_strict_unlocked(self) -> list[LeaseRecord]:
        """Read leases strictly (fail closed on symlink, non-regular, empty, or malformed JSON/records)."""
        data = read_regular_json_strict(
            self.leases_path,
            "lease registry",
            corrupt_code="lease_state_corrupt",
        )
        if data is None:
            return []
        leases = data.get("leases")
        if not isinstance(leases, dict):
            raise LockError(
                f"Corrupt lease registry '{self.leases_path}': 'leases' is not a JSON object.",
                code="lease_state_corrupt",
            )
        active: list[LeaseRecord] = []
        for lid, payload in sorted(leases.items()):
            if not isinstance(lid, str) or not isinstance(payload, Mapping):
                raise LockError(
                    f"Corrupt lease registry '{self.leases_path}': malformed entry for key {lid!r}.",
                    code="lease_state_corrupt",
                )
            try:
                active.append(LeaseRecord.from_dict(lid, payload))
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                raise LockError(
                    f"Corrupt lease registry '{self.leases_path}': invalid record '{lid}': {exc}",
                    code="lease_state_corrupt",
                ) from exc
        return active

    def list_active_strict(self, *, acquire_lock: bool = True) -> list[LeaseRecord]:
        """Return validated leases, failing closed on corruption; skips lock creation when `acquire_lock=False`."""
        if acquire_lock:
            with self._lock:
                return self._load_strict_unlocked()
        return self._load_strict_unlocked()

    def list_active(self) -> list[LeaseRecord]:
        """Return currently recorded leases without mutating disk state."""
        with self._lock:
            state = self._load_unlocked()
        leases = state.get("leases") if isinstance(state, Mapping) else {}
        if not isinstance(leases, Mapping):
            return []
        active: list[LeaseRecord] = []
        for lid, payload in sorted(leases.items()):
            if not isinstance(payload, Mapping):
                continue
            try:
                active.append(LeaseRecord.from_dict(lid, payload))
            except (KeyError, TypeError, ValueError):
                continue
        return active


def noninteractive_env(extra_env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return environment with interactive git/gh prompts disabled and C locale."""
    env = dict(os.environ)
    if extra_env:
        env.update({str(k): str(v) for k, v in extra_env.items()})
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GH_PROMPT_DISABLED"] = "1"
    env["GCM_INTERACTIVE"] = "never"
    env["LC_ALL"] = "C"
    return env


def run_noninteractive_subprocess(
    cmd: list[str] | tuple[str, ...],
    *,
    cwd: str | Path | None = None,
    input: str | None = None,
    timeout: float = 30.0,
    extra_env: Mapping[str, str] | None = None,
    errors: str = "surrogateescape",
) -> subprocess.CompletedProcess[str]:
    """Run a shell-free subprocess with DEVNULL stdin, non-interactive env, and timeout."""
    args = [str(c) for c in cmd]
    try:
        return subprocess.run(
            args,
            cwd=cwd,
            input=input,
            stdin=subprocess.DEVNULL if input is None else None,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors=errors,
            shell=False,
            env=noninteractive_env(extra_env),
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        stderr_tail = ""
        if isinstance(exc.stderr, bytes):
            stderr_tail = exc.stderr.decode("utf-8", errors="replace")
        elif isinstance(exc.stderr, str):
            stderr_tail = exc.stderr
        msg = f"Command timed out after {timeout:.1f}s: {' '.join(args[:4])}"
        combined_err = f"{stderr_tail}\n{msg}".strip() if stderr_tail else msg
        return subprocess.CompletedProcess(
            args=args,
            returncode=124,
            stdout="",
            stderr=combined_err,
        )
