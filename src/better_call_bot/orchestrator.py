"""Proactive role-driven concurrent multi-bot wave orchestrator for Better Call Bot (`v1.10.0`).

Turns a single plain-English goal into:
1. Phase-coherent Smart Routing + Project Memory + strict skill-gap assessment (`>= 0.75`).
2. Provably disjoint file-ownership partitions (strictly respecting G4 test immutability).
3. Concurrent Wave DAG (`Wave 1: BUILD/AUDIT/RESEARCH/PLAN`, `Wave 2: AUDIT`, bounded `FIX` loop, `SUBMIT & COMPLETE`).
4. Optional atomic-rollback `--activate` sprint bootstrap + injection-proof Antigravity `run_workflow` script.
"""

from __future__ import annotations

import ast
from collections.abc import Mapping, Sequence
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from typing import Any
import uuid

from better_call_bot import actions, intelligence, skills, sprint
from better_call_bot.action_gate import evaluate_action_verdict
from better_call_bot.adapters.base import derive_repo_slug
from better_call_bot.gates import oracle, stop_policy
from better_call_bot.linter import redact_secrets
from better_call_bot.spec import (
    BOT_NAME_RE,
    BotSpecError,
    RepoConfig,
    VALID_DEPARTMENTS,
    VALID_DEPARTMENT_SET,
    detect_default_test_command,
    load_bot_spec,
    load_repo_config,
    resolve_effective_bot_config,
)
from better_call_bot.storage import locking, worktree

_SLUG_CLEAN_RE = re.compile(r"[^a-z0-9]+")
_SKIP_DIR_PREFIXES = (
    ".git/",
    ".bcb/",
    ".bots/",
    ".bot-proposals/",
    ".github/",
    "secrets/",
    "node_modules/",
    "dist/",
    "build/",
    "__pycache__/",
    ".venv/",
    "venv/",
)
_UI_EXTS = frozenset({".html", ".htm", ".css", ".scss", ".sass", ".less", ".svg"})
_UI_NAME_HINTS = frozenset({"visual", "theme", "hud", "style", "scene", "canvas", "renderer", "view", "banner", "ui"})
_UI_BOT_HINTS = frozenset({"ui", "artist", "design", "css", "frontend", "visual", "theme", "ux"})
_TEST_BOT_HINTS = frozenset({"test", "qa", "spec"})
MAX_OWN_PATTERNS_PER_BOT = 16
_DEFAULT_AUDIT_LENSES: tuple[tuple[str, ...], ...] = (
    ("Bugs & Logic", "State & Concurrency", "Performance & Resources"),
    ("Security & Web Safety", "Errors & Resilience", "Contracts & Boundaries"),
    ("Tests & Regressions", "UX & Accessibility", "Code & Architecture"),
)


class OrchestratorError(ValueError):
    """Raised when orchestration planning, activation, or workflow rendering fails safely."""

    def __init__(self, message: str, *, code: str = "orchestrator_error") -> None:
        super().__init__(message)
        self.code = code


def _utc_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _strip_rel_prefix(raw: str) -> str:
    """Normalize slashes and strip leading `./` without stripping dotfiles like `.bots/` or `.github/`."""
    norm = str(raw or "").replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def _slugify(text: str, *, max_len: int = 24, fallback: str = "task") -> str:
    cleaned = _SLUG_CLEAN_RE.sub("-", str(text or "").lower()).strip("-")
    if not cleaned:
        return fallback
    trimmed = cleaned[:max_len].strip("-")
    return trimmed or fallback


def _sanitize_single_line(raw: str, *, max_len: int = 240, field: str = "goal") -> str:
    if not isinstance(raw, str):
        raise OrchestratorError(f"{field} must be a string.", code="invalid_input")
    stripped = "".join(" " if ch in ("\r", "\n", "\t") else ch for ch in raw if ord(ch) >= 32 and ord(ch) != 127)
    collapsed = " ".join(stripped.split()).strip()
    redacted = redact_secrets(collapsed)
    if len(redacted) > max_len:
        return redacted[: max_len - 3].rstrip() + "..."
    return redacted


def _redact_recursive(value: Any) -> Any:
    """Recursively redact secrets from all strings/keys BEFORE JSON serialization (never corrupts JSON syntax)."""
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, Mapping):
        return {
            (redact_secrets(str(k)) if isinstance(k, str) else k): _redact_recursive(v)
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_redact_recursive(v) for v in value]
    return value


def generate_sprint_id(goal: str, *, now: datetime | None = None) -> str:
    """Create a valid deterministic-format sprint identifier matching `SPRINT_ID_RE`."""
    slug = _slugify(goal, max_len=24, fallback="sprint")
    stamp = _utc_now(now).strftime("%Y%m%d-%H%M%S")
    return f"sp-{slug}-{stamp}"[:64]


def map_model_to_antigravity(base_model: str | None, effective_effort: str) -> dict[str, str]:
    """Map BCB 3-tier `(base_model, effective_effort)` to Antigravity `run_workflow` & `invoke_subagent` models."""
    bm = str(base_model or "").strip().lower()
    eff = str(effective_effort or "mid").strip().lower()
    eff_label_map = {
        "off": "Low",
        "low": "Low",
        "mid": "Medium",
        "high": "High",
        "xhigh": "XHigh",
        "max": "XHigh",
    }
    eff_label = eff_label_map.get(eff, "Medium")

    if "neon" in bm:
        subagent_model = f"Gemini Neon ({eff_label})"
    elif "hydrogen" in bm:
        subagent_model = f"Gemini Hydrogen ({eff_label})"
    elif "helium" in bm:
        subagent_model = f"Gemini Helium ({eff_label})"
    elif "carbon" in bm:
        c_label = "High" if eff_label == "XHigh" else eff_label
        subagent_model = f"Gemini Carbon ({c_label})"
    elif "argon" in bm:
        subagent_model = "flash"
    else:
        subagent_model = "inherit"

    if "neon" in bm or "pro" in bm or eff in ("xhigh", "max"):
        workflow_model = "pro"
    elif "flash-lite" in bm or "flash_lite" in bm:
        workflow_model = "flash_lite"
    elif "flash" in bm or "carbon" in bm or "argon" in bm or eff in ("off", "low"):
        workflow_model = "flash"
    else:
        workflow_model = "inherit"

    return {
        "workflow_model": workflow_model,
        "subagent_model": subagent_model,
    }


def _name_tokens(text: str) -> set[str]:
    return {tok for tok in _SLUG_CLEAN_RE.split(str(text or "").lower()) if tok}


_FORBIDDEN_OWN_PATTERNS: tuple[str, ...] = (
    ".git/**",
    ".bcb/**",
    ".bots/**",
    ".bot-proposals/**",
    ".github/**",
    "secrets/**",
    ".env",
    "*.pem",
    "*.key",
)


def _is_forbidden_repo_path(rel_path: str) -> bool:
    norm = _strip_rel_prefix(rel_path)
    low = norm.lower().rstrip("/")
    if not low:
        return True
    for pref in _SKIP_DIR_PREFIXES:
        bare = pref.rstrip("/")
        if low == bare or low.startswith(pref):
            return True
    name = PurePosixPath(low).name
    if name == ".env" or name.startswith(".env.") or name.endswith(".pem") or name.endswith(".key"):
        return True
    return False


def _is_existing_test_path(rel_path: str) -> bool:
    """Align strictly with Gate 2A G4 (`oracle._is_test_tree_file`) so pre-existing tests/configs stay immutable."""
    norm = _strip_rel_prefix(rel_path)
    if not norm or norm.startswith("/"):
        return False
    return oracle._is_test_tree_file(PurePosixPath(norm))


def _is_ui_path(rel_path: str) -> bool:
    norm = _strip_rel_prefix(rel_path)
    low = norm.lower()
    parts = low.split("/")
    suffix = Path(low).suffix
    if suffix in _UI_EXTS:
        return True
    if parts and parts[0] in ("ui", "web", "frontend", "styles", "public"):
        return True
    stem_tokens = _name_tokens(Path(low).stem)
    return bool(stem_tokens & _UI_NAME_HINTS)


def _is_ui_bot(bot_name: str) -> bool:
    return bool(_name_tokens(bot_name) & _UI_BOT_HINTS)


def _is_test_bot(bot_name: str) -> bool:
    return bool(_name_tokens(bot_name) & _TEST_BOT_HINTS)


def _detect_test_framework(test_command: Sequence[str]) -> str:
    joined = " ".join(str(x).lower() for x in test_command)
    if "node" in joined or "vitest" in joined or "jest" in joined or "npm" in joined:
        return "node"
    return "pytest"


def _allocate_unique_path(
    base_prefix: str,
    ext: str,
    taken_lower: set[str],
    *,
    start_idx: int = 0,
) -> str:
    """Generate a net-new path guaranteed not to collide (case-insensitively) with any existing or assigned path."""
    idx = start_idx
    while True:
        suffix = "" if idx == 0 else f"_{idx + 1}"
        cand = f"{base_prefix}{suffix}{ext}"
        if cand.lower() not in taken_lower:
            taken_lower.add(cand.lower())
            return cand
        idx += 1


def _net_new_test_path(sprint_slug: str, test_framework: str, taken_lower: set[str], *, start_idx: int = 0) -> str:
    safe_slug = _slugify(sprint_slug, max_len=24, fallback="feature").replace("-", "_")
    if test_framework == "node":
        return _allocate_unique_path(f"tests/{safe_slug}", ".test.mjs", taken_lower, start_idx=start_idx)
    return _allocate_unique_path(f"tests/test_{safe_slug}", ".py", taken_lower, start_idx=start_idx)


def discover_repo_files(repo_root: str | Path, *, max_files: int = 2000) -> list[str]:
    """List repo-relative POSIX regular non-symlink paths (excluding `.git/`, `.bcb/`, `.bots/`, `.github/`, secrets)."""
    root = Path(repo_root).resolve()
    raw_paths: list[str] = []
    try:
        proc = subprocess.run(
            [
                "git",
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "core.fsmonitor=false",
                "-C",
                str(root),
                "ls-files",
                "-z",
            ],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            env=locking.noninteractive_env(),
            timeout=10,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout:
            for item in proc.stdout.decode("utf-8", errors="ignore").split("\x00"):
                if item:
                    raw_paths.append(item)
    except (OSError, subprocess.SubprocessError):
        pass

    if not raw_paths:
        skip_dirs = {
            ".git",
            ".bcb",
            ".bots",
            ".bot-proposals",
            ".github",
            "secrets",
            "node_modules",
            "dist",
            "build",
            "__pycache__",
            ".venv",
            "venv",
        }
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(
                d for d in dirnames if d not in skip_dirs and not (Path(dirpath) / d).is_symlink()
            )
            for fname in sorted(filenames):
                full = Path(dirpath) / fname
                if full.is_symlink():
                    continue
                try:
                    rel = full.relative_to(root).as_posix()
                except ValueError:
                    continue
                raw_paths.append(rel)
                if len(raw_paths) >= max_files:
                    break
            if len(raw_paths) >= max_files:
                break

    cleaned: list[str] = []
    seen: set[str] = set()
    for p in sorted(raw_paths):
        norm = _strip_rel_prefix(p)
        if not norm or norm.startswith("/") or ".." in norm.split("/") or "," in norm:
            continue
        if _is_forbidden_repo_path(norm):
            continue
        full_p = root / norm
        if full_p.is_symlink():
            continue
        if norm not in seen:
            seen.add(norm)
            cleaned.append(norm)
            if len(cleaned) >= max_files:
                break
    return cleaned


def _pattern_overlaps_any(pattern: str, candidates: Sequence[str]) -> bool:
    for cand in candidates:
        if sprint._patterns_may_overlap(pattern, cand):
            return True
    return False


def _validate_and_normalize_explicit_owns(
    explicit_owns: Mapping[str, Sequence[str]],
    *,
    g4_existing_tests: Sequence[str],
) -> dict[str, list[str]]:
    if len(explicit_owns) > sprint.MAX_PARALLEL_LIMIT:
        raise OrchestratorError(
            f"Too many bots in --bot-owns ({len(explicit_owns)} > {sprint.MAX_PARALLEL_LIMIT}).",
            code="invalid_ownership",
        )
    normalized: dict[str, list[str]] = {}
    for raw_b, raw_pats in explicit_owns.items():
        b_name = str(raw_b or "").strip()
        if not BOT_NAME_RE.match(b_name):
            raise OrchestratorError(f"Invalid bot name '{raw_b}' in ownership mapping.", code="invalid_ownership")
        if len(raw_pats) > MAX_OWN_PATTERNS_PER_BOT:
            raise OrchestratorError(
                f"Too many ownership patterns for '{b_name}' (max {MAX_OWN_PATTERNS_PER_BOT}).",
                code="invalid_ownership",
            )
        deduped: list[str] = []
        seen: set[str] = set()
        for raw_p in raw_pats:
            try:
                clean_p = sprint._validate_own_pattern(str(raw_p))
            except sprint.SprintError as exc:
                raise OrchestratorError(str(exc), code=exc.code) from exc
            if _is_forbidden_repo_path(clean_p) or _pattern_overlaps_any(clean_p, _FORBIDDEN_OWN_PATTERNS):
                raise OrchestratorError(
                    f"Ownership pattern '{clean_p}' for '{b_name}' targets or overlaps a forbidden repository path.",
                    code="invalid_ownership",
                )
            if _pattern_overlaps_any(clean_p, g4_existing_tests):
                raise OrchestratorError(
                    f"Ownership pattern '{clean_p}' for '{b_name}' overlaps pre-existing G4-protected test/config files.",
                    code="g4_test_immutability",
                )
            if clean_p.lower() not in seen:
                seen.add(clean_p.lower())
                deduped.append(clean_p)
        if not deduped:
            raise OrchestratorError(
                f"Ownership mapping for '{b_name}' must include at least one valid pattern.",
                code="invalid_ownership",
            )
        normalized[b_name] = deduped

    if len(normalized) > 1:
        try:
            sprint.check_ownership_disjoint(normalized)
        except sprint.SprintError as exc:
            raise OrchestratorError(str(exc), code=exc.code) from exc
    return normalized


def _normalize_repo_files(repo_files: Sequence[str]) -> list[str]:
    out: list[str] = []
    seen_exact: set[str] = set()
    for raw in repo_files:
        norm = _strip_rel_prefix(str(raw or ""))
        if not norm or norm.startswith("/") or ".." in norm.split("/") or "," in norm:
            continue
        if _is_forbidden_repo_path(norm):
            continue
        try:
            valid = sprint._validate_own_pattern(norm)
        except sprint.SprintError:
            continue
        if valid not in seen_exact:
            seen_exact.add(valid)
            out.append(valid)
    return out


def auto_partition_build_ownership(
    repo_files: Sequence[str],
    bots: Sequence[str],
    *,
    sprint_slug: str,
    test_framework: str,
    explicit_owns: Mapping[str, Sequence[str]] | None = None,
) -> tuple[dict[str, list[str]], str | None]:
    """Deterministically assign strictly disjoint ownership globs/paths across concurrent BUILD bots.

    Never grants write ownership over pre-existing G4-protected test/config files.
    Always validates every pattern (`1` or `2+` bots) and proves disjointness fail-closed.
    """
    clean_bots: list[str] = []
    seen_bots: set[str] = set()
    for b in bots:
        if isinstance(b, str):
            cb = b.strip()
            if BOT_NAME_RE.match(cb) and cb not in seen_bots:
                seen_bots.add(cb)
                clean_bots.append(cb)
    if not clean_bots:
        return {}, None

    norm_files = _normalize_repo_files(repo_files)
    g4_existing_tests = [f for f in norm_files if _is_existing_test_path(f)]
    writable_files = [f for f in norm_files if not _is_existing_test_path(f)]
    taken_lower: set[str] = {f.lower() for f in norm_files}

    norm_explicit: dict[str, list[str]] = {}
    if explicit_owns:
        norm_explicit = _validate_and_normalize_explicit_owns(
            explicit_owns,
            g4_existing_tests=g4_existing_tests,
        )
        for pats in norm_explicit.values():
            taken_lower.update(p.lower() for p in pats)

    # Full explicit override covering every bot
    if norm_explicit and all(b in norm_explicit for b in clean_bots):
        return {b: list(norm_explicit[b]) for b in clean_bots}, None

    if len(clean_bots) == 1:
        b0 = clean_bots[0]
        if b0 in norm_explicit:
            return {b0: list(norm_explicit[b0])}, None
        net_new_test = _net_new_test_path(sprint_slug, test_framework, taken_lower)
        if not writable_files:
            return {b0: ["src/**", "*.html", "*.css", net_new_test]}, None
        owned = list(dict.fromkeys([*writable_files[: MAX_OWN_PATTERNS_PER_BOT - 1], net_new_test]))
        return {b0: owned}, None

    # Group case-folded Linux duplicates so variants like src/App.py & src/app.py stay together on one bot
    case_groups: dict[str, list[str]] = {}
    for wf in writable_files:
        case_groups.setdefault(wf.lower(), []).append(wf)

    assigned: dict[str, list[str]] = {b: [] for b in clean_bots}
    used_patterns: list[str] = []

    for b in clean_bots:
        if b in norm_explicit:
            assigned[b] = list(norm_explicit[b])
            used_patterns.extend(norm_explicit[b])

    unassigned_bots = [b for b in clean_bots if not assigned[b]]
    ui_bots = [b for b in unassigned_bots if _is_ui_bot(b)]
    test_bots = [b for b in unassigned_bots if _is_test_bot(b) and b not in ui_bots]
    core_bots = [b for b in unassigned_bots if b not in ui_bots and b not in test_bots]

    def _is_claimed(group: Sequence[str]) -> bool:
        return any(_pattern_overlaps_any(f, used_patterns) for f in group)

    rem_ui_groups = [grp for grp in case_groups.values() if _is_ui_path(grp[0]) and not _is_claimed(grp)]
    rem_core_groups = [grp for grp in case_groups.values() if not _is_ui_path(grp[0]) and not _is_claimed(grp)]

    safe_slug = _slugify(sprint_slug, max_len=20, fallback="feature").replace("-", "_")
    src_ext = ".js" if test_framework == "node" else ".py"

    # Check if an explicit override already owns a net-new test path
    test_assigned = any(_is_existing_test_path(p) for p in used_patterns)

    def _cap_append(bot_name: str, items: Sequence[str]) -> None:
        cur = assigned[bot_name]
        for item in items:
            if len(cur) >= MAX_OWN_PATTERNS_PER_BOT:
                break
            if item not in cur:
                cur.append(item)
                used_patterns.append(item)
                taken_lower.add(item.lower())

    # Assign UI surfaces to UI bots
    for idx, ub in enumerate(ui_bots):
        chosen = [f for grp in rem_ui_groups[idx :: len(ui_bots)] for f in grp]
        if chosen:
            _cap_append(ub, chosen)
        if not assigned[ub]:
            new_ui = _allocate_unique_path(f"src/{safe_slug}_ui", src_ext, taken_lower, start_idx=idx)
            _cap_append(ub, [new_ui])

    # Assign net-new regression test paths to dedicated test bots
    for idx, tb in enumerate(test_bots):
        tpath = _net_new_test_path(sprint_slug, test_framework, taken_lower, start_idx=idx)
        _cap_append(tb, [tpath])
        test_assigned = True

    # Assign core surfaces to core bots
    if core_bots:
        for idx, cb in enumerate(core_bots):
            chosen = [f for grp in rem_core_groups[idx :: len(core_bots)] for f in grp]
            if chosen:
                _cap_append(cb, chosen)
        for idx, cb in enumerate(core_bots):
            if not assigned[cb]:
                if not test_assigned:
                    tpath = _net_new_test_path(sprint_slug, test_framework, taken_lower)
                    _cap_append(cb, [tpath])
                    test_assigned = True
                else:
                    new_mod = _allocate_unique_path(f"src/{safe_slug}_part", src_ext, taken_lower, start_idx=idx)
                    _cap_append(cb, [new_mod])
        if not test_assigned and len(assigned[core_bots[0]]) < MAX_OWN_PATTERNS_PER_BOT:
            tpath = _net_new_test_path(sprint_slug, test_framework, taken_lower)
            _cap_append(core_bots[0], [tpath])
            test_assigned = True
    elif not test_assigned and unassigned_bots:
        target_b = unassigned_bots[0]
        if len(assigned[target_b]) < MAX_OWN_PATTERNS_PER_BOT:
            tpath = _net_new_test_path(sprint_slug, test_framework, taken_lower)
            _cap_append(target_b, [tpath])
            test_assigned = True

    final_assigned = {b: list(dict.fromkeys(pats))[:MAX_OWN_PATTERNS_PER_BOT] for b, pats in assigned.items() if pats}
    partition_note: str | None = None
    if len(final_assigned) > 1:
        try:
            sprint.check_ownership_disjoint(final_assigned)
        except sprint.SprintError as exc:
            raise OrchestratorError(redact_secrets(str(exc)), code=exc.code) from exc
    return final_assigned, partition_note


def _load_enabled_bots(repo: Path, repo_cfg: RepoConfig) -> list[dict[str, Any]]:
    """Load enabled, non-STUCK `.bots/*.md` specs with 3-tier model/effort & Antigravity mappings."""
    bots_dir = repo / ".bots"
    if not bots_dir.is_dir() or bots_dir.is_symlink():
        return []
    ledger_path = repo / ".bcb" / "bot-ledger.json"
    ledger_bots: dict[str, Any] = {}
    if ledger_path.is_file() and not ledger_path.is_symlink():
        try:
            raw_ledger = locking.read_json_locked(ledger_path, default=lambda: {"version": 1, "bots": {}})
            if isinstance(raw_ledger, Mapping) and isinstance(raw_ledger.get("bots"), Mapping):
                ledger_bots = dict(raw_ledger["bots"])
        except (json.JSONDecodeError, locking.LockError, OSError):
            ledger_bots = {}

    slug_prefix = derive_repo_slug(repo.name)
    records: list[dict[str, Any]] = []
    for md in sorted(bots_dir.glob("*.md")):
        if md.is_symlink() or not md.is_file():
            continue
        try:
            bs = load_bot_spec(md, bots_dir)
        except (BotSpecError, OSError):
            continue
        if not bs.enabled:
            continue
        l_entry = None
        for cand_key in (f"{repo.name}::{bs.name}", f"{slug_prefix}::{bs.name}", bs.name):
            val = ledger_bots.get(cand_key)
            if isinstance(val, Mapping):
                l_entry = val
                break
        if isinstance(l_entry, Mapping):
            if l_entry.get("enabled") is False:
                continue
            l_status = str(l_entry.get("status") or "").strip().upper()
            l_stage = str(l_entry.get("stage") or "").strip().lower()
            if l_status in ("STUCK", "ERROR") or l_stage == "stuck":
                continue

        eff_cfg = resolve_effective_bot_config(bs, repo_cfg)
        agy_map = map_model_to_antigravity(eff_cfg.get("model_name"), eff_cfg.get("thinking_effort", "mid"))
        records.append(
            {
                "spec": bs,
                "name": bs.name,
                "department": bs.department,
                "role": bs.role,
                "goal": bs.goal,
                "skills": list(bs.skills),
                "ephemeral": bs.ephemeral,
                "model_name": eff_cfg.get("model_name"),
                "thinking_effort": eff_cfg.get("thinking_effort"),
                "thinking_budget_tokens": eff_cfg.get("thinking_budget_tokens"),
                "model_source": eff_cfg.get("model_source"),
                "effort_source": eff_cfg.get("effort_source"),
                "antigravity_workflow_model": agy_map["workflow_model"],
                "antigravity_subagent_model": agy_map["subagent_model"],
            }
        )
    return records


def _format_bcb_shell_prefix(bcb_cli_argv: Sequence[str]) -> str:
    return shlex.join(list(bcb_cli_argv) or ["bcb"])


def _build_worker_prompt(
    *,
    bot: dict[str, Any],
    sprint_id: str,
    repo_path: str,
    worktree_path: str | None,
    phase: str,
    goal: str,
    owns: Sequence[str],
    test_command: Sequence[str],
    matched_skills: Sequence[dict[str, Any]],
    memory_hints: Sequence[dict[str, Any]],
    audit_lenses: Sequence[str] = (),
    bcb_cli_argv: Sequence[str] = ("bcb",),
    worktree_cache_env: Mapping[str, str] | None = None,
) -> str:
    bname = bot["name"]
    dept = bot["department"]
    target_dir = worktree_path or repo_path
    q_repo = shlex.quote(repo_path)
    q_target = shlex.quote(target_dir)
    q_sid = shlex.quote(sprint_id)
    q_bot = shlex.quote(bname)
    bcb_prefix = _format_bcb_shell_prefix(bcb_cli_argv)
    test_cmd_shell = shlex.join(list(test_command) or ["pytest", "-q"])

    env_hint_line = ""
    if worktree_cache_env:
        safe_exports = [
            f"{k}={shlex.quote(v)}"
            for k, v in sorted(worktree_cache_env.items())
            if k in ("PYTEST_CACHE_DIR", "TMPDIR", "RUFF_CACHE_DIR") and isinstance(v, str)
        ]
        if safe_exports:
            env_hint_line = f"Isolated Test Env Prefix: `{' '.join(safe_exports)}`\n"

    skill_lines = (
        "\n".join(f"  - {s['name']} ({s.get('path', 'declared')}): {s.get('description', '')}" for s in matched_skills)
        if matched_skills
        else "  - None matched above relevance floor (>= 0.75)."
    )
    mem_lines = (
        "\n".join(
            f"  - [{m.get('kind') or m.get('source_type', 'doc')}] "
            f"{m.get('path') or m.get('source_path', '')}: "
            f"{str(m.get('excerpt') or m.get('snippet', ''))[:160]}"
            for m in memory_hints
        )
        if memory_hints
        else "  - None."
    )

    if phase == "BUILD":
        owns_str = ", ".join(owns) if owns else "(shared worktree)"
        return (
            f"You are Better Call Bot specialist `{bname}` (department: `{dept}`, role: `{bot['role']}`).\n"
            f"Sprint ID: `{sprint_id}` | Phase: `BUILD` (CONCURRENT WAVE — sibling bots are editing OTHER files simultaneously).\n"
            f"Overall Sprint Goal: {goal}\n"
            f"Your Role Goal: {bot['goal']}\n"
            f"Repository Root: `{repo_path}`\n"
            f"Isolated Worktree (EDIT ONLY HERE, NEVER edit main repo): `{target_dir}`\n"
            f"STRICT FILE OWNERSHIP (ONLY create/edit paths matching these): {owns_str}\n"
            f"{env_hint_line}"
            f"Relevant Skills (read only if needed):\n{skill_lines}\n"
            f"Project Memory Hints:\n{mem_lines}\n\n"
            f"Execution Rules (follow strictly in order):\n"
            f"1. Update live Workshop stage:\n"
            f"   `{bcb_prefix} stage {q_bot} worktree --repo {q_repo} --task-id {q_sid} --note 'Drafting owned changes' --json`\n"
            f"2. Implement ONLY your portion of the goal inside `{target_dir}`, strictly within your owned paths ({owns_str}).\n"
            f"   NEVER edit pre-existing test files (G4 immutability lock) and NEVER touch files outside your owned paths.\n"
            f"3. Self-test your work inside `{target_dir}`:\n"
            f"   `{bcb_prefix} stage {q_bot} running_tests --repo {q_repo} --task-id {q_sid} --note 'Running self-tests' --json`\n"
            f"   Run `{test_cmd_shell}` inside `{target_dir}` (and verify syntax/imports cleanly).\n"
            f"4. Check in when done:\n"
            f"   `{bcb_prefix} sprint checkin {q_sid} --repo {q_repo} --bot {q_bot} --note '<concise 1-line summary>' --auto-stage --json`\n"
            f"5. ALWAYS finish by calling `finish` with the required JSON schema (`status: 'ok'` or `'blocked'` if blocked — never abort without calling `finish`).\n"
        )

    if phase in ("AUDIT", "TEST", "VALIDATE"):
        lens_str = ", ".join(audit_lenses) if audit_lenses else "Bugs & Logic, Security, Tests"
        q_audit_note = shlex.quote(f"Auditing ({lens_str[:60]})")
        return (
            f"You are Better Call Bot independent auditor `{bname}` (department: `{dept}`, role: `{bot['role']}`).\n"
            f"Sprint ID: `{sprint_id}` | Phase: `AUDIT` (CONCURRENT AUDIT WAVE — strictly READ-ONLY).\n"
            f"Sprint Goal: {goal}\n"
            f"Assigned Audit Lenses: {lens_str}\n"
            f"Repository Root: `{repo_path}`\n"
            f"Target Worktree to Audit: `{target_dir}`\n"
            f"{env_hint_line}"
            f"Relevant Skills:\n{skill_lines}\n"
            f"Project Memory Hints:\n{mem_lines}\n\n"
            f"Execution Rules (follow strictly in order):\n"
            f"1. Update live Workshop stage:\n"
            f"   `{bcb_prefix} stage {q_bot} scoring --repo {q_repo} --task-id {q_sid} --note {q_audit_note} --json`\n"
            f"2. Inspect `git --no-optional-locks -C {q_target} status --short` and `git --no-optional-locks -C {q_target} diff` plus any new untracked files inside `{target_dir}`.\n"
            f"   DO NOT modify any repository files. Run `{test_cmd_shell}` inside `{target_dir}` if your lens includes tests/QA.\n"
            f"3. Report concrete evidence-backed findings (`severity`: critical|high|medium|low, `file`: repo-relative path, `detail`, `fix_hint`). Set `verdict: 'CLEAN'` if 0 critical/high/medium findings remain, else `'ISSUES'`.\n"
            f"4. Check in when done:\n"
            f"   `{bcb_prefix} sprint checkin {q_sid} --repo {q_repo} --bot {q_bot} --note '<VERDICT + 1-line summary>' --auto-stage --json`\n"
            f"5. ALWAYS finish by calling `finish` with the required JSON schema.\n"
        )

    # RESEARCH / PLAN / COMMAND read-only phases
    return (
        f"You are Better Call Bot specialist `{bname}` (department: `{dept}`, role: `{bot['role']}`).\n"
        f"Sprint ID: `{sprint_id}` | Phase: `{phase}` (CONCURRENT WAVE — strictly READ-ONLY).\n"
        f"Sprint Goal: {goal}\n"
        f"Repository Root: `{repo_path}`\n"
        f"Relevant Skills:\n{skill_lines}\n"
        f"Project Memory Hints:\n{mem_lines}\n\n"
        f"1. Stage yourself: `{bcb_prefix} stage {q_bot} pulling_inbox --repo {q_repo} --task-id {q_sid} --note 'Analyzing goal' --json`\n"
        f"2. Investigate/plan your role's angle without editing repository files.\n"
        f"3. Check in: `{bcb_prefix} sprint checkin {q_sid} --repo {q_repo} --bot {q_bot} --note '<summary>' --auto-stage --json`\n"
        f"4. ALWAYS call `finish` with the required JSON schema (`bot`, `status`, `summary`, `recommendations`).\n"
    )


def _resolve_bcb_cli_argv() -> list[str]:
    """Return a reliable argv prefix to invoke `bcb` from subprocesses (including Antigravity `run_workflow`)."""
    found = shutil.which("bcb")
    if found:
        return [found]
    return [sys.executable, "-m", "better_call_bot.cli"]


def _recommend_ephemeral_bots(
    *,
    goal: str,
    sprint_id: str,
    primary_dept: str,
    build_bots: Sequence[dict[str, Any]],
    all_bot_names: set[str],
    decision: Mapping[str, Any],
    skill_gap: bool,
    repo_files: Sequence[str],
) -> list[dict[str, Any]]:
    if primary_dept != "build":
        return []
    recs: list[dict[str, Any]] = []
    low_goal = goal.lower()
    suggested = str(decision.get("suggest_specialist") or "").strip().lower()
    has_ui_bot = any(_is_ui_bot(b["name"]) for b in build_bots)
    needs_ui = (suggested == "ui-designer") or any(k in low_goal for k in ("ui", "visual", "theme", "banner", "hud", "css", "canvas", "3d", "2d"))

    if needs_ui and not has_ui_bot:
        cand = "ui-specialist" if "ui-designer" in all_bot_names else "ui-designer"
        if cand not in all_bot_names:
            recs.append(
                {
                    "name": cand,
                    "department": "build",
                    "role": "custom",
                    "thinking_effort": "high",
                    "ephemeral": True,
                    "sprint_id": sprint_id,
                    "goal": f"Deliver UI and visual polish for: {goal[:120]}",
                    "reason": "Goal targets UI/visual surfaces and no enabled UI specialist is active in build.",
                }
            )
            all_bot_names = set(all_bot_names) | {cand}

    writable = [f for f in repo_files if not _is_existing_test_path(f)]
    if len(build_bots) + len(recs) < 2 and (skill_gap or len(writable) >= 2):
        cand = "sprint-specialist"
        if cand not in all_bot_names:
            recs.append(
                {
                    "name": cand,
                    "department": "build",
                    "role": "custom",
                    "thinking_effort": "high",
                    "ephemeral": True,
                    "sprint_id": sprint_id,
                    "goal": f"Co-develop isolated module and regression tests for: {goal[:120]}",
                    "reason": (
                        "Skill gap detected with <2 build bots; adding an ephemeral specialist unlocks concurrent Wave 1 execution."
                        if skill_gap
                        else "Repository has multiple writable surfaces; adding an ephemeral specialist unlocks concurrent Wave 1 execution."
                    ),
                }
            )
    return recs


def _validate_positive_bound(val: Any, *, name: str, lo: int, hi: int) -> int:
    if isinstance(val, bool) or not isinstance(val, int) or val < lo or val > hi:
        raise OrchestratorError(f"Field '{name}' must be an integer between {lo} and {hi}.", code="invalid_input")
    return val


def plan_orchestration(
    repo_root: str | Path,
    goal: str,
    *,
    sprint_id: str | None = None,
    department: str | None = None,
    max_parallel: int = sprint.DEFAULT_MAX_PARALLEL,
    max_audit_loops: int = sprint.DEFAULT_MAX_AUDIT_LOOPS,
    explicit_bot_owns: Mapping[str, Sequence[str]] | None = None,
    contract_freeze: bool = True,
    worktree_path: str | None = None,
    branch_name: str | None = None,
    task_id: str | None = None,
    worktree_cache_env: Mapping[str, str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Compute a complete, role-driven, concurrent Wave-DAG orchestration plan (read-only)."""
    root = actions.resolve_safe_repo_path(repo_root)
    if not root.is_dir():
        raise OrchestratorError(f"Repository directory '{root}' does not exist.", code="repo_not_found")
    clean_goal = _sanitize_single_line(goal, max_len=240, field="goal")
    if not clean_goal:
        raise OrchestratorError("Orchestration goal must be a non-empty string.", code="invalid_input")

    clean_max_par = _validate_positive_bound(max_parallel, name="max_parallel", lo=1, hi=sprint.MAX_PARALLEL_LIMIT)
    clean_max_loops = _validate_positive_bound(
        max_audit_loops,
        name="max_audit_loops",
        lo=sprint.MIN_AUDIT_LOOPS,
        hi=sprint.MAX_AUDIT_LOOPS_LIMIT,
    )
    clean_sprint_id = sprint._validate_sprint_id(sprint_id) if sprint_id else generate_sprint_id(clean_goal, now=now)

    bots_dir = root / ".bots"
    if not bots_dir.is_dir() or bots_dir.is_symlink():
        raise OrchestratorError(
            f"Repository '{root}' has no '.bots/' directory. Run 'bcb init --repo \"{root}\"' first.",
            code="repo_not_initialized",
        )

    cfg_path = root / ".bcb" / "config.yaml"
    repo_cfg = load_repo_config(cfg_path, repo_root=root) if cfg_path.exists() and not cfg_path.is_symlink() else RepoConfig()
    enabled_bots = _load_enabled_bots(root, repo_cfg)
    if not enabled_bots:
        raise OrchestratorError(
            f"No enabled non-STUCK bots found under '{bots_dir}'. Enable or create bots first.",
            code="empty_squad",
        )

    by_dept: dict[str, list[dict[str, Any]]] = {d: [] for d in VALID_DEPARTMENTS}
    for b in enabled_bots:
        by_dept.setdefault(b["department"], []).append(b)

    explicit_dept: str | None = None
    if department is not None and str(department).strip():
        cand_d = str(department).strip().lower()
        if cand_d not in VALID_DEPARTMENT_SET:
            raise OrchestratorError(f"Invalid department '{department}'.", code="invalid_department")
        explicit_dept = cand_d
    if explicit_bot_owns:
        if explicit_dept is not None and explicit_dept != "build":
            raise OrchestratorError(
                "--bot-owns is only supported for department 'build'.",
                code="invalid_ownership",
            )
        explicit_dept = "build"

    decision_res = intelligence.decide_action(
        kind="route",
        config=repo_cfg.intelligence.decision,
        prompt=clean_goal,
        available_bots=[b["name"] for b in enabled_bots],
        target_department=explicit_dept,
    )
    decision_obj = dict(decision_res.get("decision") or {})
    primary_dept = explicit_dept or str(decision_obj.get("department") or "build").strip().lower()
    if primary_dept not in VALID_DEPARTMENT_SET:
        primary_dept = "build"

    memory_hints: list[dict[str, Any]] = []
    if repo_cfg.intelligence.memory.enabled:
        try:
            mem_res = intelligence.query_workspace_memory(
                clean_goal,
                config=repo_cfg.intelligence.memory,
                top_k=3,
            )
            memory_hints = list(mem_res.get("results") or [])[:3]
        except Exception:
            memory_hints = []

    skill_cov = skills.assess_skill_coverage(root, clean_goal, top_k=5)
    all_skill_metas = {s.name: s for s in skills.discover_skills(root)}
    goal_matched_skills = list(skill_cov.get("matched_skills") or [])

    test_cmd = list(repo_cfg.test_command) if cfg_path.exists() else detect_default_test_command(root)
    if not test_cmd:
        test_cmd = detect_default_test_command(root)
    test_cmd_str = shlex.join(test_cmd)
    test_fw = _detect_test_framework(test_cmd)
    repo_files = discover_repo_files(root)
    bcb_cli_argv = _resolve_bcb_cli_argv()
    bcb_prefix = _format_bcb_shell_prefix(bcb_cli_argv)

    def _skills_for_bot(bot_rec: dict[str, Any]) -> list[dict[str, Any]]:
        out_sk: list[dict[str, Any]] = []
        seen: set[str] = set()
        for sn in bot_rec.get("skills") or ():
            if sn not in seen:
                seen.add(sn)
                meta = all_skill_metas.get(sn)
                out_sk.append(meta.to_dict() if meta is not None else {"name": sn, "scope": "declared", "description": ""})
        for gm in goal_matched_skills:
            gn = str(gm.get("name") or "")
            if gn and gn not in seen:
                seen.add(gn)
                out_sk.append(gm)
        return out_sk

    def _make_worker_dict(
        b: dict[str, Any],
        *,
        phase: str,
        dept: str,
        owns: Sequence[str] = (),
        lenses: Sequence[str] = (),
    ) -> dict[str, Any]:
        b_skills = _skills_for_bot(b)
        return {
            "bot": b["name"],
            "department": dept,
            "role": b["role"],
            "goal": b["goal"],
            "owns": list(owns),
            "audit_lenses": list(lenses),
            "model_name": b["model_name"],
            "thinking_effort": b["thinking_effort"],
            "thinking_budget_tokens": b["thinking_budget_tokens"],
            "antigravity_workflow_model": b["antigravity_workflow_model"],
            "antigravity_subagent_model": b["antigravity_subagent_model"],
            "skills": b_skills,
            "self_test_command": test_cmd_str,
            "checkin_command": (
                f"{bcb_prefix} sprint checkin {shlex.quote(clean_sprint_id)} "
                f"--repo {shlex.quote(str(root))} --bot {shlex.quote(b['name'])} "
                f"--note '<summary>' --auto-stage --json"
            ),
            "worker_prompt": _build_worker_prompt(
                bot=b,
                sprint_id=clean_sprint_id,
                repo_path=str(root),
                worktree_path=worktree_path if phase in ("BUILD", "AUDIT", "TEST", "VALIDATE") else None,
                phase=phase,
                goal=clean_goal,
                owns=owns,
                test_command=test_cmd,
                matched_skills=b_skills,
                memory_hints=memory_hints,
                audit_lenses=lenses,
                bcb_cli_argv=bcb_cli_argv,
                worktree_cache_env=worktree_cache_env,
            ),
        }

    all_bot_names = {b["name"] for b in enabled_bots}
    recommended_ephemeral = (
        []
        if explicit_bot_owns
        else _recommend_ephemeral_bots(
            goal=clean_goal,
            sprint_id=clean_sprint_id,
            primary_dept=primary_dept,
            build_bots=by_dept.get("build", []),
            all_bot_names=all_bot_names,
            decision=decision_obj,
            skill_gap=bool(skill_cov.get("skill_gap")),
            repo_files=repo_files,
        )
    )

    waves: list[dict[str, Any]] = []
    partition_note: str | None = None
    lead_build_bot: str | None = None

    if primary_dept == "audit":
        auditors = by_dept.get("audit", [])[:clean_max_par]
        if not auditors:
            raise OrchestratorError("No enabled bots found in department 'audit'.", code="empty_squad")
        wave_workers = [
            _make_worker_dict(
                b,
                phase="AUDIT",
                dept="audit",
                lenses=_DEFAULT_AUDIT_LENSES[idx % len(_DEFAULT_AUDIT_LENSES)],
            )
            for idx, b in enumerate(auditors)
        ]
        waves.append(
            {
                "wave_index": 1,
                "name": "Concurrent Audit Squad",
                "phase": "AUDIT",
                "department": "audit",
                "concurrent": len(wave_workers) > 1,
                "workers": wave_workers,
            }
        )
    elif primary_dept == "research":
        researchers = by_dept.get("research", [])[:clean_max_par]
        if not researchers:
            raise OrchestratorError("No enabled bots found in department 'research'.", code="empty_squad")
        wave_workers = [_make_worker_dict(b, phase="RESEARCH", dept="research") for b in researchers]
        waves.append(
            {
                "wave_index": 1,
                "name": "Concurrent Research Squad",
                "phase": "RESEARCH",
                "department": "research",
                "concurrent": len(wave_workers) > 1,
                "workers": wave_workers,
            }
        )
    elif primary_dept == "command":
        cmd_bots = by_dept.get("command", [])[:clean_max_par]
        if not cmd_bots:
            raise OrchestratorError("No enabled bots found in department 'command'.", code="empty_squad")
        wave_workers = [_make_worker_dict(b, phase="PLAN", dept="command") for b in cmd_bots]
        waves.append(
            {
                "wave_index": 1,
                "name": "Concurrent Command Planning",
                "phase": "PLAN",
                "department": "command",
                "concurrent": len(wave_workers) > 1,
                "workers": wave_workers,
            }
        )
    else:
        # primary_dept == "build"
        builders = list(by_dept.get("build", []))
        if not builders:
            raise OrchestratorError("No enabled bots found in department 'build'.", code="empty_squad")
        if explicit_bot_owns:
            build_by_name = {b["name"]: b for b in builders}
            requested_names: list[str] = []
            for raw_b in explicit_bot_owns:
                cb = str(raw_b or "").strip()
                if not BOT_NAME_RE.match(cb) or cb not in build_by_name:
                    raise OrchestratorError(
                        f"Bot '{raw_b}' from --bot-owns is not an enabled 'build' bot.",
                        code="invalid_bot",
                    )
                if cb not in requested_names:
                    requested_names.append(cb)
            if len(requested_names) > clean_max_par:
                raise OrchestratorError(
                    f"Requested {len(requested_names)} build bots via --bot-owns, exceeding max_parallel ({clean_max_par}).",
                    code="parallel_cap_exceeded",
                )
            selected_builders = [build_by_name[b] for b in requested_names]
        else:
            builders.sort(key=lambda b: (0 if _is_ui_bot(b["name"]) else 1, b["name"]))
            selected_builders = builders[:clean_max_par]
        bot_names = [b["name"] for b in selected_builders]
        owns_map, partition_note = auto_partition_build_ownership(
            repo_files,
            bot_names,
            sprint_slug=clean_sprint_id,
            test_framework=test_fw,
            explicit_owns=explicit_bot_owns,
        )
        active_builders = [b for b in selected_builders if b["name"] in owns_map]
        perm_builders = [b for b in active_builders if not b["ephemeral"]]
        lead_rec = next(
            (b for b in perm_builders if not _is_ui_bot(b["name"])),
            perm_builders[0] if perm_builders else active_builders[0],
        )
        lead_build_bot = lead_rec["name"]

        build_workers = [
            _make_worker_dict(b, phase="BUILD", dept="build", owns=owns_map.get(b["name"], []))
            for b in active_builders
        ]
        waves.append(
            {
                "wave_index": 1,
                "name": "Concurrent Build Squad",
                "phase": "BUILD",
                "department": "build",
                "concurrent": len(build_workers) > 1,
                "workers": build_workers,
            }
        )

        auditors = by_dept.get("audit", [])[:clean_max_par]
        if auditors:
            audit_workers = [
                _make_worker_dict(
                    b,
                    phase="AUDIT",
                    dept="audit",
                    lenses=_DEFAULT_AUDIT_LENSES[idx % len(_DEFAULT_AUDIT_LENSES)],
                )
                for idx, b in enumerate(auditors)
            ]
            waves.append(
                {
                    "wave_index": 2,
                    "name": "Concurrent Audit Squad",
                    "phase": "AUDIT",
                    "department": "audit",
                    "concurrent": len(audit_workers) > 1,
                    "workers": audit_workers,
                }
            )

    wave1 = waves[0]
    parallel_subagent_calls = [
        {
            "TypeName": "self",
            "Role": f"{w['bot']} ({w['department']})",
            "Model": w["antigravity_subagent_model"],
            "Prompt": w["worker_prompt"],
        }
        for w in wave1["workers"]
    ]

    return {
        "ok": True,
        "schema_version": 1,
        "repo_path": str(root),
        "sprint_id": clean_sprint_id,
        "goal": clean_goal,
        "primary_department": primary_dept,
        "lead_bot": lead_build_bot or wave1["workers"][0]["bot"],
        "max_parallel": clean_max_par,
        "max_audit_loops": clean_max_loops,
        "test_command": test_cmd,
        "test_framework": test_fw,
        "bcb_cli_argv": bcb_cli_argv,
        "worktree_path": worktree_path,
        "branch_name": branch_name,
        "task_id": task_id,
        "activated": False,
        "contract_freeze_enabled": bool(contract_freeze and wave1["phase"] == "BUILD" and len(wave1["workers"]) >= 2),
        "waves": waves,
        "parallel_subagent_calls": parallel_subagent_calls,
        "recommended_ephemeral_bots": recommended_ephemeral,
        "partition_note": redact_secrets(partition_note) if partition_note else None,
        "decision_advice": decision_res,
        "skill_coverage": skill_cov,
        "memory_hints": memory_hints,
        "telemetry": {
            "eligible_wave1_bots": len(wave1["workers"]),
            "wave_count": len(waves),
            "concurrent_wave1": len(wave1["workers"]) > 1,
            "skill_gap": bool(skill_cov.get("skill_gap")),
            "filtered_low_confidence_skills": int(skill_cov.get("filtered_low_confidence", 0)),
            "decision_claim_boundary": decision_res.get("claim_boundary"),
            "memory_hits": len(memory_hints),
        },
    }


def _resolve_bot_ledger_key(repo: Path, bot_name: str) -> str:
    ledger_path = repo / ".bcb" / "bot-ledger.json"
    slug_prefix = derive_repo_slug(repo.name)
    if ledger_path.is_file() and not ledger_path.is_symlink():
        try:
            raw = locking.read_json_locked(ledger_path, default=lambda: {"version": 1, "bots": {}})
            bots = raw.get("bots") if isinstance(raw, Mapping) else None
            if isinstance(bots, Mapping):
                for cand in (f"{repo.name}::{bot_name}", f"{slug_prefix}::{bot_name}", bot_name):
                    if cand in bots:
                        return cand
        except (json.JSONDecodeError, locking.LockError, OSError):
            pass
    return f"{repo.name}::{bot_name}"


def _inject_worktree_into_plan(
    plan: dict[str, Any],
    *,
    worktree_path: str | None,
    branch_name: str | None,
    task_id: str | None,
    worktree_cache_env: Mapping[str, str] | None,
) -> dict[str, Any]:
    """Update plan & worker prompts in-place (on a copy) with concrete worktree details without re-invoking routing."""
    updated = deepcopy(plan)
    updated["worktree_path"] = worktree_path
    updated["branch_name"] = branch_name
    updated["task_id"] = task_id
    repo_path = updated["repo_path"]
    sid = updated["sprint_id"]
    goal = updated["goal"]
    test_cmd = updated["test_command"]
    bcb_cli_argv = updated["bcb_cli_argv"]
    mem_hints = updated.get("memory_hints") or []

    for wave in updated.get("waves") or []:
        phase = wave["phase"]
        for w in wave.get("workers") or []:
            bot_rec = {
                "name": w["bot"],
                "department": w["department"],
                "role": w["role"],
                "goal": w["goal"],
            }
            w["worker_prompt"] = _build_worker_prompt(
                bot=bot_rec,
                sprint_id=sid,
                repo_path=repo_path,
                worktree_path=worktree_path if phase in ("BUILD", "AUDIT", "TEST", "VALIDATE") else None,
                phase=phase,
                goal=goal,
                owns=w.get("owns") or (),
                test_command=test_cmd,
                matched_skills=w.get("skills") or (),
                memory_hints=mem_hints,
                audit_lenses=w.get("audit_lenses") or (),
                bcb_cli_argv=bcb_cli_argv,
                worktree_cache_env=worktree_cache_env,
            )

    wave1 = updated["waves"][0]
    updated["parallel_subagent_calls"] = [
        {
            "TypeName": "self",
            "Role": f"{w['bot']} ({w['department']})",
            "Model": w["antigravity_subagent_model"],
            "Prompt": w["worker_prompt"],
        }
        for w in wave1["workers"]
    ]
    return updated


def activate_orchestration(
    repo_root: str | Path,
    goal: str,
    *,
    sprint_id: str | None = None,
    department: str | None = None,
    max_parallel: int = sprint.DEFAULT_MAX_PARALLEL,
    max_audit_loops: int = sprint.DEFAULT_MAX_AUDIT_LOOPS,
    explicit_bot_owns: Mapping[str, Sequence[str]] | None = None,
    contract_freeze: bool = True,
    spawn_ephemeral: bool = False,
    auto_stage: bool = True,
    force_abort_existing: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """One-shot proactive bootstrap with full best-effort rollback on partial failure."""
    root = actions.resolve_safe_repo_path(repo_root)
    plan = plan_orchestration(
        root,
        goal,
        sprint_id=sprint_id,
        department=department,
        max_parallel=max_parallel,
        max_audit_loops=max_audit_loops,
        explicit_bot_owns=explicit_bot_owns,
        contract_freeze=contract_freeze,
        now=now,
    )
    sid = plan["sprint_id"]
    clean_goal = plan["goal"]
    pinned_dept = plan["primary_department"]
    bcb_dir = root / ".bcb"

    # 1. Initialize sprint (tracking any force-aborted prior sprint bots)
    init_prev_box: dict[str, Any] = {}
    try:
        sp_state = sprint.init_sprint(
            root,
            sid,
            goal=clean_goal,
            owner="project-manager",
            max_audit_loops=plan["max_audit_loops"],
            max_parallel=plan["max_parallel"],
            force_abort_existing=force_abort_existing,
            now=now,
            prev_bot_out=init_prev_box,
        )
    except sprint.SprintError as exc:
        raise OrchestratorError(str(exc), code=exc.code) from exc

    spawned_ephemeral: list[dict[str, Any]] = []
    provisioned_handle: Any = None

    try:
        if auto_stage:
            aborted_bots = init_prev_box.get("prev_bots") or []
            aborted_sid = init_prev_box.get("aborted_sprint_id")
            if aborted_bots and aborted_sid:
                sprint.auto_stage_sprint_transition(
                    root,
                    sprint_id=str(aborted_sid),
                    phase="ABORT",
                    outgoing_bots=list(aborted_bots),
                    outgoing_stage="idle",
                    outgoing_expected_task_id=str(aborted_sid),
                    note=f"Replaced by sprint {sid}",
                    now=now,
                )
            sprint.auto_stage_sprint_transition(
                root,
                sprint_id=sid,
                phase="INIT",
                next_bot="project-manager",
                note=f"Orchestrating: {clean_goal[:90]}",
                now=now,
            )

        # 2. Optionally spawn recommended ephemeral specialists (never overwrites permanent bots)
        if spawn_ephemeral and not explicit_bot_owns and plan.get("recommended_ephemeral_bots"):
            for rec in plan["recommended_ephemeral_bots"]:
                try:
                    created = actions.create_specialist_bot(
                        root,
                        name=rec["name"],
                        department=rec["department"],
                        role=rec.get("role", "custom"),
                        mode="semi",
                        thinking_effort=rec.get("thinking_effort", "high"),
                        ephemeral=True,
                        ephemeral_sprint_id=sid,
                        goal=rec["goal"],
                        instructions=(
                            f"Ephemeral specialist auto-spawned for sprint {sid}. "
                            "Follow strict file ownership and G4 test immutability."
                        ),
                        enabled=True,
                        force=False,
                        now=now,
                    )
                    spawned_ephemeral.append(created)
                except (actions.ActionError, BotSpecError, ValueError):
                    continue

            if spawned_ephemeral:
                plan = plan_orchestration(
                    root,
                    clean_goal,
                    sprint_id=sid,
                    department=pinned_dept,
                    max_parallel=max_parallel,
                    max_audit_loops=max_audit_loops,
                    explicit_bot_owns=explicit_bot_owns,
                    contract_freeze=contract_freeze,
                    now=now,
                )

        wave1 = plan["waves"][0]
        wt_path_str: str | None = None
        wt_branch: str | None = None
        wt_task_id: str | None = None
        wt_cache_env: dict[str, str] | None = None
        attach_prev_box: dict[str, Any] = {}

        # 3. For BUILD primary wave, provision isolated worktree & attach to sprint
        if wave1["phase"] == "BUILD":
            lead_bot = plan["lead_bot"]
            bots_dir = root / ".bots"
            spec_file = bots_dir / f"{lead_bot}.md"
            if not spec_file.is_file() or spec_file.is_symlink():
                raise OrchestratorError(f"Lead bot manifest '{spec_file}' not found.", code="missing_bot")
            cfg_path = bcb_dir / "config.yaml"
            repo_cfg = load_repo_config(cfg_path, repo_root=root) if cfg_path.exists() else RepoConfig()
            lead_spec = load_bot_spec(spec_file, bots_dir)
            verdict = evaluate_action_verdict(lead_spec, repo_config=repo_cfg)
            stamp = _utc_now(now).strftime("%Y%m%d%H%M%S")
            wt_task_id = f"ide-{lead_spec.name[:24]}-{stamp}-{uuid.uuid4().hex[:6]}"
            provisioned_handle = worktree.provision_worktree(
                root,
                bcb_dir,
                wt_task_id,
                verdict.role,
                lead_spec.name,
                probe_bind=False,
            )
            wt_path_str = str(provisioned_handle.path)
            wt_branch = provisioned_handle.branch_name
            raw_env = getattr(provisioned_handle, "env", None)
            if isinstance(raw_env, Mapping):
                wt_cache_env = {
                    k: str(v)
                    for k, v in raw_env.items()
                    if k in ("PYTEST_CACHE_DIR", "TMPDIR", "RUFF_CACHE_DIR") and isinstance(v, str)
                }
            ledger_path = bcb_dir / "bot-ledger.json"
            if auto_stage:
                stop_policy.record_bot_stage(
                    ledger_path,
                    _resolve_bot_ledger_key(root, lead_bot),
                    stage="worktree",
                    active_task_id=sid,
                    active_sprint_id=sid,
                    stage_note=f"Worktree ready on {wt_branch}",
                    now=now,
                )
            sp_state = sprint.attach_sprint_worktree(
                root,
                sid,
                provisioned_handle.path,
                owner=lead_bot,
                note=f"Attached shared worktree {provisioned_handle.path.name}",
                now=now,
                prev_bot_out=attach_prev_box,
            )

        # 4. Fan out Wave 1 immediately so ALL Wave 1 bots activate concurrently
        w1_bots = [w["bot"] for w in wave1["workers"]]
        w1_owns = {w["bot"]: w["owns"] for w in wave1["workers"] if w.get("owns")}
        prev_fan_box: dict[str, Any] = {}
        sp_state = sprint.fanout_sprint(
            root,
            sid,
            phase=wave1["phase"],
            department=wave1["department"],
            bots=w1_bots,
            bot_owns=w1_owns if wave1["phase"] == "BUILD" and len(w1_bots) > 1 else None,
            note=f"Proactive Wave 1 ({len(w1_bots)}): {', '.join(w1_bots)}",
            now=now,
            prev_bots_out=prev_fan_box,
        )
        if auto_stage:
            # Ensure project-manager (from INIT before attach_sprint_worktree) settles cleanly to idle
            outgoing_all = list(
                dict.fromkeys(
                    [*(attach_prev_box.get("prev_bots") or []), *(prev_fan_box.get("prev_bots") or [])]
                )
            )
            sprint.auto_stage_sprint_transition(
                root,
                sprint_id=sid,
                phase=sp_state["phase"],
                outgoing_bots=outgoing_all,
                incoming_bots=w1_bots,
                outgoing_stage="idle",
                note=f"Wave 1 active ({wave1['phase']})",
                now=now,
            )

        # Inject concrete worktree details directly into our deterministic activated plan (no second routing call!)
        final_plan = _inject_worktree_into_plan(
            plan,
            worktree_path=wt_path_str,
            branch_name=wt_branch,
            task_id=wt_task_id,
            worktree_cache_env=wt_cache_env,
        )
        final_plan["activated"] = True
        final_plan["sprint_state"] = sp_state
        final_plan["spawned_ephemeral_bots"] = spawned_ephemeral
        return final_plan
    except Exception:
        # Best-effort atomic rollback: abort sprint, settle ledger, retire spawned ephemeral bots, remove worktree
        try:
            parts_box: dict[str, Any] = {}
            sprint.finish_sprint(
                root,
                sid,
                status="aborted",
                note="Auto-aborted after activate_orchestration failure",
                now=now,
                participants_out=parts_box,
            )
            if auto_stage:
                sprint.auto_stage_sprint_transition(
                    root,
                    sprint_id=sid,
                    phase="ABORT",
                    settle_participants=parts_box.get("participants"),
                    terminal_status="aborted",
                    note="Rolled back failed activation",
                    now=now,
                )
        except Exception:
            pass
        for created in spawned_ephemeral:
            try:
                actions.retire_bot(
                    root,
                    str(created.get("bot_name") or ""),
                    reason=f"Rolled back failed activation of {sid}",
                    force=True,
                )
            except Exception:
                pass
        if provisioned_handle is not None:
            try:
                worktree.teardown_worktree(
                    root,
                    provisioned_handle.path,
                    state_dir=bcb_dir,
                    branch_name=provisioned_handle.branch_name,
                    keep_branch=False,
                )
            except Exception:
                pass
        raise


def _assert_safe_workflow_output_path(raw: str | Path) -> Path:
    s = str(raw or "").strip()
    if not s or any(ord(ch) < 32 or ord(ch) == 127 for ch in s):
        raise OrchestratorError(
            "Workflow output path must be non-empty and free of control characters.",
            code="unsafe_workflow_path",
        )
    if ".." in s.replace("\\", "/").split("/"):
        raise OrchestratorError(
            f"Workflow output path '{raw}' must not contain '..' traversal.",
            code="unsafe_workflow_path",
        )
    p = Path(s).expanduser()
    if not p.is_absolute():
        p = Path.cwd() / p
    if p.suffix.lower() != ".py":
        raise OrchestratorError("Workflow output path must end with '.py'.", code="unsafe_workflow_path")
    abs_p = Path(os.path.abspath(p))
    cur = abs_p
    visited: set[Path] = set()
    while cur not in visited:
        visited.add(cur)
        is_os_root_link = (
            (sys.platform == "darwin" and str(cur) in {"/tmp", "/var", "/etc"})
            or str(cur) == "/home"
        )
        if cur.is_symlink() and not is_os_root_link:
            raise OrchestratorError(
                f"Workflow output path '{raw}' (or ancestor '{cur}') must not be a symlink.",
                code="unsafe_workflow_path",
            )
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    env_root = os.environ.get("BCB_ALLOWED_ROOT", "").strip()
    if env_root:
        allowed_root = Path(env_root).expanduser().resolve()
        try:
            abs_p.resolve().relative_to(allowed_root)
        except ValueError as exc:
            raise OrchestratorError(
                f"Workflow output path '{raw}' escapes BCB_ALLOWED_ROOT.",
                code="unsafe_workflow_path",
            ) from exc
    return abs_p


def render_antigravity_workflow_script(
    plan: Mapping[str, Any],
    *,
    output_path: str | Path | None = None,
) -> str:
    """Render an injection-proof Antigravity `run_workflow` Python script from an orchestration plan."""
    safe_out: Path | None = None
    if output_path is not None:
        safe_out = _assert_safe_workflow_output_path(output_path)

    redacted_plan = _redact_recursive(dict(plan))
    sanitized_json = json.dumps(redacted_plan, sort_keys=True, allow_nan=False)
    plan_literal = repr(sanitized_json)

    script = f'''"""Auto-generated Better Call Bot v1.10.0 Antigravity Concurrent Wave Workflow.

Run via Antigravity `run_workflow(ScriptPath=..., Cwd=PLAN["repo_path"], Description=...)`.
All bots within each wave execute concurrently via `parallel(items, fn)`.
"""

import fnmatch
import json
import os
from pathlib import Path
import re
import subprocess
import time

PLAN = json.loads({plan_literal})
REPO = PLAN["repo_path"]
SPRINT_ID = PLAN["sprint_id"]
WORKTREE = PLAN.get("worktree_path") or REPO
BCB_CMD = list(PLAN.get("bcb_cli_argv") or ["bcb"])
WAVES = list(PLAN.get("waves") or [])
MAX_AUDIT_LOOPS = int(PLAN.get("max_audit_loops") or 3)

BUILD_RESULT_SCHEMA = {{
    "type": "object",
    "properties": {{
        "bot": {{"type": "string"}},
        "status": {{"type": "string", "enum": ["ok", "blocked"]}},
        "files_modified": {{"type": "array", "items": {{"type": "string"}}}},
        "tests_passed": {{"type": "boolean"}},
        "summary": {{"type": "string"}},
        "blocker": {{"type": "string"}},
    }},
    "required": ["bot", "status", "files_modified", "tests_passed", "summary"],
}}

AUDIT_RESULT_SCHEMA = {{
    "type": "object",
    "properties": {{
        "bot": {{"type": "string"}},
        "verdict": {{"type": "string", "enum": ["CLEAN", "ISSUES"]}},
        "summary": {{"type": "string"}},
        "findings": {{
            "type": "array",
            "items": {{
                "type": "object",
                "properties": {{
                    "severity": {{"type": "string", "enum": ["critical", "high", "medium", "low"]}},
                    "file": {{"type": "string"}},
                    "detail": {{"type": "string"}},
                    "fix_hint": {{"type": "string"}},
                }},
                "required": ["severity", "file", "detail"],
            }},
        }},
    }},
    "required": ["bot", "verdict", "summary", "findings"],
}}

READONLY_RESULT_SCHEMA = {{
    "type": "object",
    "properties": {{
        "bot": {{"type": "string"}},
        "status": {{"type": "string", "enum": ["ok", "blocked"]}},
        "summary": {{"type": "string"}},
        "recommendations": {{"type": "array", "items": {{"type": "string"}}}},
    }},
    "required": ["bot", "status", "summary"],
}}

CONTRACT_FREEZE_SCHEMA = {{
    "type": "object",
    "properties": {{
        "shared_interfaces": {{"type": "array", "items": {{"type": "string"}}}},
        "file_boundaries": {{"type": "array", "items": {{"type": "string"}}}},
        "single_source_of_truth_rules": {{"type": "array", "items": {{"type": "string"}}}},
        "summary": {{"type": "string"}},
    }},
    "required": ["shared_interfaces", "file_boundaries", "single_source_of_truth_rules", "summary"],
}}


def _strip_rel(raw):
    s = str(raw or "").replace("\\\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s


def _run_bcb(sub_args, timeout_s=180):
    proc = subprocess.run(
        BCB_CMD + list(sub_args),
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=timeout_s,
        check=False,
    )
    parsed = None
    if proc.stdout.strip():
        try:
            parsed = json.loads(proc.stdout)
        except json.JSONDecodeError:
            parsed = {{"raw": proc.stdout.strip()[:1000]}}
    return proc.returncode, parsed, proc.stderr.strip()[:1000]


def _normalize_finding_path(raw_path):
    s = str(raw_path or "").strip().replace("\\\\", "/")
    # Strip trailing :line or :line:col suffix
    s = re.sub(r":\\d+(?::\\d+)?$", "", s)
    for prefix in (WORKTREE.replace("\\\\", "/").rstrip("/") + "/", REPO.replace("\\\\", "/").rstrip("/") + "/"):
        if s.startswith(prefix):
            s = s[len(prefix):]
            break
    return _strip_rel(s).lower()


def _matches_any(rel_path, patterns):
    norm = _normalize_finding_path(rel_path)
    if not norm:
        return False
    for pat in patterns or []:
        p = _strip_rel(pat).lower()
        if p == norm or fnmatch.fnmatchcase(norm, p):
            return True
        if p.endswith("/**") and norm.startswith(p[:-2]):
            return True
    return False


def _is_named_test_file(rel_path):
    name = Path(rel_path).name.lower()
    if ".test." in name or ".spec." in name:
        return True
    if name.startswith("test_") and name.endswith((".py", ".js", ".mjs", ".cjs", ".ts")):
        return True
    if name.endswith(("_test.py", "_test.go", "_test.rs")):
        return True
    return False


def _discover_new_tests(wt_path):
    tests = []
    p1 = subprocess.run(
        [
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "core.fsmonitor=false",
            "--no-optional-locks",
            "-C",
            wt_path,
            "status",
            "--porcelain",
            "-z",
            "--untracked-files=all",
        ],
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=30,
        check=False,
    )
    if p1.returncode != 0 or not p1.stdout:
        return []
    tokens = p1.stdout.decode("utf-8", errors="ignore").split("\\x00")
    i = 0
    wt_root = Path(wt_path)
    while i < len(tokens):
        entry = tokens[i]
        i += 1
        if len(entry) < 4:
            continue
        code = entry[:2]
        path = _strip_rel(entry[3:])
        if code[0] in ("R", "C") or code[1] in ("R", "C"):
            i += 1  # Skip secondary NUL path for rename/copy
        if code not in ("??", "A ", "AM"):
            continue
        if (
            not path
            or path.startswith(("-", "/"))
            or ".." in path.split("/")
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in path)
        ):
            continue
        full = wt_root / path
        if full.is_symlink() or not full.is_file():
            continue
        if _is_named_test_file(path):
            tests.append(path)
    return sorted(dict.fromkeys(tests))


async def _run_worker(worker, schema, extra_prompt=""):
    started_at = time.time()
    prompt = worker["worker_prompt"]
    if extra_prompt:
        prompt = prompt + "\\n\\n" + extra_prompt
    res = await agent(
        prompt=prompt,
        schema=schema,
        role=f"{{worker['bot']}} ({{worker['department']}})",
        type_name="self",
        workspace="inherit",
        model=worker.get("antigravity_workflow_model") or "inherit",
    )
    ended_at = time.time()
    return {{
        "bot": worker["bot"],
        "started_at": round(started_at, 3),
        "ended_at": round(ended_at, 3),
        "result": res,
    }}


def _abort_sprint(reason):
    _run_bcb([
        "sprint", "abort", SPRINT_ID,
        "--repo", REPO,
        "--note", str(reason)[:120],
        "--auto-stage", "--json",
    ])


report = {{
    "ok": True,
    "sprint_id": SPRINT_ID,
    "repo_path": REPO,
    "worktree_path": WORKTREE,
    "waves_executed": [],
    "proposal_id": None,
    "q_score": None,
}}

if not WAVES:
    raise RuntimeError("Orchestration plan contains no waves.")

wave1 = WAVES[0]
if wave1["phase"] == "BUILD" and (not PLAN.get("activated") or not PLAN.get("worktree_path")):
    raise RuntimeError(
        "BUILD workflow must be rendered from an activated sprint (--activate) with an isolated worktree."
    )

contract_block = ""
if wave1["phase"] == "BUILD" and PLAN.get("contract_freeze_enabled") and len(wave1["workers"]) >= 2:
    phase("Wave 0.5: Interface Contract Freeze")
    roster_lines = "\\n".join(
        f"- {{w['bot']}} owns: {{', '.join(w.get('owns') or [])}}"
        for w in wave1["workers"]
    )
    cf_prompt = (
        f"You are the fast Interface Contract Freeze planner for sprint `{{SPRINT_ID}}`.\\n"
        f"READ-ONLY: DO NOT create, edit, or delete any files.\\n"
        f"Sprint Goal: {{PLAN['goal']}}\\n"
        f"Worktree: `{{WORKTREE}}`\\n"
        f"Wave 1 Concurrent Builders & Strict File Ownership:\\n{{roster_lines}}\\n\\n"
        f"Produce a concise (<= 15 short bullets total) locked interface contract BEFORE Wave 1 builders start:\\n"
        f"1. Exact exported function/class signatures, event names, and DOM IDs shared across owned files.\\n"
        f"2. Exact file/module boundaries so each builder edits ONLY its owned files.\\n"
        f"3. Explicit single-source-of-truth rules preventing duplicate or split-brain logic between files.\\n"
        f"Call `finish` immediately with the required JSON schema."
    )
    cf_started = time.time()
    cf_res = await agent(
        prompt=cf_prompt,
        schema=CONTRACT_FREEZE_SCHEMA,
        role="Interface Contract Freeze (planner)",
        type_name="self",
        workspace="inherit",
        model="flash",
    )
    report["contract_freeze"] = {{
        "duration_s": round(time.time() - cf_started, 3),
        "contract": cf_res,
    }}
    if isinstance(cf_res, dict):
        contract_block = (
            "LOCKED WAVE 0.5 INTERFACE CONTRACT (FOLLOW STRICTLY — ZERO DUPLICATE OR SPLIT-BRAIN IMPLEMENTATIONS):\\n"
            + json.dumps(cf_res, indent=2)[:2500]
        )

phase(f"Wave 1: {{wave1['name']}}")
log(f"Launching {{len(wave1['workers'])}} concurrent bot(s): {{[w['bot'] for w in wave1['workers']]}}")
if wave1["phase"] == "BUILD":
    w1_schema = BUILD_RESULT_SCHEMA
elif wave1["phase"] in ("AUDIT", "TEST", "VALIDATE"):
    w1_schema = AUDIT_RESULT_SCHEMA
else:
    w1_schema = READONLY_RESULT_SCHEMA

w1_runs = await parallel(wave1["workers"], lambda w: _run_worker(w, w1_schema, extra_prompt=contract_block))
report["waves_executed"].append({{"wave": 1, "phase": wave1["phase"], "runs": w1_runs}})

if len(w1_runs) >= 2:
    starts = [r["started_at"] for r in w1_runs]
    ends = [r["ended_at"] for r in w1_runs]
    report["wave1_overlapped_concurrently"] = max(starts) < min(ends)
else:
    report["wave1_overlapped_concurrently"] = False

if wave1["phase"] == "BUILD":
    blocked_w1 = [
        r["bot"]
        for r in w1_runs
        if not isinstance(r.get("result"), dict) or r["result"].get("status") != "ok"
    ]
    if blocked_w1:
        report["ok"] = False
        report["error"] = "wave1_builder_blocked"
        report["blocked_bots"] = blocked_w1
        _abort_sprint(f"Wave 1 blocked: {{','.join(blocked_w1)}}")
    else:
        wave2 = WAVES[1] if len(WAVES) > 1 else None
        audit_clean = wave2 is None
        if wave2 is not None:
            for round_idx in range(1, MAX_AUDIT_LOOPS + 1):
                audit_bots = [w["bot"] for w in wave2["workers"]]
                rc_fan, _, fan_err = _run_bcb([
                    "sprint", "fanout", SPRINT_ID, "--repo", REPO,
                    "--phase", "AUDIT", "--department", "audit",
                    "--bots", ",".join(audit_bots),
                    "--note", f"Wave 2 concurrent audit round {{round_idx}}",
                    "--auto-stage", "--json",
                ])
                if rc_fan != 0:
                    report["ok"] = False
                    report["error"] = "audit_fanout_failed"
                    report["fanout_stderr"] = fan_err
                    _abort_sprint("Wave 2 audit fanout failed")
                    break

                phase(f"Wave 2: Concurrent Audit (Round {{round_idx}})")
                log(f"Launching {{len(audit_bots)}} concurrent auditor(s): {{audit_bots}}")
                w2_runs = await parallel(
                    wave2["workers"],
                    lambda w: _run_worker(w, AUDIT_RESULT_SCHEMA, extra_prompt=contract_block),
                )
                report["waves_executed"].append({{"wave": 2, "round": round_idx, "phase": "AUDIT", "runs": w2_runs}})

                blocking = []
                unclean_auditors = []
                for run in w2_runs:
                    res = run.get("result")
                    if not isinstance(res, dict):
                        unclean_auditors.append(run["bot"])
                        blocking.append({{"severity": "high", "file": "", "detail": f"Auditor {{run['bot']}} returned non-dict result."}})
                        continue
                    verdict = str(res.get("verdict") or "").upper()
                    bot_findings = [
                        f for f in (res.get("findings") or [])
                        if isinstance(f, dict) and str(f.get("severity", "")).lower() in ("critical", "high", "medium")
                    ]
                    blocking.extend(bot_findings)
                    if verdict != "CLEAN" and not bot_findings:
                        unclean_auditors.append(run["bot"])
                        blocking.append({{
                            "severity": "medium",
                            "file": "",
                            "detail": f"Auditor {{run['bot']}} reported verdict '{{verdict}}': {{str(res.get('summary') or '')[:240]}}",
                        }})

                if not blocking and not unclean_auditors:
                    audit_clean = True
                    log(f"Audit Round {{round_idx}}: VERDICT CLEAN (0 critical/high/medium).")
                    break

                log(f"Audit Round {{round_idx}} found {{len(blocking)}} blocking finding(s); routing to owning builder(s).")
                if round_idx >= MAX_AUDIT_LOOPS:
                    report["ok"] = False
                    report["error"] = "max_audit_loops_exceeded"
                    report["remaining_findings"] = blocking[:25]
                    _abort_sprint("Exceeded max_audit_loops during Wave 2 audit")
                    break

                builder_fixes = {{}}
                lead_worker = next((w for w in wave1["workers"] if w["bot"] == PLAN["lead_bot"]), wave1["workers"][0])
                for finding in blocking[:25]:
                    fpath = finding.get("file", "")
                    matched_w = None
                    for w in wave1["workers"]:
                        if _matches_any(fpath, w.get("owns") or []):
                            matched_w = w
                            break
                    owner_w = matched_w or lead_worker
                    builder_fixes.setdefault(owner_w["bot"], (owner_w, []))[1].append(finding)

                fix_items = list(builder_fixes.values())
                fan_args = [
                    "sprint", "fanout", SPRINT_ID, "--repo", REPO,
                    "--phase", "BUILD", "--department", "build",
                    "--note", f"Audit round {{round_idx}} concurrent fixes",
                    "--auto-stage", "--json",
                ]
                if len(fix_items) > 1:
                    for w, _ in fix_items:
                        for own_pat in w["owns"]:
                            fan_args.extend(["--bot-owns", f"{{w['bot']}}={{own_pat}}"])
                else:
                    fan_args.extend(["--bots", fix_items[0][0]["bot"]])
                rc_fix_fan, _, fix_fan_err = _run_bcb(fan_args)
                if rc_fix_fan != 0:
                    report["ok"] = False
                    report["error"] = "fix_fanout_failed"
                    report["fanout_stderr"] = fix_fan_err
                    _abort_sprint("Fix-loop fanout failed")
                    break

                phase(f"Fix Loop (Round {{round_idx}})")
                fix_runs = await parallel(
                    fix_items,
                    lambda pair: _run_worker(
                        pair[0],
                        BUILD_RESULT_SCHEMA,
                        extra_prompt=(
                            (contract_block + "\\n\\n" if contract_block else "")
                            + "AUDIT FINDINGS TO FIX IN YOUR OWNED FILES:\\n"
                            + json.dumps(pair[1], indent=2)[:4000]
                        ),
                    ),
                )
                report["waves_executed"].append({{"wave": "fix", "round": round_idx, "phase": "BUILD", "runs": fix_runs}})
                blocked_fix = [
                    r["bot"]
                    for r in fix_runs
                    if not isinstance(r.get("result"), dict) or r["result"].get("status") != "ok"
                ]
                if blocked_fix:
                    report["ok"] = False
                    report["error"] = "fix_builder_blocked"
                    report["blocked_bots"] = blocked_fix
                    _abort_sprint(f"Fix loop blocked: {{','.join(blocked_fix)}}")
                    break

        if audit_clean:
            phase("Submit & Complete")
            new_tests = _discover_new_tests(WORKTREE)
            sub_args = [
                "submit", PLAN["lead_bot"],
                "--repo", REPO,
                "--worktree", WORKTREE,
                "--keep-worktree-on-quarantine",
                "--summary", f"Concurrent sprint {{SPRINT_ID}}: {{PLAN['goal']}}",
                "--json",
            ]
            for nt in new_tests:
                sub_args.extend(["--regression-test", nt])
            rc_sub, sub_data, sub_err = _run_bcb(sub_args)
            report["submit_rc"] = rc_sub
            report["submit_result"] = sub_data
            if rc_sub == 0 and isinstance(sub_data, dict) and sub_data.get("proposal_id"):
                pid = sub_data["proposal_id"]
                report["proposal_id"] = pid
                report["q_score"] = sub_data.get("q_score")
                rc_comp, comp_data, comp_err = _run_bcb([
                    "sprint", "complete", SPRINT_ID,
                    "--repo", REPO,
                    "--proposal-id", pid,
                    "--auto-stage", "--json",
                ])
                report["complete_rc"] = rc_comp
                report["complete_result"] = comp_data
                if rc_comp != 0:
                    report["ok"] = False
                    report["complete_stderr"] = comp_err
            else:
                report["ok"] = False
                report["submit_stderr"] = sub_err
                _abort_sprint("Gate 2A/2B submit failed")
else:
    phase("Complete Read-Only Sprint")
    rc_comp, comp_data, comp_err = _run_bcb([
        "sprint", "complete", SPRINT_ID,
        "--repo", REPO,
        "--auto-stage", "--json",
    ])
    report["complete_rc"] = rc_comp
    report["complete_result"] = comp_data
    if rc_comp != 0:
        report["ok"] = False
        report["complete_stderr"] = comp_err

print(json.dumps(report, indent=2))
'''

    try:
        compile(
            script,
            "<bcb-workflow>",
            "exec",
            flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT | ast.PyCF_ONLY_AST,
        )
    except SyntaxError as exc:
        raise OrchestratorError(f"Rendered workflow script failed syntax validation: {exc}", code="workflow_syntax_error") from exc

    if safe_out is not None:
        safe_out.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".bcb-wf-", suffix=".tmp", dir=str(safe_out.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(script)
            os.chmod(tmp_name, 0o600)
            os.replace(tmp_name, safe_out)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    return script
