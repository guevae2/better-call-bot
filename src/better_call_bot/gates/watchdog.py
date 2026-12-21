"""Layer 1 deterministic Watchdog: file-scope fencing, read-only guard, diff churn cap, and stage stall sweep."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
import fnmatch
import hashlib
import os
from pathlib import Path, PurePosixPath
import posixpath
from typing import Any

from better_call_bot.gates import stop_policy
from better_call_bot.linter import redact_secrets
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
            entry["blocked_reason"] = redact_secrets(note)[:140]
            entry["stage_updated_at"] = iso_now
            entry["stage_note"] = redact_secrets(note)[:140]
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
