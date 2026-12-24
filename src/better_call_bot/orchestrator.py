"""Proactive role-driven concurrent multi-bot wave orchestrator for Better Call Bot (`v1.12.0`).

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
import stat
import subprocess
import sys
import tempfile
from typing import Any
import uuid

from better_call_bot import actions, intelligence, skills, sprint
from better_call_bot.action_gate import evaluate_action_verdict
from better_call_bot.adapters.base import derive_repo_slug
from better_call_bot.gates import oracle, stop_policy
from better_call_bot.linter import (
    SECRET_PATTERNS as _LINTER_SECRET_PATTERNS,
    redact_and_clip,
    redact_and_clip_utf8,
    redact_secrets,
)
from better_call_bot.spec import (
    BOT_NAME_RE,
    BotSpecError,
    DEFAULT_HYDROGEN_MODEL,
    DEFAULT_NEON_MODEL,
    MODEL_EFFORT_SUPPORT,
    HandoffConfig,
    RepoConfig,
    THINKING_EFFORT_LEVELS,
    VALID_DEPARTMENTS,
    VALID_DEPARTMENT_SET,
    detect_default_test_command,
    load_bot_spec,
    load_repo_config,
    resolve_effective_bot_config,
    resolve_handoff_limits,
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
MAX_ORCHESTRATION_GOAL_CHARS = 4000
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
    redacted = redact_secrets(raw)
    stripped = "".join(
        " " if (ord(ch) < 32 or ord(ch) == 127 or ch in ("\u2028", "\u2029")) else ch
        for ch in redacted
    )
    collapsed = " ".join(stripped.split()).strip()
    if len(collapsed) > max_len:
        if max_len <= 3:
            return redact_and_clip(collapsed, max(0, max_len))
        return redact_and_clip(collapsed, max_len, ellipsis="...")
    return collapsed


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


def compute_rescue_escalation(
    *,
    failing_bot: str,
    base_model: str | None,
    effective_effort: str,
    available_bots: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Deterministically compute 1-Shot Auto-Rescue escalation target across the 3-step ladder.

    Step 1: Bump thinking effort 1 tier within model ceiling (`off/low/mid -> high`, `high -> xhigh`, `xhigh -> max`).
    Step 2: Escalate ceiling `hydrogen`/`argon`/`carbon` to `gemini-4-neon` (`high` or `xhigh`).
    Step 3: Delegate to a distinct enabled non-STUCK `bug_hunter` if available, else fresh diagnostic retry.
    """
    clean_bot = str(failing_bot or "").strip()
    bm = str(base_model or "").strip().lower()
    eff = str(effective_effort or "mid").strip().lower()
    if eff not in THINKING_EFFORT_LEVELS:
        eff = "mid"

    if not bm:
        bm = DEFAULT_HYDROGEN_MODEL

    # Step 1: Effort bump within known model ceiling
    supported = MODEL_EFFORT_SUPPORT.get(bm)
    if supported:
        next_eff: str | None = None
        if eff in ("off", "low", "mid") and "high" in supported:
            next_eff = "high"
        elif eff == "high" and "xhigh" in supported:
            next_eff = "xhigh"
        elif eff == "xhigh" and "max" in supported:
            next_eff = "max"
        if next_eff is not None:
            agy = map_model_to_antigravity(bm, next_eff)
            return {
                "rescue_bot": clean_bot,
                "base_model": bm,
                "effective_effort": next_eff,
                "workflow_model": agy["workflow_model"],
                "subagent_model": agy["subagent_model"],
                "strategy": "effort_bump",
            }

    # Step 2: Ceiling on hydrogen/argon/carbon -> escalate to gemini-4-neon
    if any(tok in bm for tok in ("hydrogen", "argon", "carbon")):
        next_model = DEFAULT_NEON_MODEL
        next_eff_s2 = "xhigh" if eff in ("xhigh", "max") else "high"
        agy = map_model_to_antigravity(next_model, next_eff_s2)
        return {
            "rescue_bot": clean_bot,
            "base_model": next_model,
            "effective_effort": next_eff_s2,
            "workflow_model": agy["workflow_model"],
            "subagent_model": agy["subagent_model"],
            "strategy": "model_escalation",
        }

    # Step 3: Already at gemini-4-neon (xhigh) or custom model -> bug_hunter handoff if available
    for cand in available_bots or ():
        if not isinstance(cand, Mapping):
            continue
        c_name = str(cand.get("name") or cand.get("bot") or "").strip()
        if not c_name or c_name == clean_bot:
            continue
        c_role = str(cand.get("role") or "").strip().lower()
        if c_role != "bug_hunter":
            continue
        if cand.get("enabled") is False:
            continue
        c_status = str(cand.get("status") or "").strip().upper()
        c_stage = str(cand.get("stage") or "").strip().lower()
        if c_status in ("STUCK", "ERROR") or c_stage == "stuck":
            continue
        target_model = DEFAULT_NEON_MODEL if "neon" in bm else (str(cand.get("model_name") or DEFAULT_NEON_MODEL).strip() or DEFAULT_NEON_MODEL)
        target_eff = "xhigh" if target_model == DEFAULT_NEON_MODEL else str(
            cand.get("effective_effort") or cand.get("thinking_effort") or "high"
        ).strip().lower()
        if target_eff not in THINKING_EFFORT_LEVELS:
            target_eff = "high"
        agy = map_model_to_antigravity(target_model, target_eff)
        return {
            "rescue_bot": c_name,
            "base_model": target_model,
            "effective_effort": target_eff,
            "workflow_model": agy["workflow_model"],
            "subagent_model": agy["subagent_model"],
            "strategy": "bug_hunter_handoff",
        }

    # Fallback Step 3b: fresh-context diagnostic retry on same bot/model
    agy = map_model_to_antigravity(bm, eff)
    return {
        "rescue_bot": clean_bot,
        "base_model": bm,
        "effective_effort": eff,
        "workflow_model": agy["workflow_model"],
        "subagent_model": agy["subagent_model"],
        "strategy": "diagnostic_retry",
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
        eff_effort = str(eff_cfg.get("effective_effort") or "mid").strip().lower()
        agy_map = map_model_to_antigravity(eff_cfg.get("model_name"), eff_effort)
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
                "thinking_effort": eff_effort,
                "requested_effort": eff_cfg.get("requested_effort"),
                "effective_effort": eff_effort,
                "clamped": bool(eff_cfg.get("clamped", False)),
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

    env_exports_list: list[str] = ["PYTHONDONTWRITEBYTECODE=1"]
    if worktree_cache_env:
        for k, v in sorted(worktree_cache_env.items()):
            if k in ("PYTEST_CACHE_DIR", "TMPDIR", "RUFF_CACHE_DIR") and isinstance(v, str):
                env_exports_list.append(f"{k}={shlex.quote(v)}")
    env_prefix_str = " ".join(env_exports_list)
    env_hint_line = f"Isolated Test Env Prefix: `{env_prefix_str}`\n" if env_exports_list else ""
    audit_test_cmd = f"{env_prefix_str} {test_cmd_shell}" if env_prefix_str else test_cmd_shell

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
            f"   DO NOT modify any repository files. Run `{audit_test_cmd}` inside `{target_dir}` if your lens includes tests/QA.\n"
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


_HANDOFF_FILE_RE = re.compile(
    r"\A(?:goal\.md|contract\.json|audit_round_(?:[1-9]|[1-9][0-9])_findings\.json|rescue_[A-Za-z0-9._-]{1,64}\.md)\Z"
)


def _ensure_dir_nofollow(parent_fd: int, name: str, *, mode: int = 0o700) -> int:
    """Open or create `name` under `parent_fd` without following symlinks and `fchmod` to `mode`."""
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(name, flags, dir_fd=parent_fd)
    except FileNotFoundError:
        try:
            os.mkdir(name, mode, dir_fd=parent_fd)
        except FileExistsError:
            pass
        fd = os.open(name, flags, dir_fd=parent_fd)
    except OSError as exc:
        if exc.errno in (getattr(os, "ELOOP", 40), 20, 40):
            raise OrchestratorError(f"Refusing symlinked or non-directory path '{name}'.", code="symlink_rejected") from exc
        raise
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, mode)
    except Exception:
        os.close(fd)
        raise
    return fd


def write_handoff_artifact(
    repo_root: str | Path,
    sprint_id: str,
    filename: str,
    content: str,
    *,
    max_bytes: int = 524_288,
) -> dict[str, Any]:
    """Atomically write a secret-redacted handoff file (`0o600`, `<= max_bytes`) under `.bcb/runs/<sprint_id>/`."""
    safe_sid = sprint._validate_sprint_id(sprint_id)
    if not isinstance(filename, str) or not _HANDOFF_FILE_RE.match(filename):
        raise OrchestratorError(f"Invalid handoff artifact filename '{filename}'.", code="invalid_input")
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 256:
        raise OrchestratorError("max_bytes must be an integer >= 256.", code="invalid_input")
    cap = max_bytes
    root = Path(os.path.realpath(repo_root))
    bcb_dir = root / ".bcb"
    runs_root = bcb_dir / "runs"
    sprint_dir = runs_root / safe_sid
    target = sprint_dir / filename

    redacted = redact_secrets(str(content or ""))
    redacted = "".join(
        " " if ((ord(ch) < 32 and ch not in ("\n", "\t")) or ord(ch) == 127 or ch in ("\u2028", "\u2029")) else ch
        for ch in redacted
    )
    encoded = redacted.encode("utf-8")
    truncated = False
    if len(encoded) > cap:
        truncated = True
        if filename.endswith(".json"):
            lo, hi = 0, min(len(redacted), cap)
            best_payload = json.dumps(
                {"truncated_at_bytes": True, "max_bytes": cap, "preview": ""},
                indent=2,
            )
            while lo <= hi:
                mid = (lo + hi) // 2
                cand_head = sprint._clip_safe_text(redacted, mid)
                cand_json = json.dumps(
                    {"truncated_at_bytes": True, "max_bytes": cap, "preview": cand_head},
                    indent=2,
                )
                if len(cand_json.encode("utf-8")) <= cap:
                    best_payload = cand_json
                    lo = mid + 1
                else:
                    hi = mid - 1
            redacted = best_payload
        else:
            header = f"<!-- truncated_at_bytes: true (max_bytes={cap}) -->\n"
            body_budget = max(0, cap - len(header.encode("utf-8")) - 1)
            head = redact_and_clip_utf8(redacted, body_budget).rstrip()
            redacted = f"{header}{head}\n"
        encoded = redacted.encode("utf-8")

    use_dir_fd = (
        hasattr(os, "O_NOFOLLOW")
        and os.open in getattr(os, "supports_dir_fd", set())
        and os.rename in getattr(os, "supports_dir_fd", set())
        and os.stat in getattr(os, "supports_dir_fd", set())
        and os.stat in getattr(os, "supports_follow_symlinks", set())
    )
    if use_dir_fd:
        root_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
        root_fd = os.open(str(root), root_flags)
        bcb_fd = runs_fd = sprint_fd = -1
        tmp_leaf = f".bcb-ho-{uuid.uuid4().hex[:12]}.tmp"
        try:
            bcb_fd = _ensure_dir_nofollow(root_fd, ".bcb", mode=0o755)
            runs_fd = _ensure_dir_nofollow(bcb_fd, "runs", mode=0o700)
            sprint_fd = _ensure_dir_nofollow(runs_fd, safe_sid, mode=0o700)
            try:
                lst = os.stat(filename, dir_fd=sprint_fd, follow_symlinks=False)
                if stat.S_ISLNK(lst.st_mode):
                    raise OrchestratorError(
                        f"Refusing to overwrite symlinked handoff file '{target}'.",
                        code="symlink_rejected",
                    )
            except FileNotFoundError:
                pass
            if Path(os.path.realpath(runs_root)) != root / ".bcb" / "runs":
                raise OrchestratorError("Refusing symlinked .bcb/runs path.", code="symlink_rejected")
            file_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
            out_fd = os.open(tmp_leaf, file_flags, 0o600, dir_fd=sprint_fd)
            try:
                with os.fdopen(out_fd, "wb") as fh:
                    if hasattr(os, "fchmod"):
                        os.fchmod(fh.fileno(), 0o600)
                    fh.write(encoded)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp_leaf, filename, src_dir_fd=sprint_fd, dst_dir_fd=sprint_fd)
            except Exception:
                try:
                    os.unlink(tmp_leaf, dir_fd=sprint_fd)
                except OSError:
                    pass
                raise
        finally:
            for fd_i in (sprint_fd, runs_fd, bcb_fd, root_fd):
                if fd_i >= 0:
                    try:
                        os.close(fd_i)
                    except OSError:
                        pass
    else:
        if bcb_dir.is_symlink() or runs_root.is_symlink() or sprint_dir.is_symlink() or target.is_symlink():
            raise OrchestratorError(f"Refusing symlinked handoff path '{target}'.", code="symlink_rejected")
        bcb_dir.mkdir(parents=True, exist_ok=True)
        runs_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        sprint_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        if Path(os.path.realpath(runs_root)) != root / ".bcb" / "runs":
            raise OrchestratorError("Refusing symlinked .bcb/runs path.", code="symlink_rejected")
        fd, tmp_name = tempfile.mkstemp(prefix=".bcb-ho-", suffix=".tmp", dir=str(sprint_dir))
        try:
            if hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(encoded)
                fh.flush()
                os.fsync(fh.fileno())
            if bcb_dir.is_symlink() or runs_root.is_symlink() or sprint_dir.is_symlink() or target.is_symlink():
                raise OrchestratorError(f"Refusing symlinked handoff path '{target}'.", code="symlink_rejected")
            os.replace(tmp_name, target)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    return {
        "path": str(target),
        "bytes": len(encoded),
        "truncated_at_bytes": truncated,
    }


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
                    "goal": f"Deliver UI and visual polish for: {redact_and_clip(goal, 120)}",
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
                    "goal": f"Co-develop isolated module and regression tests for: {redact_and_clip(goal, 120)}",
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
    auto_rescue: bool | None = None,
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
    clean_goal = _sanitize_single_line(goal, max_len=MAX_ORCHESTRATION_GOAL_CHARS, field="goal")
    if not clean_goal:
        raise OrchestratorError("Orchestration goal must be a non-empty string.", code="invalid_input")

    clean_max_par = _validate_positive_bound(max_parallel, name="max_parallel", lo=1, hi=sprint.MAX_PARALLEL_LIMIT)
    clean_max_loops = _validate_positive_bound(
        max_audit_loops,
        name="max_audit_loops",
        lo=sprint.MIN_AUDIT_LOOPS,
        hi=sprint.MAX_AUDIT_LOOPS_LIMIT,
    )
    cfg_path = root / ".bcb" / "config.yaml"
    repo_cfg = load_repo_config(cfg_path, repo_root=root) if cfg_path.exists() and not cfg_path.is_symlink() else RepoConfig()
    handoff_limits = resolve_handoff_limits(repo_cfg.handoff)
    if repo_cfg.handoff.goal_max_chars is not None:
        inline_goal_cap = int(repo_cfg.handoff.goal_max_chars)
    elif repo_cfg.handoff.mode == "compact":
        inline_goal_cap = int(handoff_limits["goal_max_chars"])
    else:
        inline_goal_cap = MAX_ORCHESTRATION_GOAL_CHARS
    clean_goal = _sanitize_single_line(goal, max_len=inline_goal_cap, field="goal")
    if not clean_goal:
        raise OrchestratorError("Orchestration goal must be a non-empty string.", code="invalid_input")
    clean_sprint_id = sprint._validate_sprint_id(sprint_id) if sprint_id else generate_sprint_id(clean_goal, now=now)
    enabled_bots = _load_enabled_bots(root, repo_cfg)
    if not enabled_bots:
        bots_dir = root / ".bots"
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
        worker_dict: dict[str, Any] = {
            "bot": b["name"],
            "department": dept,
            "role": b["role"],
            "goal": b["goal"],
            "owns": list(owns),
            "audit_lenses": list(lenses),
            "model_name": b["model_name"],
            "thinking_effort": b["thinking_effort"],
            "requested_effort": b.get("requested_effort", b["thinking_effort"]),
            "effective_effort": b.get("effective_effort", b["thinking_effort"]),
            "clamped": bool(b.get("clamped", False)),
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
        if phase == "BUILD":
            worker_dict["rescue_plan"] = compute_rescue_escalation(
                failing_bot=b["name"],
                base_model=b.get("model_name"),
                effective_effort=str(b.get("effective_effort") or b.get("thinking_effort") or "mid"),
                available_bots=enabled_bots,
            )
        return worker_dict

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

    effective_auto_rescue = (
        bool(repo_cfg.watchdog.auto_rescue_enabled)
        if auto_rescue is None
        else bool(auto_rescue)
    )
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
        "auto_rescue_enabled": effective_auto_rescue,
        "max_auto_rescues_per_bot": 1,
        "watchdog_config": {
            "stage_stall_seconds": repo_cfg.watchdog.stage_stall_seconds,
            "max_changed_files_per_submit": repo_cfg.watchdog.max_changed_files_per_submit,
            "max_diff_loc_per_submit": repo_cfg.watchdog.max_diff_loc_per_submit,
            "alignment_min_confidence": repo_cfg.watchdog.alignment_min_confidence,
            "auto_rescue_enabled": effective_auto_rescue,
        },
        "handoff_config": handoff_limits,
        "handoff_artifacts": {},
        "visual_qa_enabled": bool(repo_cfg.intelligence.decision.visual_qa_enabled),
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
    goal_artifact: Mapping[str, Any] | None = None,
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
    ptr_line = ""
    if goal_artifact is not None and goal_artifact.get("path"):
        trunc_note = "truncated at byte cap" if goal_artifact.get("truncated_at_bytes") else "0 truncation"
        ptr_line = f"\n\nFULL UNCUT SPRINT GOAL FILE: `{goal_artifact['path']}` (read if needed; {trunc_note})."
        updated.setdefault("handoff_artifacts", {})["goal"] = dict(goal_artifact)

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
            ) + ptr_line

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
    auto_rescue: bool | None = None,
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
        auto_rescue=auto_rescue,
        now=now,
    )
    sid = plan["sprint_id"]
    clean_goal = plan["goal"]
    pinned_dept = plan["primary_department"]
    bcb_dir = root / ".bcb"
    handoff_cfg = plan.get("handoff_config") or {}
    goal_art: dict[str, Any] | None = None
    handoff_warning: str | None = None

    # 1. Initialize sprint (tracking any force-aborted prior sprint bots) BEFORE writing `.bcb/runs/<sid>/goal.md`.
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
    wrote_goal_file = False

    try:
        if handoff_cfg.get("write_files"):
            try:
                raw_goal_text = str(goal or "")
                goal_art = write_handoff_artifact(
                    root,
                    sid,
                    "goal.md",
                    raw_goal_text,
                    max_bytes=int(handoff_cfg.get("artifact_max_bytes") or 524_288),
                )
                wrote_goal_file = True
                plan.setdefault("handoff_artifacts", {})["goal"] = goal_art
            except OrchestratorError as exc:
                if exc.code == "symlink_rejected":
                    raise
                handoff_warning = redact_secrets(str(exc))
                plan["handoff_warning"] = handoff_warning
            except OSError as exc:
                handoff_warning = redact_secrets(str(exc))
                plan["handoff_warning"] = handoff_warning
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
                note=f"Orchestrating: {sprint._clip_safe_text(clean_goal, 90)}",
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
                    auto_rescue=auto_rescue,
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
            # Hold lease during provision -> attach window so concurrent `bcb sprint clean` cannot reap it.
            lease_reg = locking.ProcessLeaseRegistry(bcb_dir / "leases.json")
            wt_lease = None
            try:
                wt_lease = lease_reg.acquire(wt_task_id, metadata={"role": verdict.role, "slug": lead_spec.name, "kind": "orchestrate_attach"})
            except locking.LeaseConflictError:
                wt_lease = None
            try:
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
            finally:
                if wt_lease is not None:
                    lease_reg.release(
                        wt_task_id,
                        owner_pid=wt_lease.pid,
                        owner_start_time=wt_lease.process_start_time,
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
            bot_owns=w1_owns if wave1["phase"] == "BUILD" and w1_owns else None,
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
            goal_artifact=goal_art,
        )
        if handoff_warning:
            final_plan["handoff_warning"] = handoff_warning
        final_plan["activated"] = True
        final_plan["sprint_state"] = sp_state
        final_plan["spawned_ephemeral_bots"] = spawned_ephemeral
        return final_plan
    except Exception:
        if wrote_goal_file and goal_art is not None:
            try:
                gp = Path(goal_art["path"])
                if gp.is_file() and not gp.is_symlink():
                    gp.unlink()
                if gp.parent.is_dir() and not any(gp.parent.iterdir()):
                    gp.parent.rmdir()
            except OSError:
                pass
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
    secret_specs_literal = repr(
        [(pat.pattern, int(pat.flags)) for _, pat in _LINTER_SECRET_PATTERNS]
    )

    script = f'''"""Auto-generated Better Call Bot v1.12.0 Antigravity Concurrent Wave Workflow.

Run via Antigravity `run_workflow(ScriptPath=..., Cwd=PLAN["repo_path"], Description=...)`.
All bots within each wave execute concurrently via `parallel(items, fn)`.
Includes 2-Layer Watchdog + strictly bounded 1-Shot Auto-Rescue (`max_auto_rescues_per_bot = 1`).
"""

import fnmatch
import json
import os
from pathlib import Path
import posixpath
import re
import subprocess
import tempfile
import time

PLAN = json.loads({plan_literal})
REPO = PLAN["repo_path"]
SPRINT_ID = PLAN["sprint_id"]
WORKTREE = PLAN.get("worktree_path") or REPO
BCB_CMD = list(PLAN.get("bcb_cli_argv") or ["bcb"])
WAVES = list(PLAN.get("waves") or [])
MAX_AUDIT_LOOPS = int(PLAN.get("max_audit_loops") or 3)
AUTO_RESCUE_ENABLED = bool(PLAN.get("auto_rescue_enabled", True))
MAX_AUTO_RESCUES_PER_BOT = 1
HANDOFF_CFG = dict(PLAN.get("handoff_config") or {{}})
HANDOFF_WRITE_FILES = bool(HANDOFF_CFG.get("write_files", False))
HANDOFF_MAX_BYTES = int(HANDOFF_CFG.get("artifact_max_bytes") or 524288)
CONTRACT_MAX_BYTES = int(HANDOFF_CFG.get("contract_max_bytes") or 4096)
FINDINGS_MAX_CHARS = int(HANDOFF_CFG.get("findings_max_chars") or 12000)
RESCUE_FINDINGS_MAX_CHARS = int(HANDOFF_CFG.get("rescue_findings_max_chars") or 8000)
RESCUE_EXTRA_MAX_CHARS = int(HANDOFF_CFG.get("rescue_extra_max_chars") or 8500)
VISUAL_QA_ENABLED = bool(PLAN.get("visual_qa_enabled", False))

_SECRET_PATTERNS = tuple(re.compile(pat, flags) for pat, flags in {secret_specs_literal})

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


_ANSI_CSI_RE = re.compile(
    r"(?:\\x1b\\[|\\x9b)[0-?]*[ -/]*[@-~]"
    r"|\\x1b\\][^\\x07\\x1b\\r\\n]*(?:\\x07|\\x1b\\\\|\\r?\\n)?"
    r"|\\x9d[^\\x9c\\x07\\r\\n]*(?:\\x9c|\\x07|\\r?\\n)?"
    r"|(?:\\x1bP|\\x90)[^\\x1b\\x9c]*(?:\\x1b\\\\|\\x9c)?"
    r"|\\x1b[()*+][ -~]"
)


def _clip_no_split_tag(text, cap):
    if cap <= 0:
        return ""
    if len(text) <= cap:
        return text
    out = text[:cap]
    m = re.search(r"\\[R(?:E(?:D(?:A(?:C(?:T(?:E(?:D(?::[^\\]]*)?)?)?)?)?)?)?)?$", out)
    if m:
        return out[: m.start()].rstrip()
    if out.endswith("[") and text[cap:].startswith("REDACTED"):
        return out[:-1].rstrip()
    return out.rstrip()


def _clip_utf8_bytes_no_split_tag(text, max_bytes):
    if max_bytes <= 0:
        return ""
    raw_b = text.encode("utf-8")
    if len(raw_b) <= max_bytes:
        return text
    decoded = raw_b[:max_bytes].decode("utf-8", errors="ignore")
    m = re.search(r"\\[R(?:E(?:D(?:A(?:C(?:T(?:E(?:D(?::[^\\]]*)?)?)?)?)?)?)?)?$", decoded)
    if m:
        return decoded[: m.start()].rstrip()
    if decoded.endswith("[") and text[len(decoded):].startswith("REDACTED"):
        return decoded[:-1].rstrip()
    return decoded.rstrip()


def _redact_text(text):
    raw = str(text or "")
    if _ANSI_CSI_RE.search(raw):
        stripped_chars = []
        orig_map = []
        pos = 0
        for em in _ANSI_CSI_RE.finditer(raw):
            for i in range(pos, em.start()):
                stripped_chars.append(raw[i])
                orig_map.append(i)
            pos = em.end()
        for i in range(pos, len(raw)):
            stripped_chars.append(raw[i])
            orig_map.append(i)
        stripped = "".join(stripped_chars)
        repls = []
        for pat in _SECRET_PATTERNS:
            for sm in pat.finditer(stripped):
                if sm.end() <= sm.start():
                    continue
                repls.append((orig_map[sm.start()], orig_map[sm.end() - 1] + 1, "[REDACTED]"))
        if repls:
            repls.sort(key=lambda item: (item[0], -(item[1] - item[0])))
            merged = []
            cursor = 0
            for s_idx, e_idx, tag in repls:
                if s_idx < cursor:
                    continue
                merged.append(raw[cursor:s_idx])
                merged.append(tag)
                cursor = e_idx
            merged.append(raw[cursor:])
            raw = "".join(merged)
        raw = _ANSI_CSI_RE.sub(" ", raw)
    out = "".join(
        " " if ((ord(ch) < 32 and ch != "\\n") or ord(ch) == 127 or ch in ("\\u2028", "\\u2029")) else ch
        for ch in raw
    )
    for pat in _SECRET_PATTERNS:
        out = pat.sub("[REDACTED]", out)
    return out


def _write_handoff_file(filename, content):
    if not HANDOFF_WRITE_FILES:
        return None
    if not re.match(r"\\A(?:goal\\.md|contract\\.json|audit_round_(?:[1-9]|[1-9][0-9])_findings\\.json|rescue_[A-Za-z0-9._-]{{1,64}}\\.md)\\Z", str(filename or "")):
        return None
    if isinstance(HANDOFF_MAX_BYTES, bool) or not isinstance(HANDOFF_MAX_BYTES, int) or HANDOFF_MAX_BYTES < 256:
        report["handoff_warning"] = "invalid_max_bytes"
        return None
    try:
        root_real = Path(os.path.realpath(REPO))
        bcb_dir = root_real / ".bcb"
        runs_root = bcb_dir / "runs"
        sprint_dir = runs_root / SPRINT_ID
        target = sprint_dir / filename
        red = _redact_text(str(content or ""))
        enc = red.encode("utf-8")
        cap = HANDOFF_MAX_BYTES
        if len(enc) > cap:
            if filename.endswith(".json"):
                lo, hi = 0, min(len(red), cap)
                best_payload = json.dumps({{"truncated_at_bytes": True, "max_bytes": cap, "preview": ""}}, indent=2)
                while lo <= hi:
                    mid = (lo + hi) // 2
                    cand_head = _clip_no_split_tag(red, mid)
                    cand_json = json.dumps({{"truncated_at_bytes": True, "max_bytes": cap, "preview": cand_head}}, indent=2)
                    if len(cand_json.encode("utf-8")) <= cap:
                        best_payload = cand_json
                        lo = mid + 1
                    else:
                        hi = mid - 1
                red = best_payload
            else:
                header = f"<!-- truncated_at_bytes: true (max_bytes={{cap}}) -->\\n"
                body_budget = max(0, cap - len(header.encode("utf-8")) - 1)
                head = _clip_utf8_bytes_no_split_tag(red, body_budget).rstrip()
                red = f"{{header}}{{head}}\\n"
            enc = red.encode("utf-8")
        use_dir_fd = (
            hasattr(os, "O_NOFOLLOW")
            and os.open in getattr(os, "supports_dir_fd", set())
            and os.rename in getattr(os, "supports_dir_fd", set())
            and os.stat in getattr(os, "supports_dir_fd", set())
            and os.stat in getattr(os, "supports_follow_symlinks", set())
        )
        if use_dir_fd:
            def _mkdir_open(pfd, nm, mode=0o700):
                fl = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
                try:
                    cfd = os.open(nm, fl, dir_fd=pfd)
                except FileNotFoundError:
                    try:
                        os.mkdir(nm, mode, dir_fd=pfd)
                    except FileExistsError:
                        pass
                    cfd = os.open(nm, fl, dir_fd=pfd)
                if hasattr(os, "fchmod"):
                    try:
                        os.fchmod(cfd, mode)
                    except OSError:
                        pass
                return cfd
            rfd = os.open(str(root_real), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            bfd = ufd = sfd = -1
            import uuid as _uuid_mod
            tmp_leaf = f".bcb-ho-{{_uuid_mod.uuid4().hex[:12]}}.tmp"
            try:
                bfd = _mkdir_open(rfd, ".bcb", 0o755)
                ufd = _mkdir_open(bfd, "runs", 0o700)
                sfd = _mkdir_open(ufd, SPRINT_ID, 0o700)
                if Path(os.path.realpath(runs_root)) != root_real / ".bcb" / "runs":
                    report["handoff_warning"] = "symlink_rejected"
                    return None
                try:
                    import stat as _st_mod
                    if _st_mod.S_ISLNK(os.stat(filename, dir_fd=sfd, follow_symlinks=False).st_mode):
                        report["handoff_warning"] = "symlink_rejected"
                        return None
                except FileNotFoundError:
                    pass
                ofd = os.open(tmp_leaf, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=sfd)
                try:
                    with os.fdopen(ofd, "wb") as fh:
                        fh.write(enc)
                        fh.flush()
                        os.fsync(fh.fileno())
                    os.replace(tmp_leaf, filename, src_dir_fd=sfd, dst_dir_fd=sfd)
                except Exception:
                    try:
                        os.unlink(tmp_leaf, dir_fd=sfd)
                    except OSError:
                        pass
                    raise
            finally:
                for _fd_i in (sfd, ufd, bfd, rfd):
                    if _fd_i >= 0:
                        try:
                            os.close(_fd_i)
                        except OSError:
                            pass
            return str(target)
        if bcb_dir.is_symlink() or runs_root.is_symlink() or sprint_dir.is_symlink() or target.is_symlink():
            report["handoff_warning"] = "symlink_rejected"
            return None
        bcb_dir.mkdir(parents=True, exist_ok=True)
        runs_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        sprint_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        if Path(os.path.realpath(runs_root)) != root_real / ".bcb" / "runs":
            report["handoff_warning"] = "symlink_rejected"
            return None
        fd, tmp_name = tempfile.mkstemp(prefix=".bcb-ho-", suffix=".tmp", dir=str(sprint_dir))
        try:
            if hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(enc)
                fh.flush()
                os.fsync(fh.fileno())
            if bcb_dir.is_symlink() or runs_root.is_symlink() or sprint_dir.is_symlink() or target.is_symlink() or Path(os.path.realpath(runs_root)) != root_real / ".bcb" / "runs":
                os.unlink(tmp_name)
                report["handoff_warning"] = "symlink_rejected"
                return None
            os.replace(tmp_name, target)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        return str(target)
    except Exception as exc:
        report["handoff_warning"] = _clean_field(str(exc), max_len=240)
        return None


def _strip_rel(raw):
    s = str(raw or "").replace("\\\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s


def _run_bcb(sub_args, timeout_s=180):
    try:
        proc = subprocess.run(
            BCB_CMD + list(sub_args),
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=timeout_s,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        err_msg = _clean_field(str(exc), max_len=240)
        return 124, {{"ok": False, "error": "bcb_timeout_or_os_error", "detail": err_msg}}, err_msg
    parsed = None
    raw_out = proc.stdout.strip() or proc.stderr.strip()
    if raw_out:
        try:
            parsed = json.loads(raw_out)
        except json.JSONDecodeError:
            parsed = {{"raw": _clean_field(raw_out, max_len=1000)}}
    return proc.returncode, parsed, _clean_field(proc.stderr, max_len=1000)


def _has_traversal_segment(raw):
    s = str(raw or "").strip().replace("\\\\", "/")
    if not s:
        return False
    if any(seg == ".." for seg in s.split("/")):
        return True
    stripped = s.lstrip("/")
    if not stripped:
        return False
    norm = posixpath.normpath(stripped)
    return norm == ".." or norm.startswith("../")


def _normalize_finding_path(raw_path):
    s = str(raw_path or "").strip().replace("\\\\", "/")
    # Strip trailing :line or :line:col suffix
    s = re.sub(r":\\d+(?::\\d+)?$", "", s)
    wt_real = os.path.realpath(WORKTREE).replace("\\\\", "/").rstrip("/")
    rp_real = os.path.realpath(REPO).replace("\\\\", "/").rstrip("/")
    for prefix in (
        WORKTREE.replace("\\\\", "/").rstrip("/") + "/",
        wt_real + "/",
        REPO.replace("\\\\", "/").rstrip("/") + "/",
        rp_real + "/",
    ):
        if prefix != "/" and s.startswith(prefix):
            s = s[len(prefix):]
            break
    s = _strip_rel(s).lstrip("/")
    if not s:
        return ""
    if any(seg == ".." for seg in s.split("/")):
        return s.lower()
    norm = posixpath.normpath(s)
    if norm in ("", "."):
        return ""
    return norm.lower()


def _dedup_file_key(raw_path):
    s = str(raw_path or "").strip().replace("\\\\", "/")
    wt_real = os.path.realpath(WORKTREE).replace("\\\\", "/").rstrip("/")
    rp_real = os.path.realpath(REPO).replace("\\\\", "/").rstrip("/")
    for prefix in (
        WORKTREE.replace("\\\\", "/").rstrip("/") + "/",
        wt_real + "/",
        REPO.replace("\\\\", "/").rstrip("/") + "/",
        rp_real + "/",
    ):
        if prefix != "/" and s.startswith(prefix):
            s = s[len(prefix):]
            break
    s = _strip_rel(s).lstrip("/")
    if not s:
        return ""
    if any(seg == ".." for seg in s.split("/")):
        return s
    m = re.match(r"^(.*?)(:\\d+(?::\\d+)?)$", s)
    if m:
        base_p, line_sfx = m.group(1), m.group(2)
        norm = posixpath.normpath(base_p)
        return "" if norm in ("", ".") else norm + line_sfx
    norm = posixpath.normpath(s)
    return "" if norm in ("", ".") else norm


def _match_segments(path_segs, pat_segs):
    np_len, nq_len = len(path_segs), len(pat_segs)
    dp = [[False] * (nq_len + 1) for _ in range(np_len + 1)]
    dp[np_len][nq_len] = True
    for j in range(nq_len - 1, -1, -1):
        if pat_segs[j] == "**":
            dp[np_len][j] = dp[np_len][j + 1]
    for i in range(np_len - 1, -1, -1):
        for j in range(nq_len - 1, -1, -1):
            if pat_segs[j] == "**":
                dp[i][j] = dp[i][j + 1] or dp[i + 1][j]
            elif fnmatch.fnmatchcase(path_segs[i], pat_segs[j]):
                dp[i][j] = dp[i + 1][j + 1]
    return dp[0][0]


def _matches_any(rel_path, patterns):
    if _has_traversal_segment(rel_path):
        return False
    norm = _normalize_finding_path(rel_path)
    if not norm or _has_traversal_segment(norm):
        return False
    path_segs = tuple(norm.split("/"))
    for pat in patterns or []:
        raw_p = str(pat or "").strip().replace("\\\\", "/")
        if not raw_p or _has_traversal_segment(raw_p):
            continue
        had_slash = raw_p.endswith("/")
        p = _normalize_finding_path(raw_p)
        if not p or _has_traversal_segment(p):
            continue
        if had_slash:
            p = f"{{p}}/**"
        pat_segs = tuple(p.split("/"))
        if _match_segments(path_segs, pat_segs):
            return True
        if not any(ch in "*?[" for ch in p) and _match_segments(path_segs, (*pat_segs, "**")):
            return True
    return False


_NAMED_TEST_EXTS = (".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".go", ".rs")
_TEST_CONFIG_NAMES = {{"conftest.py", "pytest.ini", "tox.ini", "setup.cfg", "vitest.config.ts", "vitest.config.js", "jest.config.js", "jest.config.ts"}}


def _is_named_test_file(rel_path):
    if _has_traversal_segment(rel_path):
        return False
    norm = _normalize_finding_path(rel_path)
    if not norm or _has_traversal_segment(norm):
        return False
    p = Path(norm)
    name = p.name.lower()
    if name in _TEST_CONFIG_NAMES:
        return False
    if p.suffix.lower() not in _NAMED_TEST_EXTS:
        return False
    if ".test." in name or ".spec." in name:
        return True
    if name.startswith("test_") or name.endswith(("_test.py", "_test.go", "_test.rs", "_test.js", "_test.ts", "_test.mjs", "_test.cjs")):
        return True
    return False


def _snapshot_worktree_hash(wt_path):
    rc, data, err = _run_bcb([
        "watchdog", "check",
        "--repo", REPO,
        "--worktree", wt_path,
        "--snapshot-only",
        "--json",
    ])
    if rc != 0 or not isinstance(data, dict) or not data.get("snapshot_hash"):
        raise RuntimeError(f"Failed to compute worktree snapshot hash (rc={{rc}}): {{err or data}}")
    return str(data["snapshot_hash"])


def _discover_new_tests(wt_path):
    git_base = [
        "git",
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "core.fsmonitor=false",
        "--no-optional-locks",
    ]
    def _safe_git(cmd, timeout_s=30):
        try:
            return subprocess.run(
                cmd,
                capture_output=True,
                stdin=subprocess.DEVNULL,
                timeout=timeout_s,
                check=False,
            )
        except (subprocess.TimeoutExpired, OSError):
            return None

    base_sha = "HEAD"
    p_head = _safe_git([*git_base, "-C", REPO, "rev-parse", "HEAD"], 15)
    if p_head is not None and p_head.returncode == 0 and p_head.stdout.strip():
        main_head = p_head.stdout.decode("utf-8", errors="ignore").strip()
        p_mb = _safe_git([*git_base, "-C", wt_path, "merge-base", main_head, "HEAD"], 15)
        base_sha = (
            p_mb.stdout.decode("utf-8", errors="ignore").strip()
            if p_mb is not None and p_mb.returncode == 0 and p_mb.stdout.strip()
            else main_head
        )

    candidates = []
    p1 = _safe_git([*git_base, "-C", wt_path, "status", "--porcelain=v1", "-z", "--untracked-files=all"], 30)
    if p1 is not None and p1.returncode == 0 and p1.stdout:
        tokens = p1.stdout.decode("utf-8", errors="ignore").split("\\x00")
        i = 0
        while i < len(tokens):
            entry = tokens[i]
            i += 1
            if len(entry) < 4:
                continue
            code = entry[:2]
            path = _strip_rel(entry[3:])
            if code[0] in ("R", "C") or code[1] in ("R", "C"):
                i += 1  # Skip secondary NUL path for rename/copy
            if code in ("??", "A ", "AM") and path:
                candidates.append(path)

    p2 = _safe_git([*git_base, "-C", wt_path, "diff", "--name-status", "-z", "--no-renames", "--diff-filter=A", base_sha], 30)
    if p2 is not None and p2.returncode == 0 and p2.stdout:
        d_tokens = p2.stdout.decode("utf-8", errors="ignore").split("\\x00")
        j = 0
        while j + 1 < len(d_tokens):
            st = d_tokens[j]
            rel = _strip_rel(d_tokens[j + 1])
            j += 2
            if st.startswith("A") and rel:
                candidates.append(rel)

    wt_root = Path(wt_path)
    wt_real = os.path.realpath(wt_root)
    pre_filtered = []
    for path in dict.fromkeys(candidates):
        if (
            not path
            or path.startswith(("-", "/"))
            or ".." in path.split("/")
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in path)
            or not _is_named_test_file(path)
        ):
            continue
        full = wt_root / path
        if full.is_symlink() or not full.is_file():
            continue
        try:
            Path(os.path.realpath(full)).relative_to(wt_real)
        except ValueError:
            continue
        pre_filtered.append(path)

    if not pre_filtered:
        return []

    p_ls = _safe_git([*git_base, "-C", wt_path, "ls-tree", "-r", "--name-only", "-z", base_sha, "--", *pre_filtered], 30)
    if p_ls is None or p_ls.returncode != 0:
        return []
    base_paths = {{
        _strip_rel(p)
        for p in p_ls.stdout.decode("utf-8", errors="ignore").split("\\x00")
        if _strip_rel(p)
    }}
    return sorted(p for p in pre_filtered if p not in base_paths)


async def _run_worker(worker, schema, extra_prompt="", model_override=None, role_override=None):
    started_at = time.time()
    prompt = worker["worker_prompt"]
    if extra_prompt:
        prompt = prompt + "\\n\\n" + extra_prompt
    res = await agent(
        prompt=prompt,
        schema=schema,
        role=role_override or f"{{worker['bot']}} ({{worker['department']}})",
        type_name="self",
        workspace="inherit",
        model=model_override or worker.get("antigravity_workflow_model") or "inherit",
    )
    ended_at = time.time()
    return {{
        "bot": worker["bot"],
        "started_at": round(started_at, 3),
        "ended_at": round(ended_at, 3),
        "result": res,
    }}


def _single_line_redacted(text, max_len):
    return _clean_field(text, max_len=max_len)


def _mark_bot_stuck(bot_name, reason, *, rescue_attempted=False, failure_sig="auto_rescue_exhausted"):
    safe_note = _single_line_redacted(reason, 140) or "Worker marked STUCK"
    safe_sig = _single_line_redacted(failure_sig, 80) or "auto_rescue_exhausted"
    cmd = [
        "stage", bot_name, "stuck",
        "--repo", REPO,
        "--task-id", SPRINT_ID,
        "--note", safe_note,
        "--failure-sig", safe_sig,
        "--json",
    ]
    if rescue_attempted:
        cmd.append("--rescue-attempted")
    rc, _, err = _run_bcb(cmd)
    if rc != 0:
        report.setdefault("stuck_mark_errors", []).append({{"bot": bot_name, "rc": rc, "stderr": _clean_field(err, max_len=240)}})


def _abort_sprint(reason):
    safe_note = _single_line_redacted(reason, 120) or "Sprint aborted"
    rc, _, err = _run_bcb([
        "sprint", "abort", SPRINT_ID,
        "--repo", REPO,
        "--note", safe_note,
        "--auto-stage", "--json",
    ])
    report["abort_rc"] = rc
    if rc != 0:
        report["abort_stderr"] = _clean_field(err, max_len=240)
    if WORKTREE:
        report["cleanup_hint"] = (
            f"Inspect preserved worktree at {{WORKTREE}}, or run "
            f"'bcb sprint clean --repo {{REPO}} --json' to remove aborted worktree & caches."
        )


_SEV_RANK = {{"critical": 0, "high": 1, "medium": 2, "low": 3}}


def _redact_obj(obj):
    if isinstance(obj, str):
        return _redact_text(obj)
    if isinstance(obj, dict):
        return {{_redact_text(str(k)): _redact_obj(v) for k, v in obj.items()}}
    if isinstance(obj, (list, tuple)):
        return [_redact_obj(v) for v in obj]
    return obj


def _clean_field(raw, max_len=1200):
    if not isinstance(raw, str):
        raw = "" if raw is None else str(raw)
    red = _redact_text(raw)
    cleaned = "".join(
        " " if (ord(ch) < 32 or ord(ch) == 127 or ch in ("\\u2028", "\\u2029")) else ch
        for ch in red
    )
    return _clip_no_split_tag(" ".join(cleaned.split()).strip(), max_len)


def _normalize_and_dedup_findings(findings):
    items = []
    for raw in findings or []:
        if not isinstance(raw, dict):
            continue
        raw_sev = raw.get("severity")
        sev = raw_sev.strip().lower() if isinstance(raw_sev, str) and raw_sev.strip() else "medium"
        if sev not in _SEV_RANK:
            sev = "medium"
        raw_file_pre = _clean_field(raw.get("file"), max_len=1024)
        dedup_file = _dedup_file_key(raw_file_pre)
        display_file = _clip_no_split_tag(dedup_file if dedup_file else raw_file_pre, 240)
        detail = _clean_field(raw.get("detail"), max_len=4000)
        fix_hint = _clean_field(raw.get("fix_hint"), max_len=2000)
        auds = set()
        single_aud = raw.get("auditor")
        if isinstance(single_aud, str) and single_aud.strip():
            ca = _clean_field(single_aud, max_len=64)
            if ca:
                auds.add(ca)
        multi_aud = raw.get("auditors")
        if isinstance(multi_aud, (list, tuple)):
            for a in multi_aud[:64]:
                if isinstance(a, str) and a.strip():
                    ca = _clean_field(a, max_len=64)
                    if ca:
                        auds.add(ca)
        items.append((sev, dedup_file, display_file, detail, fix_hint, auds))
    items.sort(key=lambda t: (_SEV_RANK.get(t[0], 4), t[1], t[3].lower()))
    deduped = []
    by_key = {{}}
    aud_sets = {{}}
    for sev, dedup_file, display_file, detail, fix_hint, auds in items:
        key = (dedup_file, detail.lower())
        existing = by_key.get(key)
        if existing is not None:
            if auds:
                aud_sets[key].update(auds)
            if fix_hint and not existing.get("fix_hint"):
                existing["fix_hint"] = fix_hint
            continue
        entry = {{"severity": sev, "file": display_file, "detail": detail}}
        if fix_hint:
            entry["fix_hint"] = fix_hint
        by_key[key] = entry
        aud_sets[key] = set(auds)
        deduped.append((key, entry))
    out = []
    for key, entry in deduped:
        aset = aud_sets[key]
        if aset:
            entry["auditors"] = sorted(aset)
        out.append(entry)
    return out


def _format_fix_findings(findings, max_chars=12000):
    deduped = _normalize_and_dedup_findings(findings)
    if not deduped:
        return "(none)"
    total = len(deduped)
    raw_lines = []
    for idx, entry in enumerate(deduped, 1):
        sev = entry["severity"]
        fpath = _clean_field(entry.get("file"), max_len=240)
        detail = entry.get("detail") or ""
        fix_hint = entry.get("fix_hint") or ""
        auds = entry.get("auditors") or []
        if len(auds) >= 2:
            shown = ", ".join(auds[:4])
            more = f", +{{len(auds) - 4}} more" if len(auds) > 4 else ""
            aud_tag = f" ({{len(auds)}} auditors: {{shown}}{{more}})"
        else:
            aud_tag = ""
        prefix = f"[{{idx}}/{{total}}] [{{sev.upper()}}] {{fpath}}{{aud_tag}}: "
        hint_sfx = f" | Fix: {{fix_hint}}" if fix_hint else ""
        raw_lines.append((prefix, detail, hint_sfx))
    full_joined = "\\n".join(p + d + h for p, d, h in raw_lines)
    if len(full_joined) <= max_chars:
        return full_joined
    # Allocate budget fairly using water-filling so short items return unused chars to long critical items.
    sep_overhead = max(0, total - 1)
    budget = max(total, max_chars - sep_overhead)
    lengths = [len(p) + len(d) + len(h) for p, d, h in raw_lines]
    caps = [0] * total
    remaining_idxs = list(range(total))
    rem_budget = budget
    while remaining_idxs:
        share = rem_budget // len(remaining_idxs)
        fitted = [i for i in remaining_idxs if lengths[i] <= share]
        if not fitted:
            for i in remaining_idxs:
                caps[i] = share
            break
        for i in fitted:
            caps[i] = lengths[i]
            rem_budget -= lengths[i]
        remaining_idxs = [i for i in remaining_idxs if lengths[i] > share]
    lines = []
    for (prefix, detail, hint_sfx), cap in zip(raw_lines, caps):
        if len(prefix) + len(detail) + len(hint_sfx) <= cap:
            lines.append(prefix + detail + hint_sfx)
            continue
        if cap <= len(prefix):
            lines.append(_clip_no_split_tag(prefix, max(1, cap)))
            continue
        avail = cap - len(prefix)
        if hint_sfx and avail > 36:
            h_body = hint_sfx[len(" | Fix: "):]
            h_reserve = min(max(20, avail // 2), len(hint_sfx))
            d_budget = max(1, avail - h_reserve)
        else:
            h_body = ""
            d_budget = avail
        if len(detail) <= d_budget:
            d_txt = detail
        elif d_budget <= 3:
            d_txt = _clip_no_split_tag(detail, max(1, d_budget))
        else:
            d_txt = _clip_no_split_tag(detail, d_budget - 3) + "..."
        rem = avail - len(d_txt)
        h_txt = ""
        if hint_sfx:
            if len(hint_sfx) <= rem:
                h_txt = hint_sfx
            elif rem >= 20:
                h_allow = max(1, rem - len(" | Fix: ") - 3)
                h_txt = " | Fix: " + _clip_no_split_tag(h_body, h_allow) + ("..." if len(h_body) > h_allow else "")
        lines.append(_clip_no_split_tag(prefix + d_txt + h_txt, cap))
    return _clip_no_split_tag("\\n".join(lines), max_chars)


def _merge_run_files(prev_run, rescue_run):
    if not isinstance(rescue_run, dict):
        return rescue_run
    prev_res = prev_run.get("result") if isinstance(prev_run, dict) else None
    resc_res = rescue_run.get("result")
    if not isinstance(resc_res, dict):
        return rescue_run
    merged_files = []
    seen_files = set()
    for src in (prev_res, resc_res):
        fm = src.get("files_modified") if isinstance(src, dict) else None
        if isinstance(fm, list):
            for mf in fm:
                if isinstance(mf, str) and mf not in seen_files:
                    seen_files.add(mf)
                    merged_files.append(mf)
    new_resc = dict(rescue_run)
    new_resc["result"] = {{**resc_res, "files_modified": merged_files}}
    return new_resc


def _safe_rel_audit_paths(raw_paths, max_items=50):
    # Fail closed (return []) if ANY changed file cannot be represented safely/completely in the delta prompt,
    # so Wave 2 automatically falls back to a full audit instead of creating a silent blindspot.
    if not isinstance(raw_paths, list):
        return []
    out = []
    seen = set()
    for raw_p in raw_paths:
        if not isinstance(raw_p, str):
            return []
        if not raw_p or raw_p != raw_p.strip():
            return []
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_p):
            return []
        if any(ch in raw_p for ch in ("`", ";", ",", "\\n", "\\r")):
            return []
        if any(ch.isspace() for ch in raw_p):
            return []
        cleaned = _strip_rel(raw_p.replace("\\\\", "/"))
        if not cleaned or cleaned.startswith("/") or ".." in cleaned.split("/"):
            return []
        norm = posixpath.normpath(cleaned)
        if not norm or norm in (".", "..") or norm.startswith("/") or ".." in norm.split("/"):
            return []
        cnorm = _clean_field(norm, max_len=200)
        if not cnorm or cnorm != norm:
            return []
        if cnorm not in seen:
            seen.add(cnorm)
            out.append(cnorm)
            if len(out) > max_items:
                return []
    return out


rescue_counts = {{}}

report = {{
    "ok": True,
    "sprint_id": SPRINT_ID,
    "repo_path": REPO,
    "worktree_path": WORKTREE,
    "waves_executed": [],
    "auto_rescues": [],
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
        cf_safe = _redact_obj(cf_res)
        cf_path = _write_handoff_file("contract.json", json.dumps(cf_safe, indent=2))
        cf_header = "LOCKED WAVE 0.5 INTERFACE CONTRACT (FOLLOW STRICTLY — ZERO DUPLICATE OR SPLIT-BRAIN IMPLEMENTATIONS):\\n"
        if cf_path:
            cf_header += f"Full uncut contract file: `{{cf_path}}`\\n"
        max_cf_bytes = max(512, min(4096, CONTRACT_MAX_BYTES) - len(cf_header.encode("utf-8")))
        cf_pretty = json.dumps(cf_safe, indent=2)
        if len(cf_pretty.encode("utf-8")) > max_cf_bytes:
            cf_pretty = json.dumps(cf_safe, separators=(",", ":"))
        if len(cf_pretty.encode("utf-8")) > max_cf_bytes:
            cf_bullets = []
            for ck, cv in cf_safe.items():
                cf_bullets.append(f"- {{ck}}: {{_clip_no_split_tag(str(cv), 600)}}")
            cf_pretty = "\\n".join(cf_bullets)
        contract_block = cf_header + _clip_utf8_bytes_no_split_tag(cf_pretty, max_cf_bytes)


async def _attempt_auto_rescue(worker, trigger_reason, diagnostics, extra_context="", max_extra_chars=RESCUE_EXTRA_MAX_CHARS):
    bot_name = worker["bot"]
    if not AUTO_RESCUE_ENABLED or rescue_counts.get(bot_name, 0) >= MAX_AUTO_RESCUES_PER_BOT:
        return None
    rescue_counts[bot_name] = rescue_counts.get(bot_name, 0) + 1
    rp = worker.get("rescue_plan") or {{}}
    rescue_bot = str(rp.get("rescue_bot") or bot_name)
    wf_model = str(rp.get("workflow_model") or "pro")
    strategy = str(rp.get("strategy") or "effort_bump")
    safe_reason = _clip_no_split_tag(_redact_text(str(trigger_reason or "")), 240)
    safe_diag = _clip_no_split_tag(_redact_text(str(diagnostics or "")), 3000)
    safe_extra = (
        _clip_no_split_tag(_redact_text(str(extra_context)), max_extra_chars)
        if extra_context
        else ""
    )
    rescue_file = _write_handoff_file(
        f"rescue_{{re.sub(r'[^A-Za-z0-9._-]+', '_', str(bot_name))[:48]}}.md",
        f"# Auto-Rescue Context ({{bot_name}})\\n\\nReason: {{trigger_reason}}\\n\\n## Diagnostics\\n{{diagnostics}}\\n\\n## Extra Context\\n{{extra_context}}\\n",
    )
    rescue_ptr = f"Full uncut rescue context file: `{{rescue_file}}`\\n" if rescue_file else ""
    handoff_note = ""
    if rescue_bot != bot_name:
        handoff_note = (
            f"\\nIDENTITY OVERRIDE (bug_hunter_handoff): Act as `{{rescue_bot}}` (taking over `{{bot_name}}`'s owned files). "
            f"Use `--bot {{rescue_bot}}` for `bcb sprint checkin` and `bcb stage {{rescue_bot}} ...`, NOT `{{bot_name}}`.\\n"
        )
    rescue_prompt = (
        (contract_block + "\\n\\n" if contract_block else "")
        + f"AUTO-RESCUE PASS (1 OF 1 — STRICTLY BOUNDED | strategy={{strategy}} | rescue_bot={{rescue_bot}}):\\n"
        + f"Previous attempt for `{{bot_name}}` failed: {{safe_reason}}\\n"
        + rescue_ptr
        + f"Exact failure diagnostics (redacted):\\n{{safe_diag}}\\n"
        + handoff_note
        + (("\\n" + safe_extra) if safe_extra else "")
        + "\\nFix the root cause strictly inside your owned files, verify tests pass, and call `finish`."
    )
    phase(f"Auto-Rescue (1/1): {{bot_name}} -> {{rescue_bot}} [{{strategy}}]")
    log(f"Running bounded 1-shot auto-rescue for {{bot_name}} via {{rescue_bot}} (model={{wf_model}}, strategy={{strategy}})")
    rescue_fan_args = [
        "sprint", "fanout", SPRINT_ID, "--repo", REPO,
        "--phase", "BUILD", "--department", "build",
        "--note", _single_line_redacted(f"Auto-rescue (1/1) for {{bot_name}} via {{rescue_bot}}", 120),
        "--auto-stage", "--json",
    ]
    rescue_owns = [str(p) for p in (worker.get("owns") or []) if str(p).strip()]
    if rescue_owns:
        for own_pat in rescue_owns:
            rescue_fan_args.extend(["--bot-owns", f"{{rescue_bot}}={{own_pat}}"])
    else:
        rescue_fan_args.extend(["--bots", rescue_bot])
    rc_rfan, _, rfan_err = _run_bcb(rescue_fan_args)
    if rc_rfan != 0:
        report["auto_rescues"].append({{
            "failing_bot": bot_name,
            "rescue_bot": rescue_bot,
            "strategy": strategy,
            "workflow_model": wf_model,
            "reason": safe_reason,
            "ok": False,
            "fanout_error": _clean_field(rfan_err, max_len=240),
        }})
        return None
    # Only re-stage the bot actually executing the rescue to `worktree`; on handoff keep `bot_name` settled idle.
    stage_target = rescue_bot
    _run_bcb([
        "stage", stage_target, "worktree",
        "--repo", REPO,
        "--task-id", SPRINT_ID,
        "--rescue-attempted",
        "--note", _single_line_redacted(f"Auto-rescue (1/1): {{strategy}} for {{bot_name}} via {{rescue_bot}}", 120),
        "--json",
    ])
    eff_worker = worker
    if rescue_bot != bot_name:
        eff_worker = dict(worker)
        eff_worker["bot"] = rescue_bot
        eff_worker["worker_prompt"] = (
            str(worker.get("worker_prompt") or "")
            .replace(f"specialist `{{bot_name}}`", f"rescue specialist `{{rescue_bot}}` (for `{{bot_name}}`)")
            .replace(f"stage {{bot_name}} ", f"stage {{rescue_bot}} ")
            .replace(f"--bot {{bot_name}}", f"--bot {{rescue_bot}}")
        )
    rescue_run = await _run_worker(
        eff_worker,
        BUILD_RESULT_SCHEMA,
        extra_prompt=rescue_prompt,
        model_override=wf_model,
        role_override=f"{{rescue_bot}} (auto-rescue for {{bot_name}})",
    )
    rescue_run["owner_bot"] = bot_name
    rescue_run["executed_by"] = rescue_bot
    rescue_ok = isinstance(rescue_run.get("result"), dict) and rescue_run["result"].get("status") == "ok"
    report["auto_rescues"].append({{
        "failing_bot": bot_name,
        "rescue_bot": rescue_bot,
        "strategy": strategy,
        "workflow_model": wf_model,
        "reason": safe_reason,
        "ok": rescue_ok,
    }})
    return rescue_run


def _check_build_watchdog():
    return _run_bcb([
        "watchdog", "check",
        "--sprint", SPRINT_ID,
        "--repo", REPO,
        "--worktree", WORKTREE,
        "--department", "build",
        "--json",
    ])


phase(f"Wave 1: {{wave1['name']}}")
log(f"Launching {{len(wave1['workers'])}} concurrent bot(s): {{[w['bot'] for w in wave1['workers']]}}")
if wave1["phase"] == "BUILD":
    w1_schema = BUILD_RESULT_SCHEMA
elif wave1["phase"] in ("AUDIT", "TEST", "VALIDATE"):
    w1_schema = AUDIT_RESULT_SCHEMA
else:
    w1_schema = READONLY_RESULT_SCHEMA

w1_ro_snap_before = None
w1_ro_snap_error = None
if wave1["phase"] != "BUILD" and (Path(WORKTREE) / ".git").exists():
    try:
        w1_ro_snap_before = _snapshot_worktree_hash(WORKTREE)
    except Exception as exc:
        w1_ro_snap_error = _clean_field(str(exc), max_len=240)
if w1_ro_snap_error is not None:
    report["ok"] = False
    report["error"] = "readonly_snapshot_failed"
    report["watchdog_stderr"] = w1_ro_snap_error
    _abort_sprint("Pre-Wave-1 read-only snapshot failed")
    print(json.dumps(_redact_obj(report), indent=2))
    raise SystemExit(0)
w1_runs = await parallel(wave1["workers"], lambda w: _run_worker(w, w1_schema, extra_prompt=contract_block))
report["waves_executed"].append({{"wave": 1, "phase": wave1["phase"], "runs": w1_runs}})

if len(w1_runs) >= 2:
    starts = [r["started_at"] for r in w1_runs]
    ends = [r["ended_at"] for r in w1_runs]
    report["wave1_overlapped_concurrently"] = max(starts) < min(ends)
else:
    report["wave1_overlapped_concurrently"] = False

if wave1["phase"] == "BUILD":
    workers_by_bot = {{w["bot"]: w for w in wave1["workers"]}}
    lead_worker = workers_by_bot.get(PLAN["lead_bot"]) or wave1["workers"][0]
    w1_failed = []
    for idx, run in enumerate(w1_runs):
        res = run.get("result")
        if isinstance(res, dict) and res.get("status") == "ok":
            continue
        b_name = run["bot"]
        diag = json.dumps(res, indent=2) if isinstance(res, dict) else str(res)
        rescue_run = await _attempt_auto_rescue(
            workers_by_bot[b_name],
            "Wave 1 builder returned blocked or invalid result",
            diag,
        )
        if rescue_run is not None and isinstance(rescue_run.get("result"), dict) and rescue_run["result"].get("status") == "ok":
            w1_runs[idx] = _merge_run_files(w1_runs[idx], rescue_run)
        else:
            w1_failed.append(b_name)
            _mark_bot_stuck(
                b_name,
                f"Wave 1 build failed (rescue_attempted={{rescue_counts.get(b_name, 0) > 0}})",
                rescue_attempted=rescue_counts.get(b_name, 0) > 0,
                failure_sig="auto_rescue_exhausted" if rescue_counts.get(b_name, 0) > 0 else "wave1_builder_blocked",
            )

    def _find_per_builder_scope_violations(runs):
        new_test_set = {{_normalize_finding_path(t) for t in _discover_new_tests(WORKTREE)}}
        violations = []
        for idx, run in enumerate(runs):
            owner_key = run.get("owner_bot") or run["bot"]
            w = workers_by_bot.get(owner_key)
            if not w or not (w.get("owns") or []):
                continue
            owns_pats = w.get("owns") or []
            bad = []
            for raw_f in (run.get("result") or {{}}).get("files_modified") or []:
                nf = _normalize_finding_path(raw_f)
                if not nf:
                    continue
                if not _has_traversal_segment(raw_f) and nf in new_test_set:
                    continue
                if not _matches_any(raw_f, owns_pats):
                    bad.append(str(raw_f))
            if bad:
                violations.append((idx, w, bad))
        return violations

    async def _enforce_build_watchdog(runs, phase_label):
        per_builder_violations = _find_per_builder_scope_violations(runs)
        for v_idx, v_worker, bad_paths in per_builder_violations:
            v_payload = {{
                "ok": False,
                "gate": "watchdog_scope",
                "error": "scope_fence_violation",
                "bot": v_worker["bot"],
                "offending_paths": bad_paths,
                "allowed_patterns": list(v_worker.get("owns") or []),
            }}
            rescue_pb = await _attempt_auto_rescue(
                v_worker,
                f"Layer 1 Watchdog per-builder scope_fence_violation after {{phase_label}}",
                json.dumps(v_payload, indent=2),
                extra_context=f"Revert or remove edits to files outside your strict ownership: {{bad_paths}} and keep all edits inside {{v_worker.get('owns') or []}}.",
            )
            re_bad = bad_paths
            if rescue_pb is not None and isinstance(rescue_pb.get("result"), dict) and rescue_pb["result"].get("status") == "ok":
                report.setdefault("watchdog_rescue_runs", []).append(rescue_pb)
                runs[v_idx] = _merge_run_files(runs[v_idx], rescue_pb)
                re_violations = _find_per_builder_scope_violations([rescue_pb])
                re_bad = re_violations[0][2] if re_violations else []
            if re_bad:
                _mark_bot_stuck(
                    v_worker["bot"],
                    f"Watchdog scope_fence_violation: {{', '.join(re_bad)[:80]}}",
                    rescue_attempted=rescue_counts.get(v_worker["bot"], 0) > 0,
                    failure_sig="watchdog_scope_fence_violation",
                )
                return False, {{**v_payload, "offending_paths": re_bad}}, ""

        rc_wd, wd_data, wd_err = _check_build_watchdog()
        if rc_wd != 0 and isinstance(wd_data, dict) and wd_data.get("error") in ("scope_fence_violation", "diff_churn_exceeded"):
            err_kind = str(wd_data.get("error"))
            offending = list(wd_data.get("offending_paths") or [])
            culprit_w = workers_by_bot.get(runs[0].get("owner_bot") or runs[0]["bot"]) if len(runs) == 1 else lead_worker
            if culprit_w is None:
                culprit_w = lead_worker
            if offending:
                offending_norm = {{_normalize_finding_path(o) for o in offending}}
                for run in runs:
                    r_files = (run.get("result") or {{}}).get("files_modified") or []
                    if any(_normalize_finding_path(f) in offending_norm for f in r_files):
                        culprit_w = workers_by_bot.get(run.get("owner_bot") or run["bot"]) or culprit_w
                        break
            extra_ctx = (
                f"Revert or remove out-of-scope files: {{offending}} and keep all edits inside {{culprit_w.get('owns') or []}}."
                if err_kind == "scope_fence_violation"
                else "Trim the diff to stay within the configured file-count and LOC churn caps."
            )
            rescue_wd = await _attempt_auto_rescue(
                culprit_w,
                f"Layer 1 Watchdog {{err_kind}} after {{phase_label}}",
                json.dumps(wd_data, indent=2),
                extra_context=extra_ctx,
            )
            if rescue_wd is not None and isinstance(rescue_wd.get("result"), dict) and rescue_wd["result"].get("status") == "ok":
                report.setdefault("watchdog_rescue_runs", []).append(rescue_wd)
                post_pb = _find_per_builder_scope_violations([rescue_wd])
                if post_pb:
                    bad_after = post_pb[0][2]
                    _mark_bot_stuck(
                        culprit_w["bot"],
                        f"Watchdog scope_fence_violation: {{', '.join(bad_after)[:80]}}",
                        rescue_attempted=rescue_counts.get(culprit_w["bot"], 0) > 0,
                        failure_sig="watchdog_scope_fence_violation",
                    )
                    return False, {{
                        "ok": False,
                        "gate": "watchdog_scope",
                        "error": "scope_fence_violation",
                        "bot": culprit_w["bot"],
                        "offending_paths": bad_after,
                        "allowed_patterns": list(culprit_w.get("owns") or []),
                    }}, ""
                for r_idx, r_item in enumerate(runs):
                    if (r_item.get("owner_bot") or r_item.get("bot")) == culprit_w["bot"]:
                        runs[r_idx] = _merge_run_files(r_item, rescue_wd)
                        break
                rc_wd, wd_data, wd_err = _check_build_watchdog()
            if rc_wd != 0:
                post_err_kind = str((wd_data or {{}}).get("error") or err_kind)
                post_offending = list((wd_data or {{}}).get("offending_paths") or [])
                detail_snip = ", ".join(post_offending)[:80] if post_offending else post_err_kind
                _mark_bot_stuck(
                    culprit_w["bot"],
                    f"Watchdog {{post_err_kind}}: {{detail_snip}}",
                    rescue_attempted=rescue_counts.get(culprit_w["bot"], 0) > 0,
                    failure_sig=f"watchdog_{{post_err_kind}}",
                )
        return rc_wd == 0, wd_data, wd_err

    if w1_failed:
        report["ok"] = False
        report["error"] = "auto_rescue_exhausted" if any(rescue_counts.get(b, 0) > 0 for b in w1_failed) else "wave1_builder_blocked"
        report["blocked_bots"] = w1_failed
        _abort_sprint(f"Wave 1 blocked: {{','.join(w1_failed)}}")
    else:
        # Layer 1 Watchdog check after Wave 1 (per-builder owns cross-check + worktree union/churn)
        wd1_ok, wd1_data, wd1_err = await _enforce_build_watchdog(w1_runs, "Wave 1")
        if not wd1_ok:
            report["ok"] = False
            report["error"] = (wd1_data or {{}}).get("error") or "watchdog_check_failed"
            report["watchdog_result"] = wd1_data
            report["watchdog_stderr"] = wd1_err
            _abort_sprint("Post-Wave-1 Watchdog check failed")
        else:
            wave2 = WAVES[1] if len(WAVES) > 1 else None
            audit_clean = wave2 is None
            if wave2 is not None:
                prev_audit_file = None
                prev_fix_files = []
                prev_finding_count = 0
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

                    try:
                        pre_audit_snap = _snapshot_worktree_hash(WORKTREE)
                    except (RuntimeError, subprocess.SubprocessError, OSError) as exc:
                        report["ok"] = False
                        report["error"] = "watchdog_snapshot_failed"
                        report["detail"] = _clean_field(str(exc), max_len=400)
                        _abort_sprint("Pre-audit worktree snapshot failed")
                        break
                    audit_extra_parts = []
                    if contract_block:
                        audit_extra_parts.append(contract_block)
                    if round_idx > 1:
                        reaudit_lines = [
                            f"WAVE 2 RE-AUDIT CONTEXT (ROUND {{round_idx}} OF {{MAX_AUDIT_LOOPS}}):",
                        ]
                        if prev_audit_file and prev_fix_files:
                            safe_prev_file = _clean_field(prev_audit_file, max_len=300).replace("`", "")
                            shown_fixes = prev_fix_files[:25]
                            more_fixes = f" (+{{len(prev_fix_files) - 25}} more)" if len(prev_fix_files) > 25 else ""
                            reaudit_lines.append(
                                f"- Prior Round {{round_idx - 1}} blocking findings ({{prev_finding_count}} item(s)): `{{safe_prev_file}}`"
                            )
                            reaudit_lines.append(
                                f"- Worktree changed files (git-verified after Fix Loop Round {{round_idx - 1}}): {{', '.join(shown_fixes)}}{{more_fixes}}"
                            )
                            reaudit_lines.extend([
                                f"- Verify every Round {{round_idx - 1}} blocking finding is completely fixed and check changed files + direct callers/tests for regressions.",
                                "- Do NOT re-audit untouched files already cleared in earlier rounds unless impacted by the fix diff.",
                            ])
                        else:
                            if prev_audit_file:
                                safe_prev_file = _clean_field(prev_audit_file, max_len=300).replace("`", "")
                                reaudit_lines.append(
                                    f"- Prior Round {{round_idx - 1}} blocking findings ({{prev_finding_count}} item(s)): `{{safe_prev_file}}`"
                                )
                            reaudit_lines.append(
                                "- Full diff/findings handoff context is incomplete; perform a full audit of the worktree changes and verify regressions."
                            )
                        if round_idx >= MAX_AUDIT_LOOPS:
                            reaudit_lines.append(
                                "- FINAL ROUND CONVERGENCE RULE: Report real functional, security, crash, contract, data-integrity, performance, or newly introduced UX/accessibility regressions as critical/high/medium; log only minor pre-existing cosmetic/polish nits as low (non-blocking)."
                            )
                        audit_extra_parts.append("\\n".join(reaudit_lines))
                    audit_extra_prompt = "\\n\\n".join(audit_extra_parts)
                    report["audit_rounds_run"] = round_idx
                    phase(f"Wave 2: Concurrent Audit (Round {{round_idx}})")
                    log(f"Launching {{len(audit_bots)}} concurrent auditor(s): {{audit_bots}}")
                    w2_runs = await parallel(
                        wave2["workers"],
                        lambda w: _run_worker(w, AUDIT_RESULT_SCHEMA, extra_prompt=audit_extra_prompt),
                    )
                    report["waves_executed"].append({{"wave": 2, "round": round_idx, "phase": "AUDIT", "runs": w2_runs}})

                    rc_ro, ro_data, ro_err = _run_bcb([
                        "watchdog", "check",
                        "--repo", REPO,
                        "--worktree", WORKTREE,
                        "--department", "audit",
                        "--since-snapshot", pre_audit_snap,
                        "--json",
                    ])
                    if rc_ro != 0:
                        report["ok"] = False
                        report["error"] = (ro_data or {{}}).get("error") or "readonly_violation"
                        report["detail"] = f"Audit round {{round_idx}} mutated the shared worktree."
                        report["watchdog_result"] = ro_data
                        report["watchdog_stderr"] = ro_err
                        _abort_sprint("Audit wave violated read-only guard")
                        break

                    blocking = []
                    unclean_auditors = []
                    for run in w2_runs:
                        auditor_name = _clean_field(run.get("bot") or "", max_len=64)
                        res = run.get("result")
                        if not isinstance(res, dict):
                            unclean_auditors.append(auditor_name)
                            blocking.append({{"severity": "high", "file": "", "detail": f"Auditor {{auditor_name}} returned non-dict result.", "auditor": auditor_name}})
                            continue
                        verdict = _clean_field(res.get("verdict") or "", max_len=24).upper()
                        raw_findings = res.get("findings")
                        iter_findings = raw_findings if isinstance(raw_findings, list) else []
                        bot_findings = []
                        for f in iter_findings:
                            if not isinstance(f, dict):
                                continue
                            f_sev = str(f.get("severity") or "").strip().lower()
                            if f_sev not in ("critical", "high", "medium"):
                                continue
                            clean_item = {{
                                "severity": f_sev,
                                "file": f.get("file"),
                                "detail": f.get("detail"),
                                "auditor": auditor_name,
                            }}
                            if f.get("fix_hint"):
                                clean_item["fix_hint"] = f.get("fix_hint")
                            bot_findings.append(clean_item)
                        blocking.extend(bot_findings)
                        if verdict != "CLEAN" and not bot_findings:
                            unclean_auditors.append(auditor_name)
                            blocking.append({{
                                "severity": "medium",
                                "file": "",
                                "detail": f"Auditor {{auditor_name}} reported verdict '{{verdict}}': {{_clean_field(res.get('summary') or '', max_len=240)}}",
                                "auditor": auditor_name,
                            }})

                    # Decision 2A: Auto-run optional $0 local visual-check whenever .html/.htm files changed (or Visual QA enabled).
                    html_targets = []
                    _wt_real = Path(os.path.realpath(WORKTREE))
                    _rp_real = Path(os.path.realpath(REPO))
                    _prior_runs = list(w1_runs) if isinstance(w1_runs, list) else []
                    for _we in (report.get("waves_executed") or []):
                        if isinstance(_we, dict) and _we.get("wave") == "fix" and isinstance(_we.get("runs"), list):
                            _prior_runs.extend(_we.get("runs") or [])
                    if isinstance(report.get("watchdog_rescue_runs"), list):
                        _prior_runs.extend(report.get("watchdog_rescue_runs") or [])
                    for _run in _prior_runs:
                        if not isinstance(_run, dict):
                            continue
                        _res = _run.get("result")
                        if not isinstance(_res, dict):
                            continue
                        _fm = _res.get("files_modified")
                        if not isinstance(_fm, list):
                            continue
                        for _mf in _fm:
                            if not isinstance(_mf, str) or any(ord(ch) < 32 or ord(ch) == 127 for ch in _mf):
                                continue
                            _raw_m = _mf.strip().replace("\\\\", "/")
                            for _pfx in (str(_wt_real).replace("\\\\", "/") + "/", str(_rp_real).replace("\\\\", "/") + "/"):
                                if _raw_m.startswith(_pfx):
                                    _raw_m = _raw_m[len(_pfx):]
                                    break
                            _mrel = posixpath.normpath(_strip_rel(_raw_m))
                            if not _mrel or _mrel in (".", "..") or _mrel.startswith("/") or ".." in _mrel.split("/"):
                                continue
                            if not _mrel.lower().endswith((".html", ".htm")) or _mrel in html_targets:
                                continue
                            _cur = _wt_real
                            _has_sym = False
                            for _seg in Path(_mrel).parts:
                                _cur = _cur / _seg
                                if _cur.is_symlink():
                                    _has_sym = True
                                    break
                            if not _has_sym and _cur.is_file():
                                html_targets.append(_mrel)
                    _vis_is_fallback = False
                    if not html_targets and VISUAL_QA_ENABLED:
                        for _fallback in ("index.html", "ui/index.html", "public/index.html", "static/dashboard.html"):
                            _fb_cur = _wt_real
                            _fb_sym = False
                            for _seg in Path(_fallback).parts:
                                _fb_cur = _fb_cur / _seg
                                if _fb_cur.is_symlink():
                                    _fb_sym = True
                                    break
                            if not _fb_sym and _fb_cur.is_file():
                                html_targets.append(_fallback)
                                _vis_is_fallback = True
                                break
                    if html_targets:
                        vis_checks = []
                        for _ht in html_targets[:3]:
                            _rc_v, _v_data, _v_err = _run_bcb([
                                "watchdog", "visual-check",
                                "--repo", REPO,
                                "--worktree", WORKTREE,
                                "--html", _ht,
                                "--json",
                            ], timeout_s=45)
                            vis_checks.append({{"html": _ht, "rc": _rc_v, "fallback": _vis_is_fallback, "result": _v_data, "stderr": _v_err}})
                            if _rc_v != 0 or not isinstance(_v_data, dict):
                                report.setdefault("visual_check_warnings", []).append({{"html": _ht, "rc": _rc_v, "detail": _clean_field(_v_err or "visual-check failed", max_len=240)}})
                            elif _v_data.get("reason") in ("timeout", "runtime_error"):
                                report.setdefault("visual_check_warnings", []).append({{"html": _ht, "rc": _rc_v, "reason": _v_data.get("reason"), "detail": _clean_field(str((_v_data.get("issues") or [{{}}])[0].get("detail") if isinstance((_v_data.get("issues") or [None])[0], dict) else _v_data.get("reason")), max_len=240)}})
                            elif not _v_data.get("skipped") and not _v_data.get("passed", True):
                                for _vi in (_v_data.get("issues") or []):
                                    if not isinstance(_vi, dict):
                                        continue
                                    if _vis_is_fallback:
                                        report.setdefault("visual_check_warnings", []).append({{
                                            "html": _ht,
                                            "rc": _rc_v,
                                            "reason": "fallback_visual_issue",
                                            "detail": f"[visual-check {{_clean_field(_vi.get('viewport', ''), max_len=24)}} {{_clean_field(_vi.get('kind', ''), max_len=32)}}] {{_clean_field(_vi.get('detail') or '', max_len=240)}}",
                                        }})
                                    else:
                                        blocking.append({{
                                            "severity": str(_vi.get("severity") or "high").lower(),
                                            "file": _ht,
                                            "detail": f"[visual-check {{_clean_field(_vi.get('viewport', ''), max_len=24)}} {{_clean_field(_vi.get('kind', ''), max_len=32)}}] {{_clean_field(_vi.get('detail') or '', max_len=240)}}",
                                            "fix_hint": "Fix overlapping/overflowing/clipped layout at desktop and mobile viewports.",
                                            "auditor": "watchdog_visual_check",
                                        }})
                        report.setdefault("visual_checks", []).extend(vis_checks)

                    if not blocking and not unclean_auditors:
                        audit_clean = True
                        log(f"Audit Round {{round_idx}}: VERDICT CLEAN (0 critical/high/medium).")
                        break

                    # Deduplicate across concurrent auditors, preserve auditor consensus, and sort by severity BEFORE capping at 25.
                    blocking = _normalize_and_dedup_findings(blocking)
                    audit_file = _write_handoff_file(
                        f"audit_round_{{round_idx}}_findings.json",
                        json.dumps(_redact_obj(blocking), indent=2),
                    )
                    if audit_file:
                        report.setdefault("audit_findings_files", []).append(audit_file)
                    if round_idx >= MAX_AUDIT_LOOPS:
                        log(f"Audit Round {{round_idx}} found {{len(blocking)}} blocking finding(s); max_audit_loops ({{MAX_AUDIT_LOOPS}}) reached, aborting.")
                        report["ok"] = False
                        report["error"] = "max_audit_loops_exceeded"
                        report["remaining_findings"] = _redact_obj(blocking[:25])
                        if audit_file:
                            report["final_audit_findings_file"] = audit_file
                        _abort_sprint("Exceeded max_audit_loops during Wave 2 audit")
                        break

                    log(f"Audit Round {{round_idx}} found {{len(blocking)}} blocking finding(s); routing to owning builder(s).")
                    audit_ptr = f"Full uncut findings JSON: `{{audit_file}}`\\n" if audit_file else ""

                    builder_fixes = {{}}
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
                        if audit_file:
                            report["final_audit_findings_file"] = audit_file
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
                                + "AUDIT FINDINGS TO FIX IN YOUR OWNED FILES (ALL BLOCKING ITEMS):\\n"
                                + audit_ptr
                                + _format_fix_findings(pair[1], max_chars=FINDINGS_MAX_CHARS)
                            ),
                        ),
                    )
                    report["waves_executed"].append({{"wave": "fix", "round": round_idx, "phase": "BUILD", "runs": fix_runs}})
                    blocked_fix = []
                    for f_idx, f_run in enumerate(fix_runs):
                        f_res = f_run.get("result")
                        if isinstance(f_res, dict) and f_res.get("status") == "ok":
                            continue
                        fb_name = f_run["bot"]
                        f_diag = json.dumps(f_res, indent=2) if isinstance(f_res, dict) else str(f_res)
                        f_rescue = await _attempt_auto_rescue(
                            workers_by_bot[fb_name],
                            f"Fix Loop round {{round_idx}} builder failed",
                            f_diag,
                            extra_context=audit_ptr + "AUDIT FINDINGS (ALL BLOCKING ITEMS):\\n" + _format_fix_findings(builder_fixes[fb_name][1], max_chars=RESCUE_FINDINGS_MAX_CHARS),
                        )
                        if f_rescue is not None and isinstance(f_rescue.get("result"), dict) and f_rescue["result"].get("status") == "ok":
                            fix_runs[f_idx] = _merge_run_files(fix_runs[f_idx], f_rescue)
                        else:
                            blocked_fix.append(fb_name)
                            _mark_bot_stuck(
                                fb_name,
                                f"Fix Loop round {{round_idx}} failed (rescue_attempted={{rescue_counts.get(fb_name, 0) > 0}})",
                                rescue_attempted=rescue_counts.get(fb_name, 0) > 0,
                                failure_sig="auto_rescue_exhausted" if rescue_counts.get(fb_name, 0) > 0 else "fix_builder_blocked",
                            )
                    if blocked_fix:
                        report["ok"] = False
                        report["error"] = "auto_rescue_exhausted" if any(rescue_counts.get(b, 0) > 0 for b in blocked_fix) else "fix_builder_blocked"
                        report["blocked_bots"] = blocked_fix
                        if audit_file:
                            report["final_audit_findings_file"] = audit_file
                        _abort_sprint(f"Fix loop blocked: {{','.join(blocked_fix)}}")
                        break

                    wdf_ok, wdf_data, wdf_err = await _enforce_build_watchdog(fix_runs, f"Fix round {{round_idx}}")
                    if not wdf_ok:
                        report["ok"] = False
                        report["error"] = (wdf_data or {{}}).get("error") or "watchdog_check_failed"
                        report["watchdog_result"] = wdf_data
                        report["watchdog_stderr"] = wdf_err
                        if audit_file:
                            report["final_audit_findings_file"] = audit_file
                        _abort_sprint(f"Post-Fix round {{round_idx}} Watchdog check failed")
                        break

                    prev_audit_file = audit_file
                    prev_finding_count = len(blocking)
                    raw_checked = wdf_data.get("checked_files") if isinstance(wdf_data, dict) else None
                    prev_fix_files = _safe_rel_audit_paths(raw_checked, max_items=50) if isinstance(raw_checked, list) else []

            if audit_clean:
                phase("Submit & Complete")
                contract_file_path = None
                if contract_block:
                    bcb_root = Path(REPO) / ".bcb"
                    contract_dir = bcb_root / "caches"
                    if not bcb_root.is_symlink() and not contract_dir.is_symlink():
                        try:
                            contract_dir.mkdir(parents=True, exist_ok=True)
                            if not contract_dir.is_symlink():
                                c_fd, c_tmp = tempfile.mkstemp(
                                    prefix=".bcb-contract-",
                                    suffix=".txt",
                                    dir=str(contract_dir),
                                )
                                try:
                                    with os.fdopen(c_fd, "w", encoding="utf-8") as cfh:
                                        cfh.write(contract_block)
                                    os.chmod(c_tmp, 0o600)
                                    contract_file_path = c_tmp
                                except Exception:
                                    try:
                                        os.unlink(c_tmp)
                                    except OSError:
                                        pass
                                    raise
                        except OSError:
                            contract_file_path = None

                def _build_submit_args():
                    new_tests = _discover_new_tests(WORKTREE)
                    args_list = [
                        "submit", PLAN["lead_bot"],
                        "--repo", REPO,
                        "--worktree", WORKTREE,
                        "--keep-worktree-on-quarantine",
                        "--summary", f"Concurrent sprint {{SPRINT_ID}}: {{_clip_no_split_tag(PLAN['goal'], 180)}}",
                        "--json",
                    ]
                    if contract_file_path:
                        args_list.extend(["--contract-file", contract_file_path])
                    for nt in new_tests:
                        args_list.extend(["--regression-test", nt])
                    return args_list

                try:
                    rc_sub, sub_data, sub_err = _run_bcb(_build_submit_args())
                    if rc_sub == 3 and isinstance(sub_data, dict) and sub_data.get("gate") == "alignment":
                        align_rescue = await _attempt_auto_rescue(
                            lead_worker,
                            f"Layer 2 Alignment Gate rejected submit ({{sub_data.get('verdict')}})",
                            json.dumps(sub_data, indent=2),
                        )
                        if align_rescue is not None and isinstance(align_rescue.get("result"), dict) and align_rescue["result"].get("status") == "ok":
                            post_align_pb = _find_per_builder_scope_violations([align_rescue])
                            if post_align_pb:
                                bad_after = post_align_pb[0][2]
                                rc_sub = 2
                                sub_data = {{
                                    "ok": False,
                                    "gate": "watchdog_scope",
                                    "error": "scope_fence_violation",
                                    "bot": lead_worker["bot"],
                                    "offending_paths": bad_after,
                                    "allowed_patterns": list(lead_worker.get("owns") or []),
                                }}
                                sub_err = f"Watchdog per-builder scope_fence_violation after alignment rescue: {{', '.join(bad_after)}}"
                            else:
                                rc_sub, sub_data, sub_err = _run_bcb(_build_submit_args())
                        if rc_sub != 0:
                            if isinstance(sub_data, dict):
                                sub_gate = str(sub_data.get("gate") or "").strip()
                                sub_err_code = str(sub_data.get("error") or "").strip()
                                if sub_gate == "alignment" or sub_err_code == "task_alignment_rejected":
                                    fail_sig = "task_alignment_rejected"
                                    stuck_note = f"Alignment Gate rejected submit ({{sub_data.get('verdict') or 'rejected'}})"
                                elif sub_err_code in ("scope_fence_violation", "diff_churn_exceeded") or sub_gate in ("watchdog_scope", "watchdog_churn"):
                                    kind_code = sub_err_code or sub_gate
                                    fail_sig = kind_code if kind_code.startswith("watchdog_") else f"watchdog_{{kind_code}}"
                                    off_paths = sub_data.get("offending_paths") or []
                                    detail_snip = ", ".join(str(p) for p in off_paths)[:80] if off_paths else kind_code
                                    stuck_note = f"Watchdog {{kind_code}} after alignment rescue: {{detail_snip}}"
                                elif sub_err_code:
                                    fail_sig = sub_err_code
                                    stuck_note = f"Submit failed after alignment rescue (gate={{sub_gate or 'unknown'}}, error={{sub_err_code}})"
                                elif sub_gate:
                                    fail_sig = f"submit_gate_{{sub_gate.lower()}}_failed"
                                    stuck_note = f"Gate {{sub_gate}} rejected submit after alignment rescue"
                                else:
                                    fail_sig = f"submit_failed_rc_{{rc_sub}}"
                                    stuck_note = f"Submit failed after alignment rescue (rc={{rc_sub}})"
                            else:
                                fail_sig = f"submit_failed_rc_{{rc_sub}}"
                                stuck_note = f"Submit failed after alignment rescue (rc={{rc_sub}})"
                            _mark_bot_stuck(
                                lead_worker["bot"],
                                stuck_note,
                                rescue_attempted=rescue_counts.get(lead_worker["bot"], 0) > 0,
                                failure_sig=fail_sig,
                            )
                finally:
                    if contract_file_path:
                        try:
                            os.unlink(contract_file_path)
                        except OSError:
                            pass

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
                    if isinstance(sub_data, dict) and sub_data.get("error"):
                        report["error"] = sub_data["error"]
                    _abort_sprint("Gate 2A/2B/Alignment submit failed")
else:
    ro_dept = str(wave1.get("department") or "audit").strip().lower()
    if ro_dept not in ("audit", "research", "command"):
        ro_dept = "audit"
    ro_wd_args = [
        "watchdog", "check",
        "--repo", REPO,
        "--worktree", WORKTREE,
        "--department", ro_dept,
        "--json",
    ]
    if w1_ro_snap_before:
        ro_wd_args.extend(["--since-snapshot", w1_ro_snap_before])
    rc_w1_ro, w1_ro_data, w1_ro_err = _run_bcb(ro_wd_args)
    if rc_w1_ro != 0:
        report["ok"] = False
        report["error"] = (w1_ro_data or {{}}).get("error") or "readonly_violation"
        report["watchdog_result"] = w1_ro_data
        report["watchdog_stderr"] = w1_ro_err
        _abort_sprint(f"Wave 1 read-only watchdog violation ({{ro_dept}})")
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

print(json.dumps(_redact_obj(report), indent=2))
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
