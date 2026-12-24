"""Layer 1 deterministic Watchdog: file-scope fencing, read-only guard, diff churn cap, and stage stall sweep."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
import fnmatch
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import subprocess
import sys
import time
from typing import Any

from better_call_bot.gates import stop_policy
from better_call_bot.linter import redact_and_clip, redact_secrets
from better_call_bot.storage import locking

READONLY_DEPARTMENTS: frozenset[str] = frozenset({"audit", "research", "command"})
_WILDCARD_CHARS = frozenset("*?[")
_TEST_DIR_NAMES = frozenset({"tests", "test", "__tests__"})


def _has_traversal_segment(raw: str) -> bool:
    s = str(raw or "").strip().replace("\\", "/")
    if not s:
        return False
    if any(seg == ".." for seg in s.split("/")):
        return True
    stripped = s.lstrip("/")
    if not stripped:
        return False
    norm = posixpath.normpath(stripped)
    return norm == ".." or norm.startswith("../")


def _normalize_rel_path(raw: str) -> str:
    s = str(raw or "").strip().replace("\\", "/")
    while "//" in s:
        s = s.replace("//", "/")
    s = s.lstrip("/")
    if not s:
        return ""
    if any(seg == ".." for seg in s.split("/")):
        # Preserve raw traversal path so callers never silently drop offending entries;
        # matching and test-exemption helpers explicitly fail closed on '..' segments.
        return s
    norm = posixpath.normpath(s)
    if norm in ("", "."):
        return ""
    return norm


def _normalize_pattern(raw: str) -> str:
    s = str(raw or "").strip().replace("\\", "/")
    if not s or _has_traversal_segment(s):
        return ""
    had_trailing_slash = s.endswith("/")
    norm = _normalize_rel_path(s)
    if not norm or _has_traversal_segment(norm):
        return ""
    if had_trailing_slash:
        norm = f"{norm}/**"
    return norm


_NAMED_TEST_EXTENSIONS: frozenset[str] = frozenset({".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".go", ".rs"})
_TEST_CONFIG_NAMES: frozenset[str] = frozenset({"conftest.py", "pytest.ini", "tox.ini", "setup.cfg", "vitest.config.ts", "vitest.config.js", "jest.config.js", "jest.config.ts"})
_SNAPSHOT_IGNORED_DIRS: frozenset[str] = frozenset({".bcb", ".bot-proposals", "__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache"})


def _is_snapshot_ignored_path(rel_path: str) -> bool:
    norm = _normalize_rel_path(rel_path)
    if not norm:
        return True
    parts = norm.split("/")
    if any(part in _SNAPSHOT_IGNORED_DIRS for part in parts):
        return True
    if norm.endswith((".pyc", ".pyo")):
        return True
    return False


def is_named_test_file_path(rel_path: str) -> bool:
    """Strict G4 named test file matcher (excludes conftest/helpers/non-test assets under tests/)."""
    if _has_traversal_segment(rel_path):
        return False
    norm = _normalize_rel_path(rel_path)
    if not norm or _has_traversal_segment(norm):
        return False
    p = PurePosixPath(norm)
    name = p.name.lower()
    if name in _TEST_CONFIG_NAMES:
        return False
    if p.suffix.lower() not in _NAMED_TEST_EXTENSIONS:
        return False
    if ".test." in name or ".spec." in name:
        return True
    if name.startswith("test_") or name.endswith(("_test.py", "_test.go", "_test.rs", "_test.js", "_test.ts", "_test.mjs", "_test.cjs")):
        return True
    return False


def is_test_file_path(rel_path: str) -> bool:
    """Return True if a repo-relative path is a strict G4 named test file."""
    return is_named_test_file_path(rel_path)


def _match_segments(path_segs: tuple[str, ...], pat_segs: tuple[str, ...]) -> bool:
    """Match normalized POSIX path segments against glob segments where `**` matches 0+ segments (iterative DP)."""
    np, nq = len(path_segs), len(pat_segs)
    dp = [False] * (nq + 1)
    dp[nq] = True
    for j in range(nq - 1, -1, -1):
        if pat_segs[j] == "**":
            dp[j] = dp[j + 1]
    for i in range(np - 1, -1, -1):
        new_dp = [False] * (nq + 1)
        for j in range(nq - 1, -1, -1):
            if pat_segs[j] == "**":
                new_dp[j] = new_dp[j + 1] or dp[j]
            elif fnmatch.fnmatchcase(path_segs[i], pat_segs[j]):
                new_dp[j] = dp[j + 1]
        dp = new_dp
    return dp[0]


def path_matches_pattern(rel_path: str, pattern: str) -> bool:
    """Return True if repo-relative POSIX `rel_path` is allowed by `pattern`."""
    if _has_traversal_segment(rel_path) or _has_traversal_segment(pattern):
        return False
    norm_path = _normalize_rel_path(rel_path)
    norm_pat = _normalize_pattern(pattern)
    if not norm_path or not norm_pat or _has_traversal_segment(norm_path) or _has_traversal_segment(norm_pat):
        return False
    path_segs = tuple(norm_path.split("/"))
    pat_segs = tuple(norm_pat.split("/"))
    if _match_segments(path_segs, pat_segs):
        return True
    has_wc = any(ch in _WILDCARD_CHARS for ch in norm_pat)
    if not has_wc and _match_segments(path_segs, (*pat_segs, "**")):
        return True
    return False


def check_scope_fence(
    changed_files: Sequence[str],
    allowed_patterns: Sequence[str],
    *,
    department: str = "build",
    allow_new_test_files: bool = True,
    new_test_files: Sequence[str] = (),
) -> dict[str, Any]:
    """Deterministically enforce file-scope fencing (BUILD) or zero-write read-only guard (AUDIT/RESEARCH)."""
    clean_dept = str(department or "build").strip().lower()
    normalized_changed: list[str] = []
    seen_changed: set[str] = set()
    for raw in changed_files or ():
        norm = _normalize_rel_path(raw)
        if norm and norm not in seen_changed:
            seen_changed.add(norm)
            normalized_changed.append(norm)

    if clean_dept in READONLY_DEPARTMENTS:
        if normalized_changed:
            return {
                "ok": False,
                "gate": "watchdog_readonly",
                "error": "readonly_violation",
                "offending_paths": normalized_changed,
                "allowed_patterns": [],
            }
        return {
            "ok": True,
            "gate": "watchdog_readonly",
            "offending_paths": [],
            "allowed_patterns": [],
        }

    clean_patterns: list[str] = []
    seen_pats: set[str] = set()
    for raw_pat in allowed_patterns or ():
        norm_p = _normalize_pattern(raw_pat)
        if norm_p and norm_p not in seen_pats:
            seen_pats.add(norm_p)
            clean_patterns.append(norm_p)

    exempt_new_tests: set[str] = set()
    if allow_new_test_files:
        for raw_nt in new_test_files or ():
            norm_nt = _normalize_rel_path(raw_nt)
            if norm_nt and is_test_file_path(norm_nt):
                exempt_new_tests.add(norm_nt)

    offending: list[str] = []
    for rel in normalized_changed:
        if rel in exempt_new_tests:
            continue
        if not any(path_matches_pattern(rel, pat) for pat in clean_patterns):
            offending.append(rel)

    if offending:
        return {
            "ok": False,
            "gate": "watchdog_scope",
            "error": "scope_fence_violation",
            "offending_paths": offending,
            "allowed_patterns": clean_patterns,
        }
    return {
        "ok": True,
        "gate": "watchdog_scope",
        "offending_paths": [],
        "allowed_patterns": clean_patterns,
    }


def check_diff_churn(
    changed_files: Sequence[str],
    diff_loc: int,
    *,
    max_files: int = 50,
    max_loc: int = 3000,
) -> dict[str, Any]:
    """Deterministically enforce Layer 1 per-submit file count and diff LOC caps."""
    unique_files: set[str] = set()
    for raw in changed_files or ():
        norm = _normalize_rel_path(raw)
        if norm:
            unique_files.add(norm)
    files_count = len(unique_files)
    loc = max(0, int(diff_loc))
    limit_files = max(1, int(max_files))
    limit_loc = max(1, int(max_loc))
    ok = (files_count <= limit_files) and (loc <= limit_loc)
    result: dict[str, Any] = {
        "ok": ok,
        "gate": "watchdog_churn",
        "files_count": files_count,
        "diff_loc": loc,
        "max_files": limit_files,
        "max_loc": limit_loc,
    }
    if not ok:
        result["error"] = "diff_churn_exceeded"
    return result


def check_stage_stalls(
    ledger: Mapping[str, Any],
    *,
    stall_seconds: int = 900,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Detect active bots whose `stage_updated_at` exceeds `stall_seconds` (pure, read-only)."""
    if not isinstance(ledger, Mapping):
        return []
    raw_bots = ledger.get("bots")
    if not isinstance(raw_bots, Mapping):
        return []
    now_dt = stop_policy._utc_now(now)
    threshold = max(1, int(stall_seconds))
    stalled: list[dict[str, Any]] = []
    for bot_key in sorted(raw_bots):
        entry = raw_bots.get(bot_key)
        if not isinstance(entry, Mapping):
            continue
        status = str(entry.get("status") or "").strip().upper()
        stage = str(entry.get("stage") or "").strip().lower()
        if status in ("STUCK", "ERROR") or stage not in stop_policy.ACTIVE_BOT_STAGES:
            continue
        raw_ts = entry.get("stage_updated_at")
        if not isinstance(raw_ts, str) or not raw_ts.strip():
            continue
        try:
            updated_dt = stop_policy._parse_iso(raw_ts)
        except ValueError:
            continue
        age_seconds = int((now_dt - updated_dt).total_seconds())
        if age_seconds > threshold:
            stalled.append(
                {
                    "bot_key": str(bot_key),
                    "stage": stage,
                    "stale_seconds": age_seconds,
                    "stage_updated_at": raw_ts.strip(),
                }
            )
    return stalled


def sweep_stalled_bots(
    ledger_path: str | Path,
    *,
    stall_seconds: int = 900,
    auto_trip_stuck: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Inspect `.bcb/bot-ledger.json` for stalled active bots; optionally atomically trip them `STUCK`."""
    target_path = Path(ledger_path)
    if target_path.is_symlink() or target_path.parent.is_symlink():
        raise ValueError(f"Ledger path '{target_path}' (or parent dir) must not be a symlink.")
    if not target_path.exists():
        return {"ok": True, "stalled": [], "tripped_stuck": []}

    now_dt = stop_policy._utc_now(now)
    iso_now = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    threshold = max(1, int(stall_seconds))

    if not auto_trip_stuck:
        ledger = locking.read_json_locked(target_path, default=lambda: {"version": 1, "bots": {}})
        stalled = check_stage_stalls(ledger, stall_seconds=threshold, now=now_dt)
        return {"ok": True, "stalled": stalled, "tripped_stuck": []}

    # Skip acquiring a write-replace cycle when no bots are stalled.
    pre_ledger = locking.read_json_locked(target_path, default=lambda: {"version": 1, "bots": {}})
    pre_stalled = check_stage_stalls(pre_ledger, stall_seconds=threshold, now=now_dt)
    if not pre_stalled:
        return {"ok": True, "stalled": [], "tripped_stuck": []}

    out_box: dict[str, list[Any]] = {"stalled": [], "tripped": []}

    def _updater(state: Any) -> dict[str, Any]:
        if not isinstance(state, dict):
            return {"version": 1, "bots": {}}
        stalled_items = check_stage_stalls(state, stall_seconds=threshold, now=now_dt)
        out_box["stalled"] = stalled_items
        bots = state.get("bots")
        if not isinstance(bots, dict) or not stalled_items:
            return state
        tripped: list[str] = []
        for item in stalled_items:
            bkey = item["bot_key"]
            raw_entry = bots.get(bkey)
            if not isinstance(raw_entry, Mapping):
                continue
            entry = dict(raw_entry)
            note = f"Watchdog stall timeout ({item['stale_seconds']}s > {threshold}s in {item['stage']})"
            entry["status"] = "STUCK"
            entry["stage"] = "stuck"
            entry["last_failure_sig"] = "watchdog_stall_timeout"
            entry["blocked_reason"] = redact_and_clip(note, 140)
            entry["stage_updated_at"] = iso_now
            entry["stage_note"] = redact_and_clip(note, 140)
            stop_policy._append_stage_log_entry(
                entry,
                ts=iso_now,
                stage="stuck",
                note=note,
                task_id=entry.get("active_task_id") if isinstance(entry.get("active_task_id"), str) else None,
            )
            bots[bkey] = entry
            tripped.append(bkey)
        out_box["tripped"] = tripped
        state["version"] = 1
        return state

    locking.update_json_locked(target_path, _updater, default_factory=lambda: {"version": 1, "bots": {}})
    return {"ok": True, "stalled": out_box["stalled"], "tripped_stuck": out_box["tripped"]}


def _parse_untracked_from_porcelain_z(porcelain_z: str) -> list[str]:
    if not porcelain_z:
        return []
    out: list[str] = []
    tokens = porcelain_z.split("\x00")
    i = 0
    while i < len(tokens):
        entry = tokens[i]
        i += 1
        if len(entry) < 4:
            continue
        code = entry[:2]
        rel = _normalize_rel_path(entry[3:])
        if code[:1] in ("R", "C"):
            i += 1
        if code == "??" and rel:
            out.append(rel)
    return out


_SAFE_GIT_BASE: tuple[str, ...] = (
    "git",
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "core.fsmonitor=false",
    "--no-optional-locks",
)


def _list_untracked_files(wt_real: Path) -> list[str]:
    proc = locking.run_noninteractive_subprocess(
        [*_SAFE_GIT_BASE, "status", "--porcelain=v1", "-z", "--untracked-files=all"],
        cwd=wt_real,
        timeout=30.0,
    )
    if proc.returncode != 0:
        raise ValueError(
            f"git status failed while listing untracked files (rc={proc.returncode}): "
            f"{(proc.stderr or '').strip()[:240]}"
        )
    if not proc.stdout:
        return []
    return _parse_untracked_from_porcelain_z(proc.stdout)


def discover_net_new_test_files(
    wt_real: Path,
    base_sha: str,
    changed_files: Sequence[str],
    *,
    untracked_files: Sequence[str] | None = None,
) -> list[str]:
    """Return subset of `changed_files` that are net-new (absent in `base_sha`) named test files under G4 rules."""
    candidates: list[str] = []
    seen_cand: set[str] = set()
    for raw in changed_files or ():
        if _has_traversal_segment(raw):
            continue
        norm = _normalize_rel_path(raw)
        if not norm or norm in seen_cand or not is_named_test_file_path(norm):
            continue
        seen_cand.add(norm)
        candidates.append(norm)
    if not candidates:
        return []

    git_base = list(_SAFE_GIT_BASE)
    ls_proc = locking.run_noninteractive_subprocess(
        [*git_base, "ls-tree", "-r", "--name-only", "-z", base_sha, "--", *candidates],
        cwd=wt_real,
        timeout=30.0,
    )
    if ls_proc.returncode != 0:
        # Fail closed: if base_sha tree cannot be verified, exempt no test files.
        return []
    base_paths: set[str] = {
        norm
        for raw in (ls_proc.stdout or "").split("\x00")
        if (norm := _normalize_rel_path(raw))
    }

    if untracked_files is not None:
        added_set: set[str] = {
            norm for raw in untracked_files if (norm := _normalize_rel_path(raw)) and norm in seen_cand
        }
    else:
        added_set = {p for p in _list_untracked_files(wt_real) if p in seen_cand}
    proc = locking.run_noninteractive_subprocess(
        [*git_base, "diff", "--name-status", "-z", "--no-renames", "--diff-filter=A", base_sha, "--", *candidates],
        cwd=wt_real,
        timeout=30.0,
    )
    if proc.returncode == 0 and proc.stdout:
        tokens = proc.stdout.split("\x00")
        i = 0
        while i + 1 < len(tokens):
            status = tokens[i]
            rel = _normalize_rel_path(tokens[i + 1])
            i += 2
            if status.startswith("A") and rel:
                added_set.add(rel)
    added_set -= base_paths

    wt_resolved = Path(os.path.realpath(wt_real))
    out: list[str] = []
    for norm in candidates:
        if norm in base_paths or norm not in added_set:
            continue
        fp = wt_real / norm
        if fp.is_symlink() or not fp.is_file():
            continue
        try:
            Path(os.path.realpath(fp)).relative_to(wt_resolved)
        except (OSError, ValueError):
            continue
        out.append(norm)
    return out


def _count_file_lines_streaming(fp: Path, *, wt_resolved: Path) -> int:
    """Stream a regular untracked file in 64 KiB chunks; skip binary files (NUL in first 4096 bytes)."""
    if fp.is_symlink() or not fp.is_file():
        return 0
    try:
        resolved = Path(os.path.realpath(fp))
        resolved.relative_to(wt_resolved)
    except (OSError, ValueError):
        return 0
    lines = 0
    total_bytes = 0
    last_byte = b""
    first_probe = bytearray()
    try:
        with fp.open("rb") as stream:
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    break
                if len(first_probe) < 4096:
                    need = 4096 - len(first_probe)
                    first_probe.extend(chunk[:need])
                    if b"\x00" in first_probe:
                        return 0
                total_bytes += len(chunk)
                lines += chunk.count(b"\n")
                last_byte = chunk[-1:]
    except OSError:
        return 0
    if total_bytes > 0 and last_byte != b"\n":
        lines += 1
    return lines


def compute_worktree_diff_loc(
    wt_real: Path,
    base_sha: str,
    *,
    untracked_files: Sequence[str] | None = None,
) -> int:
    """Compute total added + deleted LOC across tracked diff vs `base_sha` plus untracked regular files.

    Fails closed (raises ValueError) if `git diff --numstat` or untracked file listing fails.
    """
    total_loc = 0
    proc = locking.run_noninteractive_subprocess(
        [*_SAFE_GIT_BASE, "diff", "--numstat", base_sha],
        cwd=wt_real,
        timeout=30.0,
    )
    if proc.returncode != 0:
        raise ValueError(
            f"git diff --numstat failed (rc={proc.returncode}): {(proc.stderr or '').strip()[:240]}"
        )
    if proc.stdout:
        for line in proc.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) < 3:
                continue
            a_str, d_str = parts[0].strip(), parts[1].strip()
            if a_str.isdigit():
                total_loc += int(a_str)
            if d_str.isdigit():
                total_loc += int(d_str)

    untracked = list(untracked_files) if untracked_files is not None else _list_untracked_files(wt_real)
    wt_resolved = Path(os.path.realpath(wt_real))
    for rel in untracked:
        if _has_traversal_segment(rel):
            raise ValueError(f"Refusing to measure untracked path with traversal segment: {rel}")
        norm = _normalize_rel_path(rel)
        if not norm:
            continue
        fp = wt_real / norm
        total_loc += _count_file_lines_streaming(fp, wt_resolved=wt_resolved)
    return total_loc


def _truncate_utf8_bytes(text: str, max_bytes: int) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


def compute_worktree_diff_stat(
    wt_real: Path,
    base_sha: str,
    *,
    max_bytes: int = 4096,
    untracked_files: Sequence[str] | None = None,
) -> str:
    """Return secret-redacted compact `git diff --stat` (+ untracked list), bounded to `max_bytes` UTF-8."""
    parts: list[str] = []
    proc = locking.run_noninteractive_subprocess(
        [*_SAFE_GIT_BASE, "diff", "--stat", base_sha],
        cwd=wt_real,
        timeout=30.0,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        parts.append(proc.stdout.strip())
    untracked = list(untracked_files) if untracked_files is not None else _list_untracked_files(wt_real)
    if untracked:
        parts.append("Untracked files:\n" + "\n".join(f"  + {p}" for p in untracked[:50]))
    combined = "\n".join(parts)
    redacted = redact_secrets(combined)
    return _truncate_utf8_bytes(redacted, max(64, int(max_bytes)))


def _parse_porcelain_entries(porcelain_z: str) -> list[tuple[str, str]]:
    """Parse `git status --porcelain=v1 -z` into `(xy_code, rel_path)` pairs, filtering ignored BCB/cache paths."""
    if not porcelain_z:
        return []
    out: list[tuple[str, str]] = []
    tokens = porcelain_z.split("\x00")
    i = 0
    while i < len(tokens):
        entry = tokens[i]
        i += 1
        if len(entry) < 4:
            continue
        code = entry[:2]
        rel = _normalize_rel_path(entry[3:])
        if code[:1] in ("R", "C"):
            i += 1
        if not rel or _is_snapshot_ignored_path(rel):
            continue
        out.append((code, rel))
    return out


def compute_worktree_snapshot_hash(wt_real: Path) -> str:
    """Compute a deterministic SHA-256 fingerprint of HEAD, index, tracked working-tree bytes, and untracked files.

    Excludes BCB internal state (`.bcb/`, `.bot-proposals/`) and transient Python/pytest/ruff cache artifacts.
    Stream-hashes both modified tracked files (catching binary edits) and untracked files. Fails closed on error.
    """
    git_base = list(_SAFE_GIT_BASE)
    h = hashlib.sha256()

    head_proc = locking.run_noninteractive_subprocess(
        [*git_base, "rev-parse", "HEAD"],
        cwd=wt_real,
        timeout=15.0,
    )
    if head_proc.returncode != 0:
        raise ValueError(f"git rev-parse HEAD failed (rc={head_proc.returncode}): {(head_proc.stderr or '').strip()[:240]}")
    h.update(b"HEAD:")
    h.update((head_proc.stdout or "").strip().encode("utf-8", errors="surrogateescape"))
    h.update(b"\n")

    cached_proc = locking.run_noninteractive_subprocess(
        [*git_base, "diff", "--cached", "--raw", "--no-abbrev", "HEAD"],
        cwd=wt_real,
        timeout=30.0,
    )
    if cached_proc.returncode != 0:
        raise ValueError(f"git diff --cached failed (rc={cached_proc.returncode}): {(cached_proc.stderr or '').strip()[:240]}")
    h.update(b"INDEX:")
    h.update((cached_proc.stdout or "").encode("utf-8", errors="surrogateescape"))
    h.update(b"\n")

    status_proc = locking.run_noninteractive_subprocess(
        [*git_base, "status", "--porcelain=v1", "-z", "--untracked-files=all"],
        cwd=wt_real,
        timeout=30.0,
    )
    if status_proc.returncode != 0:
        raise ValueError(f"git status failed (rc={status_proc.returncode}): {(status_proc.stderr or '').strip()[:240]}")

    entries = sorted(_parse_porcelain_entries(status_proc.stdout or ""), key=lambda pair: (pair[1], pair[0]))
    for code, rel in entries:
        if _has_traversal_segment(rel):
            raise ValueError(f"Refusing to hash path with traversal segment: {rel}")
        h.update(b"ENTRY:")
        h.update(code.encode("ascii", errors="replace"))
        h.update(b":")
        rel_bytes = rel.encode("utf-8", errors="surrogateescape")
        h.update(rel_bytes)
        h.update(b"\n")
        fp = wt_real / rel
        try:
            if not fp.exists() and not fp.is_symlink():
                h.update(b"MISSING:")
                h.update(rel_bytes)
                h.update(b"\n")
            elif fp.is_symlink():
                target = os.readlink(fp)
                h.update(b"SYMLINK:")
                h.update(rel_bytes)
                h.update(b":")
                h.update(target.encode("utf-8", errors="surrogateescape"))
                h.update(b"\n")
            elif fp.is_file():
                mode_str = f"{fp.lstat().st_mode & 0o777:03o}".encode("ascii")
                fh = hashlib.sha256()
                with fp.open("rb") as stream:
                    while True:
                        chunk = stream.read(65536)
                        if not chunk:
                            break
                        fh.update(chunk)
                h.update(b"FILE:")
                h.update(rel_bytes)
                h.update(b":")
                h.update(mode_str)
                h.update(b":")
                h.update(fh.hexdigest().encode("ascii"))
                h.update(b"\n")
            elif fp.is_dir():
                h.update(b"DIR:")
                h.update(rel_bytes)
                h.update(b"\n")
            else:
                raise ValueError(f"Entry '{rel}' is neither a regular file, symlink, nor directory.")
        except OSError as exc:
            raise ValueError(f"Failed to hash file '{rel}': {exc}") from exc
    return h.hexdigest()


class VisualCheckContainmentError(ValueError):
    """Raised when `visual-check` receives a path/URL escaping worktree or loopback boundaries."""

    def __init__(self, message: str, *, code: str = "containment_rejected") -> None:
        super().__init__(message)
        self.code = code


def _validate_visual_target(
    worktree_real: Path,
    *,
    html_rel_path: str | None = None,
    loopback_url: str | None = None,
) -> str:
    from urllib.parse import quote, urlparse

    has_html = isinstance(html_rel_path, str) and bool(html_rel_path.strip())
    has_url = isinstance(loopback_url, str) and bool(loopback_url.strip())
    if has_html == has_url:
        raise VisualCheckContainmentError("Specify exactly one of --html or --url.")

    if has_html:
        raw_html = str(html_rel_path)
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_html):
            raise VisualCheckContainmentError(f"Disallowed control character in --html path '{html_rel_path}'.")
        raw_rel = raw_html.strip().replace("\\", "/")
        if raw_rel.startswith("/") or _has_traversal_segment(raw_rel):
            raise VisualCheckContainmentError(f"Disallowed --html path '{html_rel_path}'.")
        if Path(raw_rel).suffix.lower() not in {".html", ".htm"}:
            raise VisualCheckContainmentError("--html target must be a .html or .htm file.")
        wt_real = Path(os.path.realpath(worktree_real))
        cur = wt_real
        for seg in Path(raw_rel).parts:
            cur = cur / seg
            if cur.is_symlink():
                raise VisualCheckContainmentError(f"Refusing symlink inside --html path '{html_rel_path}'.")
        if not cur.is_file():
            raise VisualCheckContainmentError(f"--html target '{html_rel_path}' does not exist in worktree.")
        target_real = Path(os.path.realpath(cur))
        try:
            target_real.relative_to(wt_real)
        except ValueError as exc:
            raise VisualCheckContainmentError(f"--html target escapes worktree: '{html_rel_path}'.") from exc
        return "file://" + quote(str(target_real), safe="/:")

    raw_url_orig = str(loopback_url)
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_url_orig):
        raise VisualCheckContainmentError("Disallowed control character in --url.")
    raw_url = raw_url_orig.strip()
    try:
        parsed = urlparse(raw_url)
        _ = parsed.port
    except ValueError as exc:
        raise VisualCheckContainmentError(f"Malformed --url: {exc}") from exc
    if parsed.scheme not in {"http", "https"}:
        raise VisualCheckContainmentError("--url scheme must be http or https.")
    if parsed.username is not None or parsed.password is not None:
        raise VisualCheckContainmentError("--url must not contain userinfo credentials.")
    host = (parsed.hostname or "").strip().lower()
    if not _is_loopback_host(host):
        raise VisualCheckContainmentError(f"--url host '{host}' is forbidden; only loopback hosts are allowed.")
    return raw_url


_ALLOWED_VISUAL_SEVERITIES = frozenset({"critical", "high", "medium", "low"})
_ALLOWED_VISUAL_KINDS = frozenset({"horizontal_overflow", "overlap", "clipped_text", "page_error", "timeout", "runtime_error"})


def _is_loopback_host(host: str) -> bool:
    import ipaddress

    h = (host or "").strip().lower()
    if h == "localhost":
        return True
    try:
        addr = ipaddress.ip_address(h)
        return addr == ipaddress.IPv4Address("127.0.0.1") or addr == ipaddress.IPv6Address("::1")
    except ValueError:
        return False


def _has_playwright() -> bool:
    import importlib.util

    return importlib.util.find_spec("playwright") is not None


def _find_system_chromium(*, exclude_roots: Sequence[Path] = ()) -> str | None:
    """Locate an executable system Chrome/Chromium binary safely without PATH/CWD hijacking."""
    excluded: list[Path] = []
    for root in exclude_roots or ():
        try:
            excluded.append(Path(os.path.realpath(root)))
        except OSError:
            continue

    def _is_excluded(target: Path) -> bool:
        for ex in excluded:
            try:
                target.relative_to(ex)
                return True
            except ValueError:
                continue
        return False

    candidates: list[str] = []
    if sys.platform == "darwin":
        candidates.extend([
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
        ])
    elif sys.platform == "win32":
        for env_key in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            base = os.environ.get(env_key) or ""
            if base and os.path.isabs(base):
                candidates.append(os.path.join(base, "Google", "Chrome", "Application", "chrome.exe"))
                candidates.append(os.path.join(base, "Chromium", "Application", "chrome.exe"))

    exe_names = (
        ("google-chrome.exe", "chrome.exe", "chromium.exe")
        if sys.platform == "win32"
        else ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser")
    )
    raw_path = os.environ.get("PATH") or ""
    for raw_dir in raw_path.split(os.pathsep):
        d = raw_dir.strip()
        if not d or d == os.curdir or not os.path.isabs(d):
            continue
        try:
            d_real = Path(os.path.realpath(d))
            if not d_real.is_dir() or _is_excluded(d_real):
                continue
        except OSError:
            continue
        for name in exe_names:
            candidates.append(os.path.join(d, name))

    for cand in candidates:
        try:
            abs_cand = os.path.abspath(cand)
            if _is_excluded(Path(abs_cand)):
                continue
            real = os.path.realpath(abs_cand)
            if _is_excluded(Path(real)):
                continue
            if os.path.isfile(real) and os.access(real, os.X_OK):
                # Preserve wrapper symlink path for Snap multicall binaries (argv[0] dispatch).
                return abs_cand
        except OSError:
            continue
    return None


_VISUAL_AUDIT_JS = r"""
() => {
  const issues = [];
  const doc = document.documentElement;
  if (doc.scrollWidth > doc.clientWidth + 2) {
    issues.push({
      severity: "high",
      kind: "horizontal_overflow",
      detail: `Horizontal overflow: scrollWidth=${doc.scrollWidth}px > clientWidth=${doc.clientWidth}px.`
    });
  }
  const isVisible = (el) => {
    const cs = getComputedStyle(el);
    if (cs.display === "none" || cs.visibility === "hidden" || parseFloat(cs.opacity || "1") === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width >= 8 && r.height >= 8;
  };
  const label = (el) => {
    const id = el.id ? "#" + el.id : "";
    const cls = typeof el.className === "string" && el.className.trim()
      ? "." + el.className.trim().split(/\s+/).slice(0, 2).join(".")
      : "";
    return el.tagName.toLowerCase() + id + cls;
  };
  const candidates = Array.from(document.querySelectorAll("section, article, header, footer, nav, main, button, a, input, [role='button'], .card, [data-card]"))
    .filter((el) => {
      if (!isVisible(el)) return false;
      const cs = getComputedStyle(el);
      if (cs.pointerEvents === "none" || cs.position === "fixed" || cs.position === "sticky") return false;
      return true;
    })
    .slice(0, 180);
  for (let i = 0; i < candidates.length; i++) {
    const a = candidates[i];
    const ra = a.getBoundingClientRect();
    for (let j = i + 1; j < candidates.length; j++) {
      const b = candidates[j];
      if (a.contains(b) || b.contains(a)) continue;
      const rb = b.getBoundingClientRect();
      const ix = Math.min(ra.right, rb.right) - Math.max(ra.left, rb.left);
      const iy = Math.min(ra.bottom, rb.bottom) - Math.max(ra.top, rb.top);
      if (ix > 4 && iy > 4) {
        const minArea = Math.min(ra.width * ra.height, rb.width * rb.height);
        if (minArea > 0 && (ix * iy) / minArea > 0.15) {
          issues.push({
            severity: "high",
            kind: "overlap",
            detail: `Elements '${label(a)}' and '${label(b)}' overlap by ${Math.round(ix)}x${Math.round(iy)}px.`
          });
          if (issues.length >= 20) break;
        }
      }
    }
    if (issues.length >= 20) break;
  }
  const clipped = Array.from(document.querySelectorAll("div, p, span, h1, h2, h3, button, label")).slice(0, 200);
  for (const el of clipped) {
    if (issues.length >= 25) break;
    if (!isVisible(el)) continue;
    const cs = getComputedStyle(el);
    if (cs.overflowY === "hidden" && cs.textOverflow !== "ellipsis" && (el.textContent || "").trim().length > 0) {
      if (el.scrollHeight > el.clientHeight + 4) {
        issues.push({
          severity: "medium",
          kind: "clipped_text",
          detail: `Clipped content inside '${label(el)}' (scrollHeight=${el.scrollHeight} > clientHeight=${el.clientHeight}).`
        });
      }
    }
  }
  return issues;
}
"""


def _run_playwright_visual_probe(target_url: str, wt_real: Path, timeout_s: int) -> dict[str, Any]:
    """Run Playwright Chromium overlap/overflow/clipping audit inside this process (invoked in a hard-timed subprocess)."""
    from urllib.parse import unquote, urljoin, urlparse

    deadline = time.monotonic() + timeout_s
    is_file_target = target_url.startswith("file://")

    def _is_allowed_req(req_url: str) -> bool:
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in req_url):
            return False
        if req_url.startswith("data:") or req_url.startswith("about:"):
            return True
        try:
            pu = urlparse(req_url)
            _ = pu.port
        except ValueError:
            return False
        if pu.scheme == "file":
            if not is_file_target:
                return False
            if pu.netloc not in ("", "localhost"):
                return False
            raw_path = unquote(pu.path or "")
            if not raw_path or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_path):
                return False
            try:
                Path(os.path.realpath(raw_path)).relative_to(wt_real)
                return True
            except (OSError, ValueError):
                return False
        if is_file_target:
            return False
        if pu.username is not None or pu.password is not None:
            return False
        return pu.scheme in {"http", "https"} and _is_loopback_host(pu.hostname or "")

    def _safe_detail(text: Any, max_len: int) -> str:
        from better_call_bot import sprint as _sprint

        return _sprint._clip_safe_text(redact_secrets(str(text or "")).replace("\r", " ").replace("\n", " "), max_len)

    def _handle_route(route: Any) -> None:
        req_url = str(getattr(route.request, "url", "") or "")
        if not _is_allowed_req(req_url):
            route.abort()
            return
        if req_url.lower().startswith(("http://", "https://")):
            cur_url = req_url
            for _ in range(4):
                try:
                    resp = route.fetch(url=cur_url, max_redirects=0)
                except Exception:
                    route.abort()
                    return
                if 300 <= resp.status < 400:
                    loc = resp.headers.get("location") or resp.headers.get("Location")
                    if not loc:
                        route.fulfill(response=resp)
                        return
                    next_url = urljoin(cur_url, loc)
                    if not _is_allowed_req(next_url):
                        route.abort()
                        return
                    cur_url = next_url
                    continue
                route.fulfill(response=resp)
                return
            route.abort()
            return
        route.continue_()

    viewports = [("1280x800", 1280, 800), ("390x844", 390, 844)]
    checked: list[str] = []
    issues: list[dict[str, str]] = []
    allowed_severities = _ALLOWED_VISUAL_SEVERITIES
    allowed_kinds = _ALLOWED_VISUAL_KINDS
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            launch_rem_ms = max(1000, int((deadline - time.monotonic()) * 1000))
            try:
                browser = p.chromium.launch(
                    headless=True,
                    args=["--disable-dev-shm-usage"],
                    timeout=launch_rem_ms,
                )
            except Exception as launch_exc:
                raw_launch_low = str(launch_exc).lower()
                if (
                    isinstance(launch_exc, FileNotFoundError)
                    or "executable doesn't exist" in raw_launch_low
                    or (
                        "please run the following command to download" in raw_launch_low
                        and "install-deps" not in raw_launch_low
                        and "missing dependencies" not in raw_launch_low
                    )
                ):
                    sys_chrome = _find_system_chromium(exclude_roots=(wt_real,))
                    if not sys_chrome:
                        return {
                            "ok": True,
                            "passed": True,
                            "skipped": True,
                            "reason": "headless_browser_unavailable",
                            "viewports_checked": [],
                            "issues": [],
                        }
                    retry_rem_ms = int((deadline - time.monotonic()) * 1000)
                    if retry_rem_ms < 500:
                        raise TimeoutError(f"Visual check exceeded {timeout_s}s deadline before system Chrome fallback.")
                    try:
                        browser = p.chromium.launch(
                            headless=True,
                            executable_path=sys_chrome,
                            args=["--disable-dev-shm-usage"],
                            timeout=retry_rem_ms,
                        )
                    except Exception as fallback_exc:
                        fb_low = str(fallback_exc).lower()
                        if isinstance(fallback_exc, FileNotFoundError) or "executable doesn't exist" in fb_low:
                            return {
                                "ok": True,
                                "passed": True,
                                "skipped": True,
                                "reason": "headless_browser_unavailable",
                                "viewports_checked": [],
                                "issues": [],
                            }
                        raise
                else:
                    raise
            try:
                for vp_name, w, h in viewports:
                    rem_ms = int((deadline - time.monotonic()) * 1000)
                    if rem_ms <= 0:
                        issues.append({
                            "severity": "high",
                            "viewport": vp_name,
                            "kind": "timeout",
                            "detail": _safe_detail(f"Visual check exceeded {timeout_s}s deadline.", 240),
                        })
                        break
                    context = browser.new_context(viewport={"width": w, "height": h})
                    try:
                        context.route("**/*", _handle_route)
                        if hasattr(context, "route_web_socket"):
                            context.route_web_socket("**/*", lambda ws: ws.close())
                        page = context.new_page()
                        context.on("page", lambda popup: popup.close() if popup is not page else None)
                        page.set_default_timeout(rem_ms)
                        page_errors: list[str] = []
                        page.on("pageerror", lambda exc: page_errors.append(_safe_detail(exc, 200)))
                        page.goto(target_url, wait_until="domcontentloaded", timeout=rem_ms)
                        vp_issues = page.evaluate(_VISUAL_AUDIT_JS) or []
                        vp_list: list[dict[str, str]] = []
                        for item in vp_issues:
                            if not isinstance(item, dict):
                                continue
                            sev = str(item.get("severity") or "high").lower()
                            kind = str(item.get("kind") or "overlap").lower()
                            vp_list.append({
                                "severity": sev if sev in allowed_severities else "high",
                                "viewport": vp_name,
                                "kind": kind if kind in allowed_kinds else "overlap",
                                "detail": _safe_detail(item.get("detail") or "Visual layout issue detected.", 300),
                            })
                        for err in page_errors[:5]:
                            vp_list.append({
                                "severity": "high",
                                "viewport": vp_name,
                                "kind": "page_error",
                                "detail": err,
                            })
                        issues.extend(vp_list[:12])
                        checked.append(vp_name)
                    finally:
                        try:
                            context.close()
                        except Exception:
                            pass
            finally:
                try:
                    browser.close()
                except Exception:
                    pass
    except Exception as exc:
        msg = _safe_detail(exc, 240)
        low = str(exc).lower()
        is_timeout = isinstance(exc, TimeoutError) or "timeout" in low
        return {
            "ok": True,
            "passed": False,
            "skipped": False,
            "reason": "timeout" if is_timeout else "runtime_error",
            "viewports_checked": checked,
            "issues": [{"severity": "high", "viewport": "all", "kind": "timeout" if is_timeout else "runtime_error", "detail": msg}],
        }

    return {
        "ok": True,
        "passed": len(issues) == 0,
        "skipped": False,
        "reason": None,
        "viewports_checked": checked,
        "issues": issues[:25],
    }


def run_visual_overlap_check(
    worktree_real: Path,
    *,
    html_rel_path: str | None = None,
    loopback_url: str | None = None,
    timeout_seconds: int = 30,
    _browser_probe: Any = None,
) -> dict[str, Any]:
    """Run optional local desktop+mobile DOM overlap/overflow/clipping check (fail-open if browser missing)."""
    target_url = _validate_visual_target(
        worktree_real,
        html_rel_path=html_rel_path,
        loopback_url=loopback_url,
    )
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int) or not (1 <= timeout_seconds <= 30):
        raise VisualCheckContainmentError("timeout_seconds must be an integer in [1, 30].", code="invalid_timeout")
    timeout_s = timeout_seconds

    def _sanitize_field(val: Any, max_len: int) -> str:
        cleaned = "".join(
            " " if (ord(ch) < 32 or ord(ch) == 127 or ch in ("\u2028", "\u2029")) else ch
            for ch in redact_secrets(str(val or ""))
        )
        return redact_and_clip(" ".join(cleaned.split()).strip(), max_len)

    def _sanitize_probe_result(raw: dict[str, Any]) -> dict[str, Any]:
        raw_issues = raw.get("issues")
        iter_issues = raw_issues if isinstance(raw_issues, (list, tuple)) else []
        clean_issues: list[dict[str, str]] = []
        for item in iter_issues:
            if not isinstance(item, dict):
                continue
            sev_cand = _sanitize_field(item.get("severity") or "high", 16).lower()
            kind_cand = _sanitize_field(item.get("kind") or "overlap", 32).lower()
            clean_issues.append({
                "severity": sev_cand if sev_cand in _ALLOWED_VISUAL_SEVERITIES else "high",
                "viewport": _sanitize_field(item.get("viewport") or "all", 24) or "all",
                "kind": kind_cand if kind_cand in _ALLOWED_VISUAL_KINDS else "overlap",
                "detail": _sanitize_field(item.get("detail") or "", 300),
            })
        raw_vps = raw.get("viewports_checked")
        clean_vps = [_sanitize_field(v, 24) for v in (raw_vps if isinstance(raw_vps, (list, tuple)) else [])][:8]
        raw_reason = raw.get("reason")
        clean_reason = _sanitize_field(raw_reason, 64) if raw_reason is not None and str(raw_reason).strip() else None
        return {
            "ok": bool(raw.get("ok", True)),
            "passed": bool(raw.get("passed", len(clean_issues) == 0)),
            "skipped": bool(raw.get("skipped", False)),
            "reason": clean_reason,
            "viewports_checked": clean_vps,
            "issues": clean_issues[:25],
        }

    if _browser_probe is not None:
        return _sanitize_probe_result(dict(_browser_probe(target_url, timeout_s)))
    if not _has_playwright():
        return {
            "ok": True,
            "passed": True,
            "skipped": True,
            "reason": "headless_browser_unavailable",
            "viewports_checked": [],
            "issues": [],
        }

    wt_real = Path(os.path.realpath(worktree_real))
    child_env = dict(os.environ)
    child_env["PYTHONSAFEPATH"] = "1"
    import signal

    try:
        proc_obj = subprocess.Popen(
            [sys.executable, "-P", "-m", "better_call_bot.gates.watchdog", target_url, str(wt_real), str(timeout_s)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=child_env,
            start_new_session=(os.name == "posix"),
        )
        stdout_text, stderr_text = proc_obj.communicate(timeout=timeout_s + 2)
    except subprocess.TimeoutExpired:
        if os.name == "posix":
            try:
                os.killpg(proc_obj.pid, signal.SIGKILL)
            except OSError:
                proc_obj.kill()
        else:
            proc_obj.kill()
        try:
            proc_obj.communicate(timeout=2)
        except subprocess.TimeoutExpired:
            pass
        return {
            "ok": True,
            "passed": False,
            "skipped": False,
            "reason": "timeout",
            "viewports_checked": [],
            "issues": [{
                "severity": "high",
                "viewport": "all",
                "kind": "timeout",
                "detail": f"Visual check exceeded {timeout_s}s hard timeout.",
            }],
        }
    except OSError as exc:
        return {
            "ok": True,
            "passed": False,
            "skipped": False,
            "reason": "runtime_error",
            "viewports_checked": [],
            "issues": [{
                "severity": "high",
                "viewport": "all",
                "kind": "runtime_error",
                "detail": redact_and_clip(str(exc), 240),
            }],
        }
    proc = subprocess.CompletedProcess(proc_obj.args, proc_obj.returncode, stdout_text, stderr_text)
    raw_out = (proc.stdout or "").strip()
    if raw_out:
        try:
            parsed = json.loads(raw_out)
            if isinstance(parsed, dict):
                return _sanitize_probe_result(parsed)
        except json.JSONDecodeError:
            pass
    return {
        "ok": True,
        "passed": False,
        "skipped": False,
        "reason": "runtime_error",
        "viewports_checked": [],
        "issues": [{
            "severity": "high",
            "viewport": "all",
            "kind": "runtime_error",
            "detail": redact_and_clip((proc.stderr or raw_out or f"exit {proc.returncode}").strip(), 240),
        }],
    }


if __name__ == "__main__":
    if len(sys.argv) != 4:
        print(json.dumps({"ok": False, "error": "invalid_args"}))
        raise SystemExit(2)
    _url = sys.argv[1]
    _wt = Path(sys.argv[2])
    _to = max(1, min(30, int(sys.argv[3])))
    print(json.dumps(_run_playwright_visual_probe(_url, _wt, _to)))
