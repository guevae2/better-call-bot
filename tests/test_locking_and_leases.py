"""Phase 1 tests (8/8) for cross-platform locking, atomic JSON/JSONL, and PID leases."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sys
import pytest

from better_call_bot.storage import locking


def test_concurrent_flock_update_json_no_lost_updates(tmp_path: Path) -> None:
    state_path = tmp_path / "bot-ledger.json"
    workers = 8
    increments_per_worker = 15

    def _bump(_: int) -> None:
        for _i in range(increments_per_worker):
            locking.update_json_locked(
                state_path,
                lambda cur: {"count": int(cur.get("count", 0)) + 1},
                default_factory=lambda: {"count": 0},
            )

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(_bump, range(workers)))

    final_data = locking.read_json_locked(state_path)
    assert final_data["count"] == workers * increments_per_worker


def test_atomic_write_json_preserves_original_on_failure(tmp_path: Path) -> None:
    target = tmp_path / "live-state.json"
    locking.atomic_write_json(target, {"version": 1, "tab": "morning_review"})

    with pytest.raises(TypeError):
        locking.atomic_write_json(target, {"bad": object()})

    preserved = json.loads(target.read_text(encoding="utf-8"))
    assert preserved == {"version": 1, "tab": "morning_review"}
    leftovers = [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []


def test_concurrent_append_jsonl_locked(tmp_path: Path) -> None:
    audit_path = tmp_path / "audit.jsonl"

    def _write(idx: int) -> None:
        locking.append_jsonl_locked(audit_path, {"idx": idx, "outcome": "ok"})

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(_write, range(40)))

    lines = audit_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 40
    parsed = [json.loads(line) for line in lines]
    assert sorted(item["idx"] for item in parsed) == list(range(40))


def test_windows_msvcrt_seek_zero_before_lock_and_unlock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "win-state.json"
    calls: list[tuple[str, int, int, int]] = []

    class FakeMsvcrt:
        LK_LOCK = 1
        LK_NBLCK = 2
        LK_UNLCK = 0

        @staticmethod
        def locking(fd: int, mode: int, nbytes: int) -> None:
            calls.append(("locking", fd, mode, nbytes))

    real_lseek = os.lseek

    def spy_lseek(fd: int, offset: int, how: int) -> int:
        calls.append(("lseek", fd, offset, how))
        return real_lseek(fd, offset, how)

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(locking, "_get_msvcrt", lambda: FakeMsvcrt)
    monkeypatch.setattr(os, "lseek", spy_lseek)

    with locking.AtomicFileLock(target):
        pass

    locking_indices = [i for i, c in enumerate(calls) if c[0] == "locking"]
    assert len(locking_indices) == 2
    lock_idx, unlock_idx = locking_indices
    assert calls[lock_idx - 1][0] == "lseek"
    assert calls[lock_idx - 1][2] == 0
    assert calls[lock_idx - 1][3] == os.SEEK_SET
    assert calls[lock_idx][2:] == (FakeMsvcrt.LK_LOCK, 1)

    assert calls[unlock_idx - 1][0] == "lseek"
    assert calls[unlock_idx - 1][2] == 0
    assert calls[unlock_idx - 1][3] == os.SEEK_SET
    assert calls[unlock_idx][2:] == (FakeMsvcrt.LK_UNLCK, 1)


def test_windows_msvcrt_nonblocking_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "win-nb.json"

    class AlwaysBusyMsvcrt:
        LK_LOCK = 1
        LK_NBLCK = 2
        LK_UNLCK = 0

        @staticmethod
        def locking(fd: int, mode: int, nbytes: int) -> None:
            raise PermissionError("busy")

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(locking, "_get_msvcrt", lambda: AlwaysBusyMsvcrt)

    lock = locking.AtomicFileLock(target, timeout_seconds=0.05, poll_interval=0.01, blocking_windows=False)
    with pytest.raises(locking.LockTimeoutError):
        lock.acquire()


def test_lease_registry_acquire_conflict_and_release(tmp_path: Path) -> None:
    leases_path = tmp_path / "leases.json"
    reg = locking.ProcessLeaseRegistry(leases_path, ttl_seconds=60.0)

    rec = reg.acquire("worktree-1", metadata={"bot": "bug-hunter"})
    assert rec.pid == os.getpid()

    with pytest.raises(locking.LeaseConflictError):
        reg.acquire("worktree-1", pid=os.getpid())

    assert len(reg.list_active()) == 1
    assert reg.release("worktree-1") is True
    assert reg.release("worktree-1") is False
    assert reg.list_active() == []


def test_lease_registry_reclaims_dead_and_recycled_pids(tmp_path: Path) -> None:
    leases_path = tmp_path / "leases.json"
    alive_map = {(99999, 100.0): False, (12345, 200.0): True}
    reg = locking.ProcessLeaseRegistry(
        leases_path,
        ttl_seconds=3600.0,
        is_alive_fn=lambda pid, st: alive_map.get((pid, st), False),
        get_start_time_fn=lambda pid: 200.0 if pid == 12345 else 999.0,
    )

    locking.atomic_write_json(
        leases_path,
        {
            "version": 1,
            "leases": {
                "dead-lease": {
                    "pid": 99999,
                    "process_start_time": 100.0,
                    "acquired_at": 1000.0,
                    "metadata": {},
                },
                "recycled-lease": {
                    "pid": 12345,
                    "process_start_time": 50.0,
                    "acquired_at": 1000.0,
                    "metadata": {},
                },
            },
        },
    )

    reclaimed = reg.reclaim_stale(now=1005.0)
    assert sorted(r.lease_id for r in reclaimed) == ["dead-lease", "recycled-lease"]
    new_rec = reg.acquire("recycled-lease", pid=12345, now=1006.0)
    assert new_rec.process_start_time == 200.0


def test_lease_registry_reclaims_ttl_expired_and_read_empty(tmp_path: Path) -> None:
    missing = tmp_path / "missing.json"
    assert locking.read_json_locked(missing, default={"empty": True}) == {"empty": True}

    empty = tmp_path / "empty.json"
    empty.write_text("   \n", encoding="utf-8")
    assert locking.read_json_locked(empty, default=list) == []

    leases_path = tmp_path / "leases.json"
    reg = locking.ProcessLeaseRegistry(
        leases_path,
        ttl_seconds=60.0,
        is_alive_fn=lambda _pid, _st: True,
        get_start_time_fn=lambda _pid: 1.0,
    )
    reg.acquire("ttl-job", pid=111, now=100.0)
    reclaimed = reg.reclaim_stale(now=161.0)
    assert [r.lease_id for r in reclaimed] == ["ttl-job"]
    assert reg.list_active() == []
